"""Translates lyrics line by line with Google Translate. The phone runs this too.

This is the address that Google's own browser tools use. It needs no key, but Google doesn't
document it, so it can stop working. It is sent the words and the language to
translate to, nothing else: docs/architecture.md.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any

import requests

from tunelink.core.lyrics import clean

log = logging.getLogger(__name__)

ADDRESS = "https://translate.googleapis.com/translate_a/t"
TIMEOUT = 20
MAX_LINES, MAX_CHARACTERS = 100, 4000  # in one question
_ODD = "Google Translate doesn't answer as it should. Try again later."
# As Google names them, in their own language, for the choice in Settings.
LANGUAGES = {
    "en": "English", "ar": "العربية", "id": "Bahasa Indonesia", "bg": "Български", "cs": "Čeština",
    "da": "Dansk", "de": "Deutsch", "el": "Ελληνικά", "es": "Español", "tl": "Filipino",
    "fr": "Français", "iw": "עברית", "hi": "हिन्दी", "hr": "Hrvatski", "it": "Italiano",
    "ja": "日本語", "ko": "한국어", "hu": "Magyar", "nl": "Nederlands", "no": "Norsk",
    "pl": "Polski", "pt": "Português", "ro": "Română", "ru": "Русский", "fi": "Suomi",
    "sv": "Svenska", "vi": "Tiếng Việt", "tr": "Türkçe", "uk": "Українська",
    "zh-CN": "简体中文", "zh-TW": "繁體中文",
}  # fmt: skip

_SIGNS = re.compile("[\u3400-\u4dbf\u4e00-\u9fff]")
_KANA = re.compile("[\u3041-\u30fa]")
_KANA_HANGUL = re.compile("[\u3041-\u30fa\uac00-\ud7a3]")


class TranslateError(Exception):
    """Its text is for the person."""


def checked_language(code: Any, system: str = "en") -> str:
    """The code if LANGUAGES has it, or else the system's language, like "pt-BR", or English."""
    if code in LANGUAGES:
        return code
    parts = system.replace("_", "-").split("-")
    if parts[0] == "zh":
        return "zh-TW" if {"TW", "HK", "MO", "Hant"} & set(parts) else "zh-CN"
    first = {"he": "iw", "nb": "no", "nn": "no", "fil": "tl", "in": "id"}.get(parts[0], parts[0])
    return first if first in LANGUAGES else "en"


def translate(lines: Sequence[str], to: str, web: Any = None) -> list[str]:
    """One for each line. Empty if it has no words, or Google gives the same back."""
    todo = list(dict.fromkeys(line for line in lines if any(map(str.isalpha, line))))
    # Google takes some lines in Chinese characters for another language, so it is told which it is.
    signs = [line for line in todo if _SIGNS.search(line) and not _KANA_HANGUL.search(line)]
    rest = [line for line in todo if line not in set(signs)]
    language = "ja" if any(map(_KANA.search, rest)) else "zh-CN"
    done = _all(rest, "auto", to, web)
    if language != to:
        done |= _all(signs, language, to, web)
    return [done.get(line, "") for line in lines]


def _all(todo: list[str], language: str, to: str, web: Any) -> dict[str, str]:
    done: dict[str, str] = {}
    while todo:
        some, length = [], 0
        while todo and len(some) < MAX_LINES and length + len(todo[0]) <= MAX_CHARACTERS:
            some.append(todo.pop(0))
            length += len(some[-1])
        if not some:  # a single line this long isn't a line of a song
            todo.pop(0)
            continue
        done.update(zip(some, _ask(some, language, to, web or requests), strict=True))
    return done


def _ask(lines: list[str], language: str, to: str, web: Any) -> list[str]:
    ask = {"client": "gtx", "sl": language, "tl": to}
    try:
        r = web.post(ADDRESS, params=ask, data={"q": lines}, timeout=TIMEOUT, allow_redirects=False)
    except requests.RequestException as e:
        log.info("no translation: %s", type(e).__name__)
        raise TranslateError("Google Translate can't be reached. Are you online?") from None
    if r.status_code != 200:
        log.info("no translation: status %s", r.status_code)
        if r.status_code in (302, 403, 429):
            raise TranslateError("Google Translate wants a break. Try again in a while.")
        raise TranslateError(_ODD)
    try:
        answer = r.json()
        if len(answer) != len(lines):
            raise ValueError("another number of lines")
        # Only asked to find out the language, it says for each line which it was. That is often
        # wrong, also for lines that it translated well, so it isn't used.
        said = [words for words, _ in answer] if language == "auto" else answer
        return [_new(line, words) for line, words in zip(lines, said, strict=True)]
    except (AttributeError, TypeError, ValueError) as e:
        log.info("no translation: %s", type(e).__name__)
        raise TranslateError(_ODD) from e


def _new(line: str, words: str) -> str:
    """Empty if it only says the same again."""
    words = clean(words).replace("\n", " ")
    return "" if _letters(words) == _letters(line) else words


def _letters(text: str) -> str:
    return "".join(filter(str.isalnum, text.casefold()))
