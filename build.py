"""Packs the plugins and signs the list that TuneLink reads."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.serialization import load_pem_private_key

HERE = Path(__file__).parent
PLUGINS = {  # each one's files, and where they are from
    "music-mic": ["music-mic/plugin.json", "music-mic/main.py", "shared/mic_path.py"],
    "noise-filter": [
        "noise-filter/plugin.json",
        "noise-filter/main.py",
        "noise-filter/rnnoise.dll",  # made by build_library.py
        "noise-filter/RNNOISE-LICENSE.txt",
        "shared/mic_path.py",
    ],
}
BLOCKED: list[dict[str, str]] = []  # {"id": …, "version": …} of ones that must be switched off
API = 1


def pack(id: str) -> tuple[dict, bytes]:
    manifest = json.loads((HERE / id / "plugin.json").read_text("utf-8"))
    path = HERE / f"{id}-{manifest['version']}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for source in PLUGINS[id]:
            # A fixed date, so that the same files always give the same package.
            info = zipfile.ZipInfo(Path(source).name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, (HERE / source).read_bytes())
    return manifest, path.read_bytes()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", required=True, type=Path)
    key = load_pem_private_key(parser.parse_args().key.read_bytes(), None)
    out = HERE / "featured.json"
    before = json.loads(json.loads(out.read_text("utf-8"))["list"])["number"] if out.exists() else 0
    plugins = []
    for id in PLUGINS:
        manifest, raw = pack(id)
        plugins.append(
            {k: manifest[k] for k in ("id", "name", "version", "about", "need") if k in manifest}
            | {"api": API, "sha256": hashlib.sha256(raw).hexdigest()}
        )
    text = json.dumps({"number": before + 1, "plugins": plugins, "blocked": BLOCKED}, indent=1)
    signature = key.sign(b"TuneLink featured plugins\n" + text.encode())
    signed = {"list": text, "signature": base64.b64encode(signature).decode()}
    out.write_text(json.dumps(signed, indent=1) + "\n", "utf-8")
    print(f"list {before + 1}: " + ", ".join(f"{p['id']} {p['version']}" for p in plugins))


if __name__ == "__main__":
    main()
