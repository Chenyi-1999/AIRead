"""Private JSON-lines worker: load one CPU ZipVoice instance for one render job.

Run only through engine.py using the isolated sherpa-onnx environment. The parent
owns timeouts and kills the complete process group on cancellation or failure.
Reference WAVs and their exact transcripts are mandatory; there is no stock voice.
API: https://github.com/k2-fsa/sherpa-onnx/blob/master/python-api-examples/zipvoice-tts.py
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time


def model_files(folder):
    folder = Path(folder)
    files = {name: folder / filename for name, filename in (
        ("tokens", "tokens.txt"), ("encoder", "encoder.int8.onnx"),
        ("decoder", "decoder.int8.onnx"), ("vocoder", "vocos_24khz.onnx"),
        ("lexicon", "lexicon.txt"), ("data_dir", "espeak-ng-data"))}
    for name in ("encoder", "decoder"):
        if not files[name].is_file() and (folder / (name + ".onnx")).is_file():
            files[name] = folder / (name + ".onnx")
    missing = [str(path) for path in files.values() if not path.exists()]
    if missing:
        raise ValueError("Missing ZipVoice model files: " + ", ".join(missing))
    return {name: str(path) for name, path in files.items()}


def atomic_json(path, value):
    path = Path(path)
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(pending, path)


def serve(model_dir, threads):
    import sherpa_onnx
    import soundfile as sf

    if not hasattr(sherpa_onnx, "OfflineTtsZipvoiceModelConfig"):
        raise RuntimeError("sherpa-onnx >= 1.12.15 with ZipVoice support is required")
    config = sherpa_onnx.OfflineTtsConfig(model=sherpa_onnx.OfflineTtsModelConfig(
        zipvoice=sherpa_onnx.OfflineTtsZipvoiceModelConfig(**model_files(model_dir)),
        provider="cpu", num_threads=threads, debug=False))
    if not config.validate():
        raise RuntimeError("Invalid ZipVoice model configuration")
    tts = sherpa_onnx.OfflineTts(config)
    references = {}
    for line in sys.stdin:
        request = json.loads(line)
        result_path = request["result"]
        try:
            audio_path, transcript = request["reference_audio"], request["reference_text"]
            if not transcript.strip():
                raise ValueError("A reference needs its exact transcript")
            if audio_path not in references:
                samples, sample_rate = sf.read(audio_path, dtype="float32", always_2d=True)
                references[audio_path] = (samples.mean(axis=1), sample_rate)
            samples, sample_rate = references[audio_path]
            generation = sherpa_onnx.GenerationConfig()
            generation.reference_audio = samples
            generation.reference_sample_rate = sample_rate
            generation.reference_text = transcript
            generation.num_steps = 4
            # Assign the map: pybind's STL getter can return a copy.
            generation.extra = {"min_char_in_sentence": "30"}
            started = time.monotonic()
            audio = tts.generate(request["text"], generation)
            if not len(audio.samples):
                raise RuntimeError("ZipVoice generated empty audio")
            sf.write(request["output"], audio.samples, audio.sample_rate, subtype="PCM_16")
            atomic_json(result_path, {"ok": True, "elapsed": time.monotonic() - started,
                "sampleRate": audio.sample_rate, "sherpaVersion": getattr(sherpa_onnx, "__version__", "unknown")})
        except Exception as exc:
            atomic_json(result_path, {"ok": False, "error": str(exc)[:1600]})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    serve(args.model, args.threads)
