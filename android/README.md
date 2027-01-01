# Android app

Kotlin, Android 8 (API 26) or newer. It implements `docs/data-model.md` and `docs/protocol.md`.

| Folder | What | How it is checked |
|---|---|---|
| `core/` | `tunelink.core`: library, playlists, scores, smart shuffle, merging, audio folder. `tunelink.link`: pairing code, encryption, sync, copying, streaming. `tunelink.wifi`: optional Wi-Fi beside Bluetooth | Tests against the PC's real code |
| `phone/` | What the app does, without screens: search, downloads, account pages, connections, queue, settings | Tests against the PC's real code and the real Python helper |
| `screens/` | Every page, in Compose | Drawn on a computer, folded and unfolded |
| `app/` | What needs AndroidX or a phone: ExoPlayer, camera, services, sign-in page, starting Python | `AppTest` on a phone or a virtual one |
| `watch/` | The app on the watch: `docs/watch.md`. Its pages are in `screens/src/watch`, what it shares with the phone in `screens/src/shared` and `watch/src/shared` | `WatchTest` in `screens/`, `WatchAppTest` on a virtual watch |
| `device-tests/` | Runs `core`'s tests, `AppTest` and `FoldingTest` on a virtual Pixel fold | `.github/workflows/android-tests.yml` |
| `python/` | `phone_helper.py` runs the PC's `core` and `media` packages on the phone | Through `phone/` |

`core`, `phone` and `screens` need no Android SDK. `app` compiles the files of `screens` again, against
Android's Compose, so use only what Compose for the desktop 1.5.12 has too. That is the last version whose
parts are all on Maven Central.

## Building and testing

Java 17 or newer, and Python 3.11+ with the packages the PC's code needs for these tests:

    pip install noiseprotocol==0.3.1 "cryptography>=43" ytmusicapi mutagen
    cd android && ./gradlew build        # Windows: gradlew build

Set `TUNELINK_PYTHON` if `python3` isn't the right program. The build also fails on any call that
Android 8 doesn't have. The tests use SQLite 3.18, the version in Android 8. The pictures of all pages are
in `screens/build/pictures` afterwards: look at them after changing a page.

The app itself is part of the build once `ANDROID_HOME` is set, or `sdk.dir` in `local.properties`:

    ./gradlew :app:assembleDebug            # installs beside the real app, as app.tunelink.test
    ./gradlew :app:connectedDebugAndroidTest

It also packs the Python packages in `python/requirements.txt` into the app, so that takes the internet.

To test the release version on a virtual phone, sign it with any key (below) and add `-PvirtualPhone` to
`:app:assembleRelease :app:assembleReleaseAndroidTest`. That adds the parts for x86_64 processors.

### The key that signs releases

Android only installs an update that is signed with the same key as the app it replaces. If the key is lost,
the app has to be uninstalled first, and its library with it. Make it once, keep it outside the repository,
and keep a second copy:

    keytool -genkeypair -keystore tunelink.p12 -storetype PKCS12 -alias tunelink -keyalg RSA -keysize 4096 -validity 10000

`./gradlew :app:assembleRelease` signs with it when `TUNELINK_KEY_FILE` holds its path and
`TUNELINK_KEY_PASSWORD` its password. Without them the APK comes out unsigned. Raise `versionCode` for
every release, in `app/` and in `watch/`.

### Not proven yet

Tests use a local socket instead of Bluetooth, and made-up answers from YouTube. Still to be tried on a real phone:
Bluetooth and Wi-Fi with a real PC (`wifiAddresses` finds the phone's addresses by connection name), the
camera, saved covers in the notification, `DownloadService` keeping many downloads going with the screen off, an update from GitHub installing over the app, whether Google allows
signing in inside the app, playing for hours with the screen off, and a real phone's Keystore.

## Using `core`

Create one of each for the whole app, off the main thread. Every call blocks.

    val store = Store(AndroidDatabase(context))
    val audio = AudioFolder(File(context.filesDir, "audio"), store)
    val identity = IdentityFile(File(context.filesDir, "identity")).loadOrCreate()
    val connector = LinkConnector(identity, store, audio, Build.MODEL)

Connect a `BluetoothSocket` to the service UUID in `docs/protocol.md`, then:

    val stream = ByteStream(socket.inputStream, socket.outputStream, socket::close)
    val session = connector.pair(stream, PairingCode.parse(scannedText))   // the first time
    val session = connector.reconnect(stream, store.peers().first())       // after that
    session.onLibraryChanged = { session.syncLibrary() }
    session.onClosed = { /* reconnect, or show it */ }
    session.start()

For a PC without Bluetooth, `HomeNetwork().dial(address)` makes the stream, with an address from
`PairingCode.networkAddresses`.

For Wi-Fi, keep one `val wifi = WifiLinks(connector, store, onChange, onLibraryChanged)`, and call
`wifi.attach(session)` just before `session.start()`. Then ask through `wifi` instead of the session:
`wifi.copyFile(peer, f)`, `wifi.over(peer) { it.syncLibrary() }`, `wifi.over(peer) { it.read(...) }`,
`wifi.unpair(peer)`. It uses Wi-Fi when that is open and Bluetooth when it isn't. The person's switch is
`wifi.isAllowed`, on at first.

| To | Call |
|---|---|
| Sync | `session.syncLibrary()`, then `notifyLibraryChanged()` so the PC pulls too. After `LargeRemoval`, ask the person, then `syncLibrary(allowLargeRemoval = true)`, or `store.keepEverything()` and sync again |
| Tell the PC about an edit | `session.notifyLibraryChanged()` |
| Copy songs here | `session.missingFiles()`, then `session.copyFile(f)` for each |
| Like or dislike | `store.like(track.id)`, `store.dislike(track.id)`; show `store.scores()[track.id] ?: 0` |
| Smart shuffle | One `SmartShuffle(store)`: `next(playableTrackIds)`, and `played(track.id)` whenever any song starts |
| Stream a song | `session.remoteFiles()`, then `session.read(f, offset, length)` from the player's data source |
| Covers and lyrics | After a sync `session.syncExtras()`, again while `isMore`; then `audio.covers.all()` and `store.lyrics(track.id)` |
| Keep a download | Download into a folder inside `audio.root`, then `audio.adopt(track.id, file, mime)` |
| Unpair | `session.unpair()`, or `store.removePeer(peer)` when not connected |

- From coroutines, use `runInterruptible(Dispatchers.IO) { ... }`. Cancelling then also stops the request.
- `HandshakeFailed` on `reconnect` can mean that the PC unpaired this phone. Offer to scan a new code.
- Reload what is on screen after `syncLibrary`; the store doesn't announce changes.

## How the app does it

- Nothing is backed up or moved to a new phone (`data_extraction_rules.xml`). A copy of the library on a
  second phone would claim to be the first one. A new phone gets its library from the PC.
- `PythonRuntime` starts one helper with the Python inside youtubedl-android. That library only starts
  yt-dlp itself, so its folders are repeated there: check them when its version changes. It looks for a newer
  yt-dlp at first start and every 12 hours.
- Lines between the app and the helper can hold the YouTube sign-in. Never log one. When the sign-in may
  be used is in `docs/account.md`.
- `Extras` keeps covers, details and lyrics, and looks up what songs lack while the app is open or playing. The
  screens take saved covers from `LocalPictures`, as `file://` addresses.
- `pictureClient` loads pictures from the web, with short waits, because a VPN can leave a connection without any
  answer. `PictureLog` counts what went wrong, by site, for Settings, Storage.
- The queue holds songs that aren't here yet. `SongDataSource` finds each one when the player opens it: on
  this phone, on a connected PC, or on YouTube. From there it plays while
  it arrives, into `PlayedSongs`, which keeps the last few and gives `Downloads` its copy when one is saved.
- `Imports` copies chosen files into the library. `ChosenMusic.kt` reads them through Android's own file picker, so the app
  needs no permission for storage.
- `Updates` asks GitHub for the releases at most every 6 hours, and takes the highest finished version with a
  file `TuneLink-<version>.apk`. Android then checks that it is this app, newer and signed with the same key.
  From Android 12 on it installs without another question, once the person allowed TuneLink to install apps.
  Where Google enforces developer verification, updates also need Android's setup for unverified apps to stay
  on. The debug version doesn't update itself.
- The app targets API level 36. From 37 on, Wi-Fi also needs the permission `ACCESS_LOCAL_NETWORK`.

## Why it is built this way

- Android 8 lacks X25519 and ChaCha20-Poly1305, so they come from Bouncy Castle. java-noise expects the
  platform to have them. The Noise handshakes in `Noise.kt` follow the specification
  and pass `protocol/noise-vectors.json`, in both roles.
- JSON has its own small reader and writer, because both sides must accept the same records and measure
  the 16 KiB limit the same way. One record that a side refuses stops the whole sync.
- The phone opens every first link, so the PC's half of pairing isn't here. For Wi-Fi beside Bluetooth it listens,
  but only for a paired PC that it invited: `WifiDoor` holds the rules.
