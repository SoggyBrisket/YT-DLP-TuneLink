import subprocess
import sys
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton, QSystemTrayIcon
from test_podcasts import make
from test_ui import app, window  # noqa: F401

from tunelink.core.model import Track
from tunelink.core.podcasts import Episode, Kind, Source, State
from tunelink.media import video
from tunelink.media.channels import FoundChannel, Playlist
from tunelink.media.fetch import Resting
from tunelink.media.podcasts import Settings
from tunelink.media.ytdlp import YtDlpError
from tunelink.ui import podcasts as ui_podcasts
from tunelink.ui.background import OneInstance
from tunelink.ui.controller import Route
from tunelink.ui.downloads import Batch
from tunelink.ui.podcast_desk import age_text, checked, day_text
from tunelink.ui.podcasts import OLDER, TO_WATCH, WATCHED

CHANNEL = FoundChannel("UC" + "a" * 22, "The Long Bench")
A, B, C, D = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "ddddddddddd"


def until(qt, condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        qt.processEvents()
        time.sleep(0.01)
    assert condition()


@pytest.fixture
def pods(window):  # noqa: F811
    engine = window.app.podcasts.engine
    engine.add_channel(CHANNEL)
    now = engine.store.now()
    for n, (id, state) in enumerate(
        ((A, State.HERE), (B, State.WANTED), (C, State.KNOWN), (D, State.STUCK))
    ):
        e = Episode(id, CHANNEL.id, f"Episode {id[0]}", now - n * 90_000_000, None, 3_600_000)
        engine.store.add(e)
        engine.store.change(id, state=state)
    engine._files.path(A).write_bytes(bytes(100))
    engine.store.change(A, size=100)
    return engine


@pytest.fixture
def page(app, window, pods):  # noqa: F811
    window.open(Route("podcasts"))
    return window.page


def choose(page, name):
    next(b for b in page.lists.buttons() if b.text() == name).click()


def test_each_episode_is_in_one_list_with_what_can_be_done(page):
    assert [(i, r.button.text(), r.status.text()) for i, r in page.rows.items()] == [
        (A, "Play", "New"),
        (B, "Stop", "Waiting"),
        (D, "Try again", "Didn't work"),
    ]
    choose(page, OLDER)
    assert [(i, r.button.text()) for i, r in page.rows.items()] == [(C, "Download")]
    page.rows[C].button.click()
    assert page.desk.engine.store.episode(C).state is State.WANTED


def test_the_sidebar_counts_what_there_is_to_watch(app, window, page):  # noqa: F811
    def count():
        places = window.places
        rows = (places.item(n) for n in range(places.count()))
        return next(r.data(Qt.ItemDataRole.UserRole + 2) for r in rows if r.text() == "Podcasts")

    window._refresh_places()
    assert count() == "1"
    page.desk.engine.set_watched(A, True)
    until(app, lambda: count() is None)


def test_watched_episodes_say_until_when_and_can_be_kept(app, page):  # noqa: F811
    engine = page.desk.engine
    page.desk.mark(engine.store.episode(A), True)
    until(app, lambda: A not in page.rows)
    choose(page, WATCHED)
    at = engine.goes_at(engine.store.episode(A))
    assert page.rows[A].status.text() == f"Until {day_text(at, engine.store.now())}"
    page.desk.set_keep(engine.store.episode(A), True)
    until(app, lambda: page.rows[A].status.text() == "Kept")


def test_deleting_can_be_undone(app, window, page):  # noqa: F811
    engine = page.desk.engine
    page.desk.delete([engine.store.episode(A)])
    assert A not in page.rows and engine.path(A)
    window._run_action()
    assert A in page.rows
    page.desk.delete([engine.store.episode(A)])
    page.desk._leaving[A].timeout.emit()
    assert engine.path(A) is None and engine.store.episode(A).state is State.KNOWN


def test_a_channel_can_be_found_added_and_removed(app, window, page, monkeypatch):  # noqa: F811
    other = FoundChannel("UC" + "b" * 22, "Kitchen Physics", None, "12 subscribers")
    monkeypatch.setattr(page.desk.engine, "find", lambda words: [other, CHANNEL])
    page.add.click()
    page.adding.field.setText("kitchen")
    page.adding.go.click()
    until(app, lambda: page.adding.found.count() == 2)
    page.adding._add(other)
    until(app, lambda: len(page.channels.things) == 2)
    assert not page.adding.isVisible()
    page._choose_channel(other.id)
    assert not page.rows and page.remove.isVisible()
    page.remove.click()
    until(app, lambda: len(page.channels.things) == 1)


def test_the_person_picks_what_counts_as_an_episode(app, window, page):  # noqa: F811
    engine = page.desk.engine
    show, clips = Playlist("PL" + "p" * 32, "The show"), Playlist("PL" + "c" * 32, "<b>Clips")
    engine.lists_of = lambda id: ([], [show, clips])
    engine.store.set_kind(CHANNEL.id, Kind.ALL)
    page.refresh()
    assert page.notices.count() == 1  # it was decided without the person
    page._choose_what(CHANNEL.id)
    what = page.what
    until(app, lambda: what.choice.isVisible())
    names = [what.choice.itemText(n) for n in range(what.choice.count())]
    assert names[0] == "Playlist: The show" and what.choice.currentText() == names[-1]
    what.choice.setCurrentIndex(0)
    what.use.click()
    channel = engine.store.channel(CHANNEL.id)
    assert (channel.kind, channel.chosen) == (Kind.PLAYLISTS, True)
    assert channel.sources == (Source(show.id, show.name),)
    until(app, lambda: what.text.text() == "Episodes: The show")
    assert not what.choice.isVisible() and page.notices.count() == 0
    what.open_it()
    until(app, lambda: what.choice.isVisible())
    assert what.choice.currentIndex() == 0
    what.choice.setCurrentIndex(2)
    assert what.words.isVisible() and not what.use.isEnabled()
    what.words.setText("episode, full")
    what.use.click()
    assert engine.store.channel(CHANNEL.id).words == "episode, full"
    page._remove_channel()
    window._run_action()
    assert engine.store.channel(CHANNEL.id).kind is Kind.WORDS


def test_a_removed_playlist_is_told_on_the_channel(app, page):  # noqa: F811
    engine = page.desk.engine
    engine.store.set_kind(CHANNEL.id, Kind.WORDS, words="PKA")
    engine.store.note_gone(CHANNEL.id, ["The show"])
    said = (
        "The Long Bench: “The show” is no longer on YouTube."
        " Now its videos with “PKA” in the title count as episodes."
    )
    for only in (None, CHANNEL.id):
        page.only = only
        page.refresh()
        assert page.notices.count() == 1
        card = page.notices.itemAt(0).widget()
        assert said in [w.text() for w in card.findChildren(QLabel)]
    next(b for b in card.findChildren(QPushButton) if b.text() == "That's fine").click()
    until(app, lambda: page.notices.count() == 0)


def test_a_long_list_has_a_way_to_the_rest_and_rough_dates(app, page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ui_podcasts, "MAX_ROWS", 2)
    store = page.desk.engine.store
    for n in range(4):
        at = store.now() - (n + 2) * 366 * 86_400_000
        store.add(Episode(f"old{n:08}", CHANNEL.id, f"O{n}", at, rough=True))
    choose(page, OLDER)
    assert len(page.rows) == 2
    page._show_more()
    assert list(page.rows) == [C, *(f"old{n:08}" for n in range(3))]
    assert age_text(store.episode("old00000000").published, store.now()) == "2 years ago"
    assert age_text(0, 1000) == "just now"


def test_a_full_room_is_said_with_a_way_out(app, page):  # noqa: F811
    page.desk.engine.set_watched(A, True)
    page.desk.engine.is_full = True
    page.refresh()
    assert page.notices.count() == 1


def test_an_account_is_only_asked_for_with_the_button(app, window, page):  # noqa: F811
    engine = page.desk.engine
    engine.store.change(D, needs_account=True)
    page.refresh()
    assert page.rows[D].button.text() == "Sign in"
    window.app.account.state = "signed_in"
    asked = []
    engine.get_signed_in = asked.append
    page.refresh()
    assert page.rows[D].button.text() == "Use my account"
    page.rows[D].button.click()
    until(app, lambda: asked == [D])


def test_episodes_and_songs_know_of_each_other(app, window, pods):  # noqa: F811
    downloads, song = window.app.downloads, Track("yt:x", "X")
    assert not pods.songs_first()
    downloads.batch = Batch(3)
    assert pods.songs_first()
    downloads.batch = Batch(3, paused_until=time.time() + 100)
    assert not pods.songs_first()
    downloads.batch = None
    downloads.failed.emit(song, Resting("the account rests", 60))
    assert pods.refused_until == 0
    downloads.failed.emit(song, YtDlpError("too many", refused=True))
    assert pods.refused_until > pods.store.now()


@pytest.fixture
def film(pods, tmp_path):
    """Forty seconds long, so that 90% is far from both ends."""
    make(tmp_path / "v.mp4", "video", 40)
    make(tmp_path / "a.m4a", "audio", 40)
    video.join(tmp_path / "v.mp4", tmp_path / "a.m4a", pods.path(A))
    pods.store.change(A, duration_ms=40_000, position_ms=20_000)


def test_an_episode_plays_goes_on_and_counts_as_watched(app, window, film, pods):  # noqa: F811
    window.app.podcasts.play(pods.store.episode(A))
    page = window.page
    until(app, lambda: page.player.position() > 20_000)
    assert page.playing and not window.player_bar.isVisible()
    assert pods.playing == A
    page.seek(30_000)
    QTest.keyClick(page, Qt.Key.Key_Space)
    until(app, lambda: not page.playing)
    assert pods.store.episode(A).position_ms >= 30_000
    assert pods.store.episode(A).watched_at is None
    page.seek(37_000)
    page.toggle()
    until(app, lambda: page.playing and page.player.position() > 37_000)
    page.toggle()
    until(app, lambda: pods.store.episode(A).watched_at is not None)
    assert window.message.text().startswith("Counts as watched. It stays until")
    window.open(Route("podcasts"))
    assert pods.playing is None and page.player.source().isEmpty()
    assert window.player_bar.isVisible()
    window._step(-1)
    assert window.page is page and page.episode.id == A


def test_a_song_on_its_way_does_not_start_during_an_episode(
    app, window, film, pods, monkeypatch  # noqa: F811
):  # fmt: skip
    player, song = window.app.player, Track("yt:" + "x" * 11, "X")
    player.track, player.loading = song, True
    window.app.podcasts.play(pods.store.episode(A))
    monkeypatch.setattr(player, "_start", lambda *a, **k: pytest.fail("it started"))
    assert player.awaited is None
    player.arrived(song)
    until(app, lambda: window.page.playing)


def test_the_end_of_an_episode(app, window, film, pods):  # noqa: F811
    window.app.podcasts.play(pods.store.episode(A))
    page = window.page
    until(app, lambda: page.player.position() > 20_000)
    page.seek(39_500)
    until(app, lambda: pods.store.episode(A).watched_at is not None)
    until(app, lambda: pods.store.episode(A).position_ms == 0)


def test_full_screen_and_back(app, window, film, pods):  # noqa: F811
    window.app.podcasts.play(pods.store.episode(A))
    page = window.page
    until(app, lambda: page.player.position() > 20_000)
    QTest.keyClick(page, Qt.Key.Key_F)
    until(app, lambda: page.video.isFullScreen())
    assert page.controls.isWindow() and page.controls.isVisible()
    page._still = 100
    page._mouse_turn()
    assert not page.controls.isVisible()
    QTest.keyClick(page.video, Qt.Key.Key_Escape)
    until(app, lambda: not page.video.isFullScreen())
    assert page.controls.parent() is page and page.controls.isVisible() and page.playing


def test_closing_keeps_looking_only_with_channels_and_the_switch(
    app, window, pods, monkeypatch  # noqa: F811
):  # fmt: skip
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    ended = []
    window.closed.connect(lambda: ended.append(True))
    window.background.refresh()
    window.close()
    assert not window.isVisible() and not ended
    window.bring_up()
    assert window.isVisible()
    window.background.set_wanted(False)
    window.close()
    assert ended == [True]


def test_closing_ends_it_without_channels(app, window, monkeypatch):  # noqa: F811
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    ended = []
    window.closed.connect(lambda: ended.append(True))
    window.close()
    assert ended == [True]


def test_quitting_ends_it(app, window, pods, monkeypatch):  # noqa: F811
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    ended = []
    window.closed.connect(lambda: ended.append(True))
    window.background.refresh()
    window.quit()
    assert ended == [True]


def test_opening_it_twice_shows_the_first(app, tmp_path):  # noqa: F811
    first, shown = OneInstance(tmp_path), []
    first.wanted.connect(lambda: shown.append(True))
    assert not first.is_second(show=True)
    for show in (False, True):  # another program, as in real life
        code = (
            "import sys; from pathlib import Path; from PySide6.QtCore import QCoreApplication;"
            " from tunelink.ui.background import OneInstance; app = QCoreApplication([]);"
            f" sys.exit(7 if OneInstance(Path(sys.argv[1])).is_second(show={show}) else 1)"
        )
        second = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)])
        until(app, lambda second=second: second.poll() is not None, 60)
        assert second.returncode == 7
        assert not shown or show
    until(app, lambda: shown)
    assert not OneInstance(tmp_path / "other").is_second(show=True)
    first.close()
    assert not OneInstance(tmp_path).is_second(show=True)
    assert shown == [True]


def test_settings_are_kept_and_checked(app, window, pods):  # noqa: F811
    window.open(Route("settings"))
    window.page.keep_days.setValue(20)
    window.page.quality.setCurrentIndex(1)
    saved = window.app.store.setting("podcasts")
    s = checked(saved)
    assert (s.keep_days, s.height) == (20, 720) and s.keep_days_since > 0
    assert checked({"keep_days": 0, "height": 5, "room_gb": "x", "bad": 1}) == Settings(keep_days=7)
    assert checked(None) == Settings()
    assert TO_WATCH
