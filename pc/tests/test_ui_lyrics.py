"""Saved covers and lyrics in the window."""

from PySide6.QtCore import QBuffer, QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel
from test_ui import FOUND, app, wait_for, window  # noqa: F401 - app and window are fixtures

from tunelink.core.lyrics import Lyrics
from tunelink.core.model import Track
from tunelink.media.finder import Found
from tunelink.media.translate import TranslateError
from tunelink.ui import lyrics as lyrics_module
from tunelink.ui.art import Art, track_picture
from tunelink.ui.lyrics import LyricsView
from tunelink.ui.player import Origin

TIMED = Lyrics("[00:01.00]One\n[00:02.00]\n[00:03.00]Three", True, "Somebody")


def play(window):  # noqa: F811
    window.app.play_all(FOUND, 0, Origin("Library"))


def shown(view):
    return [w.text() for w in view.widget().findChildren(QLabel)]


def red_jpeg():
    picture = QImage(300, 300, QImage.Format.Format_RGB32)
    picture.fill(QColor("#ff0000"))
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    assert picture.save(buffer, "JPG")
    return bytes(data)


def test_lyrics_follow_the_song(app, window):  # noqa: F811
    window.app.store.set_lyrics(FOUND[0].id, TIMED)
    play(window)
    window.player_bar.lyrics.click()
    page = window.page
    assert page.words.isChecked() and page.lyrics.isVisible()
    assert shown(page.lyrics) == ["One", "♪", "Three", "Lyrics from Somebody"]
    now = []
    for ms in (0, 1500, 2500, 9000, 1000):
        page.lyrics.follow(ms)
        now.append([w.text() for w in page.lyrics._lines if w.property("role") == "lyricNow"])
    assert now == [[], ["One"], ["♪"], ["Three"], ["One"]]
    asked = []
    page.lyrics.seek.connect(asked.append)
    page.lyrics._lines[2].pressed.emit(3000)
    assert asked == [3000]


FOREIGN = Lyrics("[00:01.00]夜\n[00:02.00]\n[00:03.00]Oh", True, "Somebody")


def test_the_button_translates_and_stays_on(app, window):  # noqa: F811
    store, translations, asked = window.app.store, window.app.translations, []
    translations.translate = lambda lines, to: asked.append((lines, to)) or ["Night", "", ""]
    translations.choose("en")
    store.set_lyrics(FOUND[0].id, FOREIGN)
    store.set_lyrics(FOUND[1].id, Lyrics("I know that you were there"))
    play(window)
    window.app.open("playing")
    page = window.page
    assert not page.translate.isVisible()  # only beside lyrics
    window.player_bar.lyrics.click()
    assert page.translate.isVisible() and not page.translate.isChecked() and asked == []
    page.translate.click()
    assert shown(page.lyrics)[0] == "Translating…"
    want = ["夜", "Night", "♪", "Oh", "Lyrics from Somebody · Translated by Google"]
    wait_for(app, lambda: sorted(shown(page.lyrics)) == sorted(want))
    pressed = []
    page.lyrics.seek.connect(pressed.append)
    under = page.lyrics._lines[0].under
    QTest.mouseClick(under, Qt.MouseButton.LeftButton)
    assert pressed == [1000]
    page.lyrics.follow(1500)
    assert under.property("role") == "lyricUnderNow"
    page.translate.click()
    assert "Night" not in shown(page.lyrics)
    page.translate.click()  # kept, so Google isn't asked again
    assert "Night" in shown(page.lyrics) and asked == [(["夜", "", "Oh"], "en")]
    window.app.player.next()
    assert not page.translate.isVisible() and len(asked) == 1  # it is in English
    assert translations.is_on


def test_a_translation_that_fails_can_be_tried_again(app, window):  # noqa: F811
    def fail(lines, to):
        raise TranslateError("Google wants a break.")

    window.app.translations.choose("en")
    window.app.translations.translate = fail
    window.app.store.set_lyrics(FOUND[0].id, FOREIGN)
    play(window)
    window.player_bar.lyrics.click()
    window.page.translate.click()
    wait_for(app, lambda: "Google wants a break." in shown(window.page.lyrics))
    assert "夜" in shown(window.page.lyrics)
    window.app.translations.translate = lambda lines, to: [""] * len(lines)
    window.page.translate.click()
    window.page.translate.click()
    wait_for(app, lambda: "These lyrics are already in English." in shown(window.page.lyrics))


def test_the_sung_line_glides_to_the_middle(app, window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lyrics_module, "READING_SECONDS", 0.3)
    many = "\n".join(f"[00:{n:02}.00]Line {n}" for n in range(40))
    view = LyricsView()  # by itself, so that no player moves it
    view.resize(400, 500)
    view.show()
    view.show_lyrics("a", Lyrics(many, True))

    def off(n):
        line = view._lines[n]
        middle = line.mapTo(view.viewport(), line.rect().center()).y()
        return abs(middle - view.viewport().height() // 2)

    view.follow(20_000)
    assert off(20) < 5  # at once where it starts
    before = view.verticalScrollBar().value()
    view.follow(22_000)
    assert view.verticalScrollBar().value() - before < 10  # it doesn't jump
    wait_for(app, lambda: off(22) < 5)
    view.follow(39_000)
    wait_for(app, lambda: off(39) < 5)  # the last one too
    view._by_hand()
    view.verticalScrollBar().setValue(0)
    view.follow(38_000)
    app.processEvents()
    assert view.verticalScrollBar().value() == 0  # someone reads
    wait_for(app, lambda: off(38) < 5)  # without waiting for the next line
    view.close()


def test_no_lyrics_is_normal_and_they_can_arrive(app, window):  # noqa: F811
    play(window)
    window.app.open("playing", "lyrics")
    assert shown(window.page.lyrics) == ["No lyrics for this song."]
    window.app.extras.keep(Found(FOUND[0], lyrics=Lyrics("La\n\nLi"), looked=frozenset()))
    window.app.extras.on_found(FOUND[0].id)
    assert shown(window.page.lyrics) == ["La", "", "Li"]
    window.app.open("playing")  # the same page, as it was left
    assert window.page.words.isChecked()


def test_a_narrow_window_shows_the_cover_or_the_lyrics(app, window):  # noqa: F811
    play(window)
    window.resize(800, 600)
    window.app.open("playing")
    page = window.page
    app.processEvents()
    assert page.picture.isVisible() and not page.words.isVisible()
    window.player_bar.lyrics.click()
    assert page.lyrics.isVisible() and not page.picture.isVisible()
    page.up_next.click()
    assert page.picture.isVisible()


def test_saved_covers_need_no_internet(app, window):  # noqa: F811
    song = Track("yt:abcdefghijk", "Song", thumbnail_url="https://elsewhere.example/x.jpg")
    window.app.store.add_track(song)
    window.app.media.covers.adopt(song.id, red_jpeg())
    window.app.library_changed.emit()
    art = window.app.art
    art._fetch = Art._fetch.__get__(art)
    art._web.get = None  # asking the web would fail
    url = track_picture(song)

    def middle(size):
        canvas = QImage(size, size, QImage.Format.Format_RGB32)
        painter = QPainter(canvas)
        art.paint(painter, QRectF(0, 0, size, size), url, song.id)
        painter.end()
        return canvas.pixelColor(size // 2, size // 4)

    for size in (40, 400):
        wait_for(app, lambda size=size: middle(size).red() > 240 and middle(size).green() < 20)


def test_lrclib_can_be_switched_off(app, window):  # noqa: F811
    window.app.open("settings")
    assert window.page.lrclib.isChecked()
    window.page.lrclib.click()
    assert window.app.extras.uses_lrclib is False
