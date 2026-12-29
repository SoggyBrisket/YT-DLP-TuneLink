import functools
import http.server
import threading
import time

import pytest

from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.media import service
from tunelink.media.service import MediaFolder, MediaService, Source, track_from_music
from tunelink.media.ytdlp import Cancelled, YtDlp, YtDlpError, track_from_entry

SONG = Track("yt:abcdefghijk", "Song")


class SlowHandler(http.server.SimpleHTTPRequestHandler):
    delay = 0.0

    def copyfile(self, source, out):
        while chunk := source.read(16 * 1024):
            out.write(chunk)
            time.sleep(self.delay)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(tmp_path, monkeypatch):
    """Real yt-dlp, downloading from this machine instead of YouTube."""
    web = tmp_path / "web"
    web.mkdir()
    handler = type("Handler", (SlowHandler,), {"delay": 0.0})
    httpd = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(handler, directory=str(web))
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    monkeypatch.setattr(service, "watch_url", lambda video_id: f"{base}/{video_id}.m4a")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield web, handler
    httpd.shutdown()


@pytest.fixture
def media(tmp_path):
    return MediaFolder(tmp_path / "music", Store(tmp_path / "library.db"))


def test_download_lands_in_the_library(server, media):
    web, _ = server
    data = b"\x00\x00\x00\x1cftypM4A " + bytes(400_000)
    (web / "abcdefghijk.m4a").write_bytes(data)
    seen = []
    f = MediaService(media).download(SONG, lambda done, total: seen.append((done, total)))
    assert media.find(SONG.id).read_bytes() == data
    assert (f.mime, f.size) == ("audio/mp4", len(data))
    assert seen[-1] == (len(data), len(data))
    assert [p.name for p in media.root.iterdir()] == [f.path]


def test_failed_download_says_why_and_leaves_nothing(server, media):
    with pytest.raises(YtDlpError, match="404"):
        MediaService(media).download(SONG)
    assert list(media.root.iterdir()) == []


def test_download_can_be_cancelled(server, media):
    web, handler = server
    handler.delay = 0.2
    (web / "abcdefghijk.m4a").write_bytes(bytes(4_000_000))
    cancel = threading.Event()
    with pytest.raises(Cancelled):
        MediaService(media).download(SONG, lambda *_: cancel.set(), cancel)
    assert list(media.root.iterdir()) == []


def test_search_results_become_tracks():
    video = {
        "id": "abcdefghijk", "title": "T", "channel": "C", "duration": 12.5,
        "thumbnails": [{"url": "small"}, {"url": "big"}],
    }  # fmt: skip
    assert track_from_entry(video) == Track("yt:abcdefghijk", "T", ("C",), None, 12500, "big")
    assert track_from_entry({"id": "UCxxxxxxxxxxxxxxxxxxxxxx", "title": "A channel"}) is None
    assert track_from_entry({**video, "live_status": "is_live"}) is None
    song = {
        "videoId": "abcdefghijk", "title": "T", "artists": [{"name": "A"}, {"name": "B"}],
        "album": {"name": "L"}, "duration_seconds": 200, "thumbnails": [],
    }  # fmt: skip
    assert track_from_music(song) == Track("yt:abcdefghijk", "T", ("A", "B"), "L", 200_000)
    assert track_from_music({"videoId": None}) is None


def test_music_search_falls_back_to_ytdlp(media):
    class Broken:
        def search(self, *a, **k):
            raise KeyError("YouTube changed something")

    class Fake(YtDlp):
        def flat_list(self, url, limit):
            assert url == "https://music.youtube.com/search?q=a%26b%20%23c#songs"
            return [{"id": "abcdefghijk", "title": "Found"}]

    found = MediaService(media, Fake(), Broken()).search("a&b #c", Source.YOUTUBE_MUSIC)
    assert [t.title for t in found] == ["Found"]
