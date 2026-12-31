import pytest
from PySide6.QtCore import QEvent
from simulated import FakeListener
from test_ui import FakeAccount, FakeCatalog, FakeService, app, wait_for  # noqa: F401

from tunelink.core.store import Store
from tunelink.link.manager import LinkManager
from tunelink.media.service import MediaFolder
from tunelink.releases import Release, UpdateError
from tunelink.ui.controller import Route
from tunelink.ui.updates import UpdateBar, UpdatePart
from tunelink.ui.window import MainWindow

FOUND = Release("9.1.0", "https://files.test/setup", "https://files.test/sig", 10)
NEWER = Release("9.2.0", "https://files.test/setup2", "https://files.test/sig2", 10)


class FakeReleases:
    can_install = True
    found, error = FOUND, None
    checks = 0
    stopped = False
    check_error = None

    def __init__(self):
        self.downloaded = []

    def check(self):
        self.checks += 1
        if self.check_error or self.error:
            raise self.check_error or self.error
        return self.found

    def download(self, release, progress):
        self.downloaded.append(release.version)
        progress(5, 10)
        if self.error:
            raise self.error
        return "the installer"

    def stop(self):
        self.stopped = True


@pytest.fixture
def releases():
    return FakeReleases()


@pytest.fixture
def window(app, tmp_path, releases):  # noqa: F811
    store = Store(tmp_path / "library.db")
    media = MediaFolder(tmp_path / "music", store)
    manager = LinkManager(store, media, "My PC", tmp_path / "device.key", FakeListener)
    service = FakeService(media)
    w = MainWindow(store, media, service, manager, FakeCatalog(), FakeAccount(), releases)
    w.app.art._fetch = lambda *a: None
    w.show()
    yield w
    w.close()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def look_now(app, window):  # noqa: F811
    window.updates.check()
    wait_for(app, lambda: not window.updates.busy)
    return window.findChild(UpdateBar)


def test_a_new_version_is_offered_and_installed_only_when_asked(app, window):  # noqa: F811
    ready = []
    window.updates.ready.connect(ready.append)
    assert not window.findChild(UpdateBar).isVisible()
    bar = look_now(app, window)
    assert bar.isVisible() and "9.1.0" in bar.text.text() and ready == []
    bar.go.click()
    wait_for(app, lambda: ready)
    assert ready == ["the installer"]


def test_installs_the_newest_even_if_an_older_one_was_offered(app, window, releases):  # noqa: F811
    ready = []
    window.updates.ready.connect(ready.append)
    bar = look_now(app, window)
    bar.not_now.click()
    releases.found = NEWER
    window.updates.install()
    wait_for(app, lambda: ready)
    assert releases.downloaded == ["9.2.0"] and "9.2.0" in bar.text.text()


def test_installs_the_known_one_if_github_gives_no_answer(app, window, releases):  # noqa: F811
    ready = []
    window.updates.ready.connect(ready.append)
    bar = look_now(app, window)
    releases.check_error = OSError()
    bar.go.click()
    wait_for(app, lambda: ready)
    assert releases.downloaded == ["9.1.0"]


def test_installs_nothing_if_the_offered_one_was_withdrawn(app, window, releases):  # noqa: F811
    bar = look_now(app, window)
    releases.found = None
    bar.go.click()
    wait_for(app, lambda: not window.updates.busy)
    assert releases.downloaded == [] and not bar.isVisible()


def test_later_hides_it_until_there_is_a_newer_one(app, window, releases):  # noqa: F811
    bar = look_now(app, window)
    bar.not_now.click()
    assert not bar.isVisible()
    assert not look_now(app, window).isVisible()
    releases.found = Release("9.2.0", "https://a", "https://b", 10)
    assert look_now(app, window).isVisible()


def test_a_refused_update_says_why_and_can_be_tried_again(app, window, releases):  # noqa: F811
    bar = look_now(app, window)
    releases.error = UpdateError("The update isn't signed.")
    bar.go.click()
    wait_for(app, lambda: not window.updates.busy)
    assert bar.text.text() == "The update isn't signed." and bar.go.isEnabled()
    releases.error = OSError("secret details")
    bar.go.click()
    wait_for(app, lambda: not window.updates.busy)
    assert "secret" not in bar.text.text()


def test_settings_page_checks_and_turns_it_off(app, window, releases):  # noqa: F811
    window.open(Route("settings"))
    part = window.page.findChild(UpdatePart)
    releases.found = None
    part.check.click()
    wait_for(app, lambda: not window.updates.busy)
    assert part.status.text() == "You have the newest version." and not part.go.isVisible()
    releases.error = OSError()
    part.check.click()
    wait_for(app, lambda: not window.updates.busy)
    assert "Couldn't reach GitHub" in part.status.text()
    part.switch.setChecked(False)
    assert not window.updates.automatic and not window.updates._timer.isActive()


def test_an_unzipped_copy_opens_the_page_instead(app, window, releases, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(
        "tunelink.ui.updates.QDesktopServices.openUrl", lambda u: opened.append(u.toString())
    )
    releases.can_install = False
    bar = look_now(app, window)
    releases.found = NEWER
    bar.go.click()
    wait_for(app, lambda: not window.updates.busy)
    assert opened == [NEWER.page] and releases.downloaded == []


def test_closing_stops_a_download(window, releases):
    window.close()
    assert releases.stopped
