import json
import threading
import time

import pytest

from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.media import played
from tunelink.media.played import KEEP, PlayedSongs, Reading, checked_keep
from tunelink.media.service import MediaFolder, MediaService
from tunelink.media.ytdlp import Cancelled, YtDlp, YtDlpError


def song(n):
    return Track(f"yt:{n:011}", f"Song {n}", ("Ann",))


class Tap:
    """Lets each song through as far as a test opens it."""

    def __init__(self, data=b"0123456789"):
        self.data, self.open, self.error = data, len(data), None
        self.asked, self.running, self.most = [], 0, 0

    def __call__(self, track, folder, on_progress, cancel, on_wait=None):
        self.asked.append(track.id)
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            path = folder / "audio.m4a"
            with path.open("wb", buffering=0) as f:
                while f.tell() < len(self.data):
                    if cancel.is_set():
                        raise Cancelled
                    if self.error:
                        raise self.error
                    if new := self.data[f.tell() : self.open]:
                        f.write(new)
                        on_progress(f.tell(), len(self.data))
                    time.sleep(0.005)
            return path
        finally:
            self.running -= 1


def wait_for(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


@pytest.fixture
def tap(monkeypatch):
    monkeypatch.setattr(played, "START_BYTES", 3)
    return Tap()


@pytest.fixture
def songs(tap, tmp_path):
    s = PlayedSongs(tmp_path / "played", tap)
    yield s
    s.stop()
    s.join()


def test_a_song_can_be_read_while_it_arrives(songs, tap):
    told = []
    songs.on_change = told.append
    tap.open = 2
    copy = songs.get(song(1))
    wait_for(lambda: copy.arrived == 2)
    assert not copy.can_play and not told
    tap.open = 5
    wait_for(lambda: told == [song(1).id])
    assert copy.can_play and not copy.done
    reading = Reading(copy)
    assert reading.read(0, 4) == b"0123" and reading.available(0) == 10
    late = []
    reader = threading.Thread(target=lambda: late.append(reading.read(7, 9)))
    reader.start()
    time.sleep(0.05)
    assert not late
    tap.open = 10
    reader.join(5)
    assert late == [b"789"]
    wait_for(lambda: copy.done)
    assert reading.available(10) == 0 and reading.read(10, 5) == b""
    reading.close()
    assert songs.get(song(1)) is copy and tap.asked == [song(1).id]


def test_closing_wakes_a_reader(songs, tap):
    tap.open = 4
    copy = songs.get(song(1))
    wait_for(lambda: copy.can_play)
    reading, got = Reading(copy), []
    reader = threading.Thread(target=lambda: got.append(reading.read(6, 1)))
    reader.start()
    time.sleep(0.02)
    reading.close()
    reader.join(5)
    assert got == [b""] and reading.available(0) == 0


def test_coming_back_to_a_song_that_was_just_stopped(songs, tap, monkeypatch):
    slow_end = threading.Event()

    def fetch(track, folder, on_progress, cancel, on_wait):
        try:
            return tap(track, folder, on_progress, cancel)
        except Cancelled:
            slow_end.wait(5)  # yt-dlp takes a moment to end
            raise

    monkeypatch.setattr(songs, "_fetch", fetch)
    told = []
    songs.on_change = told.append
    tap.open = 2
    first = songs.get(song(1))
    wait_for(lambda: first.arrived == 2)
    songs.only({song(2).id})
    assert songs.find(song(1).id) is None
    again = songs.get(song(1))
    assert again is not first
    tap.open = 10
    time.sleep(0.05)
    assert tap.asked == [song(1).id]  # one at a time, so it waits for the old one's end
    slow_end.set()
    wait_for(lambda: again.done)
    wait_for(lambda: not first.folder.exists())
    assert songs.get(song(1)) is again and Reading(again).read(0, 10) == b"0123456789"
    wait_for(lambda: len(told) == 2)
    assert (isinstance(first.error, Cancelled), tap.most) == (True, 1)


def test_what_arrived_before_a_failure_can_still_be_read(songs, tap):
    tap.open = 6
    copy = songs.get(song(1))
    wait_for(lambda: copy.can_play and copy.arrived == 6)
    reading = Reading(copy)
    tap.error = YtDlpError("no internet")
    wait_for(lambda: copy.error)
    assert reading.read(4, 10) == b"45" and reading.read(6, 1) == b""
    assert (reading.error, reading.available(4), reading.available(6)) == ("no internet", 2, 0)
    reading.close()
    assert not songs.tracks()
    tap.error, tap.open = None, 10
    assert songs.get(song(1)) is not copy  # Play tries again
    wait_for(lambda: songs.tracks() == [song(1)])


def test_keeps_the_last_songs_also_after_a_restart(songs, tap, tmp_path):
    for n in range(KEEP + 2):
        songs.only({song(n).id})
        copy = songs.get(song(n))
        wait_for(lambda copy=copy: copy.done)
        if n == KEEP - 1:
            songs.heard(song(0).id)  # again, so it stays longer
    here = [song(n) for n in range(KEEP + 1, 2, -1)]
    here.insert(2, song(0))
    assert songs.tracks() == here
    (tmp_path / "played" / "left-over").mkdir()
    again = PlayedSongs(tmp_path / "played", tap)
    assert again.tracks() == here
    assert Reading(again.find(song(0).id)).read(0, 99) == b"0123456789"
    assert len([p for p in (tmp_path / "played").iterdir() if p.is_dir()]) == KEEP
    assert again.bytes() == KEEP * 10

    again.only({song(5).id})  # it plays
    again.clear()
    assert again.tracks() == [song(5)]


def test_keeps_as_many_as_the_person_chose(songs):
    def hear(n):
        songs.only({song(n).id})
        copy = songs.get(song(n))
        wait_for(lambda: copy.done)

    for n in range(8):
        hear(n)
    songs.only({song(1).id})  # plays again, so it isn't touched
    songs.keep = 5
    assert songs.tracks() == [song(n) for n in (7, 6, 5, 4, 1)]
    hear(8)
    assert len(songs.tracks()) == 5
    assert [checked_keep(v) for v in (None, "9", True, 0, 40, 999)] == [15, 15, 15, 5, 40, 100]


@pytest.mark.parametrize("text", ["", "{", "[1]", '[{"id": "x"}]', json.dumps({"a": 1})])
def test_a_broken_list_is_not_a_problem(tmp_path, tap, text):
    (tmp_path / "played.json").write_text(text)
    assert PlayedSongs(tmp_path, tap).tracks() == []


def test_one_at_a_time_and_what_is_skipped_stops(songs, tap):
    tap.open = 5
    first, second = songs.get(song(1)), songs.get(song(2))
    wait_for(lambda: first.can_play)
    time.sleep(0.05)
    assert tap.asked == [song(1).id] and not second.arrived
    songs.only({song(2).id})
    wait_for(lambda: second.can_play)
    assert isinstance(first.error, Cancelled) and songs.find(song(1).id) is None
    assert tap.most == 1


@pytest.fixture
def service(tap, tmp_path):
    media = MediaFolder(tmp_path / "music", Store(tmp_path / "library.db"))
    s = MediaService(media)
    s.fetcher.download_audio = lambda url, folder, on_progress, cancel, **how: tap(
        Track(url, "?"), folder, on_progress, cancel
    )
    yield s
    s.stop()


def test_saving_uses_the_copy_that_is_arriving(service, tap):
    tap.open = 5
    copy, saved = service.played.get(song(1)), []
    wait_for(lambda: copy.can_play)
    saver = threading.Thread(target=lambda: saved.append(service.download(song(1))))
    saver.start()
    wait_for(lambda: copy.savers)
    service.played.only(set())  # the person goes on to another song, but wants to keep this one
    time.sleep(0.03)
    tap.open = 10
    saver.join(5)
    assert saved[0].size == 10 and len(tap.asked) == 1
    assert service._media.find(song(1).id).read_bytes() == tap.data
    assert service.played.find(song(1).id).path.exists()  # it may still be playing


def test_giving_up_saving_leaves_the_song_that_plays(service, tap):
    tap.open = 5
    copy, cancel = service.played.get(song(1)), threading.Event()
    wait_for(lambda: copy.can_play)
    cancel.set()
    with pytest.raises(Cancelled):
        service.download(song(1), None, cancel)
    assert copy.is_arriving and not copy.cancel.is_set() and not service._media.store.files()


def test_yt_dlp_writes_a_file_that_can_be_read_meanwhile(tmp_path):
    """The real program, with a slow web server on this machine."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    go_on = threading.Event()
    data = bytes(range(256)) * 1200

    class Slow(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Type", "audio/mp4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()

        def do_GET(self):
            self.do_HEAD()
            try:
                self.wfile.write(data[:200_000])
                go_on.wait(20)
                self.wfile.write(data[200_000:])
            except OSError:
                pass  # yt-dlp only wanted to see its beginning

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ytdlp = YtDlp()
    url = f"http://127.0.0.1:{server.server_port}/song.m4a"
    songs = PlayedSongs(
        tmp_path / "played",
        lambda t, folder, report, cancel, on_wait: ytdlp.download_audio(
            url, folder, report, cancel, live=True
        ),
    )
    try:
        copy = songs.get(song(1))
        wait_for(lambda: copy.can_play, 30)
        assert copy.size == len(data) and not copy.done
        reading = Reading(copy)
        assert reading.read(100_000, 50_000) == data[100_000:150_000]
        go_on.set()
        assert reading.read(len(data) - 10, 10) == data[-10:]
        reading.close()
        wait_for(lambda: copy.done, 20)
        assert copy.path.read_bytes() == data
    finally:
        go_on.set()
        songs.stop()
        ytdlp.stop()
        songs.join()
        server.shutdown()
