"""Conservative sentence boundaries for a continuously spoken Chinese passage.

The caller supplies the exact spoken strings and corresponding one-character
recognition tokens. Uncertain recognition or timing returns None, asking the
caller to synthesize the group sentence-by-sentence.
"""

from __future__ import annotations

from array import array
import math
from pathlib import Path
import sys
import unicodedata
import wave


def _characters(text: str) -> list[str]:
    return [char.casefold() for char in text if unicodedata.category(char)[0] in "LN"]


def _phone(character: str, phones: dict[str, str] | None) -> str:
    if phones is not None:
        value = phones.get(character)
        if isinstance(value, str) and value:
            return value.casefold()
    return character


def match_rate(
    expected: str,
    heard: str,
    character_phones: dict[str, str] | None = None,
) -> float:
    """Return normalized edit similarity, optionally allowing same-phone chars."""
    left = _characters(expected)
    right = _characters(heard)
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0

    previous = list(range(len(right) + 1))
    for row, left_char in enumerate(left, start=1):
        current = [row]
        left_phone = _phone(left_char, character_phones)
        for column, right_char in enumerate(right, start=1):
            substitution = previous[column - 1] + (
                0 if left_char == right_char else
                0.25 if left_phone == _phone(right_char, character_phones) else 1
            )
            current.append(min(
                previous[column] + 1,
                current[column - 1] + 1,
                substitution,
            ))
        previous = current
    return max(0.0, 1.0 - previous[-1] / max(len(left), len(right)))


def _align(
    expected: list[str],
    heard: list[str],
    character_phones: dict[str, str] | None,
) -> tuple[float, list[int | None]]:
    """Globally align characters and map each expected character to recognition."""
    row_count, column_count = len(expected), len(heard)
    costs = [[0.0] * (column_count + 1) for _ in range(row_count + 1)]
    operations = [[""] * (column_count + 1) for _ in range(row_count + 1)]

    for row in range(1, row_count + 1):
        costs[row][0] = float(row)
        operations[row][0] = "delete"
    for column in range(1, column_count + 1):
        costs[0][column] = float(column)
        operations[0][column] = "insert"

    for row, expected_char in enumerate(expected, start=1):
        expected_phone = _phone(expected_char, character_phones)
        for column, heard_char in enumerate(heard, start=1):
            phone_matches = expected_phone == _phone(heard_char, character_phones)
            substitution = 0.0 if expected_char == heard_char else 0.25 if phone_matches else 1.0
            candidates = (
                (costs[row - 1][column - 1] + substitution,
                 "match" if expected_char == heard_char else "phone" if phone_matches else "substitute"),
                (costs[row - 1][column] + 1.0, "delete"),
                (costs[row][column - 1] + 1.0, "insert"),
            )
            costs[row][column], operations[row][column] = min(candidates, key=lambda item: item[0])

    mapping: list[int | None] = [None] * row_count
    row, column = row_count, column_count
    while row or column:
        operation = operations[row][column]
        if operation in ("match", "phone"):
            mapping[row - 1] = column - 1
            row -= 1
            column -= 1
        elif operation == "substitute":
            row -= 1
            column -= 1
        elif operation == "delete":
            row -= 1
        elif operation == "insert":
            column -= 1
        else:
            return 0.0, [None] * row_count

    rate = 1.0 - costs[row_count][column_count] / max(row_count, column_count)
    return max(0.0, rate), mapping


def _quiet_regions(
    samples: array,
    sample_rate: int,
    quiet_dbfs: float,
    minimum_silence_seconds: float,
) -> list[tuple[int, int]]:
    window_frames = max(1, round(sample_rate * 0.012))
    step_frames = max(1, round(sample_rate * 0.005))
    minimum_frames = max(window_frames, round(sample_rate * minimum_silence_seconds))
    amplitude_limit = 32767 * (10 ** (quiet_dbfs / 20))

    regions: list[tuple[int, int]] = []
    region_start: int | None = None
    region_end = 0
    last_quiet_start: int | None = None

    for start in range(0, len(samples) - window_frames + 1, step_frames):
        square_sum = sum(sample * sample for sample in samples[start:start + window_frames])
        quiet = square_sum <= amplitude_limit * amplitude_limit * window_frames
        continuing = last_quiet_start is None or start - last_quiet_start <= step_frames * 2
        if quiet and continuing:
            if region_start is None:
                region_start = start
            region_end = start + window_frames
            last_quiet_start = start
            continue

        if region_start is not None and region_end - region_start >= minimum_frames:
            regions.append((region_start, region_end))
        if quiet:
            region_start = start
            region_end = start + window_frames
            last_quiet_start = start
        else:
            region_start = None
            region_end = start
            last_quiet_start = None

    if region_start is not None and region_end - region_start >= minimum_frames:
        regions.append((region_start, region_end))
    return regions


def split_recording(
    wav_path: str | Path,
    texts: list[str],
    heard_tokens: list[str],
    timestamps_seconds: list[float],
    *,
    character_phones: dict[str, str] | None = None,
    overall_match_min: float = 0.94,
    line_match_min: float = 0.90,
    quiet_dbfs: float = -36.0,
    minimum_silence_seconds: float = 0.024,
    boundary_margin_seconds: float = 0.18,
) -> list[tuple[int, int]] | None:
    """Return half-open PCM frame ranges, or None to request single-line audio.

    Text must exactly match the normalized strings submitted to recognition.
    For SenseVoice, decode with use_itn=False and provide its character tokens
    and start timestamps. The caller must subtract any added audio-padding offset.
    The output ranges partition the whole mono PCM16 WAV without overlap.
    """
    if not texts:
        return None
    if len(texts) == 1:
        try:
            with wave.open(str(wav_path), "rb") as source:
                if source.getcomptype() != "NONE" or source.getnchannels() != 1 or source.getsampwidth() != 2:
                    return None
                total = source.getnframes()
                return [(0, total)] if total else None
        except (OSError, EOFError, wave.Error):
            return None
    if len(heard_tokens) != len(timestamps_seconds):
        return None
    if (not -96.0 <= quiet_dbfs <= 0.0 or minimum_silence_seconds <= 0
            or boundary_margin_seconds <= 0
            or not 0.0 <= overall_match_min <= 1.0
            or not 0.0 <= line_match_min <= 1.0):
        return None

    expected_by_line = [_characters(text) for text in texts]
    expected = [char for line in expected_by_line for char in line]
    if not expected:
        return None

    heard: list[str] = []
    token_indexes: list[int] = []
    token_char_lengths: list[int] = []
    last_timestamp = -1.0
    for token_index, (token, timestamp) in enumerate(zip(heard_tokens, timestamps_seconds)):
        if not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp):
            return None
        if timestamp < 0 or timestamp < last_timestamp:
            return None
        last_timestamp = float(timestamp)
        token_characters = _characters(token)
        token_char_lengths.append(len(token_characters))
        heard.extend(token_characters)
        token_indexes.extend([token_index] * len(token_characters))
    if not heard:
        return None

    rate, mapping = _align(expected, heard, character_phones)
    if rate < overall_match_min:
        return None

    line_spans: list[tuple[int, int]] = []
    offset = 0
    for line in expected_by_line:
        if not line:
            return None
        end = offset + len(line)
        guard = min(2, len(line))
        guarded_indexes = [
            *range(offset, offset + guard),
            *range(end - guard, end),
        ]
        guarded = [mapping[index] for index in guarded_indexes]
        if any(index is None for index in guarded):
            return None
        if any(
            expected[index] != heard[mapping[index]]
            and _phone(expected[index], character_phones)
            != _phone(heard[mapping[index]], character_phones)
            for index in guarded_indexes
        ):
            return None

        first_heard = mapping[offset]
        last_heard = mapping[end - 1]
        if first_heard is None or last_heard is None or first_heard > last_heard:
            return None
        heard_line = "".join(heard[first_heard:last_heard + 1])
        if match_rate("".join(line), heard_line, character_phones) < line_match_min:
            return None
        line_spans.append((offset, end))
        offset = end

    try:
        with wave.open(str(wav_path), "rb") as source:
            if source.getcomptype() != "NONE" or source.getnchannels() != 1 or source.getsampwidth() != 2:
                return None
            sample_rate = source.getframerate()
            frame_count = source.getnframes()
            if sample_rate < 8000 or frame_count == 0:
                return None
            duration = frame_count / sample_rate
            if any(timestamp > duration for timestamp in timestamps_seconds):
                return None
            samples = array("h")
            samples.frombytes(source.readframes(frame_count))
            if samples.itemsize != 2:
                return None
            if sys.byteorder != "little":
                samples.byteswap()
    except (OSError, EOFError, wave.Error, OverflowError):
        return None

    quiet_regions = _quiet_regions(samples, sample_rate, quiet_dbfs, minimum_silence_seconds)
    cut_frames: list[int] = []
    for (_, left_end), (right_start, _) in zip(line_spans, line_spans[1:]):
        left_heard = mapping[left_end - 1]
        right_heard = mapping[right_start]
        if left_heard is None or right_heard is None:
            return None

        left_token = token_indexes[left_heard]
        right_token = token_indexes[right_heard]
        if (left_token >= right_token or token_char_lengths[left_token] != 1
                or token_char_lengths[right_token] != 1
                or right_heard != left_heard + 1):
            return None
        left_time = float(timestamps_seconds[left_token])
        right_time = float(timestamps_seconds[right_token])
        gap_seconds = right_time - left_time
        if gap_seconds <= 0 or gap_seconds > 1.8:
            return None
        midpoint = (left_time + right_time) / 2
        left_edge = round(left_time * sample_rate)
        right_edge = round(right_time * sample_rate)
        midpoint_margin_seconds = max(
            boundary_margin_seconds,
            (gap_seconds - minimum_silence_seconds) / 2,
        )
        margin_frames = round(sample_rate * midpoint_margin_seconds)
        center = round(midpoint * sample_rate)
        candidates = []
        for quiet_start, quiet_end in quiet_regions:
            overlap_start = max(quiet_start, left_edge)
            overlap_end = min(quiet_end, right_edge)
            overlap_center = (overlap_start + overlap_end) // 2
            if (overlap_end - overlap_start >= round(sample_rate * minimum_silence_seconds)
                    and center - margin_frames <= overlap_center <= center + margin_frames):
                candidates.append((overlap_start, overlap_end))
        if not candidates:
            return None
        chosen_start, chosen_end = min(
            candidates,
            key=lambda region: abs((region[0] + region[1]) / 2 - center),
        )
        cut = (chosen_start + chosen_end) // 2
        cut = min(frame_count - 1, max(1, cut))
        if cut_frames and cut <= cut_frames[-1]:
            return None
        cut_frames.append(cut)

    ranges = []
    start = 0
    for end in [*cut_frames, frame_count]:
        if end <= start:
            return None
        ranges.append((start, end))
        start = end
    return ranges
