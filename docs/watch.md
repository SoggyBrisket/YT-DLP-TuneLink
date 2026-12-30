# The watch app

A remote control for TuneLink on the phone, for Wear OS 3 (API 30) or newer. It holds no songs and no library, and
does nothing while it isn't open. The code is in `android/watch` (what needs a watch), `android/screens/src/watch`
(its pages) and `tunelink.watch` in `android/phone` (both ends of the conversation).

## How they talk

Google Play services keep the connection between a watch and its phone, encrypted, and hand messages only to an app
with the **same id and signing key** on the other side. Google's own library for it isn't free software, so `PlayLine`
asks Play services through [microG's](https://github.com/microg/GmsCore), which is (Apache License 2.0). That library
does only what `PlayLine` uses: finding devices and sending messages. Its listeners aren't there, so messages come in
through a service on each side (`WatchService`, `PhoneService`), which Play services also start when the app is closed.
microG's own service only answers to `BIND_LISTENER`, which Google stopped using in 2016, so `MessageService` answers to
today's actions too. Without that, Play services find the app, get nothing, and drop its messages without a word (0.6.0).

Every message is one JSON object, except where the table says otherwise. A field or button that the other side doesn't know is passed over,
so the two apps may have different versions. Names and values below never change their meaning.

| Path | From | What |
|---|---|---|
| `/tunelink/hello` | Watch | Empty. The app is open there: sent at once and every 10 seconds. The phone answers with `now` |
| `/tunelink/bye` | Watch | Empty. It was closed |
| `/tunelink/do` | Watch | `act`, `song`, `value`: a button |
| `/tunelink/words` | Watch | The id of a song as plain text. The phone answers with `lyrics` |
| `/tunelink/picture` | Watch | The id of a song in the queue as plain text. The phone answers with `cover` |
| `/tunelink/now` | Phone | All that the watch shows, whenever it changes. Between two of them the watch lets the time run by itself |
| `/tunelink/lyrics` | Phone | `song`, `text` (null if there are none), `timed`, `source`, as in `docs/data-model.md` |
| `/tunelink/cover` | Phone | Not JSON: the number of the cover, a line break, and a square JPEG of at most 80,000 bytes, or nothing if the phone can't get it |

`now` has `song` (`id`, `title`, `artist`, `score`, `unsaved`, `words`, `cover`) or null, `playing`, `waiting`, `position`, `duration`,
`repeat`, `smart`, `next`, `volume`, `loudest` and `theme`. `words` is a number that changes with the lyrics, or null.
`cover` is the number of the song's picture, the same for songs with the same one, or null. The watch keeps the last eight pictures and
asks only for others.

- `act` is one of play, pause, next, previous, like, dislike, save, smart, repeat, volume, seek. A like, dislike, save or
  seek counts for the song in `song`, the one the person saw, even if another plays by now.
- The phone looks twice a second for changes, only while a watch said hello in the last 25 seconds.
- The watch shows play, pause and the volume at once, and lets the phone's word on them count again after 1.2 seconds.

## Installing and updating

The watch has no browser, so the first time `watch-install.bat` puts it there from a Windows PC with Google's adb. It opens a window (WPF,
which every Windows has) with the steps; a worker behind it does the downloads and talks to the watch.
After that the watch app looks at the same GitHub releases as the phone, for `TuneLink-watch-<version>.apk`, with the same
code (`Updates`, `PackageUpdater`). Its connection is the phone's over Bluetooth, or its own Wi-Fi. Raise the version of both apps together.

## How it is checked

- `WatchTest` connects the watch's code to the real phone app's code with a pretended radio, and draws every page.
- `WatchAppTest` runs on a virtual watch on GitHub with a pretended phone: buttons, swipes, the crown, an update of itself. It also gets a message through the real Play
  services there, which can send to themselves.
- `test-watch-install.ps1` uses the install window on Windows with a pretended watch.
- **Not tried yet:** a real watch with a real phone. Two virtual devices can only be paired by hand, with a Google account.
