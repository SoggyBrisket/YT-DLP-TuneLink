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
        found = [self.words.get(q, [f"new {q}", "ja"]) for q in self.asked[-1][2]]
        return found if self.asked[-1][1]["sl"] == "auto" else [words for words, _ in found]


def test_each_line_gets_its_own_translation():
    # The languages are as wrong as Google's often are.
    web = Web(
        {
            "Noche": ["Night", "en"],
            "Oh yeah": ["Oh yeah", "en"],
            "Adiós": ["Bye\nbye", "es"],
            "Taxi": ["taxi", "fr"],
        }
    )
    lines = ["Noche", "", "Oh yeah", "Noche", "♪ …", "Adiós", "Taxi"]
    assert translate(lines, "en", web) == ["Night", "", "", "Night", "", "Bye bye", ""]
    [(url, params, sent)] = web.asked
    assert url.startswith("https://translate.googleapis.com/")
    assert params == {"client": "gtx", "sl": "auto", "tl": "en"}
    assert sent == ["Noche", "Oh yeah", "Adiós", "Taxi"]  # nothing else, and each once


def test_chinese_characters_are_chinese_unless_there_is_kana():
    def asked(lines, to="en"):
        web = Web()
        got = translate(lines, to, web)
        return got, [(params["sl"], sent) for _, params, sent in web.asked]

    got, sent = asked(["Unrest is", "潮汐退去時", "但或許"])
    assert got == ["new Unrest is", "new 潮汐退去時", "new 但或許"]
    assert sent == [("auto", ["Unrest is"]), ("zh-CN", ["潮汐退去時", "但或許"])]
    assert asked(["夜に", "夜空"])[1] == [("auto", ["夜に"]), ("ja", ["夜空"])]
    assert asked(["夜に", "夜空"], "ja") == (["new 夜に", ""], [("auto", ["夜に"])])


def test_only_the_same_words_need_no_translation():
    web = Web({"¡Fonsi!": ["Fonsi!", "es"], "Vi": ["I saw", "en"], "Sí, sí": ["Yes, yes", "en"]})
    assert translate(["¡Fonsi!", "Vi", "Sí, sí"], "en", web) == ["", "I saw", "Yes, yes"]


def test_long_lyrics_are_sent_in_parts():
    lines = [f"línea {n} " + "x" * 90 for n in range(150)] + ["y" * 5000, "fin"]
    web = Web()
    got = translate(lines, "en", web)
    assert got[149] == f"new {lines[149]}" and got[150] == "" and got[151] == "new fin"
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
