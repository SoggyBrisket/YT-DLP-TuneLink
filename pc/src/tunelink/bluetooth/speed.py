"""Measures the real Bluetooth speed from this PC to a phone: python -m tunelink.bluetooth.speed

Uses only Python itself, so it runs without setting up the app.
"""

from __future__ import annotations

import sys

from tunelink.link.stream import StreamClosed

from .listener import SERVICE, SERVICE_NAME
from .obex import OBJECT_PUSH, Measured, Refused, send_test_file
from .stream import RfcommStream
from .windows import PairedDevice, WindowsBluetooth

TEST_BYTES = 4 * 1000 * 1000  # about one song
LIMIT_SECONDS = 45
ACCEPT_SECONDS = 60
SONG_BYTES = 3_840_000  # four minutes at 128 kbit/s
SONG_BITS_PER_SECOND = 128_000


def _duration(seconds: float) -> str:
    if seconds < 100:
        return f"{seconds:.0f} seconds"
    if seconds < 100 * 60:
        return f"{seconds / 60:.0f} minutes"
    return f"{seconds / 3600:.1f} hours"


def report(result: Measured) -> str:
    speed = result.bits_per_second
    song = SONG_BYTES * 8 / speed
    room = speed / SONG_BITS_PER_SECOND
    if room >= 3:
        streaming = f"fine, the link is {room:.0f} times faster than a song needs"
    elif room >= 1.3:
        streaming = f"possible but tight, only {room:.1f} times what a song needs"
    else:
        streaming = "too slow, songs would keep stopping"
    return "\n".join(
        [
            f"Speed, PC to phone:  {speed / 1_000_000:.2f} Mbit/s"
            f"  ({result.bytes / 1_000_000:.1f} MB in {result.seconds:.1f} s)",
            f"Copy one song:       {_duration(song)}",
            f"Copy 100 songs:      {_duration(song * 100)}",
            f"Copy 1,000 songs:    {_duration(song * 1000)}",
            f"Streaming:           {streaming}",
        ]
    )


def _choose(devices: list[PairedDevice]) -> PairedDevice | None:
    # Some phones hide what they are, so fall back to showing everything.
    devices = [d for d in devices if d.is_phone] or devices
    if len(devices) <= 1:
        return devices[0] if devices else None
    print("\nWhich one is your phone?")
    for i, d in enumerate(devices, 1):
        print(f"  {i}. {d.name}")
    while True:
        answer = input("Number: ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(devices):
            return devices[int(answer) - 1]


def run(api: WindowsBluetooth) -> int:
    adapter = api.adapter()
    if adapter is None:
        print("Bluetooth is off, or this PC has no Bluetooth. Turn it on and run this again.")
        return 1
    print("Bluetooth is on:                  yes")
    try:
        api.open_server(SERVICE, SERVICE_NAME).close()
        print("This PC can offer TuneLink:       yes")
    except OSError as e:
        print(f"This PC can offer TuneLink:       NO ({e})")

    phone = _choose(api.paired_devices())
    if phone is None:
        print(
            "\nNo phone is paired with this PC yet. In Windows, open Settings, Bluetooth & devices,"
        )
        print("Add device, and pair your phone. Then run this again.")
        return 1
    print(f"\nConnecting to {phone.name} ...")
    try:
        stream = RfcommStream(api.connect(phone.address, OBJECT_PUSH))
    except OSError as e:
        print(f"Could not connect: {e}")
        print("Check that the phone is near, unlocked and has Bluetooth on, then run this again.")
        return 1
    try:
        stream.set_timeout(ACCEPT_SECONDS)
        print("Now tap ACCEPT on the phone. It is a small text file that you can delete later.")
        result = send_test_file(
            stream,
            TEST_BYTES,
            LIMIT_SECONDS,
            accepted=lambda: print(f"Measuring, up to {LIMIT_SECONDS} seconds ..."),
        )
    except (Refused, StreamClosed) as e:
        print(f"The test did not finish: {e}")
        return 1
    finally:
        stream.close()
    print("\n" + report(result))
    return 0


def main() -> int:
    if sys.platform != "win32":
        print("This test only runs on Windows.")
        return 1
    try:
        return run(WindowsBluetooth())
    except KeyboardInterrupt:
        return 1


if __name__ == "__main__":
    sys.exit(main())
