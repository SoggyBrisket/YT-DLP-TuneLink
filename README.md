# TuneLink

Search YouTube and YouTube Music, keep songs in playlists, and share them between a Windows PC
and an Android phone over Bluetooth.

## What works today

- PC app: search both services in one page, open albums, artists and playlists, library, playlists
  (create, rename, reorder, undo), download, a player with queue and repeat, like and dislike songs, and
  a smart shuffle that favours the ones you like. Seven themes. Tested with made-up search results,
  **not yet against the real YouTube**.
- Devices page in the PC app: pair with a QR code, automatic library sync, copy songs to the PC, play
  songs that are only on the phone, unpair. Tested between two simulated devices, **not yet with a
  real phone or on Windows**.
- Optional Wi-Fi for copying songs, switched on from the Devices page, off at first. Tested on one
  machine only, not over real Wi-Fi.
- Bluetooth on Windows (`pc/src/tunelink/bluetooth`): written, tested with a simulated radio only.
  `bluetooth-speed-test.bat` measures the real speed to a paired phone, without the phone app.
- Phone app: search, account pages, library and playlists, player, scores and smart shuffle, pairing with
  the PC, sync, copying and streaming. Tested against the PC's code on one machine, **not yet with a real
  phone, real Bluetooth or the real YouTube**. How to build it is in `android/README.md`.

## Run it on Windows

Unzip `TuneLink.zip` and double-click `TuneLink.bat`. It brings its own Python; nothing is installed.
Needs 64-bit Windows 10 or 11. Your library, the log and yt-dlp updates are in
`%LOCALAPPDATA%\TuneLink`, so you can replace the app folder without losing anything.

## Work on it

    cd pc
    python -m venv .venv
    .venv\Scripts\pip install -e .[dev]
    .venv\Scripts\pytest
    .venv\Scripts\ruff check src tests

To build `TuneLink.zip`, on any system with [uv](https://docs.astral.sh/uv/):

    python packaging/build_windows.py some-output-folder

Start with `docs/architecture.md`, then `docs/data-model.md` and `docs/protocol.md`. How it looks and
behaves on both devices is in `docs/design.md`.
Only download music you have the right to download.

## Licence

TuneLink is free software under the [GNU General Public License, version 3](LICENSE). The software by others
that the phone app contains is listed with its licences in [THIRD-PARTY.txt](licences/THIRD-PARTY.txt). When
a part is added or updated, update that file too: the app shows it under Settings, Licences.
