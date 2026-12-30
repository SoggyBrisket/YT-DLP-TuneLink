import logging
import os
import platform
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from tunelink.media.updater import Updater, run_module_args

HIDDEN = "--hidden"  # given when Windows starts it, see ui/background.py


def data_folder() -> Path:
    if override := os.environ.get("TUNELINK_DATA"):
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "TuneLink"
    return Path.home() / ".local" / "share" / "tunelink"


def main() -> int:
    root = data_folder()
    root.mkdir(parents=True, exist_ok=True)
    log_file = root / "tunelink.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[RotatingFileHandler(log_file, maxBytes=500_000, backupCount=1, encoding="utf-8")],
    )
    try:
        return run(root)
    except Exception as e:
        logging.exception("TuneLink stopped")
        show_failure(f"TuneLink could not start or had to stop.\n\n{e}\n\nDetails: {log_file}")
        return 1


def show_failure(text: str) -> None:
    """The app has no console, and Qt itself may be what failed."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "TuneLink", 0x10)
    elif sys.stderr:
        print(text, file=sys.stderr)


def join_windows() -> None:
    """Setup waits for the mutex to go away before it replaces files. The id groups the window
    with its shortcut on the taskbar, instead of with other Python programs.
    Both names are in packaging/windows.iss too."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.CreateMutexW(None, False, "TuneLinkRunning")
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SoggyBrisket.TuneLink")


def run(root: Path) -> int:
    hidden = HIDDEN in sys.argv
    join_windows()
    updater = Updater(root / "components")
    updater.activate()

    # Imported here so that a missing part shows a message instead of nothing.
    from PySide6.QtWidgets import QApplication

    from tunelink.bluetooth import BluetoothListener
    from tunelink.core.podcasts import PodcastStore
    from tunelink.core.store import Store
    from tunelink.link.manager import LinkManager
    from tunelink.media.account import Account
    from tunelink.media.extras import Extras
    from tunelink.media.fetch import Fetcher
    from tunelink.media.finder import Finder
    from tunelink.media.pages import Catalog
    from tunelink.media.podcasts import Podcasts
    from tunelink.media.service import MediaFolder, MediaService
    from tunelink.media.ytdlp import YtDlp, guest_args, signed_in_args
    from tunelink.releases import Releases, start_installer
    from tunelink.ui.background import OneInstance
    from tunelink.ui.window import MainWindow
    from tunelink.wifi import NetworkListener

    app = QApplication(sys.argv)
    app.setApplicationName("TuneLink")
    # It can go on without a window, so the end is said in MainWindow.
    app.setQuitOnLastWindowClosed(False)
    instance = OneInstance(root)
    if instance.is_second(show=not hidden):
        return 0
    store = Store(root / "library.db")
    media = MediaFolder(root / "music", store)
    ytdlp = YtDlp(
        lambda: run_module_args("yt_dlp", updater.folder()),
        lambda: signed_in_args(updater.folder()),
        lambda: guest_args(updater.folder()),
    )
    name = platform.node() or "My PC"
    manager = LinkManager(
        store, media, name, root / "device.key", BluetoothListener, network=NetworkListener
    )
    account = Account(root / "account.bin", updater.folder)
    extras = Extras(store, media.covers, Finder())
    service = MediaService(media, ytdlp, extras=extras, fetcher=Fetcher(ytdlp, account))
    episodes = PodcastStore(root / "podcasts.db")
    podcasts = Podcasts(episodes, root / "podcasts", ytdlp, service.fetcher)
    releases = Releases(root / "update")
    window = MainWindow(store, media, service, manager, Catalog(ytdlp), account, releases, podcasts)
    installers: list[Path] = []
    window.updates.ready.connect(lambda path: (installers.append(path), window.quit()))
    window.closed.connect(instance.close)
    window.closed.connect(lambda: app.exit(0))
    app.commitDataRequest.connect(lambda _: window.quit())  # Windows or setup ends the app
    instance.wanted.connect(window.bring_up)
    if not (hidden and window.background.stays):
        window.show()
    updater.check_in_background()
    threading.Thread(target=ytdlp.warm_up, name="warm up", daemon=True).start()
    extras.start()
    podcasts.start()
    code = app.exec()
    store.close()
    episodes.close()
    if installers:
        start_installer(installers[0])
    return code


if __name__ == "__main__":
    sys.exit(main())
