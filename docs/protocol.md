# Pairing and transfer protocol, version 1

Reference code: `pc/src/tunelink/link`. The PC listens and the phone connects. After that both sides
are equal.

## Bluetooth service

RFCOMM service UUID: `7b0f4c52-6d1e-4f0a-9c55-2f1f3a8e6d10`, name `TuneLink`. Find the channel through
the service record, never by number. The system's own Bluetooth pairing also happens, on first connect.

## QR code

    tunelink://pair?v=1&n=<PC name>&k=<PC public key>&s=<secret>&t=<token>&a=<Bluetooth address>&w=<host:port,…>

`k` and `s` are 32 random bytes and `t` is 8, in base64url without padding. `a` is optional.
`w` is there while the PC listens on the home network, with 1 to 4 IPv4 addresses. See Home network without Bluetooth.
The code works once, for 120 seconds by the PC's clock, and only while it is on screen. Scan it inside
the app; don't register `tunelink://` with Android, where another app could claim it.

## Handshake

The phone sends the prologue, then a Noise handshake. Every Noise message has a 2-byte big-endian length
in front.

| | Prologue on the wire | Noise protocol |
|---|---|---|
| First time | `54 4C 01 50` + token | `Noise_IKpsk2_25519_ChaChaPoly_SHA256` |
| Later | `54 4C 01 52` | `Noise_IK_25519_ChaChaPoly_SHA256` |

The Noise prologue is exactly those bytes, and the secret is the PSK. Rules that matter:

1. The first handshake message can be replayed. **The PC changes nothing until the first encrypted
   message decrypts.** Only then does it use up the code and save the phone.
2. The phone saves the PC only after receiving the PC's hello.
3. A reconnecting key must be in the list of paired devices.
4. A refusal just closes the link, without a reason. Give a handshake 15 seconds.

Both sides must pass `protocol/noise-vectors.json`.

## Messages

After the handshake, each Noise message holds one frame. Byte 0 is the type.

- `0`: JSON, UTF-8, with a type in `t`
- `1`: audio or a picture: request (4 bytes), offset (8 bytes), data. Big-endian. At most 16 KiB of data.

The phone sends hello first, and the PC answers with its own.

| `t` | Fields | Meaning |
|---|---|---|
| `hello` | `v`, `device_id`, `name`, `extras` | First message each way. `extras` is 1 if covers and lyrics can be asked for |
| `sync.get` | `req`, `vv`, `marks` | Send me what I lack |
| `sync.part` | `req`, `records` | Some records |
| `sync.end` | `req`, `count`, `vv`, `marks` | That was all. Merge only now, and only if the count matches |
| `library.changed` | | Something changed here; pull when it suits you |
| `files.get` | `req` | Which audio do you have? |
| `files.part`, `files.end` | `req`, `files` (part only): `track_id`, `size`, `sha256`, `mime` | |
| `file.get` | `req`, `track_id`, `sha256`, `offset`, `length`, `playing` | Part of a file, at most 1 MiB. Answered by audio frames |
| `extras.get` | `req`, `after` | Which covers and lyrics were saved after this `rev`? 0 for all |
| `extras.part` | `req`, `extras`: `track_id`, `cover` (`sha256`, `size`, `mime`), `lyrics` (`timed` or `plain`) | `cover` and `lyrics` only if there are any |
| `extras.end` | `req`, `rev` | That was all. Ask with this `rev` next time on this link |
| `cover.get` | `req`, `sha256` | Answered by type 1 frames, from offset 0 to the picture's size |
| `lyrics.get` | `req`, `track_id` | |
| `lyrics` | `req`, `text`, `timed`, `source` | |
| `error` | `req`, `reason` | Can't do that request |
| `cancel` | `req` | Stop answering it |
| `ping` | | Sent after 15 quiet seconds. 45 seconds of silence means the link is gone |
| `unpaired` | | Forget me. The link then closes |
| `remote.on`, `remote.off`, `remote.do`, `remote.now` | | See Remote control |
| `plugin` | `plugin`, `data` | For the plugin with this id on the other device. See Plugins |

`req` is chosen by the asker, from 1 to 2^32-1. Ignore unknown types and fields. A missing `marks` means none. Close the link on a
malformed message. At most 32 requests may be open.

A file is at most 2 GiB, and `mime` is one of `audio/mp4`, `audio/webm`, `audio/ogg`, `audio/mpeg`,
`audio/flac` or `audio/wav`. Record limits are in `docs/data-model.md`.

Never send an `extras.get`, `cover.get` or `lyrics.get` to a device whose hello had no `extras`: version
0.1.0 would not answer. Pull extras after a library sync, a few seconds at a time, so that a change to the
library never waits for them. Take only what songs in this library lack, check it against the limits in
`docs/data-model.md`, and check a picture against its SHA-256. Something refused is skipped, not asked again
on that link. Covers and details found on the web are announced with `library.changed` at most once a minute.

Send order: control, audio being played, library, bulk copies and covers; one frame at a time. Two-way sync is
each side pulling from the other. A copy is checked against its SHA-256 before it joins the library.

## Remote control

A phone with an open watch can control a PC (`docs/watch.md`). These messages have no `req`, go with the most urgent
ones, and are lost if the link is.

| `t` | From | Fields |
|---|---|---|
| `remote.on` | Phone | What do you play? Sent at once and every 5 seconds while a watch is open |
| `remote.do` | Phone | `act`, `song`, `value`, as in `docs/watch.md` |
| `remote.off` | Phone | The watch was closed |
| `remote.now` | PC | What it plays |

The PC answers each `remote.on` and `remote.do` with a `remote.now`, and sends one when something changes, until 16
seconds after the last question. A PC before 0.7 never answers, and then the phone acts as if there were none.

`remote.now` has the fields of the watch's `now` with the same names, except `theme`, `player`, `others` and `gone`. Its
`song` has `picture`, a web address or null, instead of `cover`; the phone only loads it from YouTube's own picture sites. `ago` is
how many milliseconds ago it started to play, or null if it hasn't. `playing` is also true while a song is on its way, and
`pause` stops that too. An episode's id is `episode:<video id>`.

## Plugins

A plugin on the PC with the permission `devices` can talk to the same plugin on a linked device. `data` is an object of at
most 4,000 bytes. There is no `req`, and a message is lost if the link is, or if nobody there has a plugin with that id.
The phone app has one built in, `headset`: `docs/headset.md`. Versions before 0.15 ignore the message.

## Home network without Bluetooth

A PC without Bluetooth listens on its home network instead, by Wi-Fi or cable. It is off until the person agrees, because
Windows then asks whether the program may listen.

1. The PC listens only on its own addresses in 10/8, 172.16/12 and 192.168/16, on TCP port 47800, or up to 47809 if that is taken.
   It uses the same port again after a restart, and leaves out VPNs and virtual machines.
2. The phone takes only such addresses, with a port from 1024, from `w`. It remembers them for the PC and gives each 3 seconds.
   With both in the code it tries Bluetooth first, if that is on, and then the network. The same goes for reconnecting.
3. Handshakes, prologues and messages are exactly those of Bluetooth, and so are the rules above: a pairing needs the
   code on the screen, and anything else a paired key. The link counts as gone after 20 quiet seconds.
4. It is a complete link, so neither side sends `wifi.want` or `wifi.offer` for it. The phone's Wi-Fi switch and the PC's own switch
   end it.
5. Nothing is announced. If the PC's address changes, the phone can't find it until it scans a new code.

An older phone app ignores `w`.

## Wi-Fi beside Bluetooth (optional)

Here Bluetooth introduces the devices, and Wi-Fi only carries more. Both apps have a switch: off at first on
the PC, on at first on the phone. The phone listens and the PC dials, because Windows asks the person
about programs that listen. Nothing is announced on the network. Two messages, over an existing link:

| `t` | Fields | Meaning |
|---|---|---|
| `wifi.want` | | PC to phone: please open a door |
| `wifi.offer` | `hosts`, `port` | Phone to PC: 1 to 4 IPv4 addresses, and a port from 1024 to 65535 |

The phone may offer without being asked. Either side ignores these messages when its switch is off.

1. The door is a TCP port the system picks, on the phone's Wi-Fi or hotspot addresses only, never on all
   of them. It is open for 30 seconds, one door at a time, with at most 4 connections being checked.
2. The PC dials only an offer from a linked, paired device, only addresses in 10/8, 172.16/12 and
   192.168/16, and gives each address 3 seconds.
3. The PC speaks first: the `Later` prologue above and Noise_IK as the initiator, then its hello. So
   the roles of the handshake are swapped. The handshake has 15 seconds.
4. The phone answers only the key it made the offer to, and never a pairing. It sends nothing before
   that key is proven, and closes on anything else.
5. The first message can be a replay here too. **The phone changes nothing, and the door does not count
   as used, until the PC's first encrypted message decrypts.** Then the phone sends its hello and closes
   the door. Failed attempts neither use up the door nor extend its 30 seconds.

After that it is a link like any other: either one can carry any request, in both directions. Bluetooth
stays connected beside it. A Wi-Fi link counts as gone after 20 quiet seconds, not 45. Move a copy only
between two `file.get` requests, continuing the same partial file; the SHA-256 covers the whole song.
Set `TCP_NODELAY` on both ends: without it on the sending side, every range waits about 40 ms.

Others on the network can see that two devices exchange data, how much and when, and the prologue, which
gives away that it is TuneLink. They can't see names, keys or songs.

On Android 17, an app that targets API level 37 needs the `ACCESS_LOCAL_NETWORK` permission.

## Unpairing

Delete the other device's key. If connected, send `unpaired` first, over every link. Losing the pairing
closes them all. If not connected, the next reconnect is refused, and the app should offer to scan a
new code.

## Stored keys

Each device has one long-lived X25519 key. On the phone, encrypt it with an Android Keystore key.
On the PC, protect it with Windows DPAPI. The PC does this in link/keys.py.
