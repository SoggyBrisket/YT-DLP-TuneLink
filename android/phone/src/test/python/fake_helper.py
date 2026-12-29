"""phone_helper.py as it is, with made-up YouTube answers behind it."""

import base64
import json
import sys
import time
from pathlib import Path

from tunelink.media.account import Account, SignInExpired, SignIn
from tunelink.media.service import Source
from tunelink.media.pages import Card, Kind, Shelf
from tunelink.media.ytdlp import Cancelled, YtDlp

import phone_helper


class FakeYtDlp(YtDlp):
    def flat_list(self, url, limit):
        if "crash" in url:
            sys.stdout = None
            import os
            os._exit(1)
        return [{"id": "abcdefghijk", "title": f"Vidéo for {url}", "channel": "Chan", "duration": 61.5}]

    def download_audio(self, url, folder, on_progress=None, cancel=None):
        print("a stray print")
        on_progress(1, None)
        if url.endswith("slowslowslo"):
            while not cancel.is_set():
                time.sleep(0.01)
            (folder / "stopped").write_text("x")
            raise Cancelled
        on_progress(5, 10)
        (folder / "audio.m4a").write_bytes(b"0123456789")
        return folder / "audio.m4a"


class FakeMusic:
    def search(self, query, filter=None, limit=20):
        if filter == "songs":
            return [{"videoId": "abcdefghijk", "title": "A song", "artists": [{"name": "Ann"}],
                     "album": {"name": "LP"}, "duration_seconds": 100, "thumbnails": [{"url": "https://x/1"}]}]
        return [{"resultType": "album", "browseId": "MPREb1", "title": "LP", "artists": [{"name": "Ann"}]}]

    def get_album(self, id):
        return {"title": "LP", "type": "Album", "tracks": [{"videoId": "abcdefghijk", "title": "A song"}]}


class Client:
    def get_account_info(self):
        return {"accountName": "Ann"}

    homes = 0

    def get_home(self, limit):
        Client.homes += 1
        if Client.homes > 2:
            raise SignInExpired
        mix = {"playlistId": "RDTMAK5uy_x", "title": f"Mix {Client.homes}", "description": "For you"}
        return [{"title": "Mixed for you", "contents": [mix]}]

    def get_library_playlists(self, limit):
        return []


out, sys.stdout = sys.stdout, sys.stderr
settings = json.loads(sys.stdin.readline())
helper = phone_helper.Helper(out, settings, ytdlp=FakeYtDlp(), ytmusic=FakeMusic())
helper._account._make_music = lambda s: Client()
helper.serve(sys.stdin)
