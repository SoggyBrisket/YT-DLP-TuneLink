"""Presses the keyboard's keys for playing while another window is in front, on a real Windows.

    python test_media_keys.py

Checks that TuneLink hears each press once, both from there and with its own window in front.
"""

import ctypes
import sys
import time

from PySide6.QtWidgets import QApplication, QLineEdit

from tunelink.ui.media_keys import MediaKeys, windows_controls

KEYS = {"next": 0xB0, "previous": 0xB1, "toggle": 0xB3}
KEY_UP = 2


def main() -> int:
    app = QApplication(sys.argv)
    heard: list[str] = []
    playing = [True]

    def do(act: str) -> None:
        heard.append(act)
        if act in ("play", "pause"):
            playing[0] = act == "play"
            keys.refresh()

    def now() -> dict:
        return {"song": {"title": "A song", "artist": "Somebody"}, "playing": playing[0]}

    ours, other = QLineEdit(), QLineEdit()
    ours.setWindowTitle("TuneLink's window")
    other.setWindowTitle("Another app")
    ours.show()
    keys = MediaKeys(now, do, lambda pressed: windows_controls(int(ours.winId()), pressed), ours)
    keys.refresh()
    if keys._controls is None:
        print("FAILED: Windows gave no media controls")
        return 1

    def wait(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)

    def press(name: str) -> list[str]:
        heard.clear()
        ctypes.windll.user32.keybd_event(KEYS[name], 0, 0, 0)
        ctypes.windll.user32.keybd_event(KEYS[name], 0, KEY_UP, 0)
        wait(1.5)
        return list(heard)

    wait(2)
    failed = 0
    for place, front in (("another window", other), ("TuneLink's window", ours), ("hidden", other)):
        if place == "hidden":
            ours.hide()
        front.show()
        front.activateWindow()
        front.raise_()
        wait(1)
        for name, wanted in (
            ("toggle", ["pause"]), ("toggle", ["play"]), ("next", ["next"]),
            ("previous", ["previous"]),
        ):  # fmt: skip
            got = press(name)
            failed += got != wanted
            print(f"{'ok' if got == wanted else 'FAILED'}: {place}, {name}: {got}", flush=True)
    keys.close()
    if press("next"):
        failed += 1
        print("FAILED: still heard after closing")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
