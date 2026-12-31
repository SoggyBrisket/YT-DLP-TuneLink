import array
import ctypes
import math
import random

import pytest
from test_music_mic import PLUGINS, load, path

LIBRARY = PLUGINS / "build" / "librnnoise.so"
pytestmark = pytest.mark.skipif(not LIBRARY.exists(), reason="run build_library.py first")
noise = load("noise-filter")
BLOCK = path.BLOCK


@pytest.fixture
def cleaner(monkeypatch):
    load_it = ctypes.CDLL
    monkeypatch.setattr(noise.ctypes, "CDLL", lambda _: load_it(str(LIBRARY)))
    return noise.Cleaner(noise.library())


def fan(blocks):
    r, y, made = random.Random(1), 0.0, array.array("h")
    for _ in range(blocks * BLOCK):
        y = 0.97 * y + r.gauss(0, 220)
        made.append(int(y))
    return made


def loud(sound):
    return math.sqrt(sum(s * s for s in sound) / len(sound))


def test_noise_goes(cleaner):
    before = fan(100)
    after = cleaner.clean(before)
    assert len(after) == len(before)
    assert loud(after[-20 * BLOCK :]) < loud(before[-20 * BLOCK :]) / 50


def test_switched_off_it_changes_nothing_but_the_delay(cleaner):
    cleaner.share = cleaner._share = 0.0
    before = fan(20)
    after = cleaner.clean(before)
    assert after[noise.DELAY :] == before[: -noise.DELAY]


def test_any_length_comes_back_whole(cleaner):
    sound, back = fan(10), array.array("h")
    for at in range(0, len(sound), 700):
        back.extend(cleaner.clean(sound[at : at + 700]))
    assert len(back) == len(sound) // BLOCK * BLOCK
