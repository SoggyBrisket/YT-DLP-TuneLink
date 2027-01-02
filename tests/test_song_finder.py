import json
import time

import pytest
from PySide6.QtCore import QCoreApplication
from test_music_mic import load

find = load("song-finder")
SONG = {"title": "A song", "artist": "Somebody"}


def answer(skew=0.0001, **track):
    first = {"timeskew": skew, "frequencyskew": 0.0}
    return {"matches": [first], "track": {"title": "A song", "subtitle": "Somebody", **track}}


def test_answers():
    assert find.song(answer()) == (SONG, True)
    assert find.song(answer(-0.005)) == (SONG, False)
    for bad in ({}, [], None, {"matches": []}, answer(title=5), answer(title=" ")):
        assert find.song(bad) == (None, False)


def test_shazam_gets_no_place_and_no_real_time_zone():
    asked = find.question({"uri": "x", "samplems": 1})
    assert asked["geolocation"] == {} and asked["timezone"] == "Europe/London"
    assert asked.keys() == {"timezone", "signature", "timestamp", "context", "geolocation"}


class FakeRecorder:
    rate, channels = 48_000, 1
    started = 0

    def __init__(self, *_):
        FakeRecorder.started += 1
        self.sound = bytearray(b"\x00\x10" * 48_000 * 12)

    def read(self):
        pass

    def stop(self):
        pass


@pytest.fixture
def finder(monkeypatch):
    app = QCoreApplication.instance() or QCoreApplication([])
    told, answers = [], []
    monkeypatch.setattr(find, "tell", lambda t, **m: told.append({"t": t, **m}))
    monkeypatch.setattr(find, "PcSound", FakeRecorder)
    monkeypatch.setattr(find, "can_hear_pc", lambda: True)
    monkeypatch.setattr(find, "fingerprint", lambda wav: {})
    monkeypatch.setattr(find, "ask", lambda _: answers.pop(0))
    FakeRecorder.started = 0
    f = find.Finder()
    f.told, f.answers = told, answers

    def until(condition):
        end = time.monotonic() + 5
        while not condition() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.005)
        assert condition()

    f.until = until
    f.take({"t": "hello", "settings": {"from": "pc", "agreed": True}})
    return f


def test_it_starts_only_when_asked_to(finder):
    finder.until(lambda: True)
    assert finder.recorder is None and FakeRecorder.started == 0


def test_nothing_happens_before_the_person_agreed(finder):
    finder.settings["agreed"] = False
    finder.take({"t": "press", "id": "listen"})
    finder.take({"t": "asked", "by": "other", "name": "Other", "data": {}})
    assert FakeRecorder.started == 0
    assert finder.told[-1]["data"]["why"] == "not agreed"


def test_a_found_song_can_be_searched(finder):
    finder.answers.append(answer())
    finder.take({"t": "press", "id": "listen"})
    finder.until(lambda: finder.recorder is None)
    assert finder.settings["songs"] == [SONG] and "It is" in finder.status
    finder.take({"t": "press", "id": "song-0"})
    assert finder.told[-1] == {"t": "search", "text": "Somebody A song"}


def test_unsure_twice_the_same_counts(finder):
    finder.answers += [answer(0.005), answer(0.005)]
    finder.take({"t": "press", "id": "listen"})
    finder.until(lambda: finder.recorder is None)
    assert "It is" in finder.status


def test_unsure_once_says_perhaps(finder):
    finder.answers += [{}, answer(0.005)]
    finder.take({"t": "press", "id": "listen"})
    finder.until(lambda: finder.recorder is None)
    assert "perhaps" in finder.status or "It is" not in finder.status


def test_another_plugin_gets_its_answer_and_not_too_often(finder):
    finder.answers.append(answer())
    asked = {"t": "asked", "by": "other", "name": "Other", "data": {}}
    finder.take(asked)
    assert "Other asked" in finder.status
    finder.until(lambda: finder.recorder is None)
    replies = [m for m in finder.told if m["t"] == "answer"]
    assert replies == [{"t": "answer", "plugin": "other", "data": {"song": SONG, "why": ""}}]
    finder.take(asked)
    assert FakeRecorder.started == 1 and finder.told[-1]["data"]["why"] == "too soon"


def test_after_a_refusal_it_waits(finder, monkeypatch):
    def refuse(_):
        raise find.Pause("Shazam wants a pause.")

    monkeypatch.setattr(find, "ask", refuse)
    finder.take({"t": "press", "id": "listen"})
    finder.until(lambda: finder.recorder is None)
    finder.take({"t": "press", "id": "listen"})
    assert FakeRecorder.started == 1
    json.dumps(finder.told)


def test_one_that_plays_on_the_pc_is_heard_from_the_pc(finder, monkeypatch):
    finder.settings["from"] = "some microphone"
    monkeypatch.setattr(finder, "source", lambda: "some microphone")
    finder.answers.append(answer())
    finder.take({"t": "asked", "by": "radio", "name": "Radio", "data": {"from": "pc"}})
    assert FakeRecorder.started == 1  # the stand-in for the PC's sound
    finder.until(lambda: finder.recorder is None)
    assert finder.settings["from"] == "some microphone" and finder.wanted == ""
