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
    "studio/web/assets/mark.svg", "studio/web/assets/theme.js", "studio/web/assets/workbench.css",
    "studio/web/assets/acting.js", "studio/web/assets/story.js", "studio/web/assets/story-view.js",
    "studio/web/assets/story-service.js", "studio/web/assets/story-review.js", "studio/web/assets/story.css",
    "studio/web/assets/story-audition.js",
    "studio/web/assets/story-step.js",
    "studio/web/assets/review-navigation.js",
    "studio/web/assets/review-drafts.js", "studio/web/assets/story-batch.js",
    "studio/web/assets/story-outline.js", "studio/web/assets/outline.css",
    "studio/web/assets/story-brief.js",
    "studio/web/assets/character-arcs.js", "studio/web/assets/character-arcs.css",
    "studio/web/assets/arc-model.js", "studio/web/assets/arc-view.js", "studio/web/assets/arc-analysis.js",
    "studio/web/assets/arc-chapters.js",
    "studio/web/assets/download-rate.js",
    "studio/web/assets/line-edits.js", "studio/web/assets/display.js", "studio/web/assets/manuscript.css",
    "studio/web/assets/proof.js", "studio/web/assets/chapter-listen.js", "studio/web/assets/voice-trial.js",
    "studio/web/assets/roles.js", "studio/web/assets/story-people.js",
    "studio/web/assets/script-parser.js", "studio/books/laoshiren_cast.json",
    "studio/books/laoshiren_ch01_dialogue.txt", "studio/books/laoshiren_ch01_scenes.txt",
    "studio/books/laoshiren_ch01_details.json",
    "desktop/model_manifest.json", "desktop/optional_manifest.json", "desktop/web/desktop.js", "desktop/web/cast.js", "desktop/web/desktop.css",
    "desktop/web/script-export.js",
    "desktop/reading_manifest.json",
    "desktop/examples/tide.txt",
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
