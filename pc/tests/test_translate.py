"""Translating lyrics: what is asked, what is kept, and what a failure says."""

import json
from pathlib import Path

import pytest
import requests

from tunelink.core.lyrics import Lyrics
from tunelink.core.store import Store
from tunelink.media.translate import LANGUAGES, TranslateError, checked_language, translate

VECTORS = Path(__file__).parents[2] / "protocol" / "lyrics-vectors.json"


class Web:
    """Answers like Google: each line with the language that it was in."""

    def __init__(self, words=None, status=200, body=None):
        self.words, self.status_code, self.body, self.asked = words or {}, status, body, []

    def post(self, url, params, data, **_):
        self.asked.append((url, params, data["q"]))
        return self

    def json(self):
        if self.body is not None:
            return json.loads(self.body)
        return [self.words.get(q, [f"<{q}>", "ja"]) for q in self.asked[-1][2]]


def test_each_line_gets_its_own_translation():
    web = Web({"Oh yeah": ["Oh yeah", "en"], "Adiós": ["Bye\nbye", "es"], "Taxi": ["taxi", "fr"]})
    lines = ["夜", "", "Oh yeah", "夜", "♪ …", "Adiós", "Taxi"]
    assert translate(lines, "en", web) == ["<夜>", "", "", "<夜>", "", "Bye bye", ""]
    [(url, params, sent)] = web.asked
    assert url.startswith("https://translate.googleapis.com/")
    assert params == {"client": "gtx", "sl": "auto", "tl": "en"}
    assert sent == ["夜", "Oh yeah", "Adiós", "Taxi"]  # nothing else, and each once


def test_long_lyrics_are_sent_in_parts():
    lines = [f"línea {n} " + "x" * 90 for n in range(150)] + ["y" * 5000, "fin"]
    web = Web()
    got = translate(lines, "en", web)
    assert got[149] == f"<{lines[149]}>" and got[150] == "" and got[151] == "<fin>"
    assert all(sum(map(len, sent)) <= 4000 for _, _, sent in web.asked)


def test_a_failure_has_words_for_the_person():
    def refuse(*a, **k):
        raise requests.ConnectionError("secret")

    offline = Web()
    offline.post = refuse
    for web, part in (
        (offline, "online"), (Web(status=429), "break"), (Web(status=500), "later"),
        (Web(body="[]"), "later"), (Web(body='[["a"]]'), "later"), (Web(body="{}"), "later"),
        (Web(body='[[null, "es"]]'), "later"),
    ):  # fmt: skip
        with pytest.raises(TranslateError, match=part):
            translate(["Hola"], "en", web)


def test_the_language_of_the_system():
    for system, want in (
        ("en-US", "en"), ("pt-BR", "pt"), ("nb-NO", "no"), ("he-IL", "iw"), ("zh-Hant-TW", "zh-TW"),
        ("zh-CN", "zh-CN"), ("ca", "en"), ("C", "en"),
    ):  # fmt: skip
        assert checked_language(None, system) == want
    assert checked_language("fr", "en") == "fr" and checked_language("xx", "de") == "de"
    assert list(LANGUAGES)[0] == "en"


def test_what_is_surely_english():
    for case in json.loads(VECTORS.read_text("utf-8"))["english"]:
        assert Lyrics(case["text"]).is_english == case["ok"], case


def test_a_translation_belongs_to_the_words(tmp_path):
    store = Store(tmp_path / "library.db")
    plain = Lyrics("Hola\n\nAdiós")
    timed = Lyrics("[00:01.00]Hola\n[00:02.00]\n[00:03.00]Adiós", True)
    store.set_translation("yt:1", "en", plain, ["Hello", "", "Bye"])
    assert store.translation("yt:1", "en", timed) == ["Hello", "", "Bye"]  # the times came later
    assert store.translation("yt:1", "de", plain) is None
    assert store.translation("yt:1", "en", Lyrics("Hola\nAdiós")) is None
