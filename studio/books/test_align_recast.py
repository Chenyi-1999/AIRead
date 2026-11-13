"""Small PCM fixtures for conservative sentence-boundary alignment."""

from array import array
import math
from pathlib import Path
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent))
import align_recast


SAMPLE_RATE = 24_000


def _fixture(path, *, quiet_boundary=True):
    frames = []
    for index in range(SAMPLE_RATE):
        time = index / SAMPLE_RATE
        audible = time < 0.27 or time > 0.44
        if not quiet_boundary:
            audible = True
        value = round(10000 * math.sin(2 * math.pi * 240 * time)) if audible else 0
        frames.append(value)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(array("h", frames).tobytes())


def _fixture_long_pause(path):
    sample_rate = 8_000
    samples = array("h")
    for frame in range(sample_rate * 8):
        time = frame / sample_rate
        quiet = 6.625 <= time < 7.407
        value = 0 if quiet else round(10000 * math.sin(2 * math.pi * 240 * time))
        samples.append(value)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(samples.tobytes())


class SentenceAlignmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.wav = Path(self.temp.name) / "continuous.wav"
        _fixture(self.wav)

    def test_accepts_same_pronunciation_and_cuts_inside_pause(self):
        ranges = align_recast.split_recording(
            self.wav,
            ["李追远", "很平静"],
            ["李", "追", "元", "很", "平", "静"],
            [0.04, 0.13, 0.22, 0.47, 0.56, 0.66],
            character_phones={"远": "yuan", "元": "yuan"},
        )
        self.assertIsNotNone(ranges)
        self.assertEqual(len(ranges), 2)
        self.assertEqual(ranges[0][0], 0)
        self.assertEqual(ranges[-1][1], SAMPLE_RATE)
        self.assertEqual(ranges[0][1], ranges[1][0])
        self.assertGreater(ranges[0][1], round(0.27 * SAMPLE_RATE))
        self.assertLess(ranges[0][1], round(0.44 * SAMPLE_RATE))

    def test_rejects_bad_transcript_and_uncertain_acoustic_seam(self):
        valid_tokens = ["李", "追", "远", "很", "平", "静"]
        valid_times = [0.04, 0.13, 0.22, 0.47, 0.56, 0.66]
        self.assertIsNone(align_recast.split_recording(
            self.wav, ["李追远", "完全不同"], valid_tokens, valid_times,
        ))
        noisy = Path(self.temp.name) / "no-pause.wav"
        _fixture(noisy, quiet_boundary=False)
        self.assertIsNone(align_recast.split_recording(
            noisy, ["李追远", "很平静"], valid_tokens, valid_times,
        ))

    def test_edit_score_handles_punctuation_and_repetition(self):
        self.assertEqual(align_recast.match_rate("唱嘛，唱嘛！", "唱嘛唱嘛"), 1.0)
        self.assertAlmostEqual(align_recast.match_rate("李追远", "李追元"), 2 / 3)
        self.assertGreater(
            align_recast.match_rate(
                "李追远", "李追元", {"远": "yuan", "元": "yuan"},
            ),
            0.90,
        )

    def test_rejects_tokens_that_split_a_written_word(self):
        result = align_recast.split_recording(
            self.wav,
            ["李追远", "很平静"],
            ["李", "追", "远很", "平", "静"],
            [0.04, 0.13, 0.22, 0.56, 0.66],
        )
        self.assertIsNone(result)

    def test_allows_one_interior_error_in_a_40_character_line(self):
        first = list("甲乙丙丁戊己庚辛壬癸") * 4
        heard = first.copy()
        heard[19] = "黑"
        second = list("后来天气晴朗")
        tokens = heard + second
        times = [0.015 + index * 0.005 for index in range(len(heard))]
        times += [0.50 + index * 0.055 for index in range(len(second))]

        ranges = align_recast.split_recording(
            self.wav,
            ["".join(first), "".join(second)],
            tokens,
            times,
        )
        self.assertIsNotNone(ranges)
        self.assertEqual(len(ranges), 2)

    def test_rejects_an_error_on_a_sentence_boundary(self):
        first = list("甲乙丙丁戊己庚辛壬癸") * 4
        heard = first.copy()
        heard[-1] = "黑"
        second = list("后来天气晴朗")
        tokens = heard + second
        times = [0.015 + index * 0.005 for index in range(len(heard))]
        times += [0.50 + index * 0.055 for index in range(len(second))]

        self.assertIsNone(align_recast.split_recording(
            self.wav,
            ["".join(first), "".join(second)],
            tokens,
            times,
        ))

    def test_uses_overlap_of_long_pause_and_true_boundary_window(self):
        wav = Path(self.temp.name) / "long-pause.wav"
        _fixture_long_pause(wav)
        ranges = align_recast.split_recording(
            wav,
            ["边缘", "坐在"],
            ["边", "缘", "坐", "在"],
            [6.24, 6.36, 7.32, 7.56],
        )
        self.assertIsNotNone(ranges)
        self.assertEqual(len(ranges), 2)
        cut_seconds = ranges[0][1] / 8_000
        self.assertGreaterEqual(cut_seconds, 6.625)
        self.assertLessEqual(cut_seconds, 7.32)


if __name__ == "__main__":
    unittest.main()
