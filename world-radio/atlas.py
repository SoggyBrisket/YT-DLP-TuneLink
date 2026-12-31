"""The map, and what time it is somewhere. Everything comes from the two files made by build_map.py, so
nothing is asked on the internet for it."""

from __future__ import annotations

import array
import base64
import io
import json
import math
import struct
import sys
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timezone
from functools import cache
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
TOP = 84.0  # degrees. The map's projection has no poles
EARTH_KM = 6371.0


def unpack(name: str) -> tuple[dict, bytes]:
    raw = zlib.decompress((HERE / name).read_bytes())
    n = struct.unpack("<I", raw[:4])[0]
    return json.loads(raw[4 : 4 + n]), raw[4 + n :]


def to_map(x: float, y: float) -> tuple[float, float]:
    """From degrees to a square of 1 by 1, with north at the top (Web Mercator)."""
    y = max(-TOP, min(TOP, y))
    return (x + 180) / 360, 0.5 - math.asinh(math.tan(math.radians(y))) / (2 * math.pi)


def to_degrees(u: float, v: float) -> tuple[float, float]:
    return u * 360 - 180, math.degrees(math.atan(math.sinh((0.5 - v) * 2 * math.pi)))


def distance_km(x1: float, y1: float, x2: float, y2: float) -> float:
    a, b = math.radians(y1), math.radians(y2)
    h = math.sin((b - a) / 2) ** 2
    h += math.cos(a) * math.cos(b) * math.sin(math.radians(x2 - x1) / 2) ** 2
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(h)))


@dataclass
class Country:
    code: str
    name: str
    x: float
    y: float
    rings: list[list[tuple[float, float]]]  # as to_map() gives them


class Atlas:
    def __init__(self) -> None:
        head, body = unpack("map.bin")
        points = array.array("h", body)
        if sys.byteorder == "big":
            points.byteswap()
        at = 0

        def rings(lengths: list[int]) -> list[list[tuple[float, float]]]:
            nonlocal at
            made = []
            for n in lengths:
                part = points[at : at + 2 * n]
                at += 2 * n
                pairs = zip(part[::2], part[1::2], strict=True)
                made.append([to_map(x / 100, y / 100) for x, y in pairs])
            return made

        self.countries = [Country(*c[:4], rings(c[4])) for c in head["countries"]]
        self.states = [ring for s in head["states"] for ring in rings(s)]
        self.lakes = [ring for s in head["lakes"] for ring in rings(s)]
        self.places = [(z, name, *to_map(x, y)) for z, name, x, y in head["places"]]
        self.towns = head["towns"]
        self.by_code = {c.code: c for c in self.countries if c.code}

    def town(self, code: str, state: str) -> tuple[str, float, float] | None:
        """The biggest town of the state, or else the country's capital."""
        here = self.towns.get(code, {})
        found = here.get(state.strip().lower()) or here.get("")
        if found:
            return tuple(found)
        c = self.by_code.get(code)
        return (c.name, c.x, c.y) if c else None


class Zones:
    def __init__(self) -> None:
        head, self._grid = unpack("zones.bin")
        self._names, self._rules, self._n = head["names"], head["rules"], head["per_degree"]
        self._rows: list[bytes] = []
        size, above = 2 * 360 * self._n, 0
        for i in range(0, len(self._grid), size):
            above ^= int.from_bytes(self._grid[i : i + size], "little")
            self._rows.append(above.to_bytes(size, "little"))
        self._grid = b""

    def name(self, x: float, y: float) -> str:
        row = min(len(self._rows) - 1, max(0, int((90 - y) * self._n)))
        column = int((x + 180) * self._n) % (360 * self._n)
        return self._names[struct.unpack_from("<H", self._rows[row], 2 * column)[0]]

    @cache  # noqa: B019 - there is one of these, for as long as the program runs
    def _zone(self, name: str) -> ZoneInfo | timezone:
        if name not in self._rules:
            return UTC
        return ZoneInfo.from_file(io.BytesIO(base64.b64decode(self._rules[name])), name)

    def now(self, x: float, y: float, at: datetime | None = None) -> datetime:
        return (at or datetime.now(UTC)).astimezone(self._zone(self.name(x, y)))
