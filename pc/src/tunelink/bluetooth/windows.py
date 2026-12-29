"""The few Windows calls that Python's own socket module does not cover.

Python can open RFCOMM sockets on Windows. It cannot publish a service record, find a service
on another device, or read the adapter's address; those are here. Sizes are spelled out so the
layouts can be checked on any platform (tests/test_bluetooth.py).
"""

from __future__ import annotations

import ctypes
import socket
import sys
import uuid
from contextlib import contextmanager
from ctypes import POINTER, Structure, byref, c_int32, c_uint8, c_uint16, c_uint32, c_uint64
from ctypes import c_void_p as ptr
from dataclasses import dataclass

AF_BTH, BTHPROTO_RFCOMM, NS_BTH = 32, 3, 16
BT_PORT_ANY = -1  # as Python passes it, this is Windows' 0xFFFFFFFF: "pick a free channel"
RNRSERVICE_REGISTER, RNRSERVICE_DELETE = 0, 2
SOCKET_ERROR = -1
MAJOR_CLASS_PHONE = 2


class Guid(Structure):
    _fields_ = [("bytes", c_uint32 * 4)]

    @classmethod
    def of(cls, value: uuid.UUID) -> Guid:
        return cls.from_buffer_copy(value.bytes_le)


class SockaddrBth(Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("family", c_uint16), ("address", c_uint64), ("service", Guid), ("port", c_uint32)]


class SocketAddress(Structure):
    _fields_ = [("sockaddr", ptr), ("length", c_int32)]


class CsaddrInfo(Structure):
    _fields_ = [
        ("local", SocketAddress),
        ("remote", SocketAddress),
        ("socket_type", c_int32),
        ("protocol", c_int32),
    ]


class WsaQuerySet(Structure):
    _fields_ = [
        ("size", c_uint32),
        ("name", ptr),
        ("service", POINTER(Guid)),
        ("version", ptr),
        ("comment", ptr),
        ("namespace", c_uint32),
        ("provider", ptr),
        ("context", ptr),
        ("protocol_count", c_uint32),
        ("protocols", ptr),
        ("query", ptr),
        ("address_count", c_uint32),
        ("addresses", POINTER(CsaddrInfo)),
        ("output_flags", c_uint32),
        ("blob", ptr),
    ]


class FindRadioParams(Structure):
    _fields_ = [("size", c_uint32)]


class RadioInfo(Structure):
    _fields_ = [
        ("size", c_uint32),
        ("address", c_uint64),
        ("name", c_uint16 * 248),
        ("device_class", c_uint32),
        ("subversion", c_uint16),
        ("manufacturer", c_uint16),
    ]


class DeviceSearchParams(Structure):
    _fields_ = [
        ("size", c_uint32),
        ("authenticated", c_int32),
        ("remembered", c_int32),
        ("unknown", c_int32),
        ("connected", c_int32),
        ("inquire", c_int32),
        ("timeout", c_uint8),
        ("radio", ptr),
    ]


class DeviceInfo(Structure):
    _fields_ = [
        ("size", c_uint32),
        ("address", c_uint64),
        ("device_class", c_uint32),
        ("connected", c_int32),
        ("remembered", c_int32),
        ("authenticated", c_int32),
        ("last_seen", c_uint16 * 8),
        ("last_used", c_uint16 * 8),
        ("name", c_uint16 * 248),
    ]


@dataclass(frozen=True)
class Adapter:
    address: str
    name: str


@dataclass(frozen=True)
class PairedDevice:
    address: str
    name: str
    is_phone: bool


def format_address(value: int) -> str:
    return ":".join(f"{b:02X}" for b in value.to_bytes(8, "big")[2:])


def parse_address(text: str) -> int:
    data = bytes.fromhex(text.replace(":", ""))
    if len(data) != 6:
        raise ValueError("not a Bluetooth address")
    return int.from_bytes(data, "big")


def _text(units) -> str:
    return bytes(units).decode("utf-16-le", "replace").split("\0")[0]


def _sized(cls, **values):
    return cls(size=ctypes.sizeof(cls), **values)


def _function(dll, name, returns, *arguments):
    f = getattr(dll, name)
    f.restype, f.argtypes = returns, arguments
    return f


class WindowsBluetooth:
    """Raises OSError when Windows refuses something, which includes Bluetooth being off."""

    supported = True

    def __init__(self):
        if sys.platform != "win32":
            raise OSError("this part only runs on Windows")
        ws2 = ctypes.WinDLL("ws2_32", use_last_error=True)
        bt = ctypes.WinDLL("bluetoothapis", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        sock, out = ctypes.c_size_t, POINTER(ptr)
        self._getsockname = _function(ws2, "getsockname", c_int32, sock, ptr, POINTER(c_int32))
        self._connect = _function(ws2, "connect", c_int32, sock, ptr, c_int32)
        self._set_service = _function(
            ws2, "WSASetServiceW", c_int32, POINTER(WsaQuerySet), c_int32, c_uint32
        )
        self._close_handle = _function(kernel, "CloseHandle", c_int32, ptr)
        self._first_radio = _function(
            bt, "BluetoothFindFirstRadio", ptr, POINTER(FindRadioParams), out
        )
        self._close_radio_search = _function(bt, "BluetoothFindRadioClose", c_int32, ptr)
        self._radio_info = _function(bt, "BluetoothGetRadioInfo", c_uint32, ptr, POINTER(RadioInfo))
        self._allow_incoming = _function(
            bt, "BluetoothEnableIncomingConnections", c_int32, ptr, c_int32
        )
        self._enable_discovery = _function(bt, "BluetoothEnableDiscovery", c_int32, ptr, c_int32)
        self._first_device = _function(
            bt, "BluetoothFindFirstDevice", ptr, POINTER(DeviceSearchParams), POINTER(DeviceInfo)
        )
        self._next_device = _function(
            bt, "BluetoothFindNextDevice", c_int32, ptr, POINTER(DeviceInfo)
        )
        self._close_device_search = _function(bt, "BluetoothFindDeviceClose", c_int32, ptr)

    @contextmanager
    def _radio(self):
        """The first adapter's handle, or None. Windows only drives one at a time."""
        handle = ptr()
        search = self._first_radio(byref(_sized(FindRadioParams)), byref(handle))
        if not search:
            yield None
            return
        self._close_radio_search(search)
        try:
            yield handle
        finally:
            self._close_handle(handle)

    def adapter(self) -> Adapter | None:
        """None when there is no adapter, or it is switched off."""
        with self._radio() as handle:
            if handle is None:
                return None
            info = _sized(RadioInfo)
            if self._radio_info(handle, byref(info)):
                return None
            return Adapter(format_address(info.address), _text(info.name))

    def allow_incoming(self) -> None:
        with self._radio() as handle:
            if handle is None or not self._allow_incoming(handle, 1):
                raise OSError("Windows did not allow incoming Bluetooth connections")

    def set_discoverable(self, on: bool) -> None:
        """Windows itself undoes this when the program ends."""
        with self._radio() as handle:
            if handle is None or not self._enable_discovery(handle, int(on)):
                raise OSError("Windows did not change whether this PC can be found")

    def open_server(self, service: uuid.UUID, name: str) -> Server:
        sock = socket.socket(AF_BTH, socket.SOCK_STREAM, BTHPROTO_RFCOMM)
        try:
            sock.bind(("00:00:00:00:00:00", BT_PORT_ANY))
            sock.listen(4)
            return Server(self, sock, service, name)
        except BaseException:
            sock.close()
            raise

    def connect(self, address: str, service: uuid.UUID) -> socket.socket:
        """Let Windows look the service up on the other device and connect to it."""
        sock = socket.socket(AF_BTH, socket.SOCK_STREAM, BTHPROTO_RFCOMM)
        to = SockaddrBth(AF_BTH, parse_address(address), Guid.of(service), 0)
        if self._connect(sock.fileno(), byref(to), ctypes.sizeof(to)) == SOCKET_ERROR:
            error = ctypes.WinError(ctypes.get_last_error())
            sock.close()
            raise error
        return sock

    def paired_devices(self) -> list[PairedDevice]:
        search = _sized(DeviceSearchParams, authenticated=1, remembered=1, connected=1)
        info = _sized(DeviceInfo)
        found = []
        handle = self._first_device(byref(search), byref(info))
        if not handle:
            return found
        try:
            while True:
                if info.authenticated:
                    phone = (info.device_class >> 8) & 0x1F == MAJOR_CLASS_PHONE
                    found.append(
                        PairedDevice(format_address(info.address), _text(info.name), phone)
                    )
                info = _sized(DeviceInfo)
                if not self._next_device(handle, byref(info)):
                    return found
        finally:
            self._close_device_search(handle)

    def _publish(self, sock: socket.socket, service: uuid.UUID, name: str, operation: int) -> None:
        local = SockaddrBth()
        length = c_int32(ctypes.sizeof(local))
        if self._getsockname(sock.fileno(), byref(local), byref(length)) == SOCKET_ERROR:
            raise ctypes.WinError(ctypes.get_last_error())
        here = SocketAddress(ctypes.addressof(local), ctypes.sizeof(local))
        info = CsaddrInfo(local=here, socket_type=socket.SOCK_STREAM, protocol=BTHPROTO_RFCOMM)
        guid = Guid.of(service)
        text = ctypes.create_unicode_buffer(name)
        query = _sized(
            WsaQuerySet,
            name=ctypes.addressof(text),
            service=ctypes.pointer(guid),
            namespace=NS_BTH,
            address_count=1,
            addresses=ctypes.pointer(info),
        )
        if self._set_service(byref(query), operation, 0) == SOCKET_ERROR:
            raise ctypes.WinError(ctypes.get_last_error())


class Server:
    """A listening socket and its service record, which is how the phone finds the channel."""

    def __init__(self, api: WindowsBluetooth, sock: socket.socket, service: uuid.UUID, name: str):
        self._api, self._sock, self._service, self._name = api, sock, service, name
        api._publish(sock, service, name, RNRSERVICE_REGISTER)

    def accept(self, seconds: float) -> socket.socket | None:
        """The next connection, or None if none came in time."""
        self._sock.settimeout(seconds)
        try:
            return self._sock.accept()[0]
        except TimeoutError:
            return None

    def close(self) -> None:
        try:
            self._api._publish(self._sock, self._service, self._name, RNRSERVICE_DELETE)
        except OSError:
            pass  # Bluetooth is already gone, and the record with it
        self._sock.close()
