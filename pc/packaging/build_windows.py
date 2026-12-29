"""Builds TuneLink.zip for Windows, with its own Python. Runs on Linux, macOS or Windows.

    python packaging/build_windows.py OUTPUT_FOLDER      needs: uv, and pip install pefile

Nothing is compiled. It puts together the official Python for Windows from nuget.org, the
published Windows packages named in pyproject.toml, and this app, then leaves out the parts
of Qt that the app doesn't use.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tomllib
import urllib.request
import zipfile
from pathlib import Path

import pefile

PYTHON = "3.13.17"
PYTHON_SHA256 = "dce409744b088f94c6e37ba41f8100c384c27e029e843237364c602d30d475e5"
PC = Path(__file__).resolve().parents[1]

# Add a module here when the app starts to import it. DLLs they need are found automatically.
QT_MODULES = ("Core", "Gui", "Widgets", "Multimedia", "Bluetooth", "Network", "Svg", "SvgWidgets")
QT_PLUGINS = (
    "platforms", "styles", "multimedia", "imageformats", "iconengines", "tls", "networkinformation",
)  # fmt: skip

LAUNCHER = """@echo off
if not exist "%~dp0app\\python\\pythonw.exe" (
  echo Please unzip the whole TuneLink folder first, then start TuneLink from there.
  pause
  exit /b 1
)
start "" "%~dp0app\\python\\pythonw.exe" -I -m tunelink
"""


def python_for_windows(cache: Path, target: Path) -> None:
    package = cache / f"python-{PYTHON}.nupkg"
    if not package.exists():
        url = f"https://api.nuget.org/v3-flatcontainer/python/{PYTHON}/python.{PYTHON}.nupkg"
        with urllib.request.urlopen(url) as r:
            package.write_bytes(r.read())
    if hashlib.sha256(package.read_bytes()).hexdigest() != PYTHON_SHA256:
        raise SystemExit("the Python download does not match its checksum")
    with zipfile.ZipFile(package) as z:
        for name in z.namelist():
            if name.startswith("tools/") and not name.endswith("/"):
                out = target / name.removeprefix("tools/")
                if not out.resolve().is_relative_to(target.resolve()):
                    raise SystemExit(f"unexpected path in the Python download: {name}")
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(z.read(name))


def packages(site: Path) -> None:
    wanted = tomllib.loads((PC / "pyproject.toml").read_text("utf-8"))["project"]["dependencies"]
    subprocess.run(
        ["uv", "pip", "install", "--quiet", "--target", str(site), "--only-binary", ":all:",
         "--python-version", PYTHON.rpartition(".")[0],
         "--python-platform", "x86_64-pc-windows-msvc", *wanted],
        check=True,
    )  # fmt: skip
    for tool in (site / "bin").iterdir():
        if tool.name != "deno.exe":
            tool.unlink()
    shutil.copytree(
        PC / "src" / "tunelink", site / "tunelink", ignore=shutil.ignore_patterns("__pycache__")
    )


def trim_qt(qt: Path) -> None:
    libraries = {p.name.lower(): p for p in qt.iterdir() if p.suffix.lower() in (".dll", ".pyd")}
    todo = [libraries[f"qt{m.lower()}.pyd"] for m in QT_MODULES]
    for folder in QT_PLUGINS:
        todo += (qt / "plugins" / folder).glob("*.dll")
    keep: set[Path] = set()
    while todo:
        library = todo.pop()
        if library in keep:
            continue
        keep.add(library)
        with pefile.PE(str(library), fast_load=True) as pe:
            pe.parse_data_directories(directories=[1, 13])  # imports, delayed imports
            for table in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"):
                names = (e.dll.decode().lower() for e in getattr(pe, table, []))
                todo += (libraries[n] for n in names if n in libraries)
    # The C++ runtime can be needed by name at run time, and it is small.
    keep |= {p for n, p in libraries.items() if n.startswith(("msvcp", "vcruntime", "concrt"))}
    for path in sorted(qt.rglob("*"), reverse=True):
        if path.is_dir():
            if not any(path.iterdir()):
                path.rmdir()
        elif path not in keep and not (path.parent == qt and path.suffix == ".py"):
            path.unlink()


def main() -> None:
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    folder = out / "TuneLink"
    if folder.exists():
        shutil.rmtree(folder)
    python = folder / "app" / "python"
    site = python / "Lib" / "site-packages"
    python_for_windows(out, python)
    packages(site)
    trim_qt(site / "PySide6")
    (folder / "TuneLink.bat").write_bytes(LAUNCHER.replace("\n", "\r\n").encode())
    archive = out / "TuneLink.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(out))
    longest = max(len(str(p.relative_to(out))) for p in folder.rglob("*"))
    print(f"{archive}: {archive.stat().st_size / 1e6:.0f} MB, longest path {longest}")


if __name__ == "__main__":
    main()
