# Build from the project with 64-bit Python 3.12.
from pathlib import Path
from importlib.metadata import distribution
import imageio_ffmpeg
import sys

project = Path(SPECPATH).parent
def resource(path):
    p = project / path
    return (str(p), str(Path(path).parent).replace("\\", "/"))

data = [resource(name) for name in (
    "studio/web/index.html", "studio/web/app.js", "studio/web/style.css",
    "studio/web/assets/script-parser.js", "studio/books/laoshiren_cast.json",
    "studio/books/laoshiren_ch01_dialogue.txt", "studio/books/laoshiren_ch01_scenes.txt",
    "studio/books/laoshiren_ch01_details.json",
    "desktop/model_manifest.json", "desktop/optional_manifest.json", "desktop/web/desktop.js", "desktop/web/cast.js", "desktop/web/desktop.css",
    "desktop/THIRD-PARTY.txt")]
for pkg in ("pywebview", "pythonnet", "clr-loader", "bottle", "cffi", "imageio-ffmpeg"):
    dist = distribution(pkg)
    for file in dist.files or []:
        if "license" in file.name.lower() or "copying" in file.name.lower():
            data.append((str(dist.locate_file(file)), f"licenses/{pkg}"))
data.append((str(Path(sys.base_prefix) / "LICENSE.txt"), "licenses/python"))

a = Analysis([str(project / "desktop" / "main.py")], pathex=[str(project)],
             datas=data, binaries=[], hiddenimports=["webview.platforms.edgechromium", "webview.platforms.winforms",
             "studio.desktop_tts", "studio.desktop_render", "studio.book_import"],
             excludes=["imageio_ffmpeg", "tkinter", "pytest", "PySide6", "PyQt6", "numpy", "webview.platforms.qt"], hookspath=[])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="AIReadStudio", console=False,
          upx=False, icon=str(project / "desktop" / "studio.ico"))
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="AIReadStudio")
