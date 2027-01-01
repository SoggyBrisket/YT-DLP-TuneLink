"""Tries the sign-in window with the real WebView2 and a made-up site. Windows only, with the
Python that build_windows.py put together:

    OUTPUT_FOLDER\\TuneLink\\app\\python\\python.exe packaging\\test_signin_window.py [PICTURE]

No Google page is opened. Whether Google accepts this window can only be tried by a person.
"""

from __future__ import annotations

import ctypes
import faulthandler
import json
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from tunelink.media.account import NEEDED, _delete
from tunelink.ui.signin_window import SignInWindow

SECRET = "made-up-value"
KEPT = "; Max-Age=86400"  # like Google's
SCRIPTS = {
    "/login": "window.open('/help');"
    "setTimeout(() => location = 'http://127.0.0.1:1/away', 700);"
    "setTimeout(() => location = '/go', 4000)"
}
asked: list[tuple[str, str, str]] = []


class Site(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        asked.append((self.path, self.headers.get("Cookie") or "", self.headers["User-Agent"]))
        known = "SID=" in (self.headers.get("Cookie") or "")
        if self.path == "/asks" and known:
            self.send_response(302)
            self.send_header("Location", "/go")
        elif self.path == "/go":
            self.send_response(302)
            self.send_header("Location", "/music/")
            self.send_header("Set-Cookie", f"{NEEDED}={SECRET}; Secure; HttpOnly; Path=/{KEPT}")
            self.send_header("Set-Cookie", "OTHER=1; Path=/")
        else:
            self.send_response(200)
            if self.path == "/asks":  # signed in, but this page stays
                self.send_header("Set-Cookie", f"SID=1; Path=/{KEPT}")
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        page = f"<h1>A made-up sign-in page</h1><script>{SCRIPTS.get(self.path, '')}</script>"
        self.wfile.write(page.encode())

    def log_message(self, *_) -> None:
        pass


def run(
    app: QApplication,
    base: str,
    start: str,
    then=lambda window: None,
    folder: Path | None = None,
    quiet: bool = False,
) -> tuple[list, list]:
    """With a folder, the browser's files stay there."""
    answers, seen = [], []

    def allowed(address: str) -> bool:
        seen.append(address)
        return address.startswith(base)

    keep, folder = folder, folder or Path(tempfile.mkdtemp(prefix="tunelink-sign-in-"))
    window = SignInWindow(folder, base + start, base + "/music", allowed, base, quiet)
    window._new_window = seen.append  # opens no other browser here
    if window._browser:
        window._browser._new_window = seen.append
    window.finished.connect(lambda answer: (answers.append(answer), app.exit()))
    if not quiet:
        window.show()
    then(window)
    limit = QTimer(singleShot=True, interval=60_000)
    limit.timeout.connect(app.exit)
    limit.start()
    app.exec()
    kept = 0
    for file in folder.rglob("*"):
        try:
            kept += file.is_file() and SECRET.encode() in file.read_bytes()
        except OSError:
            pass  # still open
    if not keep:
        _delete(folder)
    print(
        start, answers, "files with the cookie:", kept, "folder left:", folder.exists(), flush=True
    )
    assert not kept
    return answers, seen


def browser_command_lines() -> list[str]:
    """Asks Windows itself: PowerShell took too long for this on GitHub's machine."""
    kernel, ntdll = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll")
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    ntdll.NtQueryInformationProcess.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
    ]  # fmt: skip
    ids, used = (ctypes.c_uint32 * 8192)(), ctypes.c_uint32()
    kernel.K32EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(used))
    lines = []
    for id in ids[: used.value // 4]:
        process = kernel.OpenProcess(0x1000, False, id)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            continue
        # A UNICODE_STRING: its length in bytes, and where it is in this same memory.
        answer, size = ctypes.create_string_buffer(70_000), ctypes.c_uint32()
        failed = ntdll.NtQueryInformationProcess(
            process, 60, answer, len(answer), ctypes.byref(size)
        )
        kernel.CloseHandle(process)
        if not failed:
            length = ctypes.c_uint16.from_buffer(answer).value
            at = ctypes.c_void_p.from_buffer(answer, 8).value
            line = ctypes.wstring_at(at, length // 2) if at else ""
            if "msedgewebview2.exe" in line.lower():
                lines.append(line)
    return lines


def main() -> None:
    faulthandler.dump_traceback_later(240, exit=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://localhost:{server.server_port}"
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)

    def picture(window: SignInWindow) -> None:
        """Of the screen, while the page with the made-up sign-in is open."""
        if len(sys.argv) < 2:
            return
        wait = QTimer(window, interval=100)

        def look() -> None:
            if asked:
                wait.stop()
                QTimer.singleShot(2500, lambda: app.primaryScreen().grabWindow(0).save(sys.argv[1]))

        wait.timeout.connect(look)
        wait.start()

    answers, seen = run(app, base, "/login", picture)
    print("addresses:", seen, "\nbrowser:", asked[0][2])
    assert answers == [{"status": "signed_in", "cookies": {NEEDED: SECRET, "OTHER": "1"}}]
    assert "http://127.0.0.1:1/away" in seen and base + "/help" in seen
    assert "/help" not in [path for path, *_ in asked]

    # A new window knows nothing of the last one, and closing it is an answer.
    answers, _ = run(app, base, "/again", lambda w: QTimer.singleShot(6000, w.close))
    assert answers == [{"status": "closed"}]
    assert [cookie for path, cookie, _ in asked if path == "/again"] == [""]

    # Google must not tie the sign-in to this browser, or it would end soon for TuneLink.
    lines: list[str] = []

    def look_at_options(window: SignInWindow) -> None:
        """While the browser runs."""

        def look() -> None:
            lines.extend(browser_command_lines())
            window.close()

        QTimer.singleShot(5000, window, look)

    run(app, base, "/options", look_at_options)
    options = [part for part in " ".join(lines).split() if part.startswith("--")]
    off = [part for part in options if "DeviceBoundSessions" in part]
    print(f"the browser has {len(options)} options, among them: {off[:1]}", lines[:1])
    assert options and off and all(part.startswith("--disable-features=") for part in off)
    assert all("EnableBoundSessionCredentials" in part for part in off)

    # Google sometimes asks for more after signing in. There is a way past that page.
    def past(window: SignInWindow) -> None:
        room, frame = window.screen().availableGeometry(), window.frameGeometry()
        print("window", frame, "on a screen of", room)
        assert room.contains(frame)
        assert window.skip.isHidden()
        wait = QTimer(window, interval=200)
        wait.timeout.connect(lambda: window.skip.isVisible() and (wait.stop(), press(window)))
        wait.start()

    def press(window: SignInWindow) -> None:
        if len(sys.argv) > 1:
            path = Path(sys.argv[1])
            app.primaryScreen().grabWindow(0).save(str(path.with_stem(path.stem + "-skip")))
        window.skip.click()

    answers, _ = run(app, base, "/asks", past)
    assert answers == [
        {"status": "signed_in", "cookies": {NEEDED: SECRET, "OTHER": "1", "SID": "1"}}
    ]

    # The next time, without being shown, the browser still knows who is signed in.
    folder = Path(tempfile.mkdtemp(prefix="tunelink-sign-in-"))
    answers, _ = run(app, base, "/asks", past, folder)
    assert answers[0]["status"] == "signed_in"
    answers, _ = run(app, base, "/asks", folder=folder, quiet=True)
    assert answers[0]["status"] == "signed_in" and answers[0]["cookies"][NEEDED] == SECRET
    answers, _ = run(app, base, "/again", folder=folder, quiet=True)  # a page that wants somebody
    assert answers[0]["status"] == "closed"
    _delete(folder)

    # As its own program, the way TuneLink starts it: it goes when TuneLink's end of stdin does.
    code = (
        "from tunelink.ui.signin_window import main;"
        f"main(start={base + '/child'!r}, site={base!r}, allowed=lambda a: True)"
    )
    folder = Path(tempfile.mkdtemp(prefix="tunelink-sign-in-"))
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(folder)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        started = time.monotonic()
        while not any(path == "/child" for path, *_ in asked):
            assert time.monotonic() - started < 60 and child.poll() is None
            time.sleep(0.1)
        print(f"as its own program, the page opened after {time.monotonic() - started:.1f} s")
        child.stdin.close()
        assert json.loads(child.stdout.read()) == {"status": "closed"} and child.wait(10) == 0
    finally:
        child.kill()
    _delete(folder)
    print("all good")


if __name__ == "__main__":
    main()
