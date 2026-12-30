"""Builds the Windows installer, with its own Python. Runs on Windows, or on Linux with wine.

    python packaging/build_windows.py OUTPUT_FOLDER      needs: uv, and pip install pefile

Nothing is compiled. It puts together the official Python for Windows from nuget.org, the
published Windows packages named in pyproject.toml, and this app, leaves out the parts of Qt
that the app doesn't use, and packs the result with Inno Setup (windows.iss).
"""

from __future__ import annotations

import hashlib
import os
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
INNO = "7.1.1"
INNO_SHA256 = "116cc1548c861f2f9bb9aef9b3017ed834e49804b6435853a8b6ba2e8f76ba67"
WEBVIEW2 = "1.0.4443.33"
WEBVIEW2_SHA256 = "a570cb0767db31c525040c4f889aa32cedbd71ff92d5fc2e0e98b85f9530d44b"
PC = Path(__file__).resolve().parents[1]

# Add a module here when the app starts to import it. DLLs they need are found automatically.
QT_MODULES = (
    "Core", "Gui", "Widgets", "Multimedia", "MultimediaWidgets", "Bluetooth", "Network", "Svg",
    "SvgWidgets",
)  # fmt: skip
QT_PLUGINS = (
    "platforms", "styles", "multimedia", "imageformats", "iconengines", "tls", "networkinformation",
)  # fmt: skip

# Reads PDF files, and would bring a whole PDF library along.
QT_UNWANTED = {"qpdf.dll"}
# These come under several licences and have only the commercial one in their package. TuneLink
# uses them under the GPL, whose text is included as TuneLink's own licence.
GPL_PACKAGES = ("pyside6", "shiboken6")


def from_nuget(
    name: str, version: str, sha256: str, cache: Path, target: Path, part: str = "tools/"
) -> None:
    """Unpack a package's tools folder, or another part."""
    package = cache / f"{name}-{version}.nupkg"
    if not package.exists():
        url = f"https://api.nuget.org/v3-flatcontainer/{name}/{version}/{name}.{version}.nupkg"
        with urllib.request.urlopen(url) as r:
            package.write_bytes(r.read())
    if hashlib.sha256(package.read_bytes()).hexdigest() != sha256:
        raise SystemExit(f"the download of {name} does not match its checksum")
    with zipfile.ZipFile(package) as z:
        for entry in z.namelist():
            if entry.startswith(part) and not entry.endswith("/"):
                out = target / entry.removeprefix(part)
                if not out.resolve().is_relative_to(target.resolve()):
                    raise SystemExit(f"unexpected path in the download of {name}: {entry}")
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(z.read(entry))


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
    for folder in ("share", "examples"):  # manuals and samples
        shutil.rmtree(site / folder, ignore_errors=True)
    shutil.copytree(
        PC / "src" / "tunelink", site / "tunelink", ignore=shutil.ignore_patterns("__pycache__")
    )


def trim_qt(qt: Path) -> None:
    libraries = {p.name.lower(): p for p in qt.iterdir() if p.suffix.lower() in (".dll", ".pyd")}
    todo = [libraries[f"qt{m.lower()}.pyd"] for m in QT_MODULES]
    for folder in QT_PLUGINS:
        plugins = (qt / "plugins" / folder).glob("*.dll")
        todo += (p for p in plugins if p.name not in QT_UNWANTED)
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


def webview2(site: Path, out: Path) -> None:
    """The small library that finds the PC's own WebView2, for the sign-in window."""
    parts = out / "webview2"
    from_nuget("microsoft.web.webview2", WEBVIEW2, WEBVIEW2_SHA256, out, parts, "")
    loader = parts / "build" / "native" / "x64" / "WebView2Loader.dll"
    shutil.copy(loader, site / "tunelink" / "ui")


def licences(python: Path, webview2: Path, target: Path) -> None:
    target.mkdir()
    shutil.copy(PC.parent / "LICENSE", target / "LICENSE.txt")
    shutil.copy(PC.parent / "licences" / "WINDOWS.txt", target)
    (target / "Python").mkdir()
    shutil.copy(python / "LICENSE.txt", target / "Python")
    (target / "WebView2Loader").mkdir()
    shutil.copy(webview2 / "LICENSE.txt", target / "WebView2Loader")
    for info in sorted((python / "Lib" / "site-packages").glob("*.dist-info")):
        name = info.name.partition("-")[0]
        if name.startswith(GPL_PACKAGES):
            continue
        texts = [p for p in info.rglob("*") if p.is_file() and is_licence(p.relative_to(info))]
        if not texts:
            raise SystemExit(f"{name} came without its licence: add it to licences/")
        for path in texts:
            parts = path.relative_to(info).parts
            out = target.joinpath(name, *(parts[1:] if len(parts) > 1 else parts))
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, out)


def is_licence(path: Path) -> bool:
    return path.parts[0] == "licenses" or path.name.upper().startswith(("LICEN", "COPYING"))


def installer(source: Path, out: Path) -> Path:
    inno = out / "inno"
    from_nuget("tools.innosetup", INNO, INNO_SHA256, out, inno)
    command, env, windows = [str(inno / "ISCC.exe")], None, str
    if sys.platform != "win32":
        command.insert(0, "wine")
        # wine crashes in some fuller environments
        env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "WINEPREFIX")}

        def windows(path: Path) -> str:
            return "Z:" + str(path).replace("/", "\\")

    command += ["/Qp", f"/DVersion={version()}", f"/DSource={windows(source)}"]
    command += [f"/DOutput={windows(out)}", windows(PC / "packaging" / "windows.iss")]
    made = out / f"TuneLink-{version()}-setup.exe"
    made.unlink(missing_ok=True)
    subprocess.run(command, check=True, env=env)
    return made


def version() -> str:
    return tomllib.loads((PC / "pyproject.toml").read_text("utf-8"))["project"]["version"]


def main() -> None:
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    folder = out / "TuneLink"
    if folder.exists():
        shutil.rmtree(folder)
    python = folder / "app" / "python"
    site = python / "Lib" / "site-packages"
    from_nuget("python", PYTHON, PYTHON_SHA256, out, python)
    packages(site)
    trim_qt(site / "PySide6")
    webview2(site, out)
    licences(python, out / "webview2", folder / "app" / "licences")
    shutil.copy(site / "tunelink" / "ui" / "tunelink.ico", folder / "app")
    longest = max(len(str(p.relative_to(folder))) for p in folder.rglob("*"))
    made = installer(folder, out)
    print(f"{made}: {made.stat().st_size / 1e6:.0f} MB, longest path {longest}")


if __name__ == "__main__":
    main()
