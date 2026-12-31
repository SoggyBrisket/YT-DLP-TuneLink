"""Makes map.bin and zones.bin, which are in git, so this is only needed to renew them.

    pip install timezonefinder tzdata
    python build_map.py <folder with the Natural Earth files>

The map is from Natural Earth (public domain): its GeoJSON files are at
https://github.com/nvkelso/natural-earth-vector. The time zones are from Timezone Boundary Builder
(Open Database License, © OpenStreetMap contributors), which the package timezonefinder brings, and
their rules are from the IANA database (public domain), in the package tzdata.
"""

from __future__ import annotations

import array
import base64
import importlib.resources
import json
import multiprocessing
import struct
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).parent
PER_DEGREE = 10  # squares of the time zone grid


def rings(geometry: dict) -> list:
    if geometry["type"] == "LineString":
        return [geometry["coordinates"]]
    if geometry["type"] == "MultiPolygon":
        return [ring for polygon in geometry["coordinates"] for ring in polygon]
    return geometry["coordinates"]  # of a Polygon or MultiLineString


def pack(head: object, body: bytes) -> bytes:
    raw = json.dumps(head, ensure_ascii=False, separators=(",", ":")).encode()
    return zlib.compress(struct.pack("<I", len(raw)) + raw + body, 9)


def make_map(folder: Path) -> bytes:
    def read(name: str) -> list:
        return json.loads((folder / f"{name}.json").read_text("utf-8"))["features"]

    points = array.array("h")

    def put(geometry: dict) -> list[int]:
        """Adds the points, in hundredths of a degree, and gives the length of each ring."""
        lengths = []
        for ring in rings(geometry):
            last, n = None, 0
            for x, y in ring:
                at = round(x * 100), round(y * 100)
                if at != last:
                    points.extend(at)
                    n += 1
                last = at
            lengths.append(n)
        return lengths

    countries = []
    for f in read("ne_50m_admin_0_countries"):
        p = f["properties"]
        code = p["ISO_A2_EH"] if len(p["ISO_A2_EH"]) == 2 and p["ISO_A2_EH"] != "-9" else ""
        at = round(p["LABEL_X"], 2), round(p["LABEL_Y"], 2)
        countries.append([code, p["NAME"], *at, put(f["geometry"])])
    states = [put(f["geometry"]) for f in read("ne_50m_admin_1_states_provinces_lines")]
    lakes = [
        put(f["geometry"]) for f in read("ne_50m_lakes") if f["properties"].get("scalerank", 9) <= 3
    ]
    places = sorted(
        [p["min_zoom"], p["name"], round(p["longitude"], 2), round(p["latitude"], 2)]
        for p in (f["properties"] for f in read("ne_10m_populated_places_simple"))
    )
    # Where to look for the time of a station that only names its country or state.
    towns: dict[str, dict[str, list]] = {}
    cities = [f["properties"] for f in read("ne_10m_populated_places_simple")]
    for p in sorted(cities, key=lambda p: p["pop_max"]):
        at = [p["name"], round(p["longitude"], 2), round(p["latitude"], 2)]
        here = towns.setdefault(p["iso_a2"], {})
        here[(p["adm1name"] or "?").lower()] = at  # the biggest one stays
        if p["adm0cap"] or not here.get("", [None] * 4)[3:]:
            here[""] = [*at, True] if p["adm0cap"] else at
    towns.pop("-99", None)
    head = {"countries": countries, "states": states, "lakes": lakes, "places": places}
    head["towns"] = {c: {k: v[:3] for k, v in t.items()} for c, t in towns.items()}
    if sys.byteorder == "big":
        points.byteswap()
    return pack(head, points.tobytes())


def row(y: int) -> list[str]:
    from timezonefinder import TimezoneFinder

    global finder
    finder = globals().get("finder") or TimezoneFinder()
    return [
        finder.timezone_at(lng=(x + 0.5) / PER_DEGREE - 180, lat=90 - (y + 0.5) / PER_DEGREE) or ""
        for x in range(360 * PER_DEGREE)
    ]


def make_zones() -> bytes:
    with multiprocessing.Pool() as pool:
        rows = pool.map(row, range(180 * PER_DEGREE), chunksize=20)
    names = sorted({name for r in rows for name in r})
    number = {name: i for i, name in enumerate(names)}
    body, above = b"", 0
    for r in rows:  # each as its difference from the one above, which packs far better
        now = int.from_bytes(struct.pack(f"<{len(r)}H", *(number[n] for n in r)), "little")
        body += (now ^ above).to_bytes(2 * len(r), "little")
        above = now
    rules = {}
    for name in names:
        if name:
            file = importlib.resources.files("tzdata").joinpath("zoneinfo", *name.split("/"))
            rules[name] = base64.b64encode(file.read_bytes()).decode()
    return pack({"names": names, "rules": rules, "per_degree": PER_DEGREE}, body)


if __name__ == "__main__":
    (HERE / "map.bin").write_bytes(make_map(Path(sys.argv[1])))
    (HERE / "zones.bin").write_bytes(make_zones())
