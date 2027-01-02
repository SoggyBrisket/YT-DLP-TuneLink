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
            secrets.py  encrypted files          podcasts.py  channels and episodes, in their own file
    media/  service.py  search, download  ytdlp.py  runs yt-dlp
            pages.py  albums, artists, playlists
            account.py  the person's own pages     feed.py  lists with their sign-in
            fetch.py  guest first, then the account     signed_in.py  a song with their sign-in
            guest.py  a yt-dlp that is kept ready for playing
            saved_pages.py  the last account pages
            finder.py  looks up covers, details, lyrics    extras.py  does so for the whole library
            played.py  songs that play while they arrive, and the last few
            incoming.py  music files that the person already has
            covers.py  saved pictures               tags.py  writes them into new m4a files
            channels.py  what a channel has published    video.py  gets one episode
            podcasts.py  looks, downloads, and clears what was watched
    link/   stream.py  what Bluetooth must provide   secure.py  encrypted channel
            pairing.py  QR code                      session.py  sync, copy, stream
            keys.py  this device's key               manager.py  links to all paired devices
    bluetooth/  listener.py  waits for the phone   windows.py  Windows calls
            obex.py, speed.py  the speed test
    wifi/   links.py  Wi-Fi beside Bluetooth     dial.py  reaching the phone
            listener.py  waits for the phone on the home network, without Bluetooth
    ui/     window.py  sidebar, history, messages    controller.py  what a person can do with songs
            pages.py, settings.py, devices.py        player.py  queue, shuffle, repeat
            theme.py, icons.py, art.py  the look     devices_stream.py  plays from a device
            backup.py  the backup file's part of Settings
            podcasts.py, watch.py, podcast_desk.py  episodes    background.py  without the window
            playerbar.py  the player at the bottom   waiting.py  the line about the song that comes
            plugins.py, plugin_desk.py  the Plugins page, and what is on
            cover.py  the large cover, or a plugin's video in its place
    plugins/ package.py  reads and unpacks one     featured.py  the signed list on GitHub
            signing.py  whether one is really TuneLink's
            host.py  runs one as a program of its own

`link/stream.py` defines `ByteStream`: read exactly n bytes, write, set a timeout, close.
Everything above it is finished and does not know what carries the bytes.

## Plugins

Only on the PC. TuneLink comes with none, and none is on until the person switches it on.

- **Featured plugins** are on the repository's `plugins` branch, with their source, their tests and `featured.json`.
  That list has each version's SHA-256 and is signed with a key of its own, which isn't on GitHub. TuneLink refuses
  a list with a wrong signature or a lower number than the last one. The list can also switch off a bad version.
- **Signed by TuneLink.** Each plugin also has a signature of its own, `tunelink.sig`, made with the same key. It is for
  the names and the SHA-256 of all its files, so it holds for a copy from anywhere, and one changed, added or missing
  file breaks it. `signing.py` checks what is installed when TuneLink starts and whenever the list arrives. Only then
  the badge shows, with the public key under the mouse. A plugin without it works as before. The list repeats each
  signature, for those that were installed before there were any. Python's caches are deleted from a signed plugin's
  folder, and plugins run with `-B` so that they don't come back.
- **Checking runs nothing.** `package.py` reads the zip in memory as plain bytes: no import, no pickle, no other
  program. One file with an unsafe name or type refuses the whole plugin. What counts as code is judged by the files
  in it, not by what the plugin says. Only a lone `recipe.json` is "just rules", and this version refuses those.
- **Before installing**, the person sees that it runs code, what it asks for and what it needs first.
- **Running.** Each one is a program of its own, in TuneLink's Python with `-I`. It isn't locked in: it can do what the
  person can. A plugin describes its panel as data and TuneLink draws it. The messages are in `host.py`. If a plugin
  breaks or hangs, the music goes on.
- **Its settings** are in the library's local settings and don't sync.

`music-mic` mixes the microphone with TuneLink's sound (`Player.share_sound`) into VB-CABLE, a driver that the person
installs from VB-Audio. Tested on Linux with simulated devices, **not yet on Windows with the real driver or in a game**.
With a talk button, the voice only goes through while the button is held, and the music is lower meanwhile. The
plugin asks Windows for the state of that one button and hooks nothing.

`noise-filter` cleans the voice with RNNoise. Plugins that change the voice share one microphone and one cable
through `shared/mic_path.py` on that branch, so the music is added after the filter.

`song-finder` listens after a press, makes a fingerprint on the PC and asks Shazam in an unofficial way. No recording
leaves the PC. Checked against the real Shazam, but **the PC's own sound is not yet tried on Windows**.

`headset` hands a Bluetooth headset to the phone or watch. It is the first that talks to linked devices: `docs/headset.md`.

`world-radio` has a window of its own with a map, and plays the stations itself. Its stations come from Radio Browser and
are asked for only once the map is near and stands still. **Not yet tried on real Windows with sound.**

`music-video` puts the video of the song in place of the large cover (`ui/cover.py`). **The song is what sounds**, so
play, seek, volume, lyrics, the sleep timer and other plugins work as ever, and the silent video follows it. The plugin
finds the artist's video on YouTube Music by the song's name and asks yt-dlp as a guest where it is. It compares how
the loudness of both goes up and down (`match.py`) to find where each part of the song is in the video, as videos have
scenes before or within the song. If the first video has another recording, the second is tried. The picture is read in
pieces of 1 MB when the player gets there, and passed on over 127.0.0.1. Nothing is written to disk. It asks only while
the large cover is on the screen, and leaves YouTube alone for an hour once that wants fewer questions.
**Only tried with made-up videos**: YouTube isn't reachable where it was built.

- **Version 6 of the messages** lets a plugin show a silent video from this PC on its own page, which only runs while
  the page is open, and, with the permission `song`, ask for any song on this PC to show there what it does.
- **Version 5 of the messages** has a permission `cover`: a video from this PC in place of the large cover, with where
  the song is in it. `song` also tells the song's file, once it is all here, and whether the large cover is shown.
- **Version 4 of the messages** has a permission `song`: which song plays, whether it plays, and its lyrics. A plugin
  with it can also go on to the next song. It also says where TuneLink keeps its newer yt-dlp.
- **Version 3 of the messages** lets a plugin with sound of its own pause TuneLink's.
- **Version 2 of the messages** (TuneLink 0.10) lets a plugin open TuneLink's search within 3 seconds of a press on its
  card, and ask another plugin for what that one `offers` in its `plugin.json`. A plugin that needs it says
  `"tunelink_plugin": 2`, and older apps don't show it.
- **One plugin asking another** is refused until the person allows it. The first attempt puts a switch on the card of
  the plugin that was asked, one for each that asks, and it is off. Allowing doesn't switch a plugin on.

## Podcasts

Only on the PC so far. Channels and episodes are in `podcasts.db`, beside the library and not in it: they don't
sync, and TuneLink before 0.7 refuses a sync with a kind of record it doesn't know. The videos are in `podcasts`.

- **Looking.** About every 30 minutes, each channel's feed (`feeds/videos.xml`): one small request, without
  yt-dlp. It holds the 15 newest and fails for hours on some days. So the channel's pages stand in when it has
  failed for 3 hours, at most every 6 hours, and when more came than the feed holds.
- **What is an episode** (`Kind`). Many channels have more than their podcast. In this order: what stands under the
  channel's Podcasts tab, its one playlist with "podcast" in the name, videos whose titles are counted ("PKA 836", then
  "PKA 835"), and else all its videos. A playlist without anything new for 120 days doesn't win over counted titles. The
  person can choose another playlist, words, or everything, and new episodes follow that. Other videos of the
  channel are remembered with `member` off, and not shown.
- **Playlists** are read to their end once, and later only their first 100 if new ones appear at the top. A new video in the feed
  is looked up there at once, and every 2 hours for 3 days, since some channels add it later.
- **Removed playlists.** A playlist counts as gone when YouTube says so for it ("does not exist", "is private") and the
  channel's own lists can be read and don't have it. Any other failure is taken for a passing one, and nothing changes.
  The other chosen playlists go on. Without any left, the episodes are recognised as for a new channel, and what came
  since the last good look still downloads. The channel says what happened until the person has seen it (`gone`).
- **Dates.** The feed has exact ones. YouTube's pages only say "3 years ago" (`rough`; yt-dlp's `approximate_date`), so
  within that the page's order counts. Before 0.6.3 pages had no dates, and a channel's videos and livestreams were
  laid into each other, which put 15-year-old streams among the newest videos.
- **What is downloaded** is what appeared after the channel was added. Everything else is listed under Older
  episodes. Shorts and videos under 10 minutes are left out, unless Settings says otherwise.
- **Downloading.** One at a time, as a guest. `yt-dlp -J` looks, `video.choose` picks the sharpest picture up to the
  chosen height (H.264 first, which most PCs decode in hardware) and the original language, and yt-dlp downloads
  with `--load-info-json`, so YouTube is asked once. PyAV puts picture and sound into one MP4 without
  re-encoding. A refusal stops all of it for an hour, also one that a song got.
- **Together with songs.** New episodes don't start while the song queue asks YouTube for one song after the
  other; they do while it is paused. An episode that the person asked for doesn't wait, and one that is
  already coming goes on, since YouTube counts the questions and not the bytes.
- **The account** is used for one episode, when its button is pressed. Never by itself.
- **Clearing.** Only an episode that counts as watched (90%, or marked by hand), isn't kept, and isn't open is
  deleted, after the chosen days. When the room is used up, downloads wait and a message says so. Nothing
  unwatched is deleted to make room. After the number of days was changed, nothing is deleted for a day.
- **Without the window.** With at least one channel, closing the window leaves an icon beside the clock, and an
  installed TuneLink starts with Windows (`--hidden`; the entry in the Run key is removed by uninstalling).
  Settings can switch that off. `OneInstance` makes a second start show the first.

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

### All songs about equally loud

`media/loudness.py` and the phone's `play/Levels.kt` measure each song once (EBU R 128), as soon as all of it is here,
and keep the result in `loudness.txt` on that device. The player then turns the song down or up to -16 LUFS. Only the
volume it is played with changes, never the file. A song that isn't measured yet is taken for -10 LUFS, and glides
to its own volume. The next song is measured ahead. On the phone a song never gets louder than its file, on the PC
only as far as the person's volume leaves room. Sound that plugins get (`Player.sound`) is evened out too.

### Why a song takes a while to start

YouTube refuses a song's sound until the ads before it would be over or could be skipped: about 5 seconds for one,
up to 40 for two in a row. yt-dlp reads that time from YouTube's answer and waits. Getting around it would mean
posing as a client without ads, which TuneLink doesn't do. So the next song is got ready early, the time shows, and something else plays meanwhile: on the PC `ui/player.py`
puts the coming queue aside (`_coming`), on the phone `play/Waiting.kt` does, with ExoPlayer behind its `Deck`. On
the phone, `PlayedSongs` lets the picked song go first, and ExoPlayer's own look ahead waits. Android's media keys
reach the same code through `AndroidPlayer.forAndroid`.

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
   Of a video's still the plain JPEG is taken, because the address in a search gives a WebP, which can't be written
   into the file. A plugin is told where the saved cover lies, so a streamed song has one there too.
3. If YouTube Music has no lyrics with times, [LRCLIB](https://lrclib.net) is asked, a free lyrics site that needs no key.
   **It is sent the song's title, artist, album and length, and like any website it sees the internet address
   of the device.** Nothing else is sent. A switch in Settings turns this off; it is on at first. Its
   documentation names no request limit and no terms of use (looked up in December 2026).

   Without times lyrics can't follow the song, so LRCLIB's timed ones win over YouTube Music's plain ones. It
   refuses a song whose album has another name there, so it is asked once more without the album; the length
   must still agree within 2 seconds.

**Translations** (`media/translate.py`, on both devices) come from Google Translate, and only while the person has
Translate switched on and looks at lyrics that aren't surely in their language. The address is the one that Google's
own browser tools use. It needs no key, but isn't documented, so it can stop working: then the lyrics say so and stay
as they are. **It is sent the words of the song and the language to translate to, and sees the internet address of
the device.** No title, no account. The answer is kept with the song.
Google also names a language for each line, but often a wrong one, so that decides nothing: a line has no translation
only if Google gives the same words back. Lines in Chinese characters are sent as Japanese if the song has kana, or
else as Chinese.

A download looks these up at the same time and waits at most 10 seconds for them. They are saved, and written
into the file if it is an m4a, before its SHA-256 is taken. Files that were already saved, and other types, are
left as they are. `media/extras.py` and the phone's `Extras.kt` give songs that are already in the library what
they lack: one song every 3 seconds, downloaded ones first, with longer and longer pauses while offline. The
phone does so only while the app is open or playing. Having no lyrics is normal and never shown as an error.

A cover is about 50 KB, so Bluetooth carries one in under half a second, and those of 1,000 albums in a few
minutes. The figure is an estimate.

## Importing music files

`media/incoming.py` on the PC and `Imports.kt` on the phone turn files that the person already has into songs of the
library. The phone's helper runs the PC's `read_song` and `SongIndex`, so both read tags and recognise songs alike.

- **The files are only read.** The library gets a copy, in the music folder like any download. So it goes on working when
  the originals move, at the price of the room. An import stops when less than 300 MB would stay free.
- The id is `file:` and the SHA-256 of the file, so the same file imported on both devices is one song.
- **Types**: MP3, M4A, Ogg, Opus, FLAC, WAV, and WebM without a picture. WMA, AAC without a container, AIFF and others are
  refused by name, because the protocol has no type for them or Android can't play them. Apple Lossless is taken on the PC
  only: Android's list of formats (looked up in December 2026) doesn't have it. Copy-protected files are refused.
- **Tags** give title, artists, album, year, lyrics and the cover. Without a title the file's name is used: "01 - Artist -
  Title". A cover over 512 KB or of another type is made smaller. On the PC, `cover`, `folder`, `front` or `album` as .jpg or
  .png beside the songs counts too.
- **Already there**: a song with the same title and artist and within 3 seconds in length isn't imported again, also when it
  came from YouTube. Two files from different albums both stay. If that song's sound isn't on this device, it gets
  the file's.
- What is still missing is looked up as for other songs, if the file names an artist: YouTube Music is searched for title and
  artist, and only a song that is the same by the rule above counts. LRCLIB is asked by the same switch as always.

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

The phone copies the PC's songs the same way, unless "Copy songs from the PC" is switched off. So two phones
linked to one PC end up with each other's songs, by way of the PC. Neither copies a song at the lowest score
(-100) by itself. A deleted song isn't in the library, so it isn't copied either.

These are estimates until measured on the real devices. Bluetooth headphones share the same radio.

## Optional Wi-Fi

`wifi/` opens a second, complete `LinkSession` beside the Bluetooth one. `WifiLinks.fetch_file` starts on
Bluetooth, moves over when Wi-Fi opens and back when it drops. How the devices find each other and what
is revealed to the network: `docs/protocol.md`.

For a PC without Bluetooth, `wifi/listener.py` takes the place of `bluetooth/listener.py`, and its link is the only one.

It stays on Bluetooth when the router keeps its devices apart (guest
networks often do), when a VPN captures local addresses, or when the network hands out addresses outside
the private ranges. Joining the PC to the phone's hotspot gets around the router.
