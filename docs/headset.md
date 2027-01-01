# Handing over a headset

Moves a Bluetooth headset between the phone, its watch and the PCs that are linked to the phone. Off until the person
switches it on, on the phone's Devices page. On a PC it is the plugin `headset` (branch `plugins`). The headset has to be
paired once with each device in that device's own Bluetooth settings.

Most headsets stay with the device that has them, so **the one that has it lets go first, then the next one connects**.
The phone knows all the others, so it leads (`tunelink.headset.HeadsetDesk`): it asks everybody again, leaves out those that
don't answer, has the holder disconnect, waits a moment, and has the next one connect, twice if needed. If that fails,
the headset goes back. Two PCs can only hand it over through the phone.

## Messages

JSON objects with a `kind`. To and from a PC they are the `data` of a `plugin` message (`docs/protocol.md`), to and from
the watch they go under `/tunelink/headset`.

| `kind` | To | Fields |
|---|---|---|
| `ask` | PC, watch | What do you have? Answered with `state` |
| `state` | Phone | `headsets` (`id`: its Bluetooth address, `name`, `on`), `trouble`: null, `not_allowed`, `off` or `refused`. Also sent when it changes. `show` from a watch whose app was opened |
| `do` | PC, watch | `headset`, `on`: connect or disconnect it |
| `move` | Phone | `headset`, `to`: a button was pressed there |
| `view` | PC, open watch | What to show: `you` (the receiver's id), `headset`, `name`, `spots` (`id`, `name`, `on`, `paired`), `moving` (an id or null), `problem` |
| `closed` | Phone | The watch app was closed. It can still be asked, but is told nothing |
| `off` | PC, watch | Switched off on the phone |

`on` means connected for music. The part for calls follows by itself.

## How each system does it

- **Android and Wear OS** (`BluetoothEars`): apps have no documented way to connect a headset. `BluetoothA2dp.connect` and
  `disconnect` exist, ask only for the permission for nearby devices, and are called by name. Virtual devices with Android 16,
  17 and Wear OS 14 accept that. If a later version refuses, TuneLink says so and names the Bluetooth settings.
- **Windows**: the plugin asks Windows' own Bluetooth audio driver, `KSPROPERTY_ONESHOT_RECONNECT` and `_DISCONNECT`.

**Not tried yet:** a real headset, on any device. `HeadsetTest` uses a pretended one, with the PC's real link code.
