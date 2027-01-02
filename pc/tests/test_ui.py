import os
import threading
import time
from collections import namedtuple
from dataclasses import replace
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QElapsedTimer, QEvent
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import QApplication, QInputDialog
from simulated import FakeListener

from tunelink.core.model import Track
from tunelink.core.store import Store
from tunelink.link.manager import LinkManager
from tunelink.media.account import AccountError, SignInCancelled
from tunelink.media.fetch import Resting
from tunelink.media.pages import Card, Kind, Page, Shelf
from tunelink.media.service import MediaFolder, MediaService, Source
from tunelink.media.ytdlp import Cancelled, YtDlpError
from tunelink.ui import downloads as downloads_module
from tunelink.ui.cards import TileButton
from tunelink.ui.controller import Route
from tunelink.ui.pages import BatchLine, updated_text
from tunelink.ui.player import Origin, Player, Repeat
from tunelink.ui.tracklist import Column
from tunelink.ui.waiting import WaitingBar
from tunelink.ui.window import MainWindow

FOUND = [
    Track("yt:aaaaaaaaaaa", "First song", ("Artist A",), "Album", 201_000),
    Track("yt:bbbbbbbbbbb", "Second song", ("Artist B", "Artist C"), None, 3_725_000),
]
THIRD = Track("yt:ccccccccccc", "Third song")
VIDEO = Track("yt:ddddddddddd", "A video", ("Channel",))
ALBUM = Card(Kind.ALBUM, "MPREb_1", "An album", "Artist A")
MIX = Card(Kind.MIX, "RD1", "My mix")
END = QMediaPlayer.MediaStatus.EndOfMedia


class FakeService(MediaService):
    error = None
    broken = frozenset()  # ids of songs that can't be downloaded
    slow = False

    def search(self, query, source, limit=20):
        if self.error:
            raise self.error
        self.asked = query
        return FOUND if source is Source.YOUTUBE_MUSIC else [VIDEO]

    def download(self, track, on_progress=None, cancel=None):
        self.saved = [*getattr(self, "saved", []), track.id]
        if self.error:
            raise self.error
        if track.id in self.broken:
            raise RuntimeError("the video was removed")
        if on_progress:
            on_progress(50, 100)
        source = self._media.root / f"incoming-{track.video_id}"
        source.write_bytes(b"not really audio")
        return self._media.adopt(track.id, source, "audio/mp4")

    def fetch_to_play(self, track, folder, on_progress, cancel, on_wait):
        self.fetched = [*getattr(self, "fetched", []), track.id]
        if self.error:
            raise self.error
        if track.id in self.broken:
            raise RuntimeError("the video was removed")
        path = folder / "audio.m4a"
        path.write_bytes(b"not really audio")
        return path


class FakeCatalog:
    def search(self, query):
        return [Shelf("Albums", (ALBUM,))]

    def open(self, card):
        return Page("An album", "Album · Artist A", None, (*FOUND, THIRD), (Shelf("More", (MIX,)),))

    def stop(self):
        pass


Saved = namedtuple("Saved", "content at")


class FakeAccount:
    def __init__(self):
        self.state, self.name, self.asked, self.error = "signed_out", None, [], None
        self.kept = {}
        self.is_bound, self.history = False, []
        self.window_closed = threading.Event()
        self.cancelled = 0

    def cancel_sign_in(self):
        self.cancelled += 1

    def sign_in_window(self, checking):
        self.asked.append("window")
        self.window_closed.wait(10)
        if self.error:
            raise self.error
        checking()
        self.state, self.name = "signed_in", "Somebody"

    def sign_out(self):
        self.state, self.name = "signed_out", None

    def home(self, source, refresh=False):
        """Keeps what it found, like the real one."""
        self.asked.append((source, refresh))
        if self.error:
            raise self.error
        if source not in self.kept or refresh:
            shelves = [Shelf("Your mixes", (MIX,)), Shelf("Listen again", (ALBUM,), (THIRD,))]
            self.kept[source] = Saved(shelves, time.time())
        return self.kept[source].content

    def open(self, card, refresh=False):
        self.asked.append((card, refresh))
        if self.error:
            raise self.error
        self.kept[card] = Saved(Page(card.title, "", None, (THIRD,)), time.time())
        return self.kept[card].content

    def saved_home(self, source):
        return self.kept.get(source)

    saved_page = saved_home

    def stop(self):
        pass


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path):
    store = Store(tmp_path / "library.db")
    media = MediaFolder(tmp_path / "music", store)
    manager = LinkManager(store, media, "My PC", tmp_path / "device.key", FakeListener)
    w = MainWindow(store, media, FakeService(media), manager, FakeCatalog(), FakeAccount())
    w.app.art._fetch = lambda *a: None  # no test goes to the web
    w.show()
    yield w
    w.close()
    w.deleteLater()  # or every later theme change would restyle this window too
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def wait_for(app, condition):
    timer = QElapsedTimer()
    timer.start()
    while not condition():
        assert timer.elapsed() < 5000, "timed out"
        app.processEvents()


def cells(table):
    """Title, artists, album, where it is, score and length of every row."""
    m = table.model()
    columns = (Column.TITLE, Column.ALBUM, Column.STATUS, Column.SCORE, Column.LENGTH)
    return [[m.index(r, c).data() for c in columns] for r in range(m.rowCount())]


def titles(table):
    return [r.track.title for r in table.rows]


def places(w):
    return [w.places.item(n).text() for n in range(w.places.count())]


def playlists(w):
    return places(w)[places(w).index("Playlists") + 1 :]


def search(app, w):
    w.search_box.setText("song")
    w.search_box.returnPressed.emit()
    wait_for(app, lambda: not w.page._waiting and w.page.lists())
    return w.page.lists()[0]


def fill(w, *tracks, ready=True):
    for t in tracks:
        w.app.store.add_track(t)
        if ready:
            w.app.service.download(t)
    w.app.library_changed.emit()


def library(w):
    w.open(Route("library"))
    return w.page.table


def said(w):
    return w.message.text()


def choose(menu, text):
    """Click a menu entry by its text, looking into submenus."""
    for action in menu.actions():
        if action.menu() and choose(action.menu(), text):
            return True
        if action.text().split("\t")[0] == text:
            action.trigger()
            return True
    return False


# --- organising ---------------------------------------------------------------------


def test_search_then_organise_a_playlist(app, window, monkeypatch):
    table = search(app, window)
    assert window.app.service.asked == "song"
    assert cells(table) == [
        ["First song", "Album", "", "", "3:21"],
        ["Second song", "", "", "", "1:02:05"],
    ]
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Road trip", True))
    table.selectAll()
    assert choose(table.menu(), "New playlist…")
    (p,) = window.app.store.playlists()
    assert (p.name, p.track_count) == ("Road trip", 2)
    assert playlists(window) == ["Road trip"]
    assert [c[3] for c in cells(table)] == ["0", "0"]  # they are in the library now

    window.open(Route("playlist", p.id))
    table = window.page.table
    table.selectRow(1)
    assert choose(table.menu(), "Move up")
    assert titles(table) == ["Second song", "First song"]
    assert [r.track.title for r in table.selected()] == ["Second song"]
    assert choose(table.menu(), "Remove from this playlist")
    assert titles(table) == ["First song"]
    assert len(window.app.store.tracks()) == 2


def test_deleting_a_playlist_leaves_its_page_and_can_be_undone(app, window):
    id = window.app.store.create_playlist("Mix")
    window.app.store.add_to_playlist(id, FOUND[0])
    window.open(Route("playlist", id))
    window.app.delete_playlist(id)
    assert playlists(window) == [] and window.action.isVisible()
    assert window.route.page == "home"
    window.action.click()
    assert window.app.store.playlists()[0].track_count == 1
    assert playlists(window) == ["Mix"] and not window.action.isVisible()


def test_undoing_a_library_removal_restores_the_song(app, window):
    id = window.app.store.create_playlist("Mix")
    window.app.store.add_to_playlist(id, FOUND[0])
    table = library(window)
    table.selectRow(0)
    table.remove_selected()
    assert titles(table) == []
    window.action.click()
    assert titles(table) == ["First song"]
    assert window.app.store.playlists()[0].track_count == 1


def test_finding_and_sorting_in_the_library(app, window):
    fill(window, *FOUND, THIRD, ready=False)
    window.app.store.vote(THIRD.id, True)
    table = library(window)
    window.page.sort.setCurrentText("Sort by highest score")
    assert titles(table) == ["Third song", "First song", "Second song"]
    window.page.find.setText("artist c")
    assert titles(table) == ["Second song"]
    window.page.find.setText("nothing like it")
    assert table.isHidden()


def test_a_search_in_a_playlist_cannot_reorder_it(app, window):
    id = window.app.store.create_playlist("Mix")
    for t in (*FOUND, THIRD):
        window.app.store.add_to_playlist(id, t)
    window.open(Route("playlist", id))
    window.page.find.setText("third")
    window.page.table.selectRow(0)
    window.page.table.move_selected(-1)
    window.page.find.setText("")
    assert titles(window.page.table) == ["First song", "Second song", "Third song"]


# --- pages --------------------------------------------------------------------------


def test_search_shows_sections_and_opens_an_album(app, window):
    songs = search(app, window)
    tiles = {t.tile.title: t.tile for t in window.page.findChildren(type_of_tile())}
    assert {"An album", "A video"} <= set(tiles)
    window.page._press("YouTube")
    app.processEvents()
    assert titles(window.page.lists()[0]) == ["A video"]
    tiles["An album"].open()
    wait_for(app, lambda: window.page.tracks)
    assert titles(window.page.table) == ["First song", "Second song", "Third song"]
    assert window.page.banner.facts.text().startswith("Artist A · 3 songs")
    window.back.click()
    assert window.route == Route("search", "song") and songs is not None
    assert window.search_box.text() == "song"
    window.forward.click()
    assert window.route.value == ALBUM and not window.forward.isEnabled()


def type_of_tile():
    from tunelink.ui.cards import TileButton

    return TileButton


def test_failed_search_explains_itself(app, window):
    window.app.service.error = RuntimeError("no internet")
    window.app.catalog.search = lambda q: []
    window.search_box.setText("song")
    window.search_box.returnPressed.emit()
    wait_for(app, lambda: "no internet" in texts(window.page))
    window.app.service.error = None
    button(window.page, "Try again").click()
    wait_for(app, lambda: window.page.lists())


def texts(page):
    from PySide6.QtWidgets import QLabel

    QApplication.processEvents()  # what was just added is shown by an event
    return "\n".join(x.text() for x in page.findChildren(QLabel) if x.isVisible())


def button(page, text):
    from PySide6.QtWidgets import QPushButton

    return next(b for b in page.findChildren(QPushButton) if b.text() == text and b.isVisible())


def test_leaving_a_page_while_it_loads(app, window):
    """The answer arrives when the page is long gone."""
    for n in range(40):
        window.open(Route("search", f"song {n}"))
    window.app.tasks.wait()
    for _ in range(5):
        app.processEvents()
    assert len(window._pages) < 25 and window.page.query == "song 39"


def test_themes_apply_and_are_kept(app, window):
    from tunelink.ui.theme import look

    window.open(Route("settings"))
    ember = next(b for b in window.page.themes.buttons() if b.choice == "ember")
    ember.click()
    assert look.theme.id == "ember" and window.app.store.setting("theme") == "ember"
    assert "#FF9A62" in app.styleSheet()
    look.choose("no such theme")
    assert look.choice == "system"


def test_settings_has_tabs(app, window):
    window.open(Route("settings"))
    page = window.page
    assert page.tab == "playback" and page.fetch.isVisible() and not page.window_way.isVisible()
    page._tabs["account"][1].click()
    assert page.window_way.isVisible() and not page.fetch.isVisible()
    window.open(Route("home"))
    window.open(Route("settings"))
    assert window.page is page and page.tab == "account"  # as it was left
    window.app.open("settings", "podcasts")
    assert page.tab == "podcasts" and page.keep_days.isVisible()
    window.app.open("settings", "no such tab")
    assert page.tab == "podcasts"
    assert [b.isChecked() for _, b in page._tabs.values()].count(True) == 1


# --- account ------------------------------------------------------------------------


def test_signing_in_with_the_window(app, window):
    account = window.app.account
    window.open(Route("settings", "account"))
    page = window.page
    page.window_way.click()
    app.processEvents()
    assert page.cancel.isVisible() and not page.window_way.isVisible()
    assert "window that opens" in page.problem.text()

    account.error = AccountError("Google didn't allow it.")
    account.window_closed.set()
    wait_for(app, lambda: "didn't allow" in page.problem.text())
    account.error = KeyError("secret")
    page.window_way.click()
    wait_for(app, lambda: "didn't work" in page.problem.text())
    assert "secret" not in texts(window)
    account.error = SignInCancelled()  # they closed the window, and know that
    page.window_way.click()
    wait_for(app, lambda: page.window_way.isVisible())
    assert not page.problem.text()

    account.error = None
    page.window_way.click()
    wait_for(app, lambda: "Signed in as Somebody" in texts(page))


def test_a_sign_in_can_be_cancelled_at_once(app, window):
    account = window.app.account
    window.open(Route("settings", "account"))
    page = window.page
    page.window_way.click()
    page.cancel.click()
    app.processEvents()
    assert account.cancelled and page.window_way.isVisible() and not page.cancel.isVisible()
    account.error = AccountError("too late")
    account.window_closed.set()
    window.app.tasks.wait()
    app.processEvents()
    assert "too late" not in texts(page)


def test_a_slow_check_ends_with_a_message(app, window, monkeypatch):
    from tunelink.ui import settings

    monkeypatch.setattr(settings, "_CHECK_SECONDS", 0)
    hold, account = threading.Event(), window.app.account
    account.sign_in_window = lambda checking: (checking(), hold.wait(10))
    window.open(Route("settings", "account"))
    page = window.page
    page.window_way.click()
    wait_for(app, lambda: "too long" in page.problem.text())
    app.processEvents()
    assert account.cancelled and page.window_way.isVisible()
    hold.set()


def test_settings_say_why_a_sign_in_ended(app, window):
    account = window.app.account
    account.state, account.name, account.is_bound = "signed_in", "Somebody", True
    account.history = [(0, "Signed in")]
    window.open(Route("settings", "account"))
    assert "ends often" in texts(window.page) and "What happened" not in texts(window.page)
    account.state, account.is_bound = "expired", False
    account.history = [(0, "Signed in"), (7200, "Ended: YouTube refused it")]
    window.page._show_account()
    assert "YouTube refused it" in texts(window.page)
    assert "ends often" not in texts(window.page)


def test_account_pages_keep_music_and_youtube_apart(app, window):
    window.open(Route("account", Source.YOUTUBE_MUSIC))
    assert "Sign in to see" in texts(window.page)
    window.app.account.state = "signed_in"
    window.open(Route("account", Source.YOUTUBE))
    wait_for(app, lambda: "Your mixes" in texts(window.page))
    window.back.click()
    wait_for(app, lambda: "Your mixes" in texts(window.page))
    window.forward.click()
    app.processEvents()
    asked = window.app.account.asked
    assert [s for s, _ in asked[:2]] == [Source.YOUTUBE, Source.YOUTUBE_MUSIC]
    assert not any(refresh for _, refresh in asked)
    mix = next(t for t in window.page.findChildren(type_of_tile()) if t.tile.title == "My mix")
    mix.click()
    wait_for(app, lambda: window.page.tracks)
    assert window.route.page == "mine" and titles(window.page.table) == ["Third song"]


def test_saved_account_pages_stay_when_youtube_fails_or_the_sign_in_ends(app, window):
    account = window.app.account
    account.state, account.name = "signed_in", "Somebody"
    account.kept[Source.YOUTUBE] = Saved([Shelf("Your mixes", (MIX,))], 0)
    account.error = AccountError("Can't reach YouTube.")
    window.open(Route("account", Source.YOUTUBE))
    page = window.page
    assert "Your mixes" in texts(page) and "Updated 1 January" in texts(page)
    wait_for(app, lambda: "Can't reach YouTube." in texts(page))
    assert "Your mixes" in texts(page) and not page.sign_in.isVisible()

    account.state, asked = "expired", len(account.asked)
    window.open(Route("home"))
    window.back.click()
    assert "sign-in has ended" in texts(page) and "Your mixes" in texts(page)
    assert len(account.asked) == asked  # an ended sign-in isn't used by itself
    account.error, account.state = None, "signed_in"
    button(page, "Refresh").click()
    wait_for(app, lambda: "Listen again" in texts(page))
    assert account.asked[-1] == (Source.YOUTUBE, True) and "Updated today" in texts(page)

    window.open(Route("mine", MIX))
    wait_for(app, lambda: window.page.tracks)
    account.error = AccountError("Can't reach YouTube.")
    window.page.again.click()
    wait_for(app, lambda: "Can't reach YouTube." in texts(window.page))
    assert titles(window.page.table) == ["Third song"] and account.asked[-1] == (MIX, True)

    window.app.account.sign_out()
    account.kept.clear()
    window.open(Route("account", Source.YOUTUBE))
    assert "Sign in to see" in texts(window.page) and "Your mixes" not in texts(window.page)


def test_nothing_uses_the_sign_in_until_its_page_is_opened(app, window):
    window.app.account.state = "signed_in"
    for page in ("home", "library", "settings", "devices", "search"):
        window.open(Route(page))
    app.processEvents()
    assert window.app.account.asked == []


def test_a_private_list_is_gone_after_signing_out(app, window):
    account = window.app.account
    account.state = "signed_in"
    window.open(Route("mine", MIX))
    wait_for(app, lambda: window.page.tracks)
    window.open(Route("settings"))
    account.sign_out()
    account.kept.clear()
    account.error = AccountError("You are not signed in to YouTube.")
    window.back.click()
    wait_for(app, lambda: "You are not signed in" in texts(window.page))
    assert "Loading" not in texts(window.page)
    assert not window.page.tracks and window.page.table is None


@pytest.mark.parametrize("fails", [False, True])
def test_a_private_list_that_arrives_after_signing_out_is_not_shown(app, window, fails):
    account = window.app.account
    account.state, account.name = "signed_in", "Somebody"
    if fails:
        account.open(MIX)  # a saved copy, on screen while YouTube is asked
    asking, answer = threading.Event(), threading.Event()

    def slow(card, refresh=False):
        if account.state == "signed_out":
            raise AccountError("You are not signed in to YouTube.")
        asking.set()
        answer.wait(5)
        if fails:
            raise AccountError("Can't reach YouTube.")
        return Page(card.title, "", None, (THIRD,))

    account.open = slow
    window.open(Route("mine", MIX))
    assert asking.wait(5)
    window.open(Route("settings"))
    account.sign_out()
    account.kept.clear()
    window.back.click()
    answer.set()
    wait_for(app, lambda: "You are not signed in" in texts(window.page))
    assert not window.page.tracks and window.page.table is None


def test_when_a_page_was_updated():
    now = datetime(2026, 12, 29, 0, 10)
    for then, text in (
        (datetime(2026, 12, 29, 0, 5), "Updated today at 00:05"),
        (datetime(2026, 12, 28, 14, 5), "Updated yesterday at 14:05"),
        (datetime(2026, 12, 7, 14, 5), "Updated 7 December"),
    ):
        assert updated_text(then.timestamp(), now) == text


# --- downloading and playing --------------------------------------------------------


def test_download_updates_the_row(app, window):
    table = search(app, window)
    table.selectRow(0)
    assert choose(table.menu(), "Download")
    wait_for(app, lambda: cells(table)[0][2] == "Yes")
    assert [t.title for t in window.app.store.tracks()] == ["First song"]


@pytest.fixture
def at_once(monkeypatch):
    monkeypatch.setattr(downloads_module, "REST_MS", (1, 1))


def song_list(app, w, card=ALBUM):
    w.app.open("card", card)
    wait_for(app, lambda: w.page.tracks)
    button(w.page, "Download all songs").click()
    wait_for(app, lambda: w.page.found)
    return w.page


def line(w):
    return w.page.findChild(BatchLine)


def test_downloading_an_album_after_removing_a_song(app, window, at_once):
    page = song_list(app, window)
    assert page.get.text() == "Download 3 songs" and not window.app.store.tracks()
    page.table.clicked.emit(page.table.model().index(1, Column.MORE))  # its cross
    assert titles(page.table) == ["First song", "Third song"]
    page.table.selectRow(0)
    page.table.remove_selected()
    window.action.click()
    assert titles(page.table) == ["First song", "Third song"]
    assert page.get.text() == "Download 2 songs"
    page.get.click()
    assert window.route.page == "card" and line(window).text.text() == "Downloading song 1 of 2"
    wait_for(app, lambda: window.app.downloads.batch.ended)
    assert line(window).text.text() == "2 of 2 songs downloaded."
    assert [t.title for t in window.app.store.tracks()] == ["First song", "Third song"]
    line(window).button.click()
    assert line(window).isHidden()
    page = song_list(app, window)
    assert titles(page.table) == ["Second song"] and "2 songs are on this PC" in page.facts.text()


def test_one_song_that_fails_does_not_stop_the_others(app, window, at_once):
    window.app.service.broken = {FOUND[0].id}
    messages = []
    window.app.said.connect(lambda text, _: messages.append(text))
    song_list(app, window).get.click()
    wait_for(app, lambda: window.app.downloads.batch.ended)
    assert line(window).text.text() == ("2 of 3 songs downloaded. These didn't work: “First song”.")
    assert messages == ["Downloading 3 songs, one after the other"]


def test_the_queue_stops_when_youtube_refuses(app, window, at_once):
    window.app.service.error = YtDlpError("Too many. Try again in an hour.", refused=True)
    window.app.download_in_turn([other(n) for n in range(4)])
    wait_for(app, lambda: window.app.downloads.batch.ended)
    batch = window.app.downloads.batch
    assert (
        batch.ended.startswith("Stopped. Too many. Try again in an hour. 0 of 4")
        and len(batch.failed) == 1
    )
    window.app.service.error = RuntimeError("broken")
    window.app.download_in_turn([other(n) for n in range(9)])
    wait_for(app, lambda: window.app.downloads.batch.ended)
    assert len(window.app.downloads.batch.failed) == 5


def test_a_song_that_needs_a_sign_in_offers_it(app, window):
    text = "YouTube asks for a sign-in. You can sign in under Settings."
    window.app.service.error = YtDlpError(text, refused=True, sign_in=True)
    window.app.play_all([other(n) for n in range(3)], 0, Origin("x"))
    wait_for(app, lambda: window.action.isVisible())
    shown = f"Couldn't get “{other(0).title}”: {text}"
    assert (window.action.text(), window.message.text()) == ("Sign in", shown)
    assert window.app.player.track == other(0) and not window.app.player.loading
    window.action.click()
    assert window.route.page == "settings" and window.page.tab == "account"


def test_the_player_stops_asking_when_youtube_refuses(app, window):
    window.app.play_all([other(n) for n in range(4)], 0, Origin("x"))
    wait_for(app, lambda: not window.app.player.loading)
    window.app.service.error = YtDlpError("Too many.", refused=True)
    messages = []
    window.app.said.connect(lambda text, _: messages.append(text))
    window.app.player._on_status(END)
    wait_for(app, lambda: messages)
    assert messages == [f"Couldn't get “{other(1).title}”: Too many."]
    assert window.app.player.track == other(1) and not window.app.player.loading


def test_every_download_waits_for_the_one_before(app, window, at_once, monkeypatch):
    running, most, real = [], [], window.app.service.download

    def download(track, report=None, cancel=None):
        running.append(track.id)
        most.append(len(running))
        time.sleep(0.02)
        try:
            return real(track, report, cancel)
        finally:
            running.remove(track.id)

    monkeypatch.setattr(window.app.service, "download", download)
    window.app.download_in_turn([other(n) for n in range(3)])
    window.app.download([other(8)])  # picked by hand, so it goes before the rest of the list
    window.app.download([other(9)])
    assert {other(8).id, other(9).id} < {t.id for t in window.app.store.tracks()}
    wait_for(app, lambda: window.app.downloads.batch.ended)
    asked = [other(n).id for n in (0, 9, 8, 1, 2)]
    assert (window.app.service.saved, set(most)) == (asked, {1})


def test_a_few_picked_songs_rest_too_and_leave_no_line(app, window):
    downloads = window.app.downloads
    window.app.download([other(1)])
    wait_for(app, lambda: window.app.media.find(other(1).id) and not downloads.batch)
    window.app.download([other(2)])
    app.processEvents()
    assert downloads.is_waiting(other(2).id) and downloads._rest.isActive()


def test_the_queue_pauses_while_the_account_rests(app, window, at_once, monkeypatch):
    monkeypatch.setattr(downloads_module, "LOOK_MS", 1)
    service, downloads = window.app.service, window.app.downloads
    messages = []
    window.app.said.connect(lambda text, _: messages.append(text))
    service.error = Resting("Used up.", 1800)
    window.app.download_in_turn([other(n) for n in range(3)])
    wait_for(app, lambda: downloads.batch.paused_until)
    at = time.strftime("%H:%M", time.localtime(downloads.batch.paused_until))
    assert messages[-1] == str(downloads.batch) and f"by itself at {at}" in messages[-1]
    assert messages[-1].startswith("0 of 3 songs downloaded.")
    assert downloads.is_waiting(other(0).id) and downloads.batch.failed == ()
    service.error = None
    window.app.play_all([other(0)], 0, Origin("x"))  # playing doesn't wait
    wait_for(app, lambda: window.app.player.played == [other(0).id])
    assert downloads.batch.paused_until and len(service.saved) == 1
    downloads.batch = replace(downloads.batch, paused_until=time.time() - 1)
    wait_for(app, lambda: downloads.batch.ended)
    assert downloads.batch.ended == "3 of 3 songs downloaded."

    service.error = Resting("Used up.", 1800)
    window.app.download_in_turn([other(5), other(6)])
    wait_for(app, lambda: downloads.batch.paused_until)
    service.error = None
    service.fetcher.most += 10  # the person allows more
    wait_for(app, lambda: downloads.batch.ended)
    assert downloads.batch.ended == "2 of 2 songs downloaded."


def test_signed_out_a_long_list_offers_the_sign_in_once(app, window, at_once):
    offers = []
    window.app.offered.connect(lambda *a: offers.append(a[:2]))
    text = "YouTube asks for a sign-in. You can sign in under Settings."
    window.app.service.error = YtDlpError(text, refused=True, sign_in=True)
    page = song_list(app, window)
    page.get.click()
    wait_for(app, lambda: offers)
    app.processEvents()
    assert len(offers) == len(window.app.service.saved) == 1 and offers[0][1] == "Sign in"
    assert text in offers[0][0] and line(window).sign_in.isVisible()
    line(window).sign_in.click()
    assert window.route.page == "settings" and window.page.tab == "account"


def test_the_list_says_when_the_account_may_be_used(app, window):
    assert "your account" not in song_list(app, window).facts.text()
    window.app.account.state = "signed_in"
    window.page.refresh()
    assert "at most 20 songs an hour" in window.page.facts.text()
    window.app.service.fetcher.uses_account = False
    window.page.refresh()
    assert "your account" not in window.page.facts.text()


def test_the_choices_about_account_and_pictures_are_kept(app, window):
    window.app.account.state = "signed_in"
    window.open(Route("settings"))
    page = window.page
    assert page.for_songs.isChecked() and page.space.currentText() == "1 GB"
    page.for_songs.click()
    page.space.setCurrentIndex(page.space.findText("No limit"))
    assert window.app.service.fetcher.uses_account is False
    assert window.app.store.setting("account_downloads") is False
    assert window.app.store.setting("picture_bytes") == 0
    assert window.app.art._disk.maximumCacheSize() > 10**15


def test_how_many_played_songs_stay(app, window):
    window.open(Route("settings"))
    page, played = window.page, window.app.played
    assert page.kept.value() == played.keep == 15
    page.kept.setValue(38)  # a click can land between two steps
    assert page.kept.value() == played.keep == window.app.store.setting("played_songs") == 40
    page.kept.setSliderDown(True)
    page.kept.setValue(5)
    assert "last 5 played" in page.kept_text.text() and played.keep == 40  # nothing goes yet
    page.kept.setSliderDown(False)
    assert played.keep == window.app.store.setting("played_songs") == 5


def test_the_slider_for_songs_with_the_account(app, window):
    window.app.account.state = "signed_in"
    window.open(Route("settings"))
    page = window.page
    assert page.most.value() == 30 and "30 songs an hour" in page.most_text.text()
    low = page.most_risk.text()
    page.most.setValue(97)  # a click can land between two steps
    assert page.most.value() == window.app.service.fetcher.most == 100
    assert window.app.store.setting("account_songs_an_hour") == 100
    assert "highest risk" in page.most_risk.text() != low
    page.for_songs.click()
    assert not page.most.isEnabled()


def test_download_all_of_a_playlist_waits_in_the_queue(app, window, monkeypatch):
    asked = []
    monkeypatch.setattr(window.app, "download_in_turn", asked.append)
    window.app.open("card", Card(Kind.PLAYLIST, "PLabcdefghij_1", "Road songs"))
    page = window.page
    wait_for(app, lambda: page.tracks)
    assert page.get_all.isEnabled()
    page.get_all.click()
    assert asked == [page.tracks]


def test_a_song_that_is_played_does_not_wait_in_the_queue(app, window):
    downloads = window.app.downloads
    window.app.download([other(n) for n in range(5)])  # rests for seconds after the first
    wait_for(app, lambda: downloads.batch.done == 1)
    assert downloads.is_waiting(other(4).id)
    window.app.play_all([other(4)], 0, Origin("x"))
    wait_for(app, lambda: window.app.player.played == [other(4).id])
    window.app.save(other(4))
    wait_for(app, lambda: window.app.media.find(other(4).id))
    assert (downloads.batch.total, downloads.batch.done) == (4, 1)
    downloads.cancel(other(3).id)
    downloads.stop_all()
    assert downloads.batch.ended == "Stopped. 1 of 3 songs downloaded."
    assert len(window.app.store.tracks()) == 2  # those that never had their turn stay out


def test_songs_that_cannot_be_listed(app, window):
    def fail(card):
        raise RuntimeError("no internet")

    song_list(app, window)
    good, window.app.catalog.open = window.app.catalog.open, fail
    page = window.page
    page.load()
    wait_for(app, lambda: "no internet" in texts(page))
    assert not page.get.isEnabled()
    window.app.catalog.open = good
    button(page, "Try again").click()
    wait_for(app, lambda: page.found)
    assert len(page.table.rows) == 3


def test_playing_a_found_song_does_not_save_it(app, window):
    table = search(app, window)
    table.play_row(1)
    player = window.app.player
    assert player.loading and window.player_bar.title.text() == "Second song"
    assert not window.player_bar.play.isEnabled()
    wait_for(app, lambda: not player.loading)
    assert player.played == [FOUND[1].id]
    assert window.app.store.setting("recent") == [FOUND[1].id]
    assert not window.app.store.tracks() and not window.app.store.files()
    assert "Press Save" in said(window)
    window.open(Route("home"))
    assert "Second song" in [b.tile.title for b in window.page.findChildren(TileButton)]

    save = window.player_bar.save
    assert save.isVisible() and save.text() == "Save"
    save.click()
    wait_for(app, lambda: "Saved “Second song”" in said(window))
    assert window.app.media.find(FOUND[1].id) and window.app.store.tracks() == [FOUND[1]]
    assert not save.isVisible()


def test_liking_a_song_that_plays_saves_it(app, window):
    window.app.play_all([FOUND[0]], 0, Origin("x"))
    wait_for(app, lambda: window.app.player.played)
    window.player_bar.like.click()
    wait_for(app, lambda: window.app.media.find(FOUND[0].id))
    window.app.vote([THIRD], True)  # not here, so it only joins the library
    window.app.add_to_library([FOUND[1]])
    app.processEvents()
    assert not window.app.downloads.is_running(THIRD.id)
    assert not window.app.downloads.is_running(FOUND[1].id)


def test_skipping_quickly_fetches_only_where_it_stops(app, window):
    window.app.play_all([other(n) for n in range(6)], 0, Origin("x"))
    for _ in range(4):
        window.app.player.next()
    wait_for(app, lambda: window.app.player.played == [other(4).id])
    assert set(window.app.service.fetched) <= {other(0).id, other(4).id}


def test_a_failed_download_stays_in_the_bar_and_can_be_tried_again(app, window):
    window.app.service.error = RuntimeError("no internet")
    window.app.play_all(FOUND, 0, Origin("Test"))
    wait_for(app, lambda: "no internet" in said(window))
    assert window.player_bar.play.isEnabled()
    window.app.service.error = None
    window.player_bar.play.click()
    wait_for(app, lambda: window.app.player.played)


def other(n):
    return Track(f"yt:{n:011}", f"Other {n}", ("Somebody",))


def test_the_queue_goes_on_after_a_song_that_cannot_be_downloaded(app, window):
    window.app.service.broken = {FOUND[1].id}
    fill(window, FOUND[0])
    player = window.app.player
    window.app.play_all([FOUND[0], FOUND[1], THIRD], 0, Origin("Test"))
    player._on_status(END)
    wait_for(app, lambda: player.played == [FOUND[0].id, THIRD.id])
    assert "the video was removed" in said(window)
    player.previous()  # not to the song that never played
    assert player.track == FOUND[0]

    window.app.play_all([FOUND[0], FOUND[1], THIRD], 1, Origin("Test"))  # chosen, so it stays
    wait_for(app, lambda: not player.loading)
    app.processEvents()
    assert player.track == FOUND[1] and len(player.played) == 3


def test_repeating_one_song_does_not_stop_the_queue_from_passing_a_broken_one(app, window):
    window.app.service.broken = {FOUND[1].id}
    fill(window, FOUND[0])
    player = window.app.player
    window.app.play_all([FOUND[0], FOUND[1], THIRD], 0, Origin("Test"))
    player.repeat = Repeat.ONE
    player.next()
    wait_for(app, lambda: player.played[-1:] == [THIRD.id])


def test_the_queue_stops_after_a_few_failures_in_a_row(app, window):
    fill(window, FOUND[0])
    window.app.service.error = RuntimeError("no internet")
    player, others = window.app.player, [other(n) for n in range(8)]
    asked = []
    player.wanted.connect(lambda t: asked.append(t.id))
    window.app.play_all([FOUND[0], *others], 0, Origin("Test"))
    player._on_status(END)
    wait_for(app, lambda: "no internet" in said(window) and "3 songs" in said(window))
    app.processEvents()
    assert asked == [t.id for t in others[:3]] and player.track == others[2]
    assert window.player_bar.play.isEnabled()
    window.app.service.error = None
    player.next()
    wait_for(app, lambda: player.played[-1:] == [others[3].id])


def test_shuffle_goes_on_after_a_broken_song_without_drawing_it_again(app, window):
    songs = [other(n) for n in range(3)]
    window.app.service.broken = {songs[0].id, songs[1].id}
    player = window.app.player
    for _ in range(6):
        player.shuffle(Origin("Test", songs=lambda: songs, online=True))
        wait_for(app, lambda: player.played)
        assert player.played == [songs[2].id] and player.shuffling
        player.played.clear()

    window.app.service.broken = {t.id for t in songs[:2]}
    player.shuffle(Origin("Test", songs=lambda: songs[:2], online=True))
    wait_for(app, lambda: not player.loading)
    assert "the video was removed" in said(window)


def play_library(w, n=0):
    library(w).play_row(n)
    return w.app.player


def test_queue_order_next_previous_and_repeat(app, window):
    fill(window, *FOUND, THIRD)
    player = play_library(window)
    player.add_last([THIRD])
    player.next()
    assert player.track == THIRD  # what was added by hand goes first
    player.next()
    assert player.track == FOUND[1]  # then the list goes on where it was
    player.previous()
    player.previous()
    assert player.track == FOUND[0]
    player.next()
    player._on_status(END)
    assert player.track == THIRD
    player._on_status(END)
    assert player.track == THIRD  # the end
    player.cycle_repeat()
    assert player.repeat is Repeat.ALL
    player._on_status(END)
    assert player.track == FOUND[0]
    player.cycle_repeat()
    player._on_status(END)
    assert player.track == FOUND[0]
    player.next()  # a person's own press moves on, also while repeating one
    assert player.track == FOUND[1]


def test_the_queue_can_skip_songs_that_are_not_here(app, window):
    fill(window, FOUND[0], THIRD)
    fill(window, FOUND[1], ready=False)
    window.open(Route("settings"))
    window.page.fetch.click()
    assert window.app.store.setting("fetch") is False
    player = play_library(window)
    player._on_status(END)
    assert player.track == THIRD


def test_the_queue_panel(app, window):
    fill(window, *FOUND, THIRD)
    player = play_library(window)
    window.player_bar.queue.click()
    player.add_next([THIRD])
    app.processEvents()
    text = [b.track.title for b in songs_in(window.queue)]
    assert text == ["First song", "Third song", "Second song", "Third song"]
    player.remove_extra(0)
    app.processEvents()
    songs_in(window.queue)[-1].click()
    assert player.track == THIRD
    app.processEvents()


def songs_in(widget):
    from tunelink.ui.playerbar import SongButton

    return [b for b in widget.findChildren(SongButton) if b.isVisibleTo(widget)]


def test_like_and_dislike(app, window):
    fill(window, *FOUND)
    table, bar = library(window), window.player_bar
    assert [c[3] for c in cells(table)] == ["0", "0"]
    table.selectAll()
    assert choose(table.menu(), "Like")
    assert [c[3] for c in cells(table)] == ["10", "10"]
    table.click_score(table.rows[1], 0.1)
    table.click_score(table.rows[1], 0.5)  # the number itself does nothing
    assert [c[3] for c in cells(table)] == ["10", "20"]
    assert not bar.like.isEnabled() and not bar.dislike.isEnabled()
    table.play_row(0)
    bar.dislike.click()
    bar.dislike.click()
    assert bar.score.text() == "−10" and [c[3] for c in cells(table)] == ["-10", "20"]
    window.app.store.remove_track(FOUND[0].id)
    bar.dislike.click()
    assert "Only songs in your library" in said(window)
    bar.like.click()  # liking keeps the song
    assert FOUND[0] in window.app.store.tracks() and bar.score.text() == "0"


def test_smart_shuffle_plays_on_until_a_song_is_chosen(app, window):
    fill(window, *FOUND, ready=False)
    library(window)
    player, press = window.app.player, window.page.shuffle.click
    press()
    assert not player.played and "Nothing to shuffle" in said(window)
    fill(window, *FOUND)
    press()
    assert window.player_bar.shuffle.isChecked()
    window.open(Route("home"))  # it carries on from where it was started
    for _ in range(3):
        player._on_status(END)
    played = player.played
    assert len(played) == 4 and all(a != b for a, b in zip(played, played[1:], strict=False))
    for _ in range(20):
        window.app.store.vote(FOUND[1].id, like=False)
    player.played.clear()
    for _ in range(3):
        player._on_status(END)
    assert set(player.played) == {FOUND[0].id}
    library(window).play_row(1)
    assert not player.shuffling and not window.player_bar.shuffle.isChecked()


def test_an_excluded_playlist_stays_out_of_what_is_picked_from_the_library(app, window, youtube):
    fill(window, *FOUND, THIRD)
    store, player = window.app.store, window.app.player
    memes, songs = store.create_playlist("Memes"), store.create_playlist("Songs")
    for track in FOUND:
        store.add_to_playlist(memes, track)
    store.add_to_playlist(songs, FOUND[0])  # it is in a normal playlist too
    window.open(Route("playlist", memes))
    window.page.exclude.click()
    assert store.mix_tracks() == [THIRD] and window.page.exclude.isChecked()

    def drawn():
        player.played.clear()
        window.page.shuffle.click()
        for _ in range(8):
            player._on_status(END)
        return set(player.played)

    assert drawn() == {t.id for t in FOUND}  # opened by hand
    library(window)
    assert drawn() == {THIRD.id} and len(window.page.table.rows) == 3
    window.open(Route("playlist", songs))
    assert drawn() == {FOUND[0].id}
    player.stop()
    youtube.play(NEW)
    player._fill()
    assert player.filling and player.track == THIRD
    player.stop_waiting()

    assert choose(window.app.playlist_menu(memes, window), "Exclude from library shuffle")
    library(window)
    assert not store.excluded_ids() and FOUND[0].id in drawn()


def test_shuffle_says_when_only_excluded_songs_are_there(app, window):
    fill(window, *FOUND)
    id = window.app.store.create_playlist("Memes")
    for track in FOUND:
        window.app.store.add_to_playlist(id, track)
    window.app.exclude_playlist(id, True)
    library(window)
    window.page.shuffle.click()
    assert "excluded playlist" in said(window)


def test_shuffle_does_not_repeat_a_song_you_just_chose(app, window):
    fill(window, *FOUND)
    table = library(window)
    for _ in range(12):
        table.play_row(0)
        window.page.shuffle.click()
        assert window.app.player.track == FOUND[1]


def test_shuffle_from_the_bar_keeps_the_song_that_plays(app, window):
    fill(window, *FOUND)
    player = play_library(window)
    window.player_bar.shuffle.click()
    assert player.track == FOUND[0] and player.shuffling
    player.next()
    assert player.track == FOUND[1]
    window.player_bar.shuffle.click()
    assert not player.shuffling


def test_a_mix_from_youtube_can_be_shuffled_before_it_is_downloaded(app, window):
    window.open(Route("card", ALBUM))
    wait_for(app, lambda: window.page.tracks)
    window.page.shuffle.click()
    wait_for(app, lambda: window.app.player.played)


def listen(player, monkeypatch, ms, length=200_000):
    """As if the song had played for so long."""
    monkeypatch.setattr(player._media_player, "duration", lambda: length)
    player._on_position(ms)


def test_the_next_song_is_got_ready_early(app, window, monkeypatch):
    songs, player, service = [other(n) for n in range(4)], window.app.player, window.app.service
    window.app.play_all(songs, 0, Origin("x"))
    wait_for(app, lambda: player.played)
    listen(player, monkeypatch, 19_000)
    app.processEvents()
    assert service.fetched == [songs[0].id]
    listen(player, monkeypatch, 21_000)
    wait_for(app, lambda: player.is_ready(songs[1]))
    window.app.player.add_next([songs[3]])  # now another one follows
    listen(player, monkeypatch, 22_000)
    wait_for(app, lambda: player.is_ready(songs[3]))
    listen(player, monkeypatch, 23_000)
    assert service.fetched == [songs[0].id, songs[1].id, songs[3].id]
    player._on_status(END)
    assert player.track == songs[3] and not player.loading


def test_a_short_song_gets_the_next_one_ready_halfway(app, window, monkeypatch):
    songs, player = [other(n) for n in range(2)], window.app.player
    window.app.play_all(songs, 0, Origin("x"))
    wait_for(app, lambda: player.played)
    listen(player, monkeypatch, 9_000, 20_000)
    assert not player._asked_ahead
    listen(player, monkeypatch, 11_000, 20_000)
    assert player._asked_ahead == songs[1].id


def test_shuffle_draws_and_gets_the_next_song_ready(app, window, monkeypatch):
    songs, player, service = [other(n) for n in range(9)], window.app.player, window.app.service
    player.shuffle(Origin("x", songs=lambda: songs, online=True))
    wait_for(app, lambda: player.played)
    listen(player, monkeypatch, 21_000)
    wait_for(app, lambda: len(service.fetched) == 2 and player.is_ready(player._drawn))
    drawn = player._drawn
    assert drawn != player.track
    player.add_last([])  # changes nothing
    listen(player, monkeypatch, 22_000)
    player._on_status(END)
    assert player.track == drawn and not player.loading and player.shuffling
    assert len(service.fetched) == 2 and player._drawn is None


def test_a_drawn_song_that_has_left_is_not_played(app, window, monkeypatch):
    songs, player = [other(n) for n in range(9)], window.app.player
    player.shuffle(Origin("x", songs=lambda: songs, online=True))
    wait_for(app, lambda: player.played)
    listen(player, monkeypatch, 21_000)
    drawn = player._drawn
    songs.remove(drawn)
    player.next()
    assert player.track != drawn


class Youtube:
    """Songs come when a test lets them, and the player "plays" without sound."""

    def __init__(self, app, window, monkeypatch):
        self.app, self.player, self.service = app, window.app.player, window.app.service
        self.sounds, self.let, self.fails = False, {}, set()
        media, real = self.player._media_player, window.app.played._fetch
        monkeypatch.setattr(Player, "playing", property(lambda _: self.sounds))
        for name, on in (("play", True), ("pause", False), ("stop", False)):
            monkeypatch.setattr(media, name, lambda on=on: setattr(self, "sounds", on))
        source = media.setSource
        monkeypatch.setattr(
            media, "setSource", lambda url: (setattr(self, "sounds", False), source(url))
        )

        def fetch(track, folder, on_progress, cancel, on_wait):
            event = self.let.setdefault(track.id, threading.Event())
            while not event.wait(0.01):
                if cancel.is_set():
                    raise Cancelled
            if track.id in self.fails:
                raise YtDlpError("the video was removed")
            return real(track, folder, on_progress, cancel, on_wait)

        window.app.played._fetch = fetch

    def give(self, *tracks):
        for t in tracks:
            self.let.setdefault(t.id, threading.Event()).set()

    def play(self, songs, at=0, place="playlist:x"):
        self.player.play(songs, at, Origin("x", place, online=True))

    def until(self, track):
        wait_for(self.app, lambda: self.player.track == track and not self.player.loading)

    def end(self):
        self.sounds = False
        self.player._on_status(END)


@pytest.fixture
def youtube(app, window, monkeypatch):
    return Youtube(app, window, monkeypatch)


OLD, NEW = [other(n) for n in range(4)], [other(n) for n in range(10, 14)]


def started(youtube):
    """The first old song plays."""
    youtube.give(OLD[0])
    youtube.play(OLD)
    youtube.until(OLD[0])
    assert youtube.sounds and youtube.player.awaited is None
    return youtube.player


def test_what_plays_goes_on_until_the_picked_song_is_ready(app, window, youtube):
    player, bar = started(youtube), window.findChild(WaitingBar)
    assert not bar.isVisible()
    youtube.play(NEW, 1)
    for _ in range(20):
        app.processEvents()
    assert player.track == OLD[0] and youtube.sounds and not player.loading
    assert player.awaited == NEW[1] and "Other 11" in bar.text.text() and bar.isVisible()
    assert player.upcoming()[1][0][1] == OLD[1]  # still its queue
    youtube.give(NEW[1])
    youtube.until(NEW[1])
    assert youtube.sounds and player.awaited is None and not bar.isVisible()
    assert player.upcoming()[1] == [(2, NEW[2]), (3, NEW[3])]
    player.previous()
    assert player.track == OLD[0]


def test_waiting_can_be_cancelled(app, window, youtube):
    player = started(youtube)
    youtube.play(NEW)
    wait_for(app, lambda: window.app.played.find(NEW[0].id))
    window.findChild(WaitingBar).cancel.click()
    wait_for(app, lambda: not window.app.played.find(NEW[0].id))  # YouTube isn't asked further
    assert player.track == OLD[0] and youtube.sounds and player.awaited is None
    youtube.play(NEW)
    player.previous()  # the same
    assert player.track == OLD[0] and player.awaited is None
    youtube.give(OLD[1])
    youtube.end()
    youtube.until(OLD[1])


def test_a_pick_that_fails_leaves_the_song_alone(app, window, youtube):
    player = started(youtube)
    youtube.fails = {NEW[0].id}
    youtube.play(NEW)
    youtube.give(NEW[0])
    wait_for(app, lambda: "the video was removed" in said(window))
    assert player.track == OLD[0] and youtube.sounds and player.awaited is None
    assert player.upcoming()[1][0][1] == OLD[1]


def test_next_while_waiting_goes_on_from_the_coming_song(app, window, youtube):
    player = started(youtube)
    youtube.play(NEW)
    player.next()
    player.next()
    assert player.track == OLD[0] and player.awaited == NEW[2]
    youtube.give(NEW[2])
    youtube.until(NEW[2])
    player.previous()  # not to those that never played
    assert player.track == OLD[0]


def test_next_to_a_broken_song_tries_the_one_after_it(app, window, youtube):
    player = started(youtube)
    youtube.fails = {OLD[1].id}
    player.next()
    youtube.give(OLD[1], OLD[2])
    youtube.until(OLD[2])
    assert "the video was removed" in said(window)


def test_next_with_nothing_after_it_keeps_waiting(app, window, youtube):
    player = started(youtube)
    youtube.play(NEW[:1])
    player.next()
    assert player.awaited == NEW[0] and player.track == OLD[0] and "last song" in said(window)


def test_a_second_pick_replaces_the_first(app, window, youtube):
    player = started(youtube)
    youtube.play(NEW)
    youtube.play(NEW, 3)
    youtube.give(NEW[0], NEW[3])
    youtube.until(NEW[3])
    assert player.played == [OLD[0].id, NEW[3].id]


def test_a_song_that_is_here_plays_at_once_and_ends_the_waiting(app, window, youtube):
    fill(window, THIRD)
    player = started(youtube)
    youtube.play(NEW)
    youtube.play([THIRD])
    assert player.track == THIRD and player.awaited is None
    youtube.give(NEW[0])
    app.processEvents()
    assert player.track == THIRD


def test_paused_while_waiting_stays_silent(app, window, youtube):
    player = started(youtube)
    youtube.play(NEW)
    player.toggle()
    youtube.give(NEW[0])
    youtube.until(NEW[0])
    assert not youtube.sounds
    player.toggle()
    assert youtube.sounds


def test_a_song_that_ends_first_makes_room(app, window, youtube):
    player = started(youtube)
    youtube.play(NEW)
    youtube.end()
    assert player.loading and player.track == player.awaited == NEW[0]
    youtube.give(NEW[0])
    youtube.until(NEW[0])
    assert youtube.sounds


def test_what_is_queued_while_waiting_is_kept(app, window, youtube):
    player = started(youtube)
    player.add_last([OLD[3]])
    youtube.play(NEW)
    player.add_last([THIRD])
    player.add_next([FOUND[0]])
    player.remove_extra(1)  # Other 3
    assert player.upcoming()[0] == [FOUND[0], THIRD]
    youtube.give(NEW[0])
    youtube.until(NEW[0])
    assert player.upcoming()[0] == [FOUND[0], THIRD]


def test_a_song_picked_from_the_queue_leaves_it_only_when_it_plays(app, window, youtube):
    player = started(youtube)
    player.add_last([NEW[0]])
    player.play_extra(0)
    assert player.upcoming()[0] == [NEW[0]] and player.awaited == NEW[0]
    youtube.give(NEW[0])
    youtube.until(NEW[0])
    assert not player.upcoming()[0]


def test_a_saved_song_fills_the_first_wait(app, window, youtube):
    fill(window, THIRD)
    player, bar = window.app.player, window.findChild(WaitingBar)
    youtube.play(NEW)
    assert player.loading and player._fill_timer.isActive()
    player._fill()
    assert player.track == THIRD and youtube.sounds and player.filling and not player.loading
    assert player.awaited == NEW[0] and "A saved song plays until “Other 10”" in bar.text.text()
    assert player.upcoming()[1][0] == (0, NEW[0])
    player.toggle()  # not that one
    youtube.give(NEW[0])
    youtube.until(NEW[0])
    assert youtube.sounds and not player.filling and not player._history
    assert player.upcoming()[1][0] == (1, NEW[1])
    assert window.app.store.setting("recent") == [NEW[0].id] and player.played == [NEW[0].id]


def test_nothing_fills_a_short_wait_or_if_it_is_switched_off(app, window, youtube):
    player = window.app.player
    youtube.play(NEW)
    player._fill()  # there is no saved song
    assert player.loading
    fill(window, THIRD)
    window.app.played.find(NEW[0].id).update(held_until=time.monotonic() + 2)
    player._fill()
    assert player.loading
    window.app.played.find(NEW[0].id).update(held_until=None)
    window.open(Route("settings"))
    window.page.fills.click()
    player._fill()
    assert player.loading and window.app.store.setting("fill_waits") is False
    window.page.fills.click()
    player._fill()
    assert player.filling
    player.stop_waiting()
    assert player.track == THIRD and youtube.sounds and not player.filling
    assert not player.upcoming()[1]


def test_a_failed_pick_behind_a_filler_goes_on_with_its_list(app, window, youtube):
    fill(window, THIRD)
    player = window.app.player
    youtube.fails = {NEW[0].id}
    youtube.play(NEW)
    player._fill()
    youtube.give(NEW[0], NEW[1])
    wait_for(app, lambda: "the video was removed" in said(window))
    assert player.track == THIRD and youtube.sounds
    youtube.end()
    youtube.until(NEW[1])


def test_in_a_list_the_next_song_is_got_ready_at_once(app, window, youtube, monkeypatch):
    player = started(youtube)
    listen(player, monkeypatch, 100)
    wait_for(app, lambda: window.app.played.find(OLD[1].id))
    assert not window.app.played.find(OLD[2].id)  # one, not more
    youtube.give(OLD[1])
    wait_for(app, lambda: player.is_ready(OLD[1]))
    player.next()
    assert player.track == OLD[1] and youtube.sounds
    listen(player, monkeypatch, 100)
    wait_for(app, lambda: window.app.played.find(OLD[2].id))
    youtube.play(NEW)  # goes first
    wait_for(app, lambda: not window.app.played.find(OLD[2].id))
    listen(player, monkeypatch, 200)
    assert player._asked_ahead is None


def test_the_bar_shows_how_long_youtube_holds_a_song_back(app, window):
    go_on = threading.Event()
    real = window.app.played._fetch

    def held(track, folder, on_progress, cancel, on_wait):
        on_wait(12)
        go_on.wait(5)
        return real(track, folder, on_progress, cancel, on_wait)

    window.app.played._fetch = held
    window.app.play_all([other(1)], 0, Origin("x"))
    wait_for(app, lambda: "in 12 s" in window.findChild(WaitingBar).text.text())
    assert window.app.player.loading
    wait_for(app, lambda: "in 11 s" in window.findChild(WaitingBar).text.text())
    go_on.set()
    wait_for(app, lambda: not window.app.player.loading)
    assert window.player_bar.artist.text() == "Somebody"


# --- the window ---------------------------------------------------------------------


@pytest.mark.parametrize("width", [780, 1600])
def test_every_page_fits_the_window(app, window, width):
    fill(window, *FOUND, Track("yt:eeeeeeeeeee", "Long " * 60, ("Name " * 40,), "Album " * 40))
    window.resize(width, 560)
    app.processEvents()
    width = window.width()  # Windows makes it no wider than the screen
    window.player_bar.queue.click()
    play_library(window)
    pages = [Route(p) for p in ("home", "library", "settings", "devices", "playing", "search")]
    for route in (*pages, Route("search", "x"), Route("card", ALBUM), Route("songs-of", ALBUM)):
        window.open(route)
        app.processEvents()
        inside = window.page.widget() if hasattr(window.page, "widget") else window.page
        assert inside.width() <= window.stack.width(), route
        assert window.width() == width, route
        for tab in getattr(window.page, "_tabs", ()):
            window.page.show_tab(tab)
            app.processEvents()
            assert inside.width() <= window.stack.width(), tab


def test_a_large_library_opens_quickly(app, window):
    with window.app.store._tx():
        for n in range(3000):
            window.app.store.add_track(Track(f"yt:{n:011d}", f"Song {n}", ("Someone",)))
    timer = QElapsedTimer()
    timer.start()
    library(window)
    app.processEvents()
    window.grab()
    assert timer.elapsed() < 3000


def test_temp_songs_are_listed_and_downloaded(app, window):
    w = window
    played = w.app.played
    for track in w.app.service.search("song", Source.YOUTUBE_MUSIC)[:2]:
        played.get(track)
        wait_for(app, lambda id=track.id: played.find(id) and played.find(id).done)
    w.open(Route("temp"))
    app.processEvents()
    first, second = (r.track for r in w.page.table.rows)
    assert second.id != first.id and w.page.table.offers_download
    w.page.table._on_click(w.page.table.model().index(0, Column.STATUS))
    wait_for(app, lambda: w.app.media.find(first.id))
    wait_for(app, lambda: [r.track.id for r in w.page.table.rows] == [second.id])
