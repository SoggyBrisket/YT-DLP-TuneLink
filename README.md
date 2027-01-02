# TuneLink

Search YouTube and YouTube Music, keep songs in playlists, and share them between a Windows PC
and an Android phone over Bluetooth, or over your home network.

## What works today

- PC app: search both services in one page, open albums, artists and playlists, library, playlists
  (create, rename, reorder, undo), download, a player with queue and repeat, like and dislike songs, and
  a smart shuffle that favours the ones you like. Seven themes. Tested with made-up search results,
  **not yet against the real YouTube**.
- In both apps a song plays as soon as its first part is here, without being saved. The last 15 (or 5 to 100) stay for a
  while, and Save keeps one.
- In both apps songs play about equally loud without changing the files, a sleep timer stops the music, and Settings
  has tabs. In the PC app the keyboard's keys for playing also work behind other windows.
- Both apps save the library, scores and settings to a backup file, and bring back what is missing. The music itself
  isn't in it. Tested with made-up libraries.
- Both apps save each song's cover, details and, where there are any, lyrics, and pass them on when they
  sync. They work offline, and new m4a files carry them inside. Lyrics come from YouTube Music, then from
  [LRCLIB](https://lrclib.net), which is sent the song's title, artist, album and length; Settings can turn
  that off. Tested with made-up answers.
- Lyrics can be translated, line by line, if you press Translate. Google Translate then gets the words of the song.
- Podcasts in the PC app: add YouTube channels, and new episodes are downloaded as video, up to 1080p. They stay until
  they are watched, and 14 days after that (7 to 30 can be chosen). TuneLink keeps looking while its window is
  closed. Tested with made-up channels, **not yet against the real YouTube**.
- Plugins in the PC app, added on the Plugins page. Those that are really from here say "Signed by TuneLink", and show
  the public key `+3aUBfjpc1hNdx8sKet0vvbsPzEY036d1Vb99uuS3NU=` under the mouse. The first plays your music through your microphone, together with
  your voice, for the voice chat of games. It needs [VB-CABLE](https://vb-audio.com/Cable/), a free driver by VB-Audio.
  Tested with simulated devices, **not yet with the real driver or in a game**.
  Another takes background noise out of your microphone. A third says which song is playing around you or on the PC,
  and only listens when you press its button. It asks Shazam in an unofficial way, so it may stop working.
  Music videos shows the video of the song that plays in place of its large cover, **not yet tried with real YouTube
  videos**.
- Import music files that you already have, from any folder on the PC or the phone. TuneLink copies them and leaves yours as
  they are. MP3, M4A, FLAC, Ogg, Opus, WAV and WebM; details, covers and lyrics come from the files. On the phone, choosing
  files is **not yet tried on a real one**.
- Devices page in the PC app: pair with a QR code, automatic library sync, copy songs to the PC, play
  songs that are only on the phone, unpair. Tested between two simulated devices, **not yet with a
  real phone or on Windows**.
- Songs saved on the phone are copied to the PC by themselves while the two are connected. Settings on the PC
  can turn that off. Tested between simulated devices only.
- Optional Wi-Fi for copying songs, switched on from the Devices page, off at first. Tested on one
  machine only, not over real Wi-Fi.
- Pairing and connecting over the home network, for a PC without Bluetooth: the Devices page offers it. Tested on one
  machine only.
- Bluetooth on Windows (`pc/src/tunelink/bluetooth`): written, tested with a simulated radio only.
  `bluetooth-speed-test.bat` measures the real speed to a paired phone, without the phone app.
- Phone app: search, account pages, library and playlists, player, scores and smart shuffle, pairing with
  the PC, sync, copying and streaming, and updates from this page's releases. Tested against the PC's code
  on one machine, **not yet with a real phone, real Bluetooth or the real YouTube**. How to build it is in
  `android/README.md`.
- Watch app for Wear OS, a remote control for the phone app: play, skip, like and dislike with the score, save, the crown
  as the volume, and lyrics that follow the song. It can be told what to do: pause, next, like, or "play" and a name
  ("Say it", or the icon TuneLink Voice; English only). Tested on a virtual watch and against the phone app's code, **not yet with
  a real watch**.
- Hand a Bluetooth headset between the phone, the watch and PCs with one press. Off until you switch it on, on the phone's
  Devices page; PCs need the plugin Headset. Tested with a pretended headset, **not yet with a real one**.

## Put it on a watch

Install TuneLink on the phone first. Then download `TuneLink-watch-install.bat` from the
[releases](https://github.com/SoggyBrisket/YT-DLP-TuneLink/releases) on a Windows PC, open it, and follow what it says.
The watch and the PC have to be on the same Wi-Fi. That is needed once: later the watch app offers new versions by itself.
If it can't install one, the phone app can: under Devices, over Wi-Fi with a code from the watch (**not yet tried with a
real watch**).

## Run it on Windows

Download `TuneLink-…-setup.exe` from the [releases](https://github.com/SoggyBrisket/YT-DLP-TuneLink/releases)
and open it. Needs 64-bit Windows 10 (version 1809 or newer) or 11. You choose the folder, and get a
Start menu entry and, if you like, a desktop shortcut. It installs for your Windows user, without an
administrator. The installer has no paid certificate, so Windows may warn that it doesn't know it.

TuneLink looks for new versions on the releases page and installs one when you press **Update and restart**.
You can turn that off in Settings. Your library, the log and yt-dlp updates are in
`%LOCALAPPDATA%\TuneLink`; updating keeps them, and so does uninstalling.

## Work on it

    cd pc
    python -m venv .venv
    .venv\Scripts\pip install -e .[dev]
    .venv\Scripts\pytest
    .venv\Scripts\ruff check src tests

To build the installer, on Windows or on Linux with wine, with [uv](https://docs.astral.sh/uv/):

    python packaging/build_windows.py some-output-folder

Start with `docs/architecture.md`, then `docs/data-model.md` and `docs/protocol.md`. How it looks and
behaves on both devices is in `docs/design.md`.
Only download music you have the right to download.

## Licence

TuneLink is free software under the [GNU General Public License, version 3](LICENSE). The software by others
in the phone app is listed with its licences in [THIRD-PARTY.txt](licences/THIRD-PARTY.txt), and in the Windows
app in [WINDOWS.txt](licences/WINDOWS.txt). When a part is added, update them too: the apps show them under Settings.
