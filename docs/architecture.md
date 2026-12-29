# Architecture

## Stack

| Part | Choice | Why |
|---|---|---|
| PC app | Python 3.11+, PySide6 (Qt) | One toolkit gives the window and audio playback. |
| Bluetooth on the PC | Python's own RFCOMM sockets, plus a few Windows calls through ctypes | They block, which is what `ByteStream` wants. Qt's need an event loop and buffer writes without limit. |
| YouTube on PC | yt-dlp as a separate program, with Deno | yt-dlp now needs a JavaScript runtime for YouTube; `pip` installs both. A separate program can be cancelled and updated alone. |
| YouTube Music search | ytmusicapi, falling back to yt-dlp | yt-dlp's music search returns only titles. ytmusicapi adds artist, album and length. |
| Account pages | The browser's sign-in, with ytmusicapi and yt-dlp | OAuth no longer works for either (ytmusicapi issue 813, yt-dlp's wiki). Google's official YouTube API has no mixes. See `docs/account.md`. |
| Phone app | Kotlin, native Android | Bluetooth, background playback and the camera are all Android APIs. |
| yt-dlp on the phone | youtubedl-android 0.18.1 | Its package contains Python 3.12 and QuickJS, and can update yt-dlp in place. Its README still says Python 3.8; the package itself was checked. |
| Pairing and encryption | Noise framework (IKpsk2, IK) | Published and analysed, with test vectors for both platforms. |

youtubedl-android is GPL-3.0, so TuneLink is too. Google Play does not accept YouTube downloaders, so the phone app is installed directly
(from the PC with ADB, or by allowing unverified apps on the phone).

## Shape of the PC code

    core/   model.py  shared types        store.py  library, playlists, merging
            score.py  song scores, smart shuffle
            secrets.py  encrypted files
    media/  service.py  search, download  ytdlp.py  runs yt-dlp
            pages.py  albums, artists, playlists
            account.py  the person's own pages     feed.py  yt-dlp with their sign-in
            saved_pages.py  the last account pages
    link/   stream.py  what Bluetooth must provide   secure.py  encrypted channel
            pairing.py  QR code                      session.py  sync, copy, stream
            keys.py  this device's key               manager.py  links to all paired devices
    bluetooth/  listener.py  waits for the phone   windows.py  Windows calls
            obex.py, speed.py  the speed test
    wifi/   links.py  Wi-Fi beside Bluetooth     dial.py  reaching the phone
    ui/     window.py  sidebar, history, messages    controller.py  what a person can do with songs
            pages.py, settings.py, devices.py        player.py  queue, shuffle, repeat
            theme.py, icons.py, art.py  the look     devices_stream.py  plays from a device

`link/stream.py` defines `ByteStream`: read exactly n bytes, write, set a timeout, close.
Everything above it is finished and does not know what carries the bytes.

## The Windows package

`pc/packaging/build_windows.py` puts together the official Python from nuget.org (checksum pinned),
the dependencies in `pyproject.toml`, and this app. A new dependency is picked up by itself. A new
**Qt module** must be added to `QT_MODULES` there, because unused parts of Qt are left out.

`media/updater.py` checks PyPI for yt-dlp and ytmusicapi at most every six hours, installs a newer
version beside the library, tries it out, and only then uses it.

To check a build on Linux, Wine 9 can start it from a clean environment (`env -i`), with stand-ins for
two things that Wine lacks and Windows 10 has: `icuuc.dll`, and colour profiles in `mscms.dll`.

## yt-dlp arguments both platforms use

- Search: `--flat-playlist --playlist-end N -J -- ytsearchN:<words>`
- YouTube Music without ytmusicapi: `https://music.youtube.com/search?q=<words>#songs`
- Download: `--no-playlist -f "ba[ext=m4a]/ba[ext=webm]/ba" -- <url>`

Audio is stored as YouTube serves it. Nothing is re-encoded, so ffmpeg is not needed.

## What Bluetooth can carry

Classic Bluetooth (RFCOMM) is the right kind: Low Energy is slower. Its radio tops out near 2 to 3 Mbit/s, and one published measurement of a serial link shows
1.4 to 1.6 Mbit/s. The table assumes 1.5, and 128 kbit/s songs of four minutes (3.8 MB):

| Task | Time |
|---|---|
| Stream a song | needs under a tenth of the link |
| Copy one song | about 20 seconds |
| Copy 100 songs | about 35 minutes |
| Copy 1,000 songs | about 6 hours |

These are estimates until measured on the real devices. Bluetooth headphones share the same radio.

## Optional Wi-Fi

`wifi/` opens a second, complete `LinkSession` beside the Bluetooth one. `WifiLinks.fetch_file` starts on
Bluetooth, moves over when Wi-Fi opens and back when it drops. How the devices find each other and what
is revealed to the network: `docs/protocol.md`.

It stays on Bluetooth when Bluetooth never connected first, when the router keeps its devices apart (guest
networks often do), when a VPN captures local addresses, or when the network hands out addresses outside
the private ranges. Joining the PC to the phone's hotspot gets around the router.
