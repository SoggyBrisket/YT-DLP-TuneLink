# TuneLink's featured plugins

The TuneLink app for Windows downloads its featured plugins from this branch. The app itself is on
[main](https://github.com/SoggyBrisket/YT-DLP-TuneLink).

- `music-mic`: plays your music through your microphone, together with your voice. It needs
  [VB-CABLE](https://vb-audio.com/Cable/), a free driver by VB-Audio.
- `featured.json`: the list that the app reads. It is signed, and the app refuses it if the signature
  is wrong. The key isn't on GitHub.

After a change to a plugin, raise the version in its `plugin.json`, then:

    python -m pytest
    python build.py --key <the private key>

Licence: GPL-3.0, like the app.
