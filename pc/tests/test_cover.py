"""A video in place of the large cover. It comes from a server on this computer, as a plugin's."""

import http.server
import os
import re
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import av
import pytest
from test_plugins import MANIFEST, packed
from test_ui import app, window  # noqa: F401
from test_ui_podcasts import until

from tunelink.core.model import Track
from tunelink.plugins import package
from tunelink.plugins.host import (
    CoverVideo,
    checked_cover,
    checked_items,
    checked_under,
)
from tunelink.ui.controller import Route
from tunelink.ui.player import Player

SECONDS = 12
SONG = Track(id="yt:abcdefghijk", title="Paper Boats", artists=("Rosa",), duration_ms=60_000)
URL = "http://127.0.0.1:80/x"


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    path = tmp_path_factory.mktemp("web") / "video.mp4"
    with av.open(str(path), "w", options={"movflags": "faststart"}) as out:
        s = out.add_stream("libx264", rate=10)
        s.codec_context.width, s.codec_context.height = 320, 180
        s.codec_context.pix_fmt, s.codec_context.gop_size = "yuv420p", 10
        for n in range(SECONDS * 10):
            frame = av.VideoFrame(320, 180, "yuv420p")
            for p in frame.planes:
                p.update(bytes([n % 200 + 20]) * p.buffer_size)
            frame.pts = n
            out.mux(s.encode(frame))
        out.mux(s.encode())
    data = path.read_bytes()

    class Server(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/video":
                self.send_error(404)
                return
            first = int(re.match(r"bytes=(\d+)", self.headers.get("Range") or "bytes=0")[1])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {first}-{len(data) - 1}/{len(data)}")
            self.send_header("Content-Length", str(len(data) - first))
            self.end_headers()
            self.wfile.write(data[first:])

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


@pytest.fixture
def song(window, monkeypatch):  # noqa: F811
    """One that seems to play, at a place that the test sets."""

    class Now:
        at, plays = 1000, True

    monkeypatch.setattr(Player, "playing", property(lambda _: Now.plays))
    monkeypatch.setattr(Player, "position", lambda _: Now.at)
    monkeypatch.setattr(window.app.extras, "ask", lambda _: None)
    window.app.player.track = SONG
    window.show()
    window.open(Route("playing"))
    yield Now
    window.app.plugins.stop()


def test_only_a_video_from_this_pc_is_shown():
    good = {"song": "a", "url": URL, "shifts": [[5000, -200], [0, 700]]}
    video = checked_cover(good)
    assert [video.at(ms) for ms in (0, 4999, 5000)] == [700, 5699, 4800]
    bad = [
        {"url": "http://example.com/x"}, {"url": "http://127.0.0.1:80@example.com/x"},
        {"url": "file:///C:/x"}, {"url": None}, {"song": 1}, {"shifts": [[0]]}, {"shifts": 3},
        {"shifts": [[0, True]]}, {"shifts": [[0, 10**12]]}, {"shifts": [[0, 0]] * 501},
    ]  # fmt: skip
    assert [checked_cover(good | b) for b in bad] == [None] * len(bad)


def test_the_video_follows_the_song_and_the_cover_comes_back(app, window, song, web):  # noqa: F811
    cover, desk = window.page.cover, window.app.plugins
    shown = lambda: not cover.video.isHidden() and cover.picture.isHidden()  # noqa: E731
    assert not shown()
    desk._set_cover("x", CoverVideo("yt:another", web + "video", ()))
    assert cover._now is None  # it isn't this song's
    desk._set_cover("x", CoverVideo(SONG.id, web + "video", ((0, 3000),)))
    assert not shown()  # not before its first picture
    until(app, lambda: shown() and abs(cover._player.position() - 4000) < 900)
    assert cover._player.audioOutput() is None
    song.plays, song.at = False, 6000
    until(app, lambda: abs(cover._player.position() - 9000) < 150)
    song.at = 20_000  # the video is over by then
    until(app, lambda: not shown())
    song.at = 2000
    until(app, shown)
    window.open(Route("home"))
    assert cover._now is None
    window.open(Route("playing"))
    until(app, shown)
    desk._set_cover("y", None)  # another plugin has no say
    assert shown()
    desk._set_cover("x", None)
    assert not shown()


def test_a_video_that_cannot_be_loaded_leaves_the_cover(app, window, song, web):  # noqa: F811
    cover = window.page.cover
    failed = []
    cover._player.errorOccurred.connect(lambda *_: failed.append(1))
    window.app.plugins._set_cover("x", CoverVideo(SONG.id, web + "gone", ()))
    until(app, lambda: failed)
    assert cover.video.isHidden() and not cover.picture.isHidden()


def test_only_a_plugin_that_may_gets_the_place_of_the_cover(app, window, song):  # noqa: F811
    desk = window.app.plugins
    for id, may in (("may", ["song", "cover"]), ("maynot", ["song"])):
        manifest = MANIFEST | {"id": id, "permissions": may}
        desk.install(package.read_package(packed(manifest=manifest)))
        desk.switch(id, True)
    ask = {"t": "cover", "song": SONG.id, "url": URL, "shifts": []}
    desk.hosts["maynot"]._take(ask)
    assert desk.covers == []
    desk.hosts["may"]._take(ask)
    assert desk.covers[0].url == URL
    window.open(Route("playing"))  # a new plugin had opened its own page
    assert desk._song()["large"] and desk._song()["file"] == ""
    window.open(Route("home"))
    assert not desk._song()["large"]
    desk.switch("may", False)
    until(app, lambda: desk.covers == [])


def test_a_plugin_shows_a_video_on_its_page(app, window, web):  # noqa: F811
    bad = {"kind": "video", "id": "v", "text": "Preview", "url": "http://example.com/video"}
    assert checked_items([bad]) == []
    desk = window.app.plugins
    window.show()
    desk.install(package.read_package(packed()))
    desk.switch("small", True)
    until(app, lambda: desk.hosts["small"].items)
    host = desk.hosts["small"]
    host._take({"t": "panel", "items": [bad | {"url": web + "video"}]})
    preview = window.page.panel._widgets["v"].inner
    playing = lambda: not preview._player.source().isEmpty()  # noqa: E731
    until(app, lambda: not preview._picture.isNull())
    assert preview._player.audioOutput() is None and playing()
    assert abs(preview.width() / preview.height() - 16 / 9) < 0.05 and preview.width() > 300
    window.resize(1240, 900)
    until(app, lambda: preview.width() == 560)
    box = window.page.panel._widgets["v"]
    assert box.height() < preview.height() + 50  # no gaps
    window.open(Route("home"))
    assert not playing()
    window.open(Route("plugin", "small"))
    assert window.page.panel._widgets["v"].inner._url == web + "video"
    desk.stop()


def test_a_plugin_gets_any_song_for_its_preview(app, window, tmp_path, monkeypatch):  # noqa: F811
    desk, a = window.app.plugins, window.app
    assert desk._sample() == {"id": "", "title": "", "file": "", "cover": ""}
    for id in "ab":
        song = Track(id=f"yt:abcdefghij{id}", title=f"Song {id}", artists=("Rosa",))
        a.store.add_track(song)
        (tmp_path / id).write_bytes(id.encode() * 1000)
        a.media.adopt(song.id, tmp_path / id, "audio/mp4")
    titles = [desk._sample()["title"] for _ in range(6)]
    assert set(titles) == {"Song a", "Song b"}
    assert all(x != y for x, y in zip(titles, titles[1:], strict=False))
    assert os.path.isfile(desk._sample()["file"])
    asked = []
    monkeypatch.setattr(desk, "_sample", lambda: asked.append(1) or {"file": ""})
    for id, may in (("may", ["song"]), ("maynot", ["cover"])):
        manifest = MANIFEST | {"id": id, "permissions": may}
        desk.install(package.read_package(packed(manifest=manifest)))
        desk.switch(id, True)
        desk.hosts[id]._take({"t": "sample"})
    assert asked == [1]
    desk.stop()


def test_another_plugins_video_stands_in(app, window, song, web):  # noqa: F811
    """As when Music videos fails while the Visualizer is on too."""
    cover, desk = window.page.cover, window.app.plugins
    under = CoverVideo(SONG.id, web + "video", ((0, 500),))
    desk._set_cover("visualizer", under)
    desk._set_cover("video", CoverVideo(SONG.id, web + "gone", ()))
    until(app, lambda: cover._now == under and not cover.video.isHidden())
    assert web + "gone" in cover._bad
    # One that is over before the song is: the other until the song is back in it.
    over = CoverVideo(SONG.id, web + "video", ((0, 0),))
    desk._set_cover("visualizer", CoverVideo(SONG.id, web + "video", ((0, -25_000),)))
    other = desk.covers[0]
    desk._set_cover("video", over)
    until(app, lambda: cover._now == over and cover._lengths)
    song.at = 30_000
    until(app, lambda: cover._now == other and not cover.video.isHidden())
    song.at = 2000
    until(app, lambda: cover._now == over)


def test_a_question_about_the_video_stands_under_it(app, window, song, web):  # noqa: F811
    cover, desk = window.page.cover, window.app.plugins
    given = {"song": SONG.id, "url": web + "video", "ask": "Is this the right video?"}
    assert checked_cover(given | {"url": URL, "ask": 5}).ask == ""
    said = []

    class Host:
        def press(self, id, **more):
            said.append((id, more))

        def stop(self):
            pass

    desk.hosts["video"] = Host()
    desk._set_cover("video", checked_cover(given))
    until(app, lambda: cover.yes.isVisible())
    assert cover.asked.text() == given["ask"]
    cover.maybe.click()
    assert said == [("cover:maybe", {"song": SONG.id})] and not cover.yes.isVisible()
    del desk.hosts["video"]


def test_a_plugins_line_stands_under_the_cover(app, window, song, web):  # noqa: F811
    cover, desk = window.page.cover, window.app.plugins
    said = []

    class Host:
        def press(self, id, **more):
            said.append((id, more))

        def send(self, t, **more):
            said.append((t, more))

        def stop(self):
            pass

    desk.hosts["video"] = Host()
    given = {"song": SONG.id, "text": "YouTube refused.", "button": "Ask YouTube again"}
    assert (
        checked_under(given | {"text": " "}) is None and checked_under(given | {"text": 5}) is None
    )
    desk._set_under("video", checked_under(given))
    assert cover.line.isVisible() and cover.line.text() == "YouTube refused."
    assert cover.picture.isVisible() and cover.again.text() == "Ask YouTube again"
    cover.again.click()
    cover.again.click()
    assert said == [("cover:again", {"song": SONG.id})] and not cover.again.isVisible()
    desk._set_under("video", checked_under(given | {"song": "yt:another"}))
    assert not cover.line.isVisible()  # it isn't this song's
    said.clear()
    desk._set_cover("video", CoverVideo(SONG.id, web + "gone", ()))
    until(app, lambda: said)
    assert said == [("press", {"id": "cover:failed", "song": SONG.id})]
    del desk.hosts["video"]


def test_a_video_fills_the_room_there_is(app, window, song, web):  # noqa: F811
    cover, desk, page = window.page.cover, window.app.plugins, window.page
    window.resize(1500, 850)
    window.page.show_side("lyrics")
    desk._set_cover("x", CoverVideo(SONG.id, web + "video", ()))
    wide = lambda: cover.video.width()  # noqa: E731
    until(app, lambda: cover.shows_video and wide() > 0.65 * page.width())
    assert page._side.isVisible() and page._side.x() > cover.width()  # the lyrics beside it
    window.resize(1000, 950)
    until(app, lambda: page._side.y() > page._left.y() and wide() > 0.9 * page.width())
    assert page._side.isVisible()  # the lyrics are under it here
    window.resize(820, 600)  # it can get small again
    until(app, lambda: window.width() == 820 and wide() < 600)
    desk._set_cover("x", None)
    until(app, lambda: not cover.shows_video and not page.origin.isHidden())
    assert page._layout.contentsMargins().left() == 32
