"""Packs the plugins and signs the list that TuneLink reads."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.serialization import load_pem_private_key

HERE = Path(__file__).parent
# Published packages that song-finder needs, with the SHA-256 of their Windows builds on PyPI.
WHEELS = {
    "shazamio_core-2.0.0-cp310-abi3-win_amd64.whl": "bd1ace4ac7409465eb028e67160d09cf77d49de8f64b70b9aa408c0842dc9eb9",
    "pyaudiowpatch-0.2.12.9-cp313-cp313-win_amd64.whl": "aaa847f5f76e11b42242b51293d872f811ab8925146c34ca79f21c9b18bda551",
}
LIBRARIES = [
    "shazamio_core/__init__.py",
    "shazamio_core/shazamio_core.pyd",
    "shazamio_core-2.0.0.dist-info/licenses/LICENSE",
    "shazamio_core-2.0.0.dist-info/licenses/THIRD-PARTY-NOTICES.md",
    "_portaudiowpatch.cp313-win_amd64.pyd",
    "pyaudiowpatch/__init__.py",
    "pyaudiowpatch-0.2.12.9.dist-info/licenses/LICENSE.txt",
]
PLUGINS = {  # each one's files, and where they are from
    "music-mic": ["music-mic/plugin.json", "music-mic/main.py", "shared/mic_path.py"],
    "noise-filter": [
        "noise-filter/plugin.json",
        "noise-filter/main.py",
        "noise-filter/rnnoise.dll",  # made by build_library.py
        "noise-filter/RNNOISE-LICENSE.txt",
        "shared/mic_path.py",
    ],
    "song-finder": [
        "song-finder/plugin.json",
        "song-finder/main.py",
        *(f"build/song-finder/{name}" for name in LIBRARIES),
    ],
    "world-radio": [
        "world-radio/plugin.json",
        "world-radio/main.py",
        "world-radio/atlas.py",
        "world-radio/directory.py",
        "world-radio/map.bin",  # both made by build_map.py
        "world-radio/zones.bin",
    ],
    "music-video": [
        "music-video/plugin.json",
        "music-video/main.py",
        "music-video/find.py",
        "music-video/match.py",
        "music-video/keep.py",
        "music-video/answers.py",
        "music-video/stream.py",
    ],
    "visualizer": [
        "visualizer/plugin.json",
        "visualizer/main.py",
        "visualizer/film.py",
        "visualizer/looks.py",
        "visualizer/sound.py",
    ],
    "headset": [
        "headset/plugin.json",
        "headset/main.py",
        "headset/bluetooth_audio.py",
    ],
}
BLOCKED: list[dict[str, str]] = []  # {"id": …, "version": …} of ones that must be switched off


def name_in_zip(source: str) -> str:
    folder, _, rest = source.partition("/")
    return rest.partition("/")[2] if folder == "build" else rest


def get_wheels() -> None:
    folder = HERE / "build"
    folder.mkdir(exist_ok=True)
    for name, sha256 in WHEELS.items():
        path = folder / name
        if not path.exists():
            project, version, *_ = name.split("-")
            command = [sys.executable, "-m", "pip", "download", "--no-deps", "--quiet"]
            command += ["--only-binary=:all:", "--platform=win_amd64", "--python-version=3.13"]
            subprocess.run([*command, f"--dest={folder}", f"{project}=={version}"], check=True)
        if hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
            raise SystemExit(f"{name} does not match its checksum")
        with zipfile.ZipFile(path) as z:
            z.extractall(folder / "song-finder")


def sign(files: dict[str, bytes], key) -> str:
    """For all files of one plugin. TuneLink checks it in pc/src/tunelink/plugins/signing.py."""
    lines = [f"{hashlib.sha256(files[name]).hexdigest()} {name}\n" for name in sorted(files)]
    message = b"TuneLink plugin\n" + "".join(lines).encode()
    return base64.b64encode(key.sign(message)).decode()


def pack(id: str, key) -> tuple[dict, bytes, str]:
    manifest = json.loads((HERE / id / "plugin.json").read_text("utf-8"))
    path = HERE / f"{id}-{manifest['version']}.zip"
    files = {name_in_zip(source): (HERE / source).read_bytes() for source in PLUGINS[id]}
    signature = sign(files, key)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (files | {"tunelink.sig": signature.encode()}).items():
            # A fixed date, so that the same files always give the same package.
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return manifest, path.read_bytes(), signature


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", required=True, type=Path)
    key = load_pem_private_key(parser.parse_args().key.read_bytes(), None)
    out = HERE / "featured.json"
    before = json.loads(json.loads(out.read_text("utf-8"))["list"])["number"] if out.exists() else 0
    get_wheels()
    plugins = []
    for id in PLUGINS:
        manifest, raw, signature = pack(id, key)
        plugins.append(
            {k: manifest[k] for k in ("id", "name", "version", "about", "need") if k in manifest}
            | {"api": manifest["tunelink_plugin"], "sha256": hashlib.sha256(raw).hexdigest()}
            | {"signature": signature}
        )
    text = json.dumps({"number": before + 1, "plugins": plugins, "blocked": BLOCKED}, indent=1)
    signature = key.sign(b"TuneLink featured plugins\n" + text.encode())
    signed = {"list": text, "signature": base64.b64encode(signature).decode()}
    out.write_text(json.dumps(signed, indent=1) + "\n", "utf-8")
    print(f"list {before + 1}: " + ", ".join(f"{p['id']} {p['version']}" for p in plugins))


if __name__ == "__main__":
    main()
