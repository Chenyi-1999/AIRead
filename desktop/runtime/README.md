# Windows native Qwen runtime

`payload/qwen/` is a complete app-local Windows x64 CLI runtime, not a Python
package. Package it under the same relative layout and include `licenses/`.
`AIREAD_RUNTIME` points to `payload/` (or directly to its `qwen/` directory).
The adapter is `studio.desktop_tts.DesktopTTS`; it does not download anything.

The pinned author build is qwentts.cpp `f1a6924789883bd92eeb59176793a94af55730b3`
(2026-11-13), with GGML `0d403add5cb6329935290f02462e1072045aacd2`. Source:
https://github.com/ServeurpersoCom/qwentts.cpp. The author currently publishes
Windows binaries at https://www.serveurperso.com/temp/qwentts.cpp-win64/build/Release/;
there are no GitHub release assets. Download hashes and final shipped hashes
are pinned separately in `native-manifest.json`. Mutable upstream replacements
are rejected. The only modification to the author's executable is its embedded
UTF-8/long-path manifest, retaining `asInvoker`. This fixes the CLI's omitted
`utf8_init()` call when passing Chinese paths or instructions. `patch_utf8.py`
uses Windows resource APIs; it requires no compiler/SDK on the end-user PC.

The CUDA backend uses NVIDIA cuBLAS 13.1.0.3 redistribution libraries from the
official CUDA 13.0.2 manifest. CUDA requires a compatible NVIDIA R580 or newer
driver ([NVIDIA compatibility documentation](https://docs.nvidia.com/cuda/archive/13.0.2/cuda-toolkit-release-notes/));
RTX 3060 Ti is a supported Ampere CUDA device.
The shipped DLL has been inspected with NVIDIA cuobjdump 13.0.85: native
`sm_86` cubins are present (also `sm_89`, `sm_120a`, `sm_121a`; PTX `sm_75`
and `sm_80`). Exact counts, tool hash and DLL hash are in `cuda-verification.json`.
The default `auto` selection is native GGML selection: unavailable CUDA falls
back to the bundled CPU backend. `cpu` forces CPU; `cuda` requires CUDA and
reports an error if unavailable. Installing an NVIDIA driver is a separate user
action. CUDA performance and VRAM use on RTX 3060 Ti have not been measured here.
`last_device` is derived only from the native Talker backend log, cleared before
each launch, and stays null when device initialization fails. An explicit CUDA
request rejects a successful child if it did not actually confirm CUDA0.
Native smoke was performed on a GTX 1050 host using CPU; see the task change log.

All CPU variants are included; GGML chooses the best variant supported by the
host. App-local Visual C++ 2022 CRT/OpenMP files are copied from the installed
Microsoft redistribution directory, version 14.44.35112. Windows system DLLs
and the NVIDIA driver are intentionally supplied by Windows/the user's driver.
Minimum OS: Windows 10 1903 x64 (the UTF-8 process manifest feature).

Models are kept separately, flat in `AIREAD_MODELS`:

- `qwen-talker-1.7b-base-Q4_K_M.gguf` — clone with reference WAV + exact text
- `qwen-talker-1.7b-voicedesign-Q4_K_M.gguf` — design from instruction
- `qwen-tokenizer-12hz-Q8_0.gguf` — shared audio codec

The talker GGUF includes its BPE vocabulary/merges; no extra vocab/tokenizer JSON
is required. Model weights are Apache-2.0, distinct from the MIT inference code.

Verify existing payload: `python desktop/runtime/fetch_native.py --verify-only`.
Recreate on a developer machine, with an explicit download cache and licensed
Microsoft redistribution source:

```powershell
python desktop/runtime/fetch_native.py --cache D:/A_GPT/AIRead-runtime-build --msvc-redist 'C:/Program Files (x86)/Microsoft Visual Studio/2022/BuildTools/VC/Redist/MSVC/14.44.35112'
python -m unittest desktop.runtime.test_desktop_tts -v
python desktop/runtime/smoke_native.py --models D:/models --output-dir D:/smoke --device cpu
```

The smoke command actually runs both design and clone, verifies nonempty 24 kHz
mono PCM16 WAVs, and records timings, hashes, observed device and native logs.
Adapter cancellation terminates and reaps only its own direct child; output is
published by atomic replacement only after successful WAV validation.
