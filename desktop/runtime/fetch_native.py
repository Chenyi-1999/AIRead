"""Recreate the pinned Windows payload without installing tools or drivers.

Run on Windows: python desktop/runtime/fetch_native.py --cache D:/.../cache
Author downloads are mutable: a changed upstream hash fails closed. Microsoft
app-local DLLs come from a licensed local VS 2022 redistributable directory.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import urllib.request
import zipfile

from patch_utf8 import patch


ROOT = Path(__file__).resolve().parent


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url, destination, expected):
    if destination.is_file() and sha(destination) == expected:
        return destination
    pending = destination.with_suffix(destination.suffix + ".part")
    try:
        with urllib.request.urlopen(url, timeout=60) as response, pending.open("wb") as target:
            shutil.copyfileobj(response, target, 4 * 1024 * 1024)
        if sha(pending) != expected:
            raise RuntimeError("Upstream artifact changed: " + url)
        os.replace(pending, destination)
    finally:
        pending.unlink(missing_ok=True)
    return destination


def verify(payload, manifest):
    for asset in manifest["payload"]:
        path = payload / asset["name"]
        if not path.is_file() or path.stat().st_size != asset["size"] or sha(path) != asset["sha256"]:
            raise RuntimeError("Payload verification failed: " + str(path))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--msvc-redist", type=Path, help="MSVC Redist version directory, containing x64/")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    manifest = json.loads((ROOT / "native-manifest.json").read_text(encoding="utf-8"))
    payload = ROOT / "payload/qwen"
    if args.verify_only:
        verify(payload, manifest)
        print("All native payload hashes verified.")
        return
    if not args.cache:
        parser.error("--cache is required for downloads")
    args.cache.mkdir(parents=True, exist_ok=True)
    payload.mkdir(parents=True, exist_ok=True)
    # Single-file replacements only; this script never cleans directories.
    for asset in manifest["qwen_assets"]:
        source = download(asset["url"], args.cache / asset["name"], asset["sha256"])
        shutil.copyfile(source, payload / asset["name"])
    patch(payload / "qwen-tts.exe", ROOT / "qwen-utf8.manifest")
    cublas = download(manifest["cublas"]["url"], args.cache / "cublas13.zip", manifest["cublas"]["sha256"])
    with zipfile.ZipFile(cublas) as archive:
        for name in archive.namelist():
            base = Path(name).name
            if base in ("cublas64_13.dll", "cublasLt64_13.dll"):
                with archive.open(name) as source, (payload / base).open("wb") as target:
                    shutil.copyfileobj(source, target)
            elif name.endswith("/LICENSE"):
                (ROOT / "licenses/NVIDIA-cuBLAS-LICENSE.txt").write_bytes(archive.read(name))
    if args.msvc_redist:
        for directory, names in (("Microsoft.VC143.CRT", ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")),
                                 ("Microsoft.VC143.OpenMP", ("vcomp140.dll",))):
            for name in names:
                shutil.copyfile(args.msvc_redist / "x64" / directory / name, payload / name)
    verify(payload, manifest)
    print("Pinned Windows Qwen runtime is ready.")


if __name__ == "__main__":
    main()
