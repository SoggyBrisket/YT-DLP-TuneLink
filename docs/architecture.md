# Architecture

## Stack

| Part | Choice | Why |
|---|---|---|
| PC app | Python 3.11+, PySide6 (Qt) | One toolkit gives the window and audio playback. |
| Bluetooth on the PC | Python's own RFCOMM sockets, plus a few Windows calls through ctypes | They block, which is what `ByteStream` wants. Qt's need an event loop and buffer writes without limit. |
| YouTube on PC | yt-dlp as a separate program, with Deno | yt-dlp now needs a JavaScript runtime for YouTube; `pip` installs both. A separate program can be cancelled and updated alone. |
| YouTube Music search | ytmusicapi, falling back to yt-dlp | yt-dlp's music search returns only titles. ytmusicapi adds artist, album and length. |
| Account pages | The browser's sign-in, with ytmusicapi and yt-dlp | OAuth no longer works for either (ytmusicapi issue 813, yt-dlp's wiki). Google's official YouTube API has no mixes. See `docs/account.md`. |
| Covers, details and lyrics | YouTube Music through ytmusicapi, then LRCLIB for lyrics | See below. |
| Tags in audio files | Mutagen | Pure Python, writes m4a without touching the sound, and youtubedl-android already contains it. |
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
            account.py  the person's own pages     feed.py  lists with their sign-in
            fetch.py  guest first, then the account     signed_in.py  a song with their sign-in
            guest.py  a yt-dlp that is kept ready for playing
            saved_pages.py  the last account pages
            finder.py  looks up covers, details, lyrics    extras.py  does so for the whole library
            played.py  songs that play while they arrive, and the last 15
            covers.py  saved pictures               tags.py  writes them into new m4a files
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
It also collects the licences, and fails if a part has none. `windows.iss` turns the result into an
installer. The program is in `{app}\app`, and an update replaces all of `{app}\app\python`.

`releases.py` looks at the GitHub releases for the highest version that has an installer, so releases
for the phone only, or without files, are passed over. The installer is run only if its `.sig` file is
right: a signature over the version and the SHA-256, made by the release job with the key that also signs
the Android app. The public half is in `releases.py`. If that key is ever replaced, installed copies
refuse later updates, and people have to install once by hand. The app closes before setup starts. Setup
waits for the mutex from `__main__.py` to disappear, and opens the new version at the end.
`packaging/test_installer.py` goes through all of that on a throwaway Windows machine.

`media/updater.py` checks PyPI for yt-dlp and ytmusicapi at most every six hours, installs a newer
version beside the library, tries it out, and only then uses it.

To check a build on Linux, Wine 9 can start it from a clean environment (`env -i`), with stand-ins for
two things that Wine lacks and Windows 10 has: `icuuc.dll`, and colour profiles in `mscms.dll`.

## yt-dlp arguments both platforms use

- Search: `--flat-playlist --playlist-end N -J -- ytsearchN:<words>`
- YouTube Music without ytmusicapi: `https://music.youtube.com/search?q=<words>#songs`
- Download: `--no-playlist -f "ba[ext=m4a]/ba[ext=webm]/ba" -- <url>`
- For playing also `--no-part --fixup never`, so that the file can be read while it grows. The size counts only
  if YouTube said it (`total_bytes`), because the player needs the exact one.

`media/played.py` and the phone's `PlayedSongs.kt` keep these files in `played/`, beside the folder with the
music, with `played.json` for the next start. Playing loads each song once, as it is listened to. Nothing is
done to look like another program.

### Why a song takes a while to start

YouTube refuses a song's sound until the ads before it would be over or could be skipped: about 5 seconds for one,
up to 40 for two in a row. yt-dlp reads that time from YouTube's answer and waits. Getting around it would mean
posing as a client without ads, which TuneLink doesn't do. So the next song is got ready early, and the time shows.

The rest is kept short on the PC. `media/guest.py` is a yt-dlp that keeps running, so a song doesn't wait for it to
start and load YouTube's player code. It never gets the sign-in. After a failure or a skipped song a new one takes
its place. Once YouTube has wanted a sign-in for a song, a `signed_in.py` waits too; it gets the sign-in when it is
used, for one song, and ends. Both together take some 120 MB of memory. Downloads for saving start yt-dlp as before,
and so does the phone.

The log says how long each part took, without the song: "got a song as a guest: 9.1 s (start 0.0, page 0.6, …, wait
for ads 5.0, …)", and "a song sounds 9.4 s after it was asked for".

`media/fetch.py` decides whether a song that YouTube refuses to a guest is asked for with the account
(`docs/account.md`). When a download fails, the PC's log says what yt-dlp answered, and once per run which
version it is and whether its JavaScript program starts. Cookies are taken out of that.

Audio is stored as YouTube serves it. Nothing is re-encoded, so ffmpeg is not needed.

## Covers, details and lyrics

`media/finder.py` looks them up, on both devices. **It never uses the YouTube sign-in**: it has its own
ytmusicapi client without one.

1. YouTube Music's page for the playing song gives the album, the year, the cover and often lyrics.
2. If there is no such cover, the song's own picture or the video's still is used. Pictures come only from
   ytimg.com, ggpht.com and googleusercontent.com.
3. If YouTube Music has no lyrics, [LRCLIB](https://lrclib.net) is asked, a free lyrics site that needs no key.
   **It is sent the song's title, artist, album and length, and like any website it sees the internet address
   of the device.** Nothing else is sent. A switch in Settings turns this off; it is on at first. Its
   documentation names no request limit and no terms of use (looked up in December 2026).

A download looks these up at the same time and waits at most 10 seconds for them. They are saved, and written
into the file if it is an m4a, before its SHA-256 is taken. Files that were already saved, and other types, are
left as they are. `media/extras.py` and the phone's `Extras.kt` give songs that are already in the library what
they lack: one song every 3 seconds, downloaded ones first, with longer and longer pauses while offline. The
phone does so only while the app is open or playing. Having no lyrics is normal and never shown as an error.

A cover is about 50 KB, so Bluetooth carries one in under half a second, and those of 1,000 albums in a few
minutes. The figure is an estimate.

## What Bluetooth can carry

Classic Bluetooth (RFCOMM) is the right kind: Low Energy is slower. Its radio tops out near 2 to 3 Mbit/s, and one published measurement of a serial link shows
1.4 to 1.6 Mbit/s. The table assumes 1.5, and 128 kbit/s songs of four minutes (3.8 MB):

| Task | Time |
|---|---|
| Stream a song | needs under a tenth of the link |
| Copy one song | about 20 seconds |
| Copy 100 songs | about 35 minutes |
| Copy 1,000 songs | about 6 hours |

The PC copies songs saved on the phone by itself, one at a time, once a sync is complete (`DeviceLink` in
`link/manager.py`). It waits while the phone plays a song from the PC. A copy that broke off goes on from its
`.part` file at the next connection. "Stop copying", or a full disk, pauses this until the phone connects again.
A song downloaded on the phone while connected is noticed after about a minute, because the phone announces
downloads together with covers and lyrics.

These are estimates until measured on the real devices. Bluetooth headphones share the same radio.

## Optional Wi-Fi

`wifi/` opens a second, complete `LinkSession` beside the Bluetooth one. `WifiLinks.fetch_file` starts on
Bluetooth, moves over when Wi-Fi opens and back when it drops. How the devices find each other and what
is revealed to the network: `docs/protocol.md`.

It stays on Bluetooth when Bluetooth never connected first, when the router keeps its devices apart (guest
networks often do), when a VPN captures local addresses, or when the network hands out addresses outside
the private ranges. Joining the PC to the phone's hotspot gets around the router.
