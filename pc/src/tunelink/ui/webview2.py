"""Microsoft Edge WebView2, the browser part that comes with Windows 11, called through ctypes.

Only what the sign-in window needs. The numbers are places in the interfaces' method tables, from
Microsoft's WebView2.idl; published interfaces never change. Everything runs on the window's thread.
"""

from __future__ import annotations

import ctypes
import uuid
from collections.abc import Callable
from ctypes import POINTER, byref, c_int, c_long, c_uint32, c_void_p, c_wchar_p
from pathlib import Path

LOADER = Path(__file__).with_name("WebView2Loader.dll")  # put there by packaging/build_windows.py

# Edge can have Google tie a sign-in to this browser on this PC (Device Bound Session Credentials).
# TuneLink's requests come from outside it, so such a sign-in ends for them after minutes or hours,
# again and again. Without these, Google gives the ordinary one that Firefox gets.
OPTIONS = "--disable-features=DeviceBoundSessions,EnableBoundSessionCredentials"
_OLDEST = "104.0.1293.44"  # the first WebView2 with _ENVIRONMENT

_ENVIRONMENT = "ee0eb9df-6f12-46ce-b53f-3f47b9c928e0"  # ICoreWebView2Environment10
_VIEW_2 = "9e8f0cf8-e670-4b5e-b2bc-73e061e3184c"  # ICoreWebView2_2
_SETTINGS_4 = "cb56846c-4168-4d53-b04f-03b6d6796ff2"  # ICoreWebView2Settings4
_OPTIONS = "2fde08a8-1e9a-4766-8c05-95a9ceb9d1c5"  # ICoreWebView2EnvironmentOptions
_ON_ENVIRONMENT = "4e8a3389-c9d8-4bd2-b6b5-124fee6cc14d"
_ON_CONTROLLER = "6c4819f3-c9b7-4260-8127-c9f5bde7f68c"
_ON_COOKIES = "5a4f5069-5c15-47c3-8646-f4de1c116670"
_ON_STARTING = "9adbe429-f36d-432b-9ddc-f8881fbd76e3"
_ON_COMPLETED = "d33a35bf-1c49-4f98-93ab-006e0533fe1c"
_ON_NEW_WINDOW = "d4c185fe-c81c-4989-97af-2d3fa7ab5651"
_IUNKNOWN = "00000000-0000-0000-c000-000000000046"
_E_NOINTERFACE = -2147467262

# Windows' calling convention. The other one only lets this file be imported elsewhere.
_method = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)


class Missing(Exception):
    """This PC has no WebView2, or one that is too old."""


class Rect(ctypes.Structure):
    _fields_ = [(side, c_long) for side in ("left", "top", "right", "bottom")]


def _guid(text: str) -> ctypes.Array:
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _checked(result: int) -> None:
    if result < 0:
        raise OSError(f"WebView2 answered {result & 0xFFFFFFFF:#010x}")


class _Object:
    """A COM object. It is released when Python forgets it."""

    def __init__(self, pointer: int | None, add_reference: bool = False):
        if not pointer:
            raise OSError("WebView2 gave nothing")
        self._pointer = pointer
        if add_reference:
            self._method(1, ())(pointer)

    def _method(self, place: int, types: tuple) -> Callable:
        table = c_void_p.from_address(self._pointer).value
        return _method(c_long, c_void_p, *types)(c_void_p.from_address(table + place * 8).value)

    def call(self, place: int, *values: tuple) -> None:
        """Each value comes with its type: (type, value)."""
        method = self._method(place, tuple(t for t, _ in values))
        _checked(method(self._pointer, *(v for _, v in values)))

    def get(self, place: int, kind: type, *values: tuple):
        out = kind()
        self.call(place, *values, (POINTER(kind), byref(out)))
        return out.value

    def object(self, place: int, *values: tuple) -> _Object:
        return _Object(self.get(place, c_void_p, *values))

    def text(self, place: int) -> str:
        pointer = self.get(place, c_void_p)
        try:
            return ctypes.wstring_at(pointer) if pointer else ""
        finally:
            free = ctypes.windll.ole32.CoTaskMemFree
            free.argtypes = [c_void_p]
            free(pointer)

    def as_(self, interface: str) -> _Object:
        wanted = _guid(interface)  # has to live until the call is over
        return self.object(0, (c_void_p, ctypes.addressof(wanted)))

    def __del__(self) -> None:
        self._method(2, ())(self._pointer)


class _Handler:
    """A COM object that calls a Python function with the two values that WebView2 gives."""

    def __init__(self, interface: str, called: Callable[[int | None, int | None], None], first):
        accepted = {bytes(_guid(_IUNKNOWN)), bytes(_guid(interface))}

        def query(this, wanted, out) -> int:
            known = ctypes.string_at(wanted, 16) in accepted
            c_void_p.from_address(out).value = this if known else None
            return 0 if known else _E_NOINTERFACE

        def invoke(_, a, b) -> int:
            called(a, b)
            return 0

        # Kept alive by whoever holds this object, so it doesn't count its references.
        self._methods = (
            _method(c_long, c_void_p, c_void_p, c_void_p)(query),
            _method(c_uint32, c_void_p)(lambda _: 1),
            _method(c_uint32, c_void_p)(lambda _: 1),
            _method(c_long, c_void_p, first, c_void_p)(invoke),
        )
        pointers = [ctypes.cast(m, c_void_p).value for m in self._methods]
        self._table = (c_void_p * 4)(*pointers)
        self._object = c_void_p(ctypes.addressof(self._table))
        self.argument = (c_void_p, ctypes.addressof(self._object))


class _Options:
    """What the browser is started with. WebView2 reads it while the environment is created.
    The environment variable for the same didn't reach the browser on GitHub's Windows machine."""

    def __init__(self) -> None:
        accepted = {bytes(_guid(_IUNKNOWN)), bytes(_guid(_OPTIONS))}

        def query(this, wanted, out) -> int:
            known = ctypes.string_at(wanted, 16) in accepted
            c_void_p.from_address(out).value = this if known else None
            return 0 if known else _E_NOINTERFACE

        def text(value: str | None) -> Callable:
            def get(_, out) -> int:
                c_void_p.from_address(out).value = None
                if value is None:
                    return 0
                copy = ctypes.windll.shlwapi.SHStrDupW  # the reader frees it
                copy.argtypes, copy.restype = [c_wchar_p, c_void_p], c_long
                return copy(value, out)

            return get

        def no(_, out) -> int:
            c_int.from_address(out).value = 0
            return 0

        getter = _method(c_long, c_void_p, c_void_p)
        keep = getter(lambda *_: 0)  # nobody sets anything
        self._methods = (
            _method(c_long, c_void_p, c_void_p, c_void_p)(query),
            _method(c_uint32, c_void_p)(lambda _: 1),
            _method(c_uint32, c_void_p)(lambda _: 1),
            getter(text(OPTIONS)),  # AdditionalBrowserArguments
            keep,
            getter(text(None)),  # Language
            keep,
            getter(text(_OLDEST)),  # TargetCompatibleBrowserVersion
            keep,
            getter(no),  # AllowSingleSignOnUsingOSPrimaryAccount: not with the Windows account
            _method(c_long, c_void_p, c_int)(lambda *_: 0),
        )
        pointers = [ctypes.cast(m, c_void_p).value for m in self._methods]
        self._table = (c_void_p * len(pointers))(*pointers)
        self._object = c_void_p(ctypes.addressof(self._table))
        self.pointer = ctypes.addressof(self._object)


class Browser:
    """A browser of its own inside a window. All it knows is in its folder."""

    def __init__(
        self,
        window: int,
        folder: Path,
        *,
        ready: Callable[[], None],
        failed: Callable[[Exception], None],
        allowed: Callable[[str], bool],
        arrived: Callable[[str], None],
        new_window: Callable[[str], None],
    ):
        """`folder` keeps the browser's own files, with the cookies encrypted. `allowed` says
        whether an address may be opened, and `arrived` hears of each one that was."""
        self._window, self._ready, self._failed = window, ready, failed
        self._allowed, self._arrived, self._new_window = allowed, arrived, new_window
        self._handlers: list[_Handler] = []
        self._controller: _Object | None = None
        self._view: _Object | None = None
        self._bounds = Rect()
        self._closed = False
        self.has_loaded = False  # the last page, without an error
        try:
            loader = ctypes.WinDLL(str(LOADER))
        except OSError as e:
            raise Missing("no loader") from e
        create = loader.CreateCoreWebView2EnvironmentWithOptions
        create.argtypes = [c_wchar_p, c_wchar_p, c_void_p, c_void_p]
        create.restype = c_long
        handler = self._handler(_ON_ENVIRONMENT, self._has_environment, c_long)
        self._options = _Options()
        result = create(None, str(folder), self._options.pointer, handler[1])
        if result < 0:
            raise Missing(f"not found, {result & 0xFFFFFFFF:#010x}")

    def _handler(self, interface: str, called: Callable, first=c_void_p) -> tuple:
        def safely(a, b) -> None:
            if self._closed:
                return
            try:
                called(a, b)
            except Exception as e:
                self._failed(e)

        self._handlers.append(_Handler(interface, safely, first))
        return self._handlers[-1].argument

    def _has_environment(self, result: int, pointer: int | None) -> None:
        _checked(result)
        try:
            environment = _Object(pointer, add_reference=True).as_(_ENVIRONMENT)
        except OSError as e:
            raise Missing("too old") from e
        options = environment.object(20)  # CreateCoreWebView2ControllerOptions
        done = self._handler(_ON_CONTROLLER, self._has_controller, c_long)
        environment.call(21, (c_void_p, self._window), (c_void_p, options._pointer), done)
        self._environment = environment

    def _has_controller(self, result: int, pointer: int | None) -> None:
        _checked(result)
        self._controller = _Object(pointer, add_reference=True)
        self._view = view = self._controller.object(25)  # get_CoreWebView2
        settings = view.object(3)
        settings.call(6, (c_int, 0))  # put_IsWebMessageEnabled
        settings.call(16, (c_int, 0))  # put_AreHostObjectsAllowed
        # Its files stay, so it must not keep what is typed. It never offers to keep passwords.
        settings.as_(_SETTINGS_4).call(28, (c_int, 0))  # put_IsGeneralAutofillEnabled
        for place, interface, called in (
            (7, _ON_STARTING, self._starting),
            (15, _ON_COMPLETED, self._completed),
            (44, _ON_NEW_WINDOW, self._opens_window),
        ):
            view.get(place, ctypes.c_int64, self._handler(interface, called))
        self.resize(self._bounds.right, self._bounds.bottom)
        self._ready()

    def _starting(self, _, pointer: int | None) -> None:
        event = _Object(pointer, add_reference=True)
        if not self._allowed(event.text(3)):
            event.call(8, (c_int, 1))  # put_Cancel

    def _completed(self, _, pointer: int | None) -> None:
        self.has_loaded = bool(_Object(pointer, add_reference=True).get(3, c_int))  # get_IsSuccess
        self._arrived(self.address)

    def _opens_window(self, _, pointer: int | None) -> None:
        event = _Object(pointer, add_reference=True)
        event.call(6, (c_int, 1))  # put_Handled: no window of its own
        self._new_window(event.text(3))

    # --- for the window -----------------------------------------------------------------

    @property
    def address(self) -> str:
        return self._view.text(4) if self._view else ""

    def open(self, address: str) -> None:
        self._view.call(5, (c_wchar_p, address))

    def resize(self, width: int, height: int) -> None:
        """In real pixels, not Qt's."""
        self._bounds = Rect(0, 0, width, height)
        if self._controller:
            self._controller.call(6, (Rect, self._bounds))

    def focus(self) -> None:
        if self._controller:
            self._controller.call(12, (c_int, 0))

    def cookies(self, address: str, found: Callable[[dict[str, str]], None]) -> None:
        """What the browser would send to this address."""

        def got(result: int, pointer: int | None) -> None:
            _checked(result)
            cookies = _Object(pointer, add_reference=True)
            each = [cookies.object(4, (c_uint32, n)) for n in range(cookies.get(3, c_uint32))]
            found({cookie.text(3): cookie.text(4) for cookie in each})

        manager = self._view.as_(_VIEW_2).object(66)
        manager.call(5, (c_wchar_p, address), self._handler(_ON_COOKIES, got, c_long))

    def close(self) -> None:
        self._closed = True
        if self._controller:
            self._controller.call(24)
        self._controller = self._view = self._environment = None
