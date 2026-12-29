"""The yt-dlp that is kept ready for playing, and what the log says about how long a song took."""

import http.server
import logging
import sys
import threading
import time

import pytest

from tunelink.media import guest
from tunelink.media.ytdlp import Cancelled, SignInNeeded, Steps, YtDlp, YtDlpError, guest_args


@pytest.fixture
def site(monkeypatch):
    """Songs of 300,000 bytes. "/slow" stops halfway, and "/gone" isn't there."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(404 if "gone" in self.path else 200)
            self.send_header("Content-Type", "audio/mp4")
            self.send_header("Content-Length", "300000")
            self.end_headers()
            try:
                self.wfile.write(self.path[1].encode() * 150_000)
                if "slow" in self.path:
                    time.sleep(3)
                self.wfile.write(self.path[1].encode() * 150_000)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def ytdlp():
    y = YtDlp(guest=lambda: guest_args(None))
    y.warm_up()
    yield y
    y.stop()


def get(ytdlp, tmp_path, url, **how):
    folder = tmp_path / f"100% {url.rpartition('/')[2].replace('?', '-')}"
    folder.mkdir()
    return ytdlp.download_audio(url, folder, live=True, **how)


def test_one_program_gets_several_songs(tmp_path, site, ytdlp, caplog):
    caplog.set_level(logging.INFO)
    first = ytdlp._spare.process
    seen = []
    for name in ("a.m4a", "b.m4a"):
        path = get(ytdlp, tmp_path, f"{site}/{name}", on_progress=lambda *p: seen.append(p))
        assert path.name == "audio.m4a" and path.read_bytes() == name[0].encode() * 300_000
        assert seen[-1] == (300_000, 300_000)
    assert ytdlp._spare.process is first and len(ytdlp._running) == 1
    lines = [r.getMessage() for r in caplog.records if "got a song" in r.getMessage()]
    assert len(lines) == 2 and "a guest" in lines[0] and "first piece" in lines[0]
    assert "127.0.0.1" not in str(lines) and "m4a" not in str(lines)


def test_a_failure_is_told_and_the_next_song_gets_a_new_program(tmp_path, site, ytdlp, monkeypatch):
    monkeypatch.setattr(ytdlp, "_describe", lambda: "")
    first = ytdlp._spare.process
    with pytest.raises(YtDlpError, match="404"):
        get(ytdlp, tmp_path, f"{site}/gone.m4a")
    assert first.poll() is not None and ytdlp._spare.process is not first
    assert get(ytdlp, tmp_path, f"{site}/a.m4a").exists()


def test_a_song_can_be_stopped_at_any_moment(tmp_path, site, ytdlp):
    cancel = threading.Event()
    first = ytdlp._spare.process
    started = time.monotonic()
    with pytest.raises(Cancelled):
        get(
            ytdlp, tmp_path, f"{site}/slow.m4a", cancel=cancel,
            on_progress=lambda done, _: done >= 100_000 and cancel.set(),
        )  # fmt: skip
    assert first.poll() is not None and time.monotonic() - started < 10
    assert get(ytdlp, tmp_path, f"{site}/b.m4a").stat().st_size == 300_000


def test_two_songs_at_once(tmp_path, site, ytdlp):
    paths = []
    threads = [
        threading.Thread(target=lambda n=n: paths.append(get(ytdlp, tmp_path, f"{site}/{n}.m4a")))
        for n in "cd"
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(p.read_bytes()[:1] for p in paths) == [b"c", b"d"]
    assert len(ytdlp._running) == 1


def test_songs_still_come_if_it_cannot_be_kept_ready(tmp_path, site):
    y = YtDlp(guest=lambda: [sys.executable, "-c", "raise SystemExit('odd')"])
    y.warm_up()
    assert get(y, tmp_path, f"{site}/a.m4a").exists()
    assert y._guest is None and not y._running


def test_the_signed_in_program_waits_without_the_sign_in(tmp_path, site, ytdlp, monkeypatch):
    """Only once YouTube has refused a song to a guest."""
    monkeypatch.setattr(ytdlp, "_describe", lambda: "")
    cookies = "# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/\tFALSE\t2147483647\tn\ts3cret\n"
    get(ytdlp, tmp_path, f"{site}/a.m4a", cookies=cookies)
    assert ytdlp._member is None
    refuse = AD.replace("[youtube] abc: Downloading webpage", "ERROR: Sign in to confirm")
    real, ytdlp._guest = ytdlp._guest, lambda: [sys.executable, "-c", refuse.replace(" 0", " 1")]
    with pytest.raises(SignInNeeded):
        get(ytdlp, tmp_path, f"{site}/b.m4a")
    ytdlp._guest = real
    get(ytdlp, tmp_path, f"{site}/c.m4a", cookies=cookies)
    waiting = ytdlp._member.process
    assert waiting.poll() is None and "s3cret" not in str(ytdlp._member.command)
    path = get(ytdlp, tmp_path, f"{site}/d.m4a", cookies=cookies)
    assert path.read_bytes() == b"d" * 300_000
    assert waiting.poll() == 0 and ytdlp._member.process is not waiting  # each only once
    ytdlp.stop()
    assert ytdlp._member.process.wait(5)


def test_an_update_is_used_for_the_next_song(tmp_path, site):
    folder = [None]
    y = YtDlp(guest=lambda: guest_args(folder[0]))
    y.warm_up()
    old = y._spare.process
    folder[0] = tmp_path
    assert get(y, tmp_path, f"{site}/a.m4a").exists()
    assert old.poll() is not None and y._spare.command[-1] == str(tmp_path)
    y.stop()


AD = f"""
import json, pathlib, sys
print("{guest.READY}", flush=True)
url, folder = json.loads(sys.stdin.readline())
print("[youtube] abc: Downloading webpage")
print("[youtube] abc: Downloading player 1234-tcl")
print("[youtube] [jsc:deno] Solving JS challenges using deno")
print("[download] Sleeping 12.00 seconds as required by the site...")
print("[download] Destination: x")
pathlib.Path(folder, "audio.m4a").write_bytes(b"x")
print("TUNELINK 1 1")
print("{guest.DONE} 0", flush=True)
sys.stdin.read()
"""


def test_waiting_for_ads_is_told(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    y = YtDlp(guest=lambda: [sys.executable, "-c", AD])
    waits = []
    get(y, tmp_path, "https://www.youtube.com/watch?v=abc", on_wait=waits.append)
    y.stop()
    assert waits == [12.0]
    (line,) = [r.getMessage() for r in caplog.records]
    parts = ["start", "page", "player code", "JavaScript", "wait for ads", "first piece"]
    assert all(p in line for p in parts) and "abc" not in line


def test_steps_add_up():
    now = [0.0]
    steps = Steps(lambda: now[0])
    for seconds, line in ((1, "[youtube] x: Downloading webpage"), (2, "nothing"), (0, "")):
        now[0] += seconds
        steps.read(line)
    now[0] += 0.5
    assert str(steps) == "3.5 s (start 1.0, page 2.5)"
