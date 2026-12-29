"""yt-dlp, started before it is needed, for playing songs as a guest. A program of its own.

    python -m tunelink.media.guest <folder with a newer yt-dlp, or ""> [yt-dlp's arguments]

Starting yt-dlp takes a second or more, and each start loads YouTube's player code again. This one
stays and keeps both. Every line on stdin is one song: a JSON list of its address and an empty
folder. It asks YouTube for nothing until then, and never gets the person's sign-in:
`signed_in.py` does those, one program for each song.
"""

from __future__ import annotations

import json
import sys
from contextlib import suppress

READY, DONE = "TUNELINK-READY", "TUNELINK-DONE"


def main() -> int:
    folder, *args = sys.argv[1:]
    if folder:
        sys.path.insert(0, folder)

    import yt_dlp

    with yt_dlp.YoutubeDL(yt_dlp.parse_options(args).ydl_opts) as ydl:
        with suppress(Exception):  # only so that the first song doesn't wait for these
            ydl.get_info_extractor("Youtube")
            _ = [runtime.info for runtime in ydl._js_runtimes.values() if runtime]
        print(READY, flush=True)
        for line in sys.stdin:
            url, target = json.loads(line)
            ydl.params["outtmpl"]["default"] = target.replace("%", "%%") + "/audio.%(ext)s"
            code = 1
            try:
                code = ydl.download([url])
            except yt_dlp.DownloadError:
                pass  # it has written why
            except Exception as e:
                print(f"ERROR: yt-dlp stopped ({type(e).__name__})")
            print(DONE, code, flush=True)
            if code:
                return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
