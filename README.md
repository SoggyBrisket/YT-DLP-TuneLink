# TuneLink's featured plugins

The TuneLink app for Windows downloads its featured plugins from this branch. The app itself is on
[main](https://github.com/SoggyBrisket/YT-DLP-TuneLink).

- `music-mic`: plays your music through your microphone, together with your voice. It needs
  [VB-CABLE](https://vb-audio.com/Cable/), a free driver by VB-Audio.
- `noise-filter`: takes background noise out of your microphone, alone or together with `music-mic`. It uses
  [RNNoise](https://github.com/xiph/rnnoise) 0.2 (BSD licence), built from its source by `noise-filter/build_library.py`.
- `song-finder`: listens for a few seconds after a press and says which song it hears. It asks Shazam in an
  unofficial way, with a fingerprint and never the recording. It needs TuneLink 0.10 and uses
  [shazamio-core](https://pypi.org/project/shazamio-core/) (MIT) and
  [PyAudioWPatch](https://pypi.org/project/PyAudioWPatch/) (Apache-2.0), which `build.py` puts into the package.
- `world-radio`: a map of the world with live radio stations and the local time there, in a window of its own.
  Stations come from [Radio Browser](https://www.radio-browser.info) (public domain), the map from
  [Natural Earth](https://www.naturalearthdata.com) (public domain), and the time zones from
  [Timezone Boundary Builder](https://github.com/evansiroky/timezone-boundary-builder) (ODbL,
  © OpenStreetMap contributors) and the IANA database. `world-radio/build_map.py` makes the two map files. With `song-finder` installed, a press
  names the song on air and saves it to the library. It needs TuneLink 0.16.
- `music-video`: the music video of the song that plays, in place of its large cover. The song keeps its own
  sound; the plugin finds the place in the video by comparing both. It asks YouTube as a guest, loads the video
  piece by piece, and saves nothing. It needs TuneLink 0.13. Its search on
  YouTube was only tried with made-up results.
- `visualizer`: pictures that move with the song, in place of its large cover: five looks and one to make
  yourself, in the colors of the song's cover. Bars and blocks can have a scale in Hz and dB. It reads the
  song's file and draws on this PC, and only asks YouTube for the cover of a song that has none in its
  file. TuneLink gets the pictures as a video that is never stored. If `music-video` has a video, that is shown. It needs
  TuneLink 0.13.
- `headset`: moves a Bluetooth headset between this PC, the phone and the watch. The phone leads, with the part that
  is built into its app (`docs/headset.md` on `main`). On the PC it asks Windows' own Bluetooth audio driver to connect
  or disconnect, as [ToothTray](https://github.com/m2jean/ToothTray) does. It needs TuneLink 0.15. **Not yet tried with
  a real headset.**
- `shared/mic_path.py`: how plugins share one microphone and one cable. Every plugin that changes the voice
  should use it, and then works together with the others.
- `featured.json`: the list that the app reads. It is signed, and the app refuses it if the signature
  is wrong. The key isn't on GitHub.

Each package also has a signature of its own in `tunelink.sig`, for all files in it. TuneLink shows "Signed by
TuneLink" on those where it is right.

After a change to a plugin, raise the version in its `plugin.json`, then:

    python noise-filter/build_library.py    # once, for the tests
    python -m pytest
    python build.py --key <the private key>

Licence: GPL-3.0, like the app.
