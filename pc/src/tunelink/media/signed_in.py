"""Runs yt-dlp for one song as the signed-in person. A separate program, like yt-dlp itself.

    python -m tunelink.media.signed_in <folder with a newer yt-dlp, or ""> [yt-dlp's arguments]

The cookies come in through stdin, because a command line can be seen by other programs, and
yt-dlp's own way of taking them needs a plain file. Everything else is as yt-dlp does it.
"""

from __future__ import annotations

import io
import sys


def main() -> int:
    folder, *args = sys.argv[1:]
    if folder:
        sys.path.insert(0, folder)
    cookies = sys.stdin.read()

    import yt_dlp

    parsed = yt_dlp.parse_options(args)
    options = parsed.ydl_opts | {
        "cookiefile": io.StringIO(cookies),
        "mark_watched": False,
        "cachedir": False,
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        return ydl.download(parsed.urls)


if __name__ == "__main__":
    sys.exit(main())
