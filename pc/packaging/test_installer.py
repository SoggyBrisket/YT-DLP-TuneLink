"""Installs, updates and uninstalls TuneLink on this Windows machine, as a person would.

    python packaging/test_installer.py OUTPUT_FOLDER [PICTURE]  after build_windows.py OUTPUT_FOLDER

Only for a throwaway machine: it uses the real shortcuts and the real library folder. It makes a
later version 99.0.0 signed with its own key, and lets the installed app find and install that.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import winreg
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

PC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PC / "src"))
from tunelink import __version__  # noqa: E402
from tunelink.releases import installer_name, sign  # noqa: E402

NEW = "99.0.0"
OUT = Path(sys.argv[1]).resolve()
WORK = OUT / "test"
TARGET = Path(os.environ["LOCALAPPDATA"]) / "Test folder" / "TuneLink"
DATA = Path(os.environ["LOCALAPPDATA"]) / "TuneLink"
MENU = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/TuneLink.lnk"
UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
ENTRY = "{7E0E6B3C-3B0B-4E57-9A5C-6D2C0B8C51F4}_is1"  # AppId in windows.iss

# Runs in the installed app's own Python: the real app, with a pretend GitHub, and a click.
DRIVER = """
import json, sys
from pathlib import Path
from PySide6.QtCore import QTimer
from tunelink import __main__, releases
from tunelink.ui import window

work = Path(sys.argv[1])
def pretend(url):
    return (work / ("list.json" if "api.github.com" in url else url.rsplit("/", 1)[1])).open("rb")
releases._open = pretend
releases.Releases.__init__.__defaults__ = (releases.__version__, (work / "public.pem").read_bytes())

class Window(window.MainWindow):
    def __init__(self, *a):
        super().__init__(*a)
        self.app.store.create_playlist("Keep me")
        self.updates.changed.connect(self.press)
    def press(self):
        if self.updates.release and not self.updates.busy and not self.updates.note:
            QTimer.singleShot(500, self.updates.install)
            self.updates.changed.disconnect(self.press)
window.MainWindow = Window
sys.exit(__main__.main())
"""


def say(text: str) -> None:
    print(time.strftime("%H:%M:%S"), text, flush=True)


def run(*command: object, seconds: int = 180) -> None:
    say(f"running {Path(str(command[0])).name}")
    done = subprocess.run([str(c) for c in command], timeout=seconds, stdin=subprocess.PIPE)
    if done.returncode:
        raise SystemExit(f"{command[0]} ended with {done.returncode}")


def expect(ok: object, what: str) -> None:
    if not ok:
        for log in (*WORK.glob("*.log"), DATA / "tunelink.log"):
            if log.exists():
                text = log.read_text("utf-8", "replace").splitlines()
                print(f"--- {log.name}", *text[-25:], sep="\n")
        raise SystemExit(f"FAILED: {what}")
    say(f"ok: {what}")


def wait(condition, seconds: int) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.5)
    return False


def installed_version() -> str | None:
    file = TARGET / "app/python/Lib/site-packages/tunelink/__init__.py"
    return file.read_text("utf-8").split('"')[1] if file.exists() else None


def listed_version() -> str | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{UNINSTALL}\\{ENTRY}") as entry:
            return winreg.QueryValueEx(entry, "DisplayVersion")[0]
    except FileNotFoundError:
        return None


def starts_with_windows() -> bool:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        names = [winreg.EnumValue(key, n)[0] for n in range(winreg.QueryInfoKey(key)[1])]
    return "TuneLink" in names


def app_runs() -> bool:
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel.OpenMutexW(0x00100000, False, "TuneLinkRunning")
    if handle:
        kernel.CloseHandle(ctypes.c_void_p(handle))
    return bool(handle)


def make_newer_version() -> None:
    source = OUT / "TuneLink"
    code = source / "app/python/Lib/site-packages/tunelink/__init__.py"
    script = (PC / "packaging/windows.iss").read_text("utf-8")
    script = script.replace("lzma2/max", "zip/1").replace("SolidCompression=yes", "")  # faster
    (WORK / "fast.iss").write_text(script, "utf-8")
    old = code.read_text("utf-8")
    code.write_text(f'__version__ = "{NEW}"\n', "utf-8")
    try:
        run(
            OUT / "inno/ISCC.exe", "/Qp", f"/DVersion={NEW}", f"/DSource={source}",
            f"/DOutput={WORK}", WORK / "fast.iss",
        )  # fmt: skip
    finally:
        code.write_text(old, "utf-8")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    setup = WORK / installer_name(NEW)
    signature = WORK / (setup.name + ".sig")
    signature.write_text(sign(key, NEW, setup), "ascii")
    (WORK / "public.pem").write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    files = [
        {"name": f.name, "size": f.stat().st_size, "browser_download_url": f"https://x/{f.name}"}
        for f in (setup, signature)
    ]
    release = {"tag_name": f"v{NEW}", "draft": False, "prerelease": False, "assets": files}
    (WORK / "list.json").write_text(json.dumps([release]), "utf-8")


def main() -> None:
    if DATA.exists() or listed_version():
        raise SystemExit("TuneLink is already on this machine. Use a throwaway one.")
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir()
    make_newer_version()
    quiet = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/SP-")
    run(OUT / installer_name(__version__), *quiet, f"/DIR={TARGET}", f"/LOG={WORK / 'setup.log'}")
    expect(installed_version() == __version__, "installed in the chosen folder")
    expect(MENU.exists(), "there is a Start menu shortcut")
    expect(listed_version() == __version__, "Windows lists it among the installed apps")
    parts = (
        "import av; from PySide6 import QtMultimediaWidgets, QtNetwork; import tunelink.media.video"
    )
    run(TARGET / "app/python/python.exe", "-I", "-c", parts)
    say("ok: the parts for episodes load")
    leftover = TARGET / "app/python/from-the-old-version.txt"
    leftover.write_text("x")

    (WORK / "driver.py").write_text(DRIVER, "utf-8")
    python = TARGET / "app/python/python.exe"
    run(python, "-I", WORK / "driver.py", WORK, seconds=120)
    expect(wait(lambda: installed_version() == NEW, 120), "the app installed the newer version")
    expect(wait(app_runs, 90), "the new version opened by itself")
    expect(listed_version() == NEW, "Windows lists the newer version")
    expect(not leftover.exists(), "nothing of the old version stayed")
    time.sleep(8)
    expect(app_runs(), "the new version keeps running")
    if len(sys.argv) > 2:
        import ctypes

        from PIL import ImageGrab

        user = ctypes.WinDLL("user32")
        user.FindWindowW.restype = ctypes.c_void_p
        window = ctypes.c_void_p(user.FindWindowW(None, "TuneLink"))
        user.SetWindowPos(window, ctypes.c_void_p(-1), 0, 0, 0, 0, 3)  # in front, same place
        time.sleep(1)
        ImageGrab.grab().save(sys.argv[2])
    subprocess.run(["taskkill", "/IM", "pythonw.exe"], capture_output=True)  # as the X does
    expect(wait(lambda: not app_runs(), 60), "it closes")
    with sqlite3.connect(DATA / "library.db") as library:
        kept = "Keep me" in "\n".join(library.iterdump())
    library.close()
    expect(kept, "the playlist made before the update is still there")

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:  # as the app does with channels
        winreg.SetValueEx(key, "TuneLink", 0, winreg.REG_SZ, "test")
    run(TARGET / "unins000.exe", "/VERYSILENT", "/SUPPRESSMSGBOXES")
    expect(wait(lambda: not TARGET.exists(), 60), "uninstalling removes the program")
    expect(not MENU.exists() and not listed_version(), "and its shortcut and entry")
    expect(not starts_with_windows(), "and it no longer starts with Windows")
    expect((DATA / "library.db").exists(), "but not the library")


if __name__ == "__main__":
    main()
