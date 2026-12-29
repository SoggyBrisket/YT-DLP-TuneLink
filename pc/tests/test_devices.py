import io
import os
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QMessageBox
from simulated import Phone, State
from test_ui import app, cells, library, playlists, said, wait_for, window  # noqa: F401  (fixtures)

from tunelink.core.model import Track
from tunelink.link.pairing import OFFER_SECONDS
from tunelink.ui.controller import Route
from tunelink.ui.player import Origin


def tone(seconds):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(bytes(16000 * seconds))
    return out.getvalue()


@pytest.fixture
def phone(tmp_path):
    phone = Phone(tmp_path)
    yield phone
    phone.close()


@pytest.fixture
def page(window):  # noqa: F811
    window.open(Route("devices"))
    return window.devices


@pytest.fixture
def by_hand(window):  # noqa: F811
    """Songs are only copied when the person asks."""
    window.app.manager.set_copies_saved(False)


def shown_code(page, monkeypatch):
    """Press the button and return the text in the code."""
    seen = []
    show = page._manager.show_code
    monkeypatch.setattr(page._manager, "show_code", lambda: seen.append(show()) or seen[-1])
    page._pair.click()
    return seen[-1].to_uri()


def pair(app, page, phone, monkeypatch):  # noqa: F811
    phone.join(page._manager._listener, shown_code(page, monkeypatch))
    wait_for(app, lambda: page._cards and "up to date" in card(page).status.text())


def card(page):
    (c,) = page._cards.values()
    return c


def test_pair_from_the_page(app, window, page, phone, monkeypatch):  # noqa: F811
    phone.store.create_playlist("From phone")
    code = shown_code(page, monkeypatch)
    assert page._code.isVisible() and page._qr._squares
    assert not page._pair.isVisible() and "2:00" in page._time_left.text()
    phone.join(page._manager._listener, code)
    wait_for(app, lambda: page._cards and not page._code.isVisible())
    assert not page._qr._squares
    assert said(window) == "Paired with My phone"
    wait_for(app, lambda: playlists(window) == ["From phone"])
    assert window.page is page


@pytest.mark.parametrize("how", ["other page", "minimised", "bluetooth off", "time"])
def test_the_code_ends_when_it_is_off_screen(app, window, page, monkeypatch, how):  # noqa: F811
    shown_code(page, monkeypatch)
    desk = page._manager._desk
    assert desk._offer
    if how == "other page":
        library(window)
    elif how == "minimised":
        window.showMinimized()
    elif how == "bluetooth off":
        page._manager._listener.change(State.OFF)
    else:
        monkeypatch.setattr(page._shown_for, "elapsed", lambda: OFFER_SECONDS * 1000)
    wait_for(app, lambda: desk._offer is None)
    assert page._code.isHidden()
    if how == "bluetooth off":
        assert "Bluetooth is off" in page._note.text() and not page._pair.isEnabled()


def test_unpair_asks_first(app, page, phone, monkeypatch):  # noqa: F811
    pair(app, page, phone, monkeypatch)
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, "question", lambda *a: answers.pop(0))
    card(page).unpair.click()
    app.processEvents()
    assert page._cards
    card(page).unpair.click()
    wait_for(app, lambda: not page._cards)
    assert not answers


def test_a_large_removal_is_a_question(app, window, page, phone, monkeypatch):  # noqa: F811
    for n in range(30):
        window.app.store.add_track(Track(f"yt:{n:011d}", "x"))
    pair(app, page, phone, monkeypatch)
    phone.session.sync_library()
    for t in phone.store.tracks():
        phone.store.remove_track(t.id)
    phone.session.notify_library_changed()
    wait_for(app, lambda: card(page).keep.isVisible())
    assert "remove 30 songs from" in card(page).question.text()
    card(page).allow.click()
    wait_for(app, lambda: not window.app.store.tracks() and not card(page).keep.isVisible())


def test_copy_from_the_page(app, window, page, phone, monkeypatch, by_hand):  # noqa: F811
    phone.add_song(1)
    pair(app, page, phone, monkeypatch)
    wait_for(app, lambda: card(page).copy.isVisible())
    assert card(page).copy.text() == "Copy 1 song to this PC"
    card(page).copy.click()
    wait_for(app, lambda: "all on this PC too" in card(page).status.text())
    assert cells(library(window))[0][2] == "Yes"


def test_the_switch_in_settings(app, window, page, phone, monkeypatch):  # noqa: F811
    window.open(Route("settings"))
    switch = window.page.copies
    assert switch.isChecked()  # on at first
    switch.click()
    track = phone.add_song(1)
    window.open(Route("devices"))
    pair(app, page, phone, monkeypatch)
    wait_for(app, lambda: card(page).copy.isVisible())
    assert window.app.media.find(track.id) is None
    switch.click()
    wait_for(app, lambda: "all on this PC too" in card(page).status.text())
    assert window.app.media.find(track.id)


def test_play_from_the_phone(app, window, page, phone, monkeypatch, by_hand):  # noqa: F811
    player = window.app.player
    track = phone.add_song(1, tone(30), "audio/wav")
    pair(app, page, phone, monkeypatch)
    table = library(window)
    wait_for(app, lambda: cells(table) and cells(table)[0][2] == "On My phone")
    window.page.shuffle.click()  # it draws from songs on the phone too
    wait_for(app, lambda: player.position() > 200)
    player.seek(25_000)
    wait_for(app, lambda: player.position() > 25_200)
    assert window.app.media.find(track.id) is None  # played, not copied


@pytest.mark.parametrize("seek", [False, True])
@pytest.mark.usefixtures("by_hand")
def test_losing_the_phone_while_playing_says_so(app, window, page, phone, monkeypatch, seek):  # noqa: F811
    player = window.app.player
    track = phone.add_song(1, tone(200), "audio/wav")
    pair(app, page, phone, monkeypatch)
    wait_for(app, lambda: window.app.manager.remote_file(track.id))
    read = phone.session._serve_file
    served = []

    def five_blocks(req, m):  # the rest never comes
        served.append(req)
        if len(served) <= 5:
            read(req, m)

    phone.session._serve_file = five_blocks
    player.play([track], 0, Origin("Test"))
    wait_for(app, lambda: len(served) == 6 and player.position() > 100)
    phone.session.close()
    # To a part that never arrived, or near the end of the 20.4 seconds that did.
    player.seek(100_000 if seek else 19_000)
    if not seek:
        wait_for(app, lambda: player.position() > 19_500)
    wait_for(app, lambda: "connection to the device was lost" in said(window))


def test_the_wifi_switch(app, window, page, phone, monkeypatch, by_hand, local_wifi):  # noqa: F811
    phone.add_song(1)
    pair(app, page, phone, monkeypatch)
    assert not page._wifi.isChecked() and not window.app.manager.wifi_enabled  # off at first
    page._wifi.click()
    assert window.app.manager.wifi_enabled
    wait_for(app, lambda: card(page).copy.isVisible())
    card(page).copy.click()
    wait_for(app, lambda: "Connected over Wi-Fi" in card(page).status.text())
    page._wifi.click()
    wait_for(app, lambda: card(page).status.text().startswith("Connected. "))
    assert not phone.session.closed


def test_a_sync_keeps_the_selection(app, window, page, phone, monkeypatch):  # noqa: F811
    for n in (2, 3):
        window.app.store.add_track(Track(f"yt:{n:011d}", f"Song {n}"))
    pair(app, page, phone, monkeypatch)
    table = library(window)
    table.selectRow(1)
    phone.add_song(1)
    phone.session.notify_library_changed()
    wait_for(app, lambda: len(table.rows) == 3)
    assert [r.track.title for r in table.selected()] == ["Song 3"]
