"""Themes that can be read, and pictures from the web."""

import functools
import http.server
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from test_ui import FOUND, app, fill, library, songs_in, wait_for, window  # noqa: F401  (fixtures)

from tunelink.core.model import Track
from tunelink.ui import art as pictures
from tunelink.ui.art import Art, is_allowed, track_picture
from tunelink.ui.theme import THEMES, plain


def contrast(a, b):
    def light(c):
        parts = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c.getRgbF()]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    x, y = sorted((light(QColor(a)), light(QColor(b))), reverse=True)
    return (x + 0.05) / (y + 0.05)


@pytest.mark.parametrize("t", THEMES, ids=lambda t: t.id)
def test_every_theme_can_be_read(t):
    for behind in (t.background, t.panel, t.surface, t.raised):
        assert contrast(t.text, behind) >= 7
        assert contrast(t.muted, behind) >= 4.5
        assert contrast(t.accent, behind) >= 4.5
    assert contrast(t.on_accent, t.accent) >= 4.5
    # Behind the title of a page there can be a trace of any picture.
    for colour in ("#FFFFFF", "#000000", "#FF0000", "#00FF00", "#0000FF", "#FFFF00"):
        assert contrast(t.muted, t.wash(colour)) >= 4.5


def test_only_youtubes_picture_servers_are_asked():
    assert is_allowed("https://i.ytimg.com/vi/x/mqdefault.jpg")
    assert is_allowed("https://lh3.googleusercontent.com/abc=w120-h120-l90-rj")
    for url in (
        "http://i.ytimg.com/x.jpg", "https://evil.example/x.jpg", "https://evilytimg.com/x.jpg",
        "https://i.ytimg.com.evil.example/x", "https://i.ytimg.com@evil.example/x",
        "file:///etc/passwd", "",
    ):  # fmt: skip
        assert not is_allowed(url)
    assert track_picture(FOUND[0]) == "https://i.ytimg.com/vi/aaaaaaaaaaa/mqdefault.jpg"
    mine = track_picture(Track("file:" + "0" * 64, "x"))
    assert mine and not is_allowed(mine)  # only found if a cover is saved


def test_html_in_a_title_is_shown_as_text():
    assert plain("<img src='x'>") == "&lt;img src=&#x27;x&#x27;&gt;"
    assert plain("Rock & Roll") == "Rock & Roll"


@pytest.fixture
def web(tmp_path, monkeypatch):
    folder = tmp_path / "web"
    folder.mkdir()
    asked = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            super().do_GET()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(folder))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(pictures, "is_allowed", lambda url: True)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    yield folder, f"http://127.0.0.1:{server.server_port}", asked
    server.shutdown()


def paint(art, url, side):
    canvas = QImage(side, side, QImage.Format.Format_RGB32)
    p = QPainter(canvas)
    art.paint(p, QRectF(0, 0, side, side), url, "seed", radius=0)
    p.end()
    return canvas.pixelColor(side // 2, side // 2).name()


def test_a_picture_arrives_and_is_kept(app, tmp_path, web):  # noqa: F811
    folder, base, asked = web
    red = QImage(320, 180, QImage.Format.Format_RGB32)
    red.fill(QColor("#ff0000"))
    red.save(str(folder / "a.png"))
    art = Art(tmp_path / "cache", app)
    loaded = []
    art.loaded.connect(loaded.append)
    assert paint(art, f"{base}/a.png", 40) != "#ff0000"  # a stand-in, without waiting
    wait_for(app, lambda: loaded)
    assert paint(art, f"{base}/a.png", 40) == "#ff0000"
    assert art.tint(f"{base}/a.png", "seed").name() == "#ff0000"
    assert asked == ["/a.png"]


def test_a_bad_picture_is_asked_for_once(app, tmp_path, web):  # noqa: F811
    folder, base, asked = web
    (folder / "bad.png").write_bytes(b"not a picture")
    art = Art(tmp_path / "cache", app)
    for _ in range(3):
        paint(art, f"{base}/bad.png", 40)
        wait_for(app, lambda: not art._replies)
    assert len(asked) == 1


def test_memory_stays_small(app, tmp_path, monkeypatch):  # noqa: F811
    from PySide6.QtGui import QPixmap

    monkeypatch.setattr(pictures, "MEMORY_BYTES", 1_000_000)
    art = Art(tmp_path / "cache", app)
    for n in range(50):
        art._keep((str(n),), QPixmap(200, 200))
    assert art._bytes <= 1_000_000 and len(art._memory) == 6


def test_pages_that_are_gone_do_not_hear_about_pictures(app, window, capfd):  # noqa: F811
    from tunelink.ui.controller import Route
    from tunelink.ui.theme import look

    fill(window, *FOUND)
    library(window).play_row(0)
    window.player_bar.queue.click()
    app.processEvents()
    assert songs_in(window.queue)
    for n in range(20):
        window.open(Route("search", f"song {n}"))
    window.app.tasks.wait()
    for _ in range(5):
        app.processEvents()
        app.sendPostedEvents(None, 52)  # really delete what was marked for it
    window.app.player.next()
    window.app.art.loaded.emit(track_picture(FOUND[0]))
    look.changed.emit()
    app.processEvents()
    assert "Error" not in capfd.readouterr().err.replace("FFmpeg error", "")


def test_the_design_guide_has_these_colours():
    """The phone is built from the guide."""
    guide = (Path(__file__).parents[2] / "docs" / "design.md").read_text("utf-8")
    for t in THEMES:
        row = next(line for line in guide.splitlines() if f"| `{t.id}` |" in line)
        cells = [c.strip(" `") for c in row.strip("|").split("|")]
        kind = "dark" if t.dark else "light"
        assert cells == [
            t.name, t.id, kind, t.background, t.panel, t.surface, t.raised, t.line, t.text,
            t.muted, t.accent, t.on_accent,
        ]  # fmt: skip
