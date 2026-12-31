"""Songs from different places play about equally loud, and their files stay as they are."""

import math
import os
import wave
from array import array

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from test_ui import app, wait_for, window  # noqa: F401

from tunelink.core.model import Track
from tunelink.media.loudness import SILENCE, TARGET, TYPICAL, Loudness, LoudnessBook, measure
from tunelink.ui.controller import Route
from tunelink.ui.player import Origin, louder

RATE = 48_000


def tone(path, level, seconds=4, channels=2):
    """A sine of 1 kHz. With both channels, its loudness is its level in dB below full scale."""
    peak = 32767 * 10 ** (level / 20)
    one = [round(peak * math.sin(2 * math.pi * 1000 * n / RATE)) for n in range(RATE)]
    samples = array("h", [s for s in one for _ in range(channels)])
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(samples.tobytes() * seconds)
    return path


def rms(sound):
    samples = array("h", sound)
    return math.sqrt(sum(s * s for s in samples) / len(samples))


@pytest.mark.parametrize(("level", "channels"), [(-6, 2), (-30, 2), (-20, 1)])
def test_measures_as_the_standard_says(tmp_path, level, channels):
    found = measure(tone(tmp_path / "a.wav", level, channels=channels).read_bytes())
    assert found.lufs == pytest.approx(level, abs=0.2)
    assert 20 * math.log10(found.peak) == pytest.approx(level, abs=0.3)


def test_gain():
    assert Loudness(TARGET, 1).gain == 1
    assert Loudness(TARGET + 20, 1).gain == pytest.approx(0.1)
    assert Loudness(TARGET - 50, 0.01).gain < 4  # a nearly silent song isn't blown up
    assert Loudness(SILENCE, 0).gain == 1
    assert louder(array("h", [100, -30000]).tobytes(), 2) == array("h", [200, -32768]).tobytes()


def test_measures_once_also_after_a_restart(tmp_path):
    song, found = tone(tmp_path / "a.wav", -20), []
    book = LoudnessBook(tmp_path / "loudness.txt")
    book.on_found = found.append
    book.ask("good", song.read_bytes)
    book.ask("bad", lambda: b"not music")
    book._worker.shutdown(wait=True)
    assert found == ["good"] and not book.needs("bad")
    with (tmp_path / "loudness.txt").open("a") as f:
        f.write('["cut o')
    again = LoudnessBook(tmp_path / "loudness.txt")
    assert again.find("good") == book.find("good") and not again.needs("good")
    assert again.needs("bad")
    again.stop()
    again.ask("bad", song.read_bytes)  # does nothing any more


def save(w, tmp_path, name, level):
    track = Track(f"file:{name}", name)
    w.app.store.add_track(track)
    w.app.media.adopt(track.id, tone(tmp_path / f"{name}.wav", level, seconds=20), "audio/wav")
    return track


def test_loud_and_quiet_songs_come_out_alike(app, window, tmp_path):  # noqa: F811
    player, heard = window.app.player, []
    loud, quiet = save(window, tmp_path, "loud", -4), save(window, tmp_path, "quiet", -24)
    before = {t: window.app.media.find(t.id).read_bytes() for t in (loud, quiet)}
    player.set_volume(0.3)
    player.sound.connect(heard.append)
    player.share_sound(True)  # as the plugin "Music through my mic" gets it

    def level(track):
        """Of the speakers' volume, and of the shared sound."""
        player.play([track], 0, Origin("x"))
        find = player._loudness.find
        wait_for(app, lambda: find(track.id) and player._gain == find(track.id).gain)
        heard.clear()
        wait_for(app, lambda: len(heard) > 5)
        lufs = find(track.id).lufs
        return player._audio.volume() * 10 ** (lufs / 20), rms(b"".join(heard[2:]))

    speakers, shared = zip(level(loud), level(quiet), strict=True)
    assert speakers[0] == pytest.approx(speakers[1], rel=0.03)
    assert shared[0] == pytest.approx(shared[1], rel=0.05)
    assert player.volume == pytest.approx(0.3)  # what the person sees stays

    player.set_evens(False)
    wait_for(app, lambda: not player._glide.isActive())
    assert player._audio.volume() == pytest.approx(0.3)
    heard.clear()
    wait_for(app, lambda: len(heard) > 5)
    assert rms(b"".join(heard[2:])) == pytest.approx(shared[1] / 10 ** (8 / 20), rel=0.05)
    assert {t: window.app.media.find(t.id).read_bytes() for t in before} == before


def test_known_songs_start_right_and_others_with_a_guess(app, window, tmp_path):  # noqa: F811
    player = window.app.player
    first, second = save(window, tmp_path, "a", -30), save(window, tmp_path, "b", -8)
    player.play([first, second], 0, Origin("x", "library:"))
    assert player._gain == TYPICAL.gain
    # The next song is measured while the first one still plays, so it needs no glide.
    wait_for(app, lambda: player._loudness.find(second.id))
    player.next()
    assert player._gain == pytest.approx(10 ** ((TARGET + 8) / 20), rel=0.03)


def test_the_switch_is_kept(app, window):  # noqa: F811
    window.open(Route("settings"))
    assert window.page.evens.isChecked()  # on from the start
    window.page.evens.click()
    assert not window.app.player.evens and window.app.store.setting("even_volume") is False
