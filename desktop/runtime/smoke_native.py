"""Real offline design + clone smoke. Writes evidence only to --output-dir."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio.desktop_tts import DesktopTTS


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--device", default="cpu", choices=("cpu", "auto", "cuda"))
    parser.add_argument("--design-only", action="store_true")
    args = parser.parse_args()
    output = Path(args.output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    class LoggedTTS(DesktopTTS):
        def _run(self, command, text, log, cancel):
            try:
                return super()._run(command, text, log, cancel)
            finally:
                (output / ("clone.log" if "--ref-wav" in command else "design.log")).write_bytes(log.read_bytes())
    native = LoggedTTS(args.models, device=args.device)
    record = {"device_requested": args.device, "fingerprint": native.fingerprint(), "takes": []}
    text = "你好，这是本机配音测试。"
    for name in (("design",) if args.design_only else ("design", "clone")):
        path = output / (name + ".wav")
        start = time.monotonic()
        native.synthesize(text, path, reference=(output / "design.wav", text) if name == "clone" else None,
                          direction="A calm adult male voice, natural and clear Mandarin Chinese.")
        with wave.open(str(path), "rb") as audio:
            pcm = audio.readframes(audio.getnframes())
            assert audio.getframerate() == 24000 and audio.getnchannels() == 1
            assert any(pcm), "silent waveform"
            seconds = audio.getnframes() / audio.getframerate()
        take = {"mode": name, "duration": seconds, "elapsed": time.monotonic() - start,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "device_observed": native.last_device}
        record["takes"].append(take)
        (output / "smoke.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        print(json.dumps(take), flush=True)


if __name__ == "__main__":
    main()
