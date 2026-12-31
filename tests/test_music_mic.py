import array
import importlib.util
import itertools
import math
import sys
from pathlib import Path

import pytest

PLUGINS = Path(__file__).parents[1]
sys.path.append(str(PLUGINS / "shared"))


def load(id):
    spec = importlib.util.spec_from_file_location(id, PLUGINS / id / "main.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[id] = module
    spec.loader.exec_module(module)
    return module


mic = load("music-mic")
path = sys.modules["mic_path"]
BLOCK = mic.BLOCK


def flat(value, n=BLOCK):
    return array.array("h", [value]) * n


def ready(mixer, voice=None, music=None, blocks=1):
    """Feeds as much as is taken, and gives the last block."""
    if voice is not None:
        mixer.voice.add(flat(voice, mic.VOICE_WAITS[0] * 48))
    if music is not None:
        mixer.music.add(flat(music, mic.MUSIC_WAITS[0] * 48))
    for _ in range(blocks):
        if voice is not None:
            mixer.voice.add(flat(voice))
        if music is not None:
            mixer.music.add(flat(music))
        block = mixer.block()
        assert len(block) == BLOCK
    return block


def test_silence_without_anything():
    assert ready(mic.Mixer()) == flat(0)


def test_voice_goes_through_unchanged_without_music():
    assert ready(mic.Mixer(), voice=5000, blocks=20) == flat(5000)


def test_music_is_off_at_first():
    assert ready(mic.Mixer(), music=9000, blocks=100) == flat(0)


def test_music_is_mixed_at_its_loudness():
    m = mic.Mixer()
    m.music_on, m.loudness = True, 0.5
    assert set(ready(m, music=9000, blocks=100)) == {4500}


def test_music_is_lowered_while_talking_and_comes_back():
    m = mic.Mixer()
    m.music_on, m.loudness = True, 0.5
    talking = ready(m, voice=2000, music=10000, blocks=100)
    assert talking[-1] == pytest.approx(3500, abs=2)
    quiet = ready(m, voice=0, music=10000, blocks=150)
    assert quiet[-1] == pytest.approx(5000, abs=2)


def test_muted_voice_is_not_heard_and_does_not_lower_the_music():
    m = mic.Mixer()
    m.music_on, m.loudness, m.voice_on = True, 0.5, False
    assert set(ready(m, voice=9000, music=1000, blocks=100)) == {500}


def test_with_a_talk_button_the_voice_is_only_heard_while_it_is_held():
    m = mic.Mixer()
    m.music_on, m.loudness, m.held = True, 0.5, False
    ready(m, voice=2000, music=10000, blocks=100)
    assert set(ready(m, voice=2000, music=10000)) == {5000}  # full music, no voice
    m.held = True
    assert ready(m, voice=2000, music=10000, blocks=100)[-1] == pytest.approx(3500, abs=2)
    m.held = False
    assert ready(m, voice=2000, music=10000, blocks=mic.TAIL_BLOCKS - 1)[-1] > 3400  # end of a word
    assert ready(m, voice=2000, music=10000, blocks=100)[-1] == pytest.approx(5000, abs=2)


def test_the_talk_button_never_starts_paused_music_and_keeps_the_meter_still():
    m = mic.Mixer()
    m.music_on, m.held = True, True
    assert ready(m, voice=2000, blocks=50) == flat(2000)  # the song is paused: nothing arrives
    m.held = False
    ready(m, voice=2000, blocks=50)
    m.voice_peak = 0
    assert ready(m, voice=2000, blocks=50) == flat(0) and m.voice_peak == 0


def test_the_talk_button_wins_over_the_switches_it_hides():
    m = mic.Mixer()
    m.voice_on, m.lower, m.music_on, m.loudness, m.held = False, False, True, 0.5, True
    assert ready(m, voice=2000, music=10000, blocks=100)[-1] == pytest.approx(3500, abs=2)


def test_the_voice_fades_in_and_out_without_a_click():
    m = mic.Mixer()
    m.held = False
    ready(m, voice=9000, blocks=5)
    m.held = True
    out = list(ready(m, voice=9000))
    m.held = False
    for _ in range(mic.TAIL_BLOCKS):
        out += ready(m, voice=9000)
    assert max(abs(a - b) for a, b in itertools.pairwise(out)) < 50 and out[-1] == 0


def test_loud_sound_is_cut_off_not_wrapped_round():
    m = mic.Mixer()
    m.music_on, m.loudness, m.lower = True, 1.0, False
    assert set(ready(m, voice=30000, music=30000, blocks=100)) == {32767}


def test_voice_goes_on_when_the_music_stops():
    m = mic.Mixer()
    m.music_on = True
    ready(m, voice=1000, music=1000, blocks=100)
    m.music.clear()
    assert ready(m, voice=1000, blocks=5) == flat(1000)


@pytest.mark.parametrize("drift", [-0.002, 0.002])
def test_clock_drift_neither_runs_out_nor_piles_up(drift):
    s, owed, missing, most = mic.Stream(*mic.VOICE_WAITS), 0.0, 0, 0
    s.add(flat(1, 15 * 48 + BLOCK))
    s.take()
    for _ in range(60_000):  # ten minutes
        owed += BLOCK * (1 + drift)
        n, owed = int(owed), owed - int(owed)
        s.add(flat(1, n))
        block = s.take()
        missing += block is None or 0 in block
        most = max(most, len(s._held))
    assert missing == 0 and most < 40 * 48


def test_a_lump_of_sound_does_not_make_the_voice_late():
    s = mic.Stream(*mic.VOICE_WAITS)
    s.add(flat(1, 48_000))
    assert len(s._held) <= 30 * 48


def test_music_in_lumps_has_no_gaps_and_a_backlog_goes_at_once():
    s = mic.Stream(*mic.MUSIC_WAITS)
    s.add(flat(1, 40_000))  # it waited while the plugin was starting
    for i in range(1000):
        if i % 10 == 0:
            s.add(flat(1, 4800))
        assert 0 not in s.take()
    assert len(s._held) < 200 * 48


def test_meter():
    assert mic.percent(0) == 0 and mic.percent(32767) == 100
    assert 45 <= mic.percent(int(32768 * math.pow(10, -30 / 20))) <= 55


def test_other_shapes_of_microphone_sound():
    stereo = array.array("h", [100, 300, -100, -300]).tobytes()
    assert list(path.to_mono(stereo + b"x", 2, False)) == [200, -200]
    floats = array.array("f", [0.5, 0.5, 2.0, 2.0]).tobytes()
    assert list(path.to_mono(floats, 2, True)) == [16383, 32767]
