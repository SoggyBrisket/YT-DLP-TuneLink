"""Writes details, cover and lyrics into an audio file, so that other players show them too."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from tunelink.core.lyrics import Lyrics
from tunelink.core.model import Track

from .covers import picture_type

log = logging.getLogger(__name__)


def write_tags(path: Path, track: Track, cover: bytes | None, lyrics: Lyrics | None) -> bool:
    """Only before the file joins the library: its SHA-256 changes, and copies are checked by it.

    Works on m4a, which is what YouTube nearly always gives. Other types stay as they are."""
    if path.suffix.lower() != ".m4a":
        return False
    copy = path.with_name(path.name + ".tagged")
    try:
        from mutagen.mp4 import MP4, MP4Cover

        shutil.copyfile(path, copy)
        song = MP4(copy)
        if song.tags is None:
            song.add_tags()
        tags = {
            "\xa9nam": track.title,
            "\xa9ART": ", ".join(track.artists),
            "\xa9alb": track.album,
            "\xa9day": str(track.year) if track.year else None,
            "\xa9lyr": lyrics.plain if lyrics else None,
        }
        for name, value in tags.items():
            if value:
                song.tags[name] = [value]
        kinds = {"image/jpeg": MP4Cover.FORMAT_JPEG, "image/png": MP4Cover.FORMAT_PNG}
        if cover and (kind := kinds.get(picture_type(cover))) is not None:
            song.tags["covr"] = [MP4Cover(cover, kind)]
        song.save()
        MP4(copy)  # it can still be read
        os.replace(copy, path)
        return True
    except Exception as e:
        log.warning("the song's details were not written into its file: %r", e)
        return False
    finally:
        copy.unlink(missing_ok=True)
