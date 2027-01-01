"""Headset handoff: moves a Bluetooth headset between this PC and the devices that are linked to it.

A headset usually stays with the device that has it. So the phone, which knows all the others, first has that
one let go and then has the next one connect. This plugin says what is paired and connected here, does
what the phone asks, and shows the person the buttons. docs/headset.md on TuneLink's main branch has the messages.
Without a linked phone it can still connect the headset to this PC and disconnect it.
"""

from __future__ import annotations

import json
import queue
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Any

sys.path.append(str(Path(__file__).resolve().parent))  # TuneLink starts Python without it

import bluetooth_audio

CALM, BUSY = 2.0, 0.4  # seconds between two looks at Windows, and while something should change
SOON = 12.0  # seconds that it should take at most
_lock = threading.Lock()


def tell(t: str, **fields: Any) -> None:
    with _lock:
        print(json.dumps({"t": t, **fields}), flush=True)


class Handoff:
    """Everything but the reading of messages happens on one thread, which may wait for Windows."""

    def __init__(self, windows: Any = bluetooth_audio):
        self.windows = windows
        self.inbox: queue.Queue[dict[str, Any]] = queue.Queue()
        self.devices: dict[str, str] = {}  # names of linked devices by id
        self.views: dict[str, dict[str, Any]] = {}  # what each phone said last
        self.headsets: list[bluetooth_audio.Headset] | None = []
        self.refused = False
        self.chosen = ""
        self.hint = ""
        self.wanted: tuple[str, bool] | None = None  # what was pressed here, without a phone
        self.busy_until = 0.0
        self.said: Any = None  # the last state
        self.panel: Any = None

    # --- the work -------------------------------------------------------------------

    def run(self) -> None:
        self.windows.start()
        while True:
            self.look()
            busy = time.monotonic() < self.busy_until
            try:
                message = self.inbox.get(timeout=BUSY if busy else CALM)
            except queue.Empty:
                continue
            if message["t"] == "end":
                return
            self.take(message)
            while not self.inbox.empty():
                message = self.inbox.get()
                if message["t"] == "end":
                    return
                self.take(message)

    def look(self) -> None:
        try:
            self.headsets = self.windows.look()
        except OSError as e:
            print(f"looking failed: {e!r}", file=sys.stderr, flush=True)
        if self.wanted:
            id, on = self.wanted
            if self.is_on(id) == on:
                self.wanted = None
            elif time.monotonic() > self.busy_until:
                self.wanted = None
                self.hint = (
                    "It didn't connect. Is it switched on and close by? It may still be connected to "
                    "another device, which has to let go of it first."
                    if on
                    else "It didn't disconnect. Try it in Windows' Bluetooth settings."
                )
        if self.state() != self.said:
            self.said = self.state()
            for device in self.devices:
                self.send(device, self.said)
        self.show()

    def state(self) -> dict[str, Any]:
        found = self.headsets
        trouble = "off" if found is None else "refused" if self.refused else None
        shown = [{"id": h.id, "name": h.name, "on": h.on} for h in found or []]
        return {"kind": "state", "headsets": shown[:12], "trouble": trouble}

    def is_on(self, id: str) -> bool:
        return any(h.on for h in self.headsets or [] if h.id == id)

    def switch(self, id: str, on: bool) -> None:
        for h in self.headsets or []:
            if h.id == id:
                self.refused = not self.windows.switch(h, on)
                self.busy_until = time.monotonic() + SOON

    def send(self, device: str, data: dict[str, Any]) -> None:
        tell("tell", device=device, data=data)

    # --- messages -------------------------------------------------------------------

    def take(self, m: dict[str, Any]) -> None:
        t = m["t"]
        if t == "hello":
            self.chosen = str(m["settings"].get("headset", ""))
        elif t == "devices":
            new = {d["id"]: d["name"] for d in m["devices"]}
            self.views = {i: v for i, v in self.views.items() if i in new}
            for device in new.keys() - self.devices.keys():
                self.send(device, self.state())
            self.devices = new
        elif t == "heard":
            self.hear(m["device"], m["data"])
        elif t == "set" and m["id"] == "headset":
            self.chosen = m["value"]
            tell("save", settings={"headset": self.chosen})
        elif t == "press":
            self.press(m["id"])

    def hear(self, device: str, data: dict[str, Any]) -> None:
        kind, id = data.get("kind"), data.get("headset")
        if kind == "ask":
            self.send(device, self.state())
        elif kind == "do" and isinstance(id, str):
            self.switch(id, data.get("on") is True)
        elif kind == "view":
            self.views[device] = data
            self.hint = ""
        elif kind == "off":
            self.views.pop(device, None)

    def press(self, id: str) -> None:
        self.hint = ""
        what, _, rest = id.partition(":")
        mine = self.mine()
        if what == "to" and self.views:
            device, view = next(iter(self.views.items()))
            spots = [s["id"] for s in spots_of(view)]
            if rest.isdigit() and int(rest) < len(spots) and mine:
                self.send(device, {"kind": "move", "headset": mine.id, "to": spots[int(rest)]})
        elif what in ("here", "away") and mine:
            self.wanted = mine.id, what == "here"
            self.switch(mine.id, what == "here")
            if self.refused:
                self.wanted = None
                self.hint = "This PC's Bluetooth driver doesn't let TuneLink do that."

    def mine(self) -> bluetooth_audio.Headset | None:
        found = self.headsets or []
        view = next(iter(self.views.values()), {})
        for id in (view.get("headset") if view.get("moving") else None, self.chosen):
            if h := next((h for h in found if h.id == id), None):
                return h
        on = [h for h in found if h.on] or [h for h in found if h.id == view.get("headset")]
        return (on or found or [None])[0]

    # --- what the person sees --------------------------------------------------------

    def show(self) -> None:
        items, badge = self.items()
        if (items, badge) != self.panel:
            self.panel = items, badge
            tell("panel", items=items)
            tell("badge", text=badge)

    def items(self) -> tuple[list[dict[str, Any]], str]:
        items: list[dict[str, Any]] = []

        def add(kind: str, id: str, text: str, **more: Any) -> None:
            items.append({"kind": kind, "id": id, "text": text, **more})

        mine = self.mine()
        if self.headsets is None:
            add("warning", "off", "This PC has no Bluetooth, or it is off.")
            return items, ""
        if mine is None:
            add(
                "text",
                "none",
                "No headset yet. Pair it with this PC in Windows' Bluetooth settings.",
            )
            return items, ""
        if len(self.headsets) > 1:
            options = [[h.id, h.name] for h in self.headsets]
            add("choice", "headset", "Headset", value=mine.id, options=options)
        view = next(iter(self.views.values()), None)
        if view is None:
            where = "connected to this PC" if mine.on else "not connected to this PC"
            add("text", "where", f"{mine.name} is {where}.")
            busy = self.wanted is not None
            if mine.on:
                add("button", "away", "Disconnect it from this PC", enabled=not busy)
            else:
                text = "Connecting…" if busy else "Connect it to this PC"
                add("button", "here", text, enabled=not busy)
            if self.hint:
                add("warning", "hint", self.hint)
            add("text", "how", "To move it between your devices, link your phone to this PC. Then switch on "
                "“Hand over a headset” in TuneLink on the phone, on its Devices page.")  # fmt: skip
            return items, ""
        you, moving = view.get("you"), view.get("moving")
        if (
            view.get("headset") != mine.id
        ):  # the phone shows another one: only this PC's word counts
            spots = [dict(s, on=s["id"] == you and mine.on, paired=True) for s in spots_of(view)]
        else:
            spots = spots_of(view)

        def name(s: dict[str, Any]) -> str:
            return (
                "this PC" if s["id"] == you else "your phone" if s["id"] == "phone" else s["name"]
            )

        goal = next((name(s) for s in spots if s["id"] == moving), "")
        at = next((name(s) for s in spots if s["on"]), "")
        text = f"is on its way to {goal}" if goal else f"is on {at}" if at else "isn't connected"
        add("text", "where", f"{mine.name} {text}.")
        for n, s in enumerate(spots):
            if not s["paired"]:
                add("text", f"pair:{n}", f"Pair it with {name(s)} once to move it there.")
            elif not s["on"]:
                add("button", f"to:{n}", f"Move it to {name(s)}", enabled=not moving)
        problem = view.get("problem")
        if isinstance(problem, str) and problem:
            add("warning", "problem", problem)
        return items, f"Headset going to {goal}" if goal else ""


def spots_of(view: dict[str, Any]) -> list[dict[str, Any]]:
    """Checked, because it comes from another device."""
    spots = view.get("spots")
    return [
        {
            "id": s["id"],
            "name": s["name"][:60],
            "on": s.get("on") is True,
            "paired": s.get("paired") is True,
        }
        for s in (spots if isinstance(spots, list) else [])[:10]
        if isinstance(s, dict) and isinstance(s.get("id"), str) and isinstance(s.get("name"), str)
    ]


def main() -> None:
    handoff = Handoff()
    worker = threading.Thread(target=handoff.run, daemon=True)
    worker.start()
    while len(head := sys.stdin.buffer.read(5)) == 5:
        raw = sys.stdin.buffer.read(struct.unpack("<I", head[1:])[0])
        if head[:1] == b"J":
            handoff.inbox.put(json.loads(raw))
    handoff.inbox.put({"t": "end"})
    worker.join(1)


if __name__ == "__main__":
    main()
