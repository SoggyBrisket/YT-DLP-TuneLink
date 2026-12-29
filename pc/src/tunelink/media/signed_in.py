"""Runs yt-dlp for one song as the signed-in person. A separate program, like yt-dlp itself.

    python -m tunelink.media.signed_in <folder with a newer yt-dlp, or ""> [yt-dlp's arguments]

The first line on stdin is a JSON list of the song's address and where to put it. The cookies come
after it, because a command line can be seen by other programs, and
yt-dlp's own way of taking them needs a plain file. Everything else is as yt-dlp does it.
"""

from __future__ import annotations

import io
import json
import sys


def main() -> int:
    folder, *args = sys.argv[1:]
    if folder:
        sys.path.insert(0, folder)

    import yt_dlp

    # This can be started ahead of time. It waits here, without the sign-in.
    first = sys.stdin.readline()
    if not first:
        return 0  # it wasn't needed
    url, target = json.loads(first)
    cookies = sys.stdin.read()
    options = yt_dlp.parse_options([*args, "-o", target]).ydl_opts | {
        "cookiefile": io.StringIO(cookies),
        "mark_watched": False,
        "cachedir": False,
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        return ydl.download([url])


if __name__ == "__main__":
    sys.exit(main())
