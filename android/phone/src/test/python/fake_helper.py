"""phone_helper.py as it is, with made-up YouTube answers behind it."""

import base64
import json
import sys
import time
from pathlib import Path

from tunelink.media.account import Account, SignInExpired, SignIn
from tunelink.media.service import Source
from tunelink.media.pages import Card, Kind, Shelf
from tunelink.media.ytdlp import Cancelled, SignInNeeded, YtDlp, YtDlpError

from tunelink.media.finder import Finder
from tunelink.media.translate import TranslateError

import phone_helper


class FakeYtDlp(YtDlp):
    def flat_list(self, url, limit):
        if "crash" in url:
            sys.stdout = None
            import os
            os._exit(1)
        return [{"id": "abcdefghijk", "title": f"Vidéo for {url}", "channel": "Chan", "duration": 61.5}]

    def download_audio(self, url, folder, on_progress=None, cancel=None, *, cookies=None, live=False, on_wait=None):
        print("a stray print")
        if url.endswith("failsfailsf"):
            raise YtDlpError("Video unavailable")
        if url.endswith("refusedrefu"):
            raise YtDlpError("Too many.", refused=True)
        if "wants" in url and "__Secure-3PAPISID" not in (cookies or ""):
            raise SignInNeeded("YouTube asks for a sign-in.", refused=True)
        if on_wait:
            on_wait(5.5)
        on_progress(1, None)
        if url.endswith("slowslowslo"):
            while not cancel.is_set():
                time.sleep(0.01)
            (folder / "stopped").write_text("x")
            raise Cancelled
        (folder / "audio.m4a").write_bytes(b"01234")
        on_progress(5, 10)
        (folder / "audio.m4a").write_bytes(b"0123456789")
        return folder / "audio.m4a"


class FakeMusic:
    def search(self, query, filter=None, limit=20):
        if filter == "songs":
            return [{"videoId": "abcdefghijk", "title": "A song", "artists": [{"name": "Ann"}],
                     "album": {"name": "LP"}, "duration_seconds": 100, "thumbnails": [{"url": "https://x/1"}]}]
        return [{"resultType": "album", "browseId": "MPREb1", "title": "LP", "artists": [{"name": "Ann"}]}]

    def get_artist(self, id):
        more = [{"browseId": "MPREb1", "title": "LP"}, {"browseId": "gone", "title": "Lost"}]
        return {"name": "Ann", "albums": {"results": more}}

    def get_album(self, id):
        if id == "gone":
            raise KeyError("contents")
        return {"title": "LP", "type": "Album", "tracks": [{"videoId": "abcdefghijk", "title": "A song"}]}


PICTURE = b"\xff\xd8\xff\xc0\x00\x11\x08\x00\x40\x00\x40" + bytes(range(256))


class Watch:
    """YouTube Music about a song that plays."""

    def get_watch_playlist(self, videoId, limit):
        if videoId == "unreachable":
            raise ConnectionError
        art = [{"url": "https://lh3.googleusercontent.com/a=w60-h60"}]
        song = {"videoId": videoId, "title": "Other", "album": {"name": "LP"}, "year": "1999", "thumbnail": art}
        return {"tracks": [song], "lyrics": None}


class Web:
    def get(self, url, params=None, **_):
        return Answer(json=params and {"plainLyrics": f"Words of {params['track_name']}", "syncedLyrics": None})


class Answer:
    status_code = 200

    def __init__(self, json):
        self._json = json

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def iter_content(self, _size):
        return iter([PICTURE])

    def json(self):
        return self._json


class Client:
    def get_account_info(self):
        return {"accountName": "Ann"}

    homes = 0

    def get_home(self, limit):
        self.homes += 1
        if self.homes > 2:
            raise SignInExpired
        mix = {"playlistId": "RDTMAK5uy_x", "title": f"Mix {self.homes}", "description": "For you"}
        return [{"title": "Mixed for you", "contents": [mix]}]

    def get_library_playlists(self, limit):
        return []


def translate(lines, to):
    if "fail" in lines:
        raise TranslateError("Google wants a break.")
    return [f"{to}: {line}" if line else "" for line in lines]


out, sys.stdout = sys.stdout, sys.stderr
settings = json.loads(sys.stdin.readline())
helper = phone_helper.Helper(out, settings, ytdlp=FakeYtDlp(), ytmusic=FakeMusic(), finder=Finder(Watch(), Web()), translate=translate)
helper._account._make_music = lambda s: Client()
helper.serve(sys.stdin)
