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
| `/tunelink/do` | Watch | `act`, `song`, `value`, `player`: a button |
| `/tunelink/words` | Watch | The id of a song as plain text. The phone answers with `lyrics` |
| `/tunelink/version` | Watch | `version` of the app there, `newer` if it knows of one, `step` (none, checking, downloading, installing), `bytes`, `total`, `problem`: the answer to `update`, news while an update runs that the phone asked for, and once after an update |
| `/tunelink/picture` | Watch | The id of a song in the queue as plain text. The phone answers with `cover` |
| `/tunelink/headset` | Both | Handing over a headset, see `docs/headset.md` |
| `/tunelink/say` | Watch | What the person said, as plain text. The phone does it and answers with `said` |
| `/tunelink/said` | Phone | What it did, or why not, as plain text |
| `/tunelink/now` | Phone | All that the watch shows, whenever it changes. Between two of them the watch lets the time run by itself |
| `/tunelink/update` | Phone | `go`: true if the watch should update itself now, false if the phone only wants to know the version |
| `/tunelink/lyrics` | Phone | `song`, `text` (null if there are none), `timed`, `source`, as in `docs/data-model.md` |
| `/tunelink/cover` | Phone | Not JSON: the number of the cover, a line break, and a square JPEG of at most 80,000 bytes, or nothing if the phone can't get it |

`now` has `song` (`id`, `title`, `artist`, `score`, `unsaved`, `words`, `cover`) or null, `playing`, `waiting`, `position`, `duration`,
`repeat`, `smart`, `next`, `volume`, `loudest`, `theme`, `player`, `others`, `gone` and `kind`. `words` is a number that changes with the lyrics, or null.
`cover` is the number of the song's picture, the same for songs with the same one, or null. The watch keeps the last eight pictures and
asks only for others.

- `act` is one of play, pause, next, previous, like, dislike, save, smart, repeat, volume, seek, player. A like, dislike, save or
  seek counts for the song in `song`, the one the person saw, even if another plays by now.
- The phone looks twice a second for changes, only while a watch said hello in the last 25 seconds.
- The watch shows play, pause and the volume at once, and lets the phone's word on them count again after 1.2 seconds.

## Speaking to it

Gemini on the watch can't pick a song in TuneLink: only a few services that Google has chosen get that, and the way for
other apps (AppFunctions) is a preview that runs through Play's console, which an app installed from GitHub has no part
in. Wear OS also offers apps no voice commands of their own. So the watch app listens itself, with the watch's speech
input, and the phone does what was said (`Spoken`):

- **Say it**, at the top of the watch's last page, or **TuneLink Voice**, a second icon in the watch's list of apps that
  listens at once. "Hey Google, open TuneLink Voice" should open it.
- pause, resume, next, previous, like, dislike, save, shuffle on/off, repeat (all, off), volume up/down.
- "play" and a song, artist, album or playlist of the library. Anything else is searched on YouTube Music.
- The commands act on what the watch shows, also a PC. A song can only be picked on the phone.
- English only.

Gemini's own "pause" and "next" go to whatever Android says is playing on the phone, without this. A linked PC isn't
known to Android, so those don't reach it.

## A PC that is linked to the phone

The phone stays the watch's only partner. While a watch is open, it asks the linked PCs what they play, shows that on the
watch and passes the buttons on (`Computers`; on the PC `tunelink/ui/remote.py`; messages in `docs/protocol.md`).

- `player` (`id`, `name`) is the device that the watch is about, and null if there is only the phone. The phone's id is
  `phone`. `others` are those it could change to. `kind` is `song` or `episode`; in an episode, previous and next skip.
- The watch belongs to the device that **started playing last**, or that the person chose on the watch since (`act` player).
  One song after another is no start: up to 2 seconds of silence don't count. Both sides send how long ago it was, not a
  time, because clocks differ.
- A press names the `player` it was meant for, and goes there even if the watch has changed to another meanwhile.
- **Never stale.** A PC that isn't connected, or leaves a question or button unanswered for 4 seconds, is `gone`: the watch
  says so and offers the others. If something else plays, the watch changes to that. `song` is null then, so that an older
  watch app shows nothing either.
- **Staying connected.** The phone app keeps a link to a PC while it lasts, but only looks for one that is lost while it is
  in sight or plays. An open watch counts too (`Devices.isWatched`), and has it try at once. Nothing is asked and nothing is
  dialled for this while no watch is open, so a closed watch app costs the battery nothing extra. While one is open, the
  phone's processor stays awake (`WatchService`), or it would answer late in a pocket.

## Installing and updating

The watch has no browser, so the first time `watch-install.bat` puts it there from a Windows PC with Google's adb. It opens a window (WPF,
which every Windows has) with the steps; a worker behind it does the downloads and talks to the watch.
After that the watch app looks at the same GitHub releases as the phone, for `TuneLink-watch-<version>.apk`, with the same
code (`Updates`, `PackageUpdater`). Raise the version of both apps together.

- **The person starts it** on the watch's last page, or in the phone app under Devices, where the watch app's version is. The
  phone only says so (`update`): the watch fetches and installs the file itself (`SelfUpdate`), as a job, because Android
  stops an app that isn't in sight. An older watch app doesn't answer, and then the phone shows no button.
- **Over Wi-Fi.** While the phone is near, Wear OS leaves Wi-Fi off and sends everything over Bluetooth through the phone,
  which is slow. So the watch asks for Wi-Fi while it downloads (`WifiRoad`), and only uses the phone's connection if there
  is none within 15 seconds or it doesn't lead to GitHub. Nothing goes from phone to watch over the home network, so a VPN
  on the phone doesn't matter.
- **It ends.** Android doesn't always say how an install went. After a minute without a word, TuneLink offers Update again,
  and with that the phone's button is back (`Updates.endIfSilent`). A refusal shows Android's own reason, also if it comes
  late or after Android ended the app.
- **From the phone, without the watch's own TuneLink.** If that one can't update itself, the Devices page also installs over
  Android's wireless debugging (`WatchInstall`, `WirelessDebugging`, with the library Kadb), as `watch-install.bat` does from a
  PC. The person switches it on and types the watch's code; the phone finds the rest on the home network, or asks for it. The key is new each time and never stored,
  and afterwards wireless debugging is switched off. Needs Android 10 on the phone, and no VPN that blocks the home network.
- **Small.** R8 takes out what the watch app never uses, and the code in the APK is compressed. `keep.pro` keeps microG whole,
  because it reads messages by the names of its fields.

## How it is checked

- `SpokenTest` checks what is understood and found. `WatchTest` connects the watch's code to the real phone app's code with a pretended radio, and draws every page.
- `WatchAppTest` runs on a virtual watch on GitHub with a pretended phone: buttons, swipes, the crown, an update of itself. It also gets a message through the real Play
  services there, which can send to themselves.
- `small-app.py` then uses the small app, as it is released: it finds the newest release on GitHub and gets it over the virtual watch's Wi-Fi, until
  Android refuses it for its key. `WatchAppTest` runs on an app with everything in it, because the tests need parts that the small one lacks.
- `WirelessDebuggingTest` has the virtual fold pair with itself, by the code on Android's own page, and install an app.
- `test-watch-install.ps1` uses the install window on Windows with a pretended watch.
- `WatchTest` also pairs with the PC's real link code in a process of its own, and `test_ui_remote.py` tests the PC's side with its real window.
- **Not tried yet:** a real watch with a real phone, and controlling a PC over real Bluetooth. Two virtual devices can only be paired by hand, with a Google account.
