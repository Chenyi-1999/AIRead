"""Launch a source checkout as a separate Windows desktop profile.

Run from the repository root with python -m desktop.preview. No installer,
model download, key lookup or external service is needed to edit and use rules.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path


def prepare(base, *, models=None, ffmpeg=None):
    """Resolve paths before touching the environment. Never use the installed profile."""
    resources = Path(__file__).resolve().parents[1]
    home = (Path(base).expanduser() / "AIReadStudio-Preview").resolve()
    installed = (Path(os.environ["LOCALAPPDATA"]) / "AIReadStudio").resolve()
    if home == installed or installed in home.parents or home in installed.parents:
        raise ValueError("预览数据目录与安装版目录重叠，请选择其他位置。")
    model_path = Path(models).expanduser().resolve() if models else (home / "models").resolve()
    if model_path == installed or installed in model_path.parents or model_path in installed.parents:
        raise ValueError("请为预览版选择独立的模型目录。")
    for directory in (home, model_path):
        if directory.exists() and not directory.is_dir():
            raise ValueError("目录位置已被文件占用。")
    if not ffmpeg:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    encoder = Path(ffmpeg).resolve()
    if not encoder.is_file():
        raise ValueError("找不到本机 FFmpeg。")
    runtime = resources / "desktop/runtime/payload/qwen"
    return {"AIREAD_PREVIEW": "1", "AIREAD_DESKTOP_HOME": str(home), "AIREAD_MODELS": str(model_path),
            "AIREAD_RUNTIME": str(runtime), "AIREAD_FFMPEG": str(encoder)}


def main():
    cli = argparse.ArgumentParser(description="用独立数据目录打开声间源码预览版。")
    cli.add_argument("--base", default=os.environ.get("LOCALAPPDATA"),
                     help="预览数据的父目录，自动追加 AIReadStudio-Preview")
    cli.add_argument("--models", help="首次使用的独立模型目录。已保存的存储设置优先。")
    cli.add_argument("--check", action="store_true", help="只检查环境，无需启动窗口。")
    args = cli.parse_args()
    if os.name != "nt" or not args.base:
        cli.error("此入口需要 Windows。其他系统请运行 studio/server.py。")
    try:
        import webview  # noqa: F401
        preview = prepare(args.base, models=args.models)
    except (ImportError, RuntimeError, OSError, ValueError) as exc:
        cli.error(f"{exc} 请检查 desktop/requirements-build.txt 中的依赖。")
    if args.check:
        print("预览目录", preview["AIREAD_DESKTOP_HOME"])
        print("初始模型目录", preview["AIREAD_MODELS"])
        runtime = Path(preview["AIREAD_RUNTIME"])
        print("配音运行库", "已找到 Qwen" if (runtime / "qwen-tts.exe").is_file() else "未准备 Qwen，仍可编辑和分析")
        return
    # A developer shell may already target a production book or API provider.
    for name in tuple(os.environ):
        if name.startswith("AIREAD_"):
            os.environ.pop(name)
    os.environ.update(preview)
    from desktop import launcher
    launcher.main()


if __name__ == "__main__":
    main()
