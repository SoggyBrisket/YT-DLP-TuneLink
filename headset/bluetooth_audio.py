"""Windows' Bluetooth headsets: which are paired, which one is connected, connecting and disconnecting.

Windows has no public call for "connect this headset". Its own Bluetooth audio driver takes two requests
for that, KSPROPERTY_ONESHOT_RECONNECT and _DISCONNECT, which Microsoft documents for drivers. They go to
the driver behind each of the headset's sound devices. Another Bluetooth software's driver may not know them.

Everything here blocks, and each thread that uses it has to call start() first.
"""

from __future__ import annotations

import ctypes
import re
import uuid
from ctypes import POINTER, Structure, Union, byref, c_uint32, c_void_p, c_wchar_p
from dataclasses import dataclass, field

ACTIVE, UNPLUGGED = 1, 8
CONNECT, DISCONNECT = 0, 1
ALL_FLOWS, EVERYTHING = 2, 23  # eAll, CLSCTX_ALL
# The driver's name for a music device contains the headset's address, the one for calls doesn't.
_ADDRESS = re.compile(r"[&_]([0-9a-f]{12})_c[0-9a-f]{8}", re.IGNORECASE)


@dataclass
class Headset:
    id: str  # its address, as AA:BB:CC:DD:EE:FF
    name: str
    on: bool
    drivers: list[str] = field(default_factory=list)


@dataclass
class Endpoint:
    """One of Windows' sound devices that belongs to a Bluetooth device."""

    container: str  # the same for all parts of one headset
    name: str
    active: bool
    driver: str


def grouped(endpoints: list[Endpoint], known: dict[str, str]) -> list[Headset]:
    """The headsets behind them. `known` has the name of each paired device by its address."""
    groups: dict[str, list[Endpoint]] = {}
    for e in endpoints:
        groups.setdefault(e.container, []).append(e)
    found = {}
    for group in groups.values():
        raw = next((m[1] for e in group if (m := _ADDRESS.search(e.driver))), "")
        if raw:
            id = ":".join(raw[i : i + 2] for i in range(0, 12, 2)).upper()
        else:
            names = " ".join(e.name for e in group)
            same = [a for a, name in known.items() if name and name in names]
            if len(same) != 1:
                continue  # without an address, no other device could tell which one it is
            id = same[0]
        music = [e for e in group if _ADDRESS.search(e.driver)] or group
        found[id] = Headset(
            id,
            known.get(id) or group[0].name,
            any(e.active for e in music),
            [e.driver for e in group],
        )
    return sorted(found.values(), key=lambda h: h.name)


# --- Windows ----------------------------------------------------------------------------


class GUID(Structure):
    _fields_ = (("raw", ctypes.c_ubyte * 16),)

    @classmethod
    def of(cls, text: str) -> GUID:
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class PropertyKey(Structure):
    _fields_ = (("set", GUID), ("id", c_uint32))


class _Value(Union):
    _fields_ = (("text", c_wchar_p), ("guid", POINTER(GUID)), ("room", c_void_p * 2))


class PropVariant(Structure):
    _fields_ = (("type", ctypes.c_uint16), ("_", ctypes.c_uint16 * 3), ("value", _Value))


class KsProperty(Structure):
    _fields_ = (("set", GUID), ("id", c_uint32), ("flags", c_uint32))


class SystemTime(Structure):
    _fields_ = (("parts", ctypes.c_uint16 * 8),)


class BluetoothDevice(Structure):
    _fields_ = (
        ("size", c_uint32),
        ("address", ctypes.c_uint64),
        ("device_class", c_uint32),
        ("connected", ctypes.c_int32),
        ("remembered", ctypes.c_int32),
        ("authenticated", ctypes.c_int32),
        ("seen", SystemTime),
        ("used", SystemTime),
        ("name", ctypes.c_wchar * 248),
    )


class BluetoothSearch(Structure):
    _fields_ = (
        ("size", c_uint32),
        ("authenticated", ctypes.c_int32),
        ("remembered", ctypes.c_int32),
        ("unknown", ctypes.c_int32),
        ("connected", ctypes.c_int32),
        ("inquire", ctypes.c_int32),
        ("timeout", ctypes.c_ubyte),
        ("radio", c_void_p),
    )


ENUMERATOR = GUID.of("BCDE0395-E52F-467C-8E3D-C4579291692E")
I_ENUMERATOR = GUID.of("A95664D2-9614-4F35-A746-DE8DB63617E6")
I_TOPOLOGY = GUID.of("2A07407E-6497-4A18-9787-32F79BD0D98F")
I_KS_CONTROL = GUID.of("28F54685-06FD-11D2-B27A-00A0C9223196")
BT_AUDIO = GUID.of("7FA06C40-B8F6-4C7E-8556-E8C33A12E54D")
CONTAINER = PropertyKey(GUID.of("8C7ED206-3F8A-4827-B3AB-AE9E1FAEFC6C"), 2)
NAME = PropertyKey(GUID.of("026E516E-B814-414B-83CD-856D6FEF4822"), 2)
VT_TEXT, VT_GUID = 31, 72


class Com:
    """A COM object, called by the place of a method in its table. Released when it goes."""

    def __init__(self, at: c_void_p):
        self._at = at

    def call(self, method: int, *args) -> None:
        """Raises OSError if it fails."""
        table = ctypes.cast(self._at, POINTER(POINTER(c_void_p))).contents
        types = [type(a) if isinstance(a, ctypes._SimpleCData) else c_void_p for a in args]
        call = ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, *types)(table[method])
        call(
            self._at,
            *(a if isinstance(a, ctypes._SimpleCData) else ctypes.cast(a, c_void_p) for a in args),
        )

    def get(self, method: int, *args) -> Com:
        """For one whose last argument is the object that it gives."""
        out = c_void_p()
        self.call(method, *args, ctypes.pointer(out))
        return Com(out)

    def number(self, method: int) -> int:
        out = c_uint32()
        self.call(method, ctypes.pointer(out))
        return out.value

    def text(self, method: int) -> str:
        out = c_void_p()
        self.call(method, ctypes.pointer(out))
        try:
            return ctypes.wstring_at(out.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)

    def __del__(self):
        if self._at:
            table = ctypes.cast(self._at, POINTER(POINTER(c_void_p))).contents
            ctypes.WINFUNCTYPE(c_uint32, c_void_p)(table[2])(self._at)


def start() -> None:
    ctypes.OleDLL("ole32").CoInitializeEx(None, 0)


def _enumerator() -> Com:
    out = c_void_p()
    ctypes.OleDLL("ole32").CoCreateInstance(
        byref(ENUMERATOR), None, EVERYTHING, byref(I_ENUMERATOR), byref(out)
    )
    return Com(out)


def _property(store: Com, key: PropertyKey) -> str:
    value = PropVariant()
    store.call(5, ctypes.pointer(key), ctypes.pointer(value))
    try:
        if value.type == VT_TEXT:
            return value.value.text or ""
        return bytes(value.value.guid.contents.raw).hex() if value.type == VT_GUID else ""
    finally:
        ctypes.windll.ole32.PropVariantClear(byref(value))


def _driver(device: Com) -> str:
    """The id of the driver's part that this sound device hangs on."""
    topology = device.get(3, ctypes.pointer(I_TOPOLOGY), c_uint32(EVERYTHING), c_void_p())
    return topology.get(4, c_uint32(0)).text(10)


def endpoints(all_of_them: bool = False) -> list[Endpoint]:
    """Those of Bluetooth devices, connected or not."""
    devices = _enumerator().get(3, c_uint32(ALL_FLOWS), c_uint32(ACTIVE | UNPLUGGED))
    found = []
    for i in range(devices.number(3)):
        try:
            device = devices.get(4, c_uint32(i))
            driver = _driver(device)
            if not all_of_them and "\\bth" not in driver.lower():
                continue
            store = device.get(4, c_uint32(0))
            container, name = _property(store, CONTAINER), _property(store, NAME)
            found.append(Endpoint(container, name, device.number(6) == ACTIVE, driver))
        except OSError:
            continue  # it went away meanwhile, or has no such part
    return found


def request(driver: str, what: int) -> None:
    """Asks a driver to connect or disconnect. Raises OSError if it refuses."""
    at = ctypes.create_unicode_buffer(driver)
    device = _enumerator().get(5, ctypes.pointer(at))
    control = device.get(3, ctypes.pointer(I_KS_CONTROL), c_uint32(EVERYTHING), c_void_p())
    ask, got = KsProperty(BT_AUDIO, what, 1), c_uint32()
    size = c_uint32(ctypes.sizeof(ask))
    control.call(3, ctypes.pointer(ask), size, c_void_p(), c_uint32(0), ctypes.pointer(got))


def paired() -> dict[str, str] | None:
    """The names of the paired devices by address. None without Bluetooth, or if it is off."""
    bt = ctypes.WinDLL("bthprops.cpl")
    for name in ("BluetoothFindFirstRadio", "BluetoothFindFirstDevice"):
        getattr(bt, name).restype = c_void_p
    for name in ("BluetoothFindRadioClose", "BluetoothFindDeviceClose"):
        getattr(bt, name).argtypes = [c_void_p]
    bt.BluetoothFindNextDevice.argtypes = [c_void_p, c_void_p]
    size, radio = c_uint32(4), c_void_p()
    search = bt.BluetoothFindFirstRadio(byref(size), byref(radio))
    if not search:
        return None
    bt.BluetoothFindRadioClose(search)
    close = ctypes.WinDLL("kernel32").CloseHandle
    close.argtypes = [c_void_p]
    close(radio)
    wanted = BluetoothSearch(
        size=ctypes.sizeof(BluetoothSearch), authenticated=1, remembered=1, connected=1
    )
    device, found = BluetoothDevice(size=ctypes.sizeof(BluetoothDevice)), {}
    search = bt.BluetoothFindFirstDevice(byref(wanted), byref(device))
    more = bool(search)
    while more:
        address = f"{device.address & 0xFFFFFFFFFFFF:012X}"
        found[":".join(address[i : i + 2] for i in range(0, 12, 2))] = device.name
        more = bt.BluetoothFindNextDevice(search, byref(device))
    if search:
        bt.BluetoothFindDeviceClose(search)
    return found


def look() -> list[Headset] | None:
    """All paired headsets. None without Bluetooth."""
    known = paired()
    return None if known is None else grouped(endpoints(), known)


def switch(headset: Headset, on: bool) -> bool:
    """False if no driver takes the request. Whether the headset came or went shows later."""
    taken = False
    for driver in dict.fromkeys(headset.drivers):
        try:
            request(driver, CONNECT if on else DISCONNECT)
            taken = True
        except OSError:
            pass
    return taken
