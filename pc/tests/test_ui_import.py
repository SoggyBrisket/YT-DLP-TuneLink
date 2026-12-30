from pathlib import Path

from PySide6.QtWidgets import QMessageBox
from test_import import picture, sound, tag_mp3
from test_ui import (  # noqa: F401 - app and window are fixtures
    app,
    choose,
    fill,
    library,
    titles,
    wait_for,
    window,
)

from tunelink.core.model import Track
from tunelink.media.incoming import Outcome
from tunelink.ui.art import first_picture, track_picture
from tunelink.ui.controller import Route
from tunelink.ui.incoming import ImportLine, describe


def line(w):
    return w.page.findChild(ImportLine)


def test_importing_a_folder(app, window, tmp_path, monkeypatch):  # noqa: F811
    folder = tmp_path / "from"
    tag_mp3(sound(folder, "a.mp3"), "Alpha", cover=picture())
    tag_mp3(sound(folder, "b.mp3"), "Beta")
    (folder / "old.wma").write_bytes(b"x")
    table = library(window)
    assert not line(window).isVisible()
    imports = window.app.imports
    asked = []
    monkeypatch.setattr(
        imports, "_may_import", lambda folder, heap: asked.append(len(heap.files)) or False
    )
    imports.look_in(folder)
    assert line(window).isVisible() and line(window).button.text() == "Stop"
    wait_for(app, lambda: not imports.running)
    assert asked == [3] and titles(table) == [] and not line(window).isVisible()

    monkeypatch.setattr(imports, "_may_import", lambda *_: True)
    imports.look_in(folder)
    wait_for(app, lambda: not imports.running)
    assert titles(table) == ["Alpha", "Beta"]
    assert line(window).text.text() == "Imported 2 songs. 1 file couldn't be imported."
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: shown.append(box.informativeText()))
    line(window).which.click()
    assert shown == ["old.wma: WMA files don't play on both devices"]
    first = window.app.store.tracks()[0]
    assert track_picture(first) in window.app.art._saved
    line(window).button.click()
    assert not line(window).isVisible()

    window.app.player.play([first], 0, table.origin)
    assert not window.app.player.loading


def test_the_button_offers_files_and_a_folder(app, window, tmp_path, monkeypatch):  # noqa: F811
    library(window)
    assert window.page.bring.isVisible()
    path = tag_mp3(sound(tmp_path / "from", "a.mp3"))
    imports = window.app.imports
    monkeypatch.setattr(
        "tunelink.ui.incoming.QFileDialog.getOpenFileNames", lambda *a: ([str(path)], "")
    )
    assert choose(imports.menu(window), "Choose files…")
    wait_for(app, lambda: not imports.running)
    assert titles(window.page.table) == ["Song"]
    assert Path(window.app.store.setting("import_from")) == path.parent
    fill(window, Track("yt:aaaaaaaaaaa", "One"))
    id = window.app.store.create_playlist("Mine")
    window.open(Route("playlist", id))
    assert not hasattr(window.page, "bring")


def test_words_about_how_it_went():
    assert describe(Outcome(), False) == "Imported 0 songs."
    o = Outcome(added=1, known=2, filled=1, apple_lossless=1)
    assert describe(o, True) == (
        "Stopped. Imported 1 song. 1 song of your library got the sound from your files."
        " 2 songs you already had. 1 song in Apple Lossless may not play on the phone."
    )
    assert describe(Outcome(known=3), False) == "3 songs you already had."


def test_a_playlist_shows_a_real_picture_first():
    file, web = Track("file:x", "Mine"), Track("yt:aaaaaaaaaaa", "One")
    assert first_picture([file, web]) == track_picture(web)
    assert first_picture([file]) == "saved:file:x"
    assert first_picture([]) is None
