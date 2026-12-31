"""Fast, ephemeral Windows reading proof. Never part of a voice or a render.

The private loopback editor can send a few *plain text* lines to the local
System.Speech synthesizer. The program is constant. No script, voice name,
path or switch is supplied by the requester. A single bounded child only
writes PCM to a pipe. All playback and highlighting happen in the editor.
"""
from __future__ import annotations

from dataclasses import dataclass
import io
import json
import os
import re
import struct
import subprocess
import threading
import wave

from studio.server import APIError
from studio.device_policy import system_directory


RATE = 16000
MAX_LINES = 16
MAX_CHARS = 800
MAX_PCM = RATE * 2 * 360
TIMEOUT = 25
_GATE = threading.BoundedSemaphore(1)


def executable():
    base = system_directory()
    if base:
        path = base / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if path.is_file():
            return path
    return None


# Use the inbox Windows PowerShell and .NET Framework. The request data
# travels as ASCII JSON, including surrogate pairs, via standard input only.
# Speak(string) is intentionally the plain-text overload, never SpeakSsml.
_PROGRAM = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$reader = $null
$pcm = $null
try {
    Add-Type -AssemblyName System.Speech
    $data = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
    $reader = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $selected = $reader.GetInstalledVoices() | Where-Object {
        $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq $data.language
    } | Select-Object -First 1
    if (-not $selected) { exit 21 }
    $reader.SelectVoice($selected.VoiceInfo.Name)
    $reader.Rate = [int]$data.rate
    $format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
        16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
        [System.Speech.AudioFormat.AudioChannel]::Mono)
    $pcm = New-Object System.IO.MemoryStream
    $reader.SetOutputToAudioStream($pcm, $format)
    $sizes = @()
    foreach ($line in $data.lines) {
        $reader.Speak([string]$line)
        if ($pcm.Length -gt 11520000) { exit 22 }
        $sizes += [int]$pcm.Length
    }
    $reader.SetOutputToNull()
    $stream = [Console]::OpenStandardOutput()
    foreach ($size in $sizes) {
        $header = [BitConverter]::GetBytes([int]$size)
        $stream.Write($header, 0, 4)
    }
    $pcm.WriteTo($stream)
    $stream.Flush()
} catch {
    exit 23
} finally {
    if ($null -ne $reader) { $reader.Dispose() }
    if ($null -ne $pcm) { $pcm.Dispose() }
}
"""


@dataclass(frozen=True)
class Reading:
    audio: bytes
    ends: tuple[int, ...]
    language: str


def request(payload):
    if not isinstance(payload, dict) or set(payload) - {"lines", "rate", "language"}:
        raise APIError(400, "请提供要校听的台词。")
    lines = payload.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= MAX_LINES:
        raise APIError(400, "一次校听可选择 1 到 16 句。")
    if not all(isinstance(line, str) and any(c.isalnum() for c in line) and
               not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", line) for line in lines):
        raise APIError(400, "请先选择有正文的台词。")
    if sum(map(len, lines)) > MAX_CHARS:
        raise APIError(413, "一次校听最多 800 字，长段请分开试听。")
    rate = payload.get("rate", 0)
    if type(rate) is not int or not -4 <= rate <= 6:
        raise APIError(400, "校听语速超出范围。")
    language = payload.get("language", "auto")
    if language == "auto":
        language = "zh" if any(re.search(r"[\u3400-\u9fff]", line) for line in lines) else "en"
    if language not in ("zh", "en"):
        raise APIError(400, "系统校听支持中文或英文。")
    return {"lines": lines, "rate": rate, "language": language}


def _decode(data, count, language):
    head = count * 4
    if not head < len(data) <= head + MAX_PCM:
        raise APIError(502, "没有收到完整的系统朗读音频。")
    sizes = struct.unpack_from("<" + "I" * count, data)
    if (any(end % 2 or end <= start for start, end in zip((0, *sizes), sizes))
            or sizes[-1] != len(data) - head):
        raise APIError(502, "系统朗读音频的句子位置无效。")
    result = io.BytesIO()
    with wave.open(result, "wb") as audio:
        audio.setparams((1, 2, RATE, 0, "NONE", "NONE"))
        audio.writeframes(data[head:])
    return Reading(result.getvalue(), tuple(round(end * 500 / RATE) for end in sizes), language)


def synthesize(payload):
    info = request(payload)
    exe = executable()
    if not exe:
        raise APIError(503, "当前系统没有可用的 Windows 本地朗读组件。")
    if not _GATE.acquire(timeout=3):
        raise APIError(409, "上次校听还在处理，请稍后重试。")
    try:
        command = [str(exe), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _PROGRAM]
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("AIREAD_")}
        env["PSModulePath"] = str(exe.parent / "Modules")
        data = json.dumps(info, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        try:
            output = subprocess.run(command, cwd=exe.parent, env=env, input=data, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                    timeout=TIMEOUT, check=False)
        except subprocess.TimeoutExpired:
            raise APIError(504, "系统校听超时。请缩短台词或检查 Windows 语音包。") from None
        except OSError:
            raise APIError(503, "无法启动系统校听，请检查 Windows 语音组件。") from None
        if output.returncode == 21:
            label = "中文" if info["language"] == "zh" else "英文"
            raise APIError(503, f"没有找到{label}系统语音。可在 Windows 语言设置中添加相应语音包。")
        if output.returncode == 22:
            raise APIError(413, "本段朗读超过 6 分钟，请分开校听。")
        if output.returncode:
            raise APIError(503, "Windows 朗读不可用。请检查系统语音包或改用正式角色试听。")
        return _decode(output.stdout, len(info["lines"]), info["language"])
    finally:
        _GATE.release()
