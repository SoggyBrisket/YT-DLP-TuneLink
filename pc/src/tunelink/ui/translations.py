"""The translated lines under the lyrics. Made once for a song, then kept with it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QLocale, QObject, Signal

from tunelink.core.lyrics import Lyrics
from tunelink.media.translate import LANGUAGES, TranslateError, checked_language, translate

if TYPE_CHECKING:
    from .controller import Controller

ON, LANGUAGE = "translate_lyrics", "translate_to"  # names of the settings


class Translations(QObject):
    changed = Signal()

    def __init__(self, app: Controller):
        super().__init__(app)
        self._app = app
        self._running: set[tuple[str, str, str]] = set()
        self._failed: dict[tuple[str, str, str], str] = {}
        self.translate = translate  # tests replace it

    @property
    def is_on(self) -> bool:
        """The button stays as it was left, also for the next song."""
        return self._app.store.setting(ON) is True

    def switch(self, on: bool) -> None:
        self._app.store.set_setting(ON, on)
        self._failed.clear()  # pressing the button again is another try
        self.changed.emit()

    @property
    def system_language(self) -> str:
        return checked_language(None, QLocale.system().bcp47Name())

    @property
    def language(self) -> str:
        return checked_language(self.chosen, QLocale.system().bcp47Name())

    @property
    def chosen(self) -> str | None:
        return self._app.store.setting(LANGUAGE)

    def choose(self, language: str | None) -> None:
        self._app.store.set_setting(LANGUAGE, language)
        self.changed.emit()

    def is_offered(self, lyrics: Lyrics | None) -> bool:
        return lyrics is not None and not (self.language == "en" and lyrics.is_english)

    def lines(self, track_id: str, lyrics: Lyrics) -> tuple[list[str] | None, str]:
        """What stands under each line, and what to tell the person. Asks for it if need be; then
        `changed` says that it is here."""
        if not self.is_on or not self.is_offered(lyrics):
            return None, ""
        to = self.language
        found = self._app.store.translation(track_id, to, lyrics)
        if found is not None:
            if any(found):
                return found, ""
            return None, f"These lyrics are already in {LANGUAGES[to]}."
        key = (track_id, to, lyrics.mark)
        if key in self._failed:
            return None, self._failed[key]
        if key not in self._running:
            self._ask(key, lyrics)
        return None, "Translating…"

    def _ask(self, key: tuple[str, str, str], lyrics: Lyrics) -> None:
        track_id, to, _ = key
        self._running.add(key)
        words = [words for _, words in lyrics.lines()]

        def done(lines: list[str]) -> None:
            self._running.discard(key)
            self._app.store.set_translation(track_id, to, lyrics, lines)
            self.changed.emit()

        def failed(e: Exception) -> None:
            self._running.discard(key)
            known = isinstance(e, TranslateError)
            self._failed[key] = str(e) if known else "The lyrics couldn't be translated."
            self.changed.emit()

        self._app.tasks.run(lambda _: self.translate(words, to), done, failed)
