import sys

import pytest
from test_music_mic import PLUGINS, load

sys.path.append(str(PLUGINS / "headset"))
handoff = load("headset")
audio = sys.modules["bluetooth_audio"]
ID, OTHER = "0C:DD:24:11:22:33", "AA:BB:CC:DD:EE:FF"
A2DP = (
    r"{2}.\\?\bthenum#{0000110b-0000-1000-8000-00805f9b34fb}_vid&00010075_pid&a013#7&2c1f&0&"
    r"0cdd24112233_c00000000#{6994ad04-93ef-11d0-a3cc-00a0c9223196}\global/00010001"
)
HFP = r"{2}.\\?\bthhfenum#bthhfpaudio#8&1a&0&97#{6994ad04-93ef-11d0-a3cc-00a0c9223196}\global/1"


def ends(active, driver=A2DP, container="c1", name="KZ AZ09 Pro Stereo"):
    return audio.Endpoint(container, name, active, driver)


def test_the_parts_of_one_headset_belong_together():
    parts = [ends(True, HFP, name="KZ AZ09 Pro Hands-Free"), ends(False)]
    (found,) = audio.grouped(parts, {ID: "KZ AZ09 Pro"})
    assert (found.id, found.name) == (ID, "KZ AZ09 Pro")
    assert not found.on  # only for calls isn't enough
    assert found.drivers == [HFP, A2DP]
    assert audio.grouped([ends(True)], {})[0].name == "KZ AZ09 Pro Stereo"


def test_one_without_an_address_is_found_by_its_name():
    (found,) = audio.grouped([ends(True, HFP)], {ID: "KZ AZ09 Pro", OTHER: "Mouse"})
    assert found.id == ID and found.on
    assert audio.grouped([ends(True, HFP)], {OTHER: "Mouse"}) == []
    assert audio.grouped([ends(True, HFP)], {OTHER: "KZ", ID: "KZ AZ09 Pro"}) == []  # which one?


class Windows:
    def __init__(self, *headsets):
        self.headsets, self.asked, self.takes = list(headsets), [], True

    def start(self):
        pass

    def look(self):
        return [audio.Headset(**vars(h)) for h in self.headsets]

    def switch(self, headset, on):
        self.asked.append((headset.id, on))
        return self.takes


@pytest.fixture
def told(monkeypatch):
    found = []
    monkeypatch.setattr(handoff, "tell", lambda t, **m: found.append({"t": t, **m}))
    return found


def texts(told):
    panel = [m for m in told if m["t"] == "panel"][-1]["items"]
    return [i["text"] for i in panel]


def start(*headsets):
    made = handoff.Handoff(Windows(*headsets))
    made.take({"t": "hello", "settings": {}})
    made.look()
    return made


def kz(on=False):
    return audio.Headset(ID, "KZ AZ09 Pro", on)


def test_alone_it_connects_here(told, monkeypatch):
    h = start(kz())
    assert texts(told)[:2] == ["KZ AZ09 Pro is not connected to this PC.", "Connect it to this PC"]
    h.take({"t": "press", "id": "here"})
    assert h.windows.asked == [(ID, True)]
    h.look()
    assert "Connecting…" in texts(told)
    h.windows.headsets[0].on = True
    h.look()
    assert "Disconnect it from this PC" in texts(told)
    h.take({"t": "press", "id": "away"})
    h.busy_until = 0  # and nothing happens
    h.look()
    assert any("didn't disconnect" in t for t in texts(told))
    h.windows.takes = False
    h.take({"t": "press", "id": "away"})
    h.look()
    assert any("driver" in t for t in texts(told))


def test_without_bluetooth_or_headset(told):
    start()
    assert "Pair it" in texts(told)[0]
    h = handoff.Handoff(Windows())
    h.windows.look = lambda: None
    h.look()
    assert "no Bluetooth" in texts(told)[0] and h.state()["trouble"] == "off"


def heard(h, **data):
    h.take({"t": "heard", "device": "pixel", "name": "Pixel", "data": data})
    h.look()


def view(**more):
    spots = [
        {"id": "phone", "name": "Phone", "on": True, "paired": True},
        {"id": "pc1", "name": "Office PC", "on": False, "paired": True},
        {"id": "w", "name": "Pixel Watch 5", "on": False, "paired": False},
        {"id": 5, "name": "nonsense"},
    ]
    return {"kind": "view", "you": "pc1", "headset": ID, "spots": spots, "moving": None} | more


def test_with_a_phone(told):
    h = start(kz())
    told.clear()
    h.take({"t": "devices", "devices": [{"id": "pixel", "name": "Pixel"}]})
    state = {"kind": "state", "headsets": [{"id": ID, "name": "KZ AZ09 Pro", "on": False}]}
    assert told == [{"t": "tell", "device": "pixel", "data": state | {"trouble": None}}]
    heard(h, **view())
    assert texts(told) == [
        "KZ AZ09 Pro is on your phone.",
        "Move it to this PC",
        "Pair it with Pixel Watch 5 once to move it there.",
    ]
    h.take({"t": "press", "id": "to:1"})
    assert told[-1]["data"] == {"kind": "move", "headset": ID, "to": "pc1"}
    heard(h, kind="do", headset=ID, on=True)
    assert h.windows.asked == [(ID, True)]
    h.windows.headsets[0].on = True
    told.clear()
    h.look()
    assert told[0]["data"]["headsets"][0]["on"]  # at once, since the phone waits for it
    heard(h, **view(moving="pc1", problem="Something"))
    assert texts(told)[0] == "KZ AZ09 Pro is on its way to this PC." and "Something" in texts(told)
    heard(h, kind="off")
    assert "Disconnect it from this PC" in texts(told)
    for bad in ({"kind": "view", "spots": 5}, {"kind": "do", "headset": 5}, {"kind": []}, {}):
        heard(h, **bad)


def test_several_headsets(told):
    h = start(kz(), audio.Headset(OTHER, "Living room", True))
    panel = [m for m in told if m["t"] == "panel"][-1]["items"]
    assert panel[0]["kind"] == "choice" and panel[0]["value"] == OTHER
    h.take({"t": "set", "id": "headset", "value": ID})
    assert told[-1] == {"t": "save", "settings": {"headset": ID}}
    h.look()
    assert "KZ AZ09 Pro is not connected to this PC." in texts(told)


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows itself")
def test_real_windows():
    """On a PC with any sound device: every call works, and a driver that isn't Bluetooth's refuses."""
    audio.start()
    audio.paired()
    audio.look()
    found = audio.endpoints(all_of_them=True)
    print(found)
    assert found and all(e.driver and e.name and len(e.container) == 32 for e in found)
    with pytest.raises(OSError):
        audio.request(found[0].driver, audio.CONNECT)
