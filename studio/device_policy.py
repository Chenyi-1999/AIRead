"""Advisory Windows device fit for the shipped quantized desktop runtimes.

No GPU context, model, remote service or external executable is needed here.
All sizes are in MiB. The thresholds below are conservative planning bands,
not vendor requirements. The user can always pin CPU or CUDA explicitly.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import re
import threading
import time


_MIB = 1024 * 1024
_LIFE_SECONDS = 20
_LOCK = threading.Lock()
_CACHED = None
_STAMP = 0.0


class _PhysicalMemory(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                ("page_total", ctypes.c_uint64), ("page_free", ctypes.c_uint64),
                ("virtual_total", ctypes.c_uint64), ("virtual_free", ctypes.c_uint64),
                ("extended", ctypes.c_uint64)]


class _VideoMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_uint64), ("free", ctypes.c_uint64), ("used", ctypes.c_uint64)]


def system_directory():
    if os.name == "nt":
        target = ctypes.create_unicode_buffer(32768)
        count = ctypes.windll.kernel32.GetSystemDirectoryW(target, len(target))
        if 0 < count < len(target):
            return Path(target.value)
    return None


def _ram():
    status = _PhysicalMemory()
    status.length = ctypes.sizeof(status)
    if os.name == "nt" and ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return status.total // _MIB, status.available // _MIB
    return None, None


def _nvml_paths(base):
    yield base / "nvml.dll"
    # Older NVIDIA desktop drivers installed NVML under Program Files.
    programs = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x26, None, 0, programs) == 0 and programs.value:
        yield Path(programs.value) / "NVIDIA Corporation" / "NVSMI" / "nvml.dll"


def _vram(base, bus):
    """Map CUDA 0 by PCI ID; NVML's first adapter need not match it."""
    for path in _nvml_paths(base):
        if not path.is_file():
            continue
        try:
            nvml = ctypes.WinDLL(str(path))
            if nvml.nvmlInit_v2():
                continue
            try:
                handle = ctypes.c_void_p()
                if nvml.nvmlDeviceGetHandleByPciBusId_v2(bus, ctypes.byref(handle)):
                    continue
                info = _VideoMemory()
                if (nvml.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(info)) == 0
                        and 0 < info.total and info.free <= info.total):
                    return info.free // _MIB
            finally:
                nvml.nvmlShutdown()
        except (OSError, AttributeError):
            continue
    return None


def _gpu():
    """Query only the device the native command uses. Never create a context."""
    base = system_directory()
    if not base:
        return None, "unknown"
    path = base / "nvcuda.dll"
    if not path.is_file():
        return None, "no-driver"
    driver = ctypes.WinDLL(str(path))
    count = ctypes.c_int()
    initialized = driver.cuInit(0)
    if initialized == 100:
        return None, "no-device"
    if initialized or driver.cuDeviceGetCount(ctypes.byref(count)):
        return None, "driver-error"
    if count.value < 1:
        return None, "no-device"
    device = ctypes.c_int()
    size = ctypes.c_size_t()
    name = ctypes.create_string_buffer(256)
    if (driver.cuDeviceGet(ctypes.byref(device), 0) or driver.cuDeviceGetName(name, len(name), device)
            or driver.cuDeviceTotalMem_v2(ctypes.byref(size), device) or not size.value):
        return None, "driver-error"
    version = ctypes.c_int()
    api = None
    if not driver.cuDriverGetVersion(ctypes.byref(version)):
        api = f"{version.value // 1000}.{(version.value % 1000) // 10}"
    major, minor = ctypes.c_int(), ctypes.c_int()
    capability = None
    if (hasattr(driver, "cuDeviceGetAttribute")
            and not driver.cuDeviceGetAttribute(ctypes.byref(major), 75, device)
            and not driver.cuDeviceGetAttribute(ctypes.byref(minor), 76, device)):
        capability = major.value * 10 + minor.value
    bus = ctypes.create_string_buffer(32)
    free = None
    if hasattr(driver, "cuDeviceGetPCIBusId") and not driver.cuDeviceGetPCIBusId(bus, len(bus), device):
        free = _vram(base, bus.value)
    total = size.value // _MIB
    return {"name": name.value.decode("utf-8", "replace"), "cuda": api, "index": 0, "count": count.value,
            "compute": capability,
            "totalMiB": total, "freeMiB": min(free, total) if free is not None else None}, "available"


def inspect_machine(*, refresh=False):
    """Cache for consecutive lines. A driver check failure never prevents editing."""
    global _CACHED, _STAMP
    with _LOCK:
        if _CACHED is not None and time.monotonic() - _STAMP < (3 if refresh else _LIFE_SECONDS):
            return _CACHED
        try:
            total, free = _ram()
        except (OSError, AttributeError, ValueError):
            total, free = None, None
        try:
            gpu, state = _gpu()
        except (OSError, AttributeError, ValueError):
            gpu, state = None, "driver-error"
        _CACHED = {"cores": os.cpu_count(), "ramMiB": total, "freeRamMiB": free,
                   "gpu": gpu, "graphics": state}
        _STAMP = time.monotonic()
        return _CACHED


# Approximate GPU planning size, free-memory guard, RAM planning size, expression.
# Rounded bands allow for a display reservation. A much smaller free pool causes
# auto to run the same model on CPU. Explicit selectors always pass through.
MODELS = {
    "qwen3": (4, 2600, 8, "设计新声线，按节奏和停顿演绎"),
    "voxcpm1": (3, 1650, 6, "轻量复用参考声，节奏与停顿可调"),
    "cosyvoice3": (6, 3450, 10, "按中文表演指令控制情绪"),
    "indextts25": (8, 5160, 12, "八维情绪强度，适合重点对白"),
    "indextts2": (8, 5350, 12, "八维情绪强度，延续既有配音"),
}


def _fits(total, gib):
    return total is None or total >= gib * 1024 - 256


def _incompatible(gpu, model):
    # The shipped Qwen DLL contains PTX from sm_75 and uses cuBLAS 13.
    # audio.cpp is the separate v0.9.5 CUDA 12.4 distribution.
    minimum = 13 if model == "qwen3" else 12
    api = gpu.get("cuda")
    if api and int(api.split(".")[0]) < minimum:
        return f"驱动支持 CUDA {api}，本运行库使用 {minimum}.x"
    if model == "qwen3" and gpu.get("compute") is not None and gpu["compute"] < 75:
        return "此版 Qwen3 的 GPU 代码至少需要计算能力 7.5"
    return ""


def _route(info, model, selection):
    if selection != "auto" or model not in MODELS:
        return selection
    gpu = info.get("gpu")
    if not gpu:
        return "auto" if info.get("graphics") == "unknown" else "cpu"
    threshold, reserve, _, _ = MODELS[model]
    if _incompatible(gpu, model) or not _fits(gpu["totalMiB"], threshold):
        return "cpu"
    if gpu.get("freeMiB") is not None and gpu["freeMiB"] < reserve:
        return "cpu"
    return "auto"


def runtime_device(model, selection):
    if selection != "auto" or os.name != "nt":
        return selection
    return _route(inspect_machine(), model, selection)


class CudaMemoryError(RuntimeError):
    """Only a failing native inference process can report this condition."""


_CUDA_OOM = re.compile(
    r"\b(?:CUDA_ERROR_OUT_OF_MEMORY|cudaErrorMemoryAllocation)\b|"
    r"\bCUDA(?:\s+error)?\s*[:=-]?\s*out of memory\b|"
    r"\b(?:cudaMalloc(?:Async)?|ggml_cuda_buffer_type_alloc_buffer)\b"
    r"[^\r\n]{0,125}\bout of memory\b", re.I)


def inference_failure(message, detail):
    if _CUDA_OOM.search(detail):
        return CudaMemoryError("NVIDIA 显存不足。请释放显存或将计算设备改为 CPU。")
    return RuntimeError(message)


class AutoPlacement:
    """One adapter, serialized by the desktop synthesis lock, never changes the saved device."""

    def __init__(self):
        self.note = ""
        self._cpu_until = {}

    def run(self, model, requested, attempt):
        self.note = ""
        if requested == "auto" and self._cpu_until.get(model, 0) > time.monotonic():
            self.note = "刚才显存不足，同一模型暂用 CPU。"
            return attempt("cpu")
        route = runtime_device(model, requested)
        try:
            return attempt(route)
        except CudaMemoryError:
            if requested != "auto" or route == "cpu":
                raise
            self.note = "显存不足，正在用同一模型在 CPU 上重试。"
            try:
                result = attempt("cpu")
            except Exception:
                self.note = "显存不足，CPU 重试未完成。"
                raise
            self._cpu_until[model] = time.monotonic() + 300
            self.note = "显存不足，已用 CPU 完成。这个模型在 5 分钟内优先用 CPU。"
            return result


def reading_policy(info=None):
    """Plan one local CPU reader. No CUDA context is used by this process."""
    if info is None:
        ram, free = _ram()
        cores = os.cpu_count()
    else:
        ram, free, cores = info.get("ramMiB"), info.get("freeRamMiB"), info.get("cores")
    threads = max(1, min(6, (cores or 2) - 1))
    serial = not cores or cores <= 6 or not ram or ram < 15360 or free is None or free < 10240
    note = "配音时自动让出内存，配音结束后接着分析。" if serial else "可与单句配音同时运行。"
    if free is not None and free < 3072:
        note += " 当前系统可用内存不足 3 GiB，建议先关闭其他大模型或用本机初分。"
    return {"threads": threads, "serializeVoice": serial, "note": note}


def recommendations(info, selection="auto"):
    """Explain working choices without changing the editor or downloading files."""
    gpu = info.get("gpu")
    ram, free = info.get("ramMiB"), info.get("freeRamMiB")
    if selection == "cpu" or not gpu:
        tier, heading = "cpu", "CPU 工作流"
        tip = "用系统语音检查断句。正式配音先试一句，已有参考音可从 VoxCPM 0.5B 起步。"
        if selection == "cuda":
            tip = "已指定 CUDA，但未检测到可用的 NVIDIA 驱动设备。可手动切换到 CPU。"
    elif not _fits(gpu["totalMiB"], 4):
        tier, heading = "small", "显存不足 4 GiB"
        tip = "优先系统校听或轻量模型。显存不足时，自动模式会让较大的模型使用 CPU。"
    elif not _fits(gpu["totalMiB"], 6):
        tier, heading = "4", "4 至 6 GiB 显存"
        tip = "先用 Qwen3 设计声线，已有参考音可试 VoxCPM。每次只运行一个模型。"
    elif not _fits(gpu["totalMiB"], 8):
        tier, heading = "6", "6 至 8 GiB 显存"
        tip = "可试 CosyVoice3 的中文指令，再按相同的声线生成重点对白。"
    elif not _fits(gpu["totalMiB"], 12):
        tier, heading = "8", "8 至 12 GiB 显存"
        tip = "先用一段短对白试 IndexTTS-2.5 或 CosyVoice3。制本大模型和配音可分时运行。"
    else:
        tier, heading = "12", "12 GiB 以上显存"
        tip = "可用不同情绪试配同一句，再按角色指定模型。正式配音仍逐句串行运行。"
    rows = {}
    if selection != "cpu" and gpu and all(_incompatible(gpu, key) for key in MODELS):
        tip = "检测到了显卡，当前驱动与随附配音运行库不兼容。自动模式将使用 CPU。"
        if selection == "cuda":
            tip = "已指定 CUDA，但当前驱动不兼容。请切换到自动或 CPU，再试配一小段。"
    elif selection != "cpu" and gpu and _incompatible(gpu, "qwen3"):
        tip = "此版 Qwen3 需要更新的显卡或驱动。已有声线可先试其他模型，声线设计可使用 CPU。"
    for model, (target, reserve, cpu_ram, use) in MODELS.items():
        path = _route(info, model, selection)
        reason = _incompatible(gpu, model) if gpu else ""
        if selection == "cuda" and not gpu:
            grade, note = "warning", "CUDA 未就绪"
        elif selection == "cuda" and reason:
            grade, note = "warning", "指定 CUDA · 运行库不兼容"
        elif path == "cpu":
            if (ram is not None and ram < (cpu_ram - .5) * 1024) or (free is not None and free < 2200):
                grade, note = "warning", "CPU · 内存偏紧，先释放内存"
            elif model in ("indextts2", "indextts25", "cosyvoice3"):
                grade, note = "caution", "CPU · 较慢，先试短句"
            else:
                grade, note = "good", "CPU · 可先试用"
        elif not gpu:
            grade, note = "caution", "设备信息未知，先试短句"
        elif not _fits(gpu["totalMiB"], target) or (gpu.get("freeMiB") is not None and gpu["freeMiB"] < reserve):
            grade, note = "warning", "指定 CUDA · 显存偏紧"
        else:
            grade, note = "good", "可试 GPU 配音"
        rows[model] = {"grade": grade, "route": path, "note": note, "use": use,
                       "reason": reason if selection != "cpu" else "",
                       "vramPlanGiB": target, "ramPlanGiB": cpu_ram}
    return {**info, "selection": selection, "tier": tier, "heading": heading, "tip": tip, "models": rows,
            "reader": reading_policy(info)}
