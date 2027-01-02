"""Looks after the plugins: gets, installs, starts and stops them. None is on until the person
switches it on."""

from __future__ import annotations

import json
import logging
import random
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, Signal

from tunelink.media import songlist
from tunelink.media.service import Source
from tunelink.plugins import featured, package, signing
from tunelink.plugins.featured import Featured, Offer
from tunelink.plugins.host import CoverVideo, Host, Under
from tunelink.plugins.package import BadPlugin, Manifest, Package
from tunelink.releases import numbers

if TYPE_CHECKING:
    from tunelink.core.model import Peer, Track

    from .controller import Controller

log = logging.getLogger(__name__)

# ALLOWED: which plugins may ask which other ones for something: {asked: {asking: true or false}}
ON, NUMBER, ALLOWED = "plugins_on", "plugins_list", "plugins_allowed"  # names of settings
MAX_SETTINGS = 50_000
MAX_DATA = 4_000  # bytes of one message from a plugin to a linked device
STEADY = 60.0  # seconds. One that ran so long before it broke is started again


class PluginDesk(QObject):
    changed = Signal()  # which are here, on or offered, or how a download goes
    panel_changed = Signal(str)  # a plugin's id
    updated = Signal(str, str, object)  # plugin, item, value
    pause_wanted = Signal()  # a plugin plays something itself
    cover_changed = Signal()
    installed = Signal(str)  # one that wasn't here before
    _heard = Signal(object, object)  # carries messages from the links' threads to this one
    confirm = Signal(object)  # a Package that was downloaded: ask the person, then install() it

    def __init__(self, app: Controller, root: Path):
        super().__init__(app)
        self._app, self._root = app, root
        self.here: dict[str, Manifest] = {}
        self._signed: set[str] = set()  # those here whose files have TuneLink's signature
        self.featured: Featured | None = None
        self._look_here()
        self.hosts: dict[str, Host] = {}
        self._started: dict[str, float] = {}
        self._open: set[tuple[str, str]] = set()  # who asked whom, and has no answer yet
        self._hears: set[str] = set()  # those that get the music's sound
        self._devices: dict[str, list[dict[str, str]]] = {}  # the devices that each knows of
        self._told: dict[str, dict[str, Any]] = {}  # what each knows of the song that plays
        self._covers: dict[str, CoverVideo] = {}  # by plugin, the last one given at the end
        self._lines: dict[str, Under] = {}  # by plugin, for under the cover
        self._large = False
        self._sampled = ""  # the last song that a plugin got for showing what it does
        self._keeping: set[str] = set()  # those whose song is being looked for
        self.busy = ""  # the id of the plugin that is downloaded, or "list"
        self.note = ""
        app.player.sound.connect(self._give_sound)
        self.pause_wanted.connect(app.player.pause)
        app.player.changed.connect(self._tell_song)
        app.extras_changed.connect(self._tell_song)
        app.library_changed.connect(self._tell_song)  # a paired device may have brought lyrics
        self._heard.connect(self._pass_on)
        app.manager.on_plugin = self._heard.emit
        app.played_changed.connect(self._tell_song)  # the song's file may be complete now

    # --- state ----------------------------------------------------------------------

    def _on(self) -> list[str]:
        value = self._app.store.setting(ON)
        return [i for i in value if isinstance(i, str)] if isinstance(value, list) else []

    def is_on(self, id: str) -> bool:
        return id in self.hosts

    def offers(self) -> list[Offer]:
        return list(self.featured.offers) if self.featured else []

    def _look_here(self) -> None:
        """Which are here, and which of them are signed as they are now."""
        self.here = package.installed(self._root)
        offers = {(o.id, o.version): o.signature for o in self.offers()}
        self._signed = {
            id
            for id, m in self.here.items()
            if signing.check_installed(self._root / id, offers.get((id, m.version), ""))
        }

    def is_signed(self, id: str) -> bool:
        """Whether it was really made by TuneLink: what is here, or else what would be installed."""
        if id in self.here:
            return id in self._signed
        return any(o.id == id and o.signature for o in self.offers())

    def is_featured(self, id: str) -> bool:
        """Not if it is another thing than the one on the list, although it has the same name."""
        offer = next((o for o in self.offers() if o.id == id), None)
        have = self.here.get(id)
        other = have and offer and have.version == offer.version and offer.signature
        return offer is not None and not (other and id not in self._signed)

    def update_for(self, id: str) -> Offer | None:
        """A newer version of one that is here."""
        have = self.here.get(id)
        for o in self.offers():
            if have and o.id == id and numbers(o.version) > numbers(have.version):
                return o
        return None

    @property
    def badges(self) -> list[str]:
        return [h.badge for h in self.hosts.values() if h.badge]

    @property
    def covers(self) -> list[CoverVideo]:
        """The videos that were given for the place of this song's large cover, the one to show
        first. The others stand in when it can't be shown."""
        track = self._app.player.track
        return [v for v in reversed(self._covers.values()) if track and v.song == track.id]

    def _set_cover(self, id: str, video: CoverVideo | None) -> None:
        had = self._covers.pop(id, None)
        if video:
            self._covers[id] = video
        if video or had:
            self.cover_changed.emit()

    @property
    def under(self) -> Under | None:
        """The line for under this song's large cover, the last one given."""
        track = self._app.player.track
        mine = (u for u in reversed(self._lines.values()) if track and u.song == track.id)
        return next(mine, None)

    def _set_under(self, id: str, line: Under | None) -> None:
        had = self._lines.pop(id, None)
        if line:
            self._lines[id] = line
        if line != had:
            self.cover_changed.emit()

    def press_under(self, line: Under) -> None:
        for id, given in self._lines.items():
            if given == line and id in self.hosts:
                self.hosts[id].press("cover:again", song=line.song)
                return

    def cover_failed(self, video: CoverVideo) -> None:
        """The plugin that gave it hears that it couldn't be played."""
        for id, given in self._covers.items():
            if given == video and id in self.hosts:
                self.hosts[id].send("press", id="cover:failed", song=video.song)

    def answer_cover(self, video: CoverVideo, yes: bool) -> None:
        """The person answered the question under a video. The plugin that gave it hears it."""
        for id, given in self._covers.items():
            if given == video and id in self.hosts:
                self.hosts[id].press("cover:yes" if yes else "cover:no", song=video.song)
                return

    def set_large(self, on: bool) -> None:
        """Whether the large cover is on the screen, so that a plugin does nothing in vain."""
        self._large = on
        self._tell_song()

    # --- the list -------------------------------------------------------------------

    def start(self) -> None:
        """Those that were on, when TuneLink opens."""
        for id in self._on():
            if id in self.here:
                self._run(id)
        if self.here:
            self.look()  # one of them may have turned out to be bad

    def look(self) -> None:
        if self.busy:
            return
        self.busy = "list"
        self.changed.emit()

        def done(found: Featured) -> None:
            self.busy = ""
            if found.number >= (self._app.store.setting(NUMBER) or 0):
                self._app.store.set_setting(NUMBER, found.number)
                self.featured, self.note = found, ""
                self._look_here()
                self._stop_blocked()
            self.changed.emit()

        self._app.tasks.run(lambda _: featured.get_list(), done, self._failed)

    def _failed(self, e: Exception) -> None:
        self.busy = ""
        known = isinstance(e, BadPlugin)
        self.note = str(e) if known else "Couldn't reach GitHub. Please try again later."
        self.changed.emit()

    def _stop_blocked(self) -> None:
        for id, m in self.here.items():
            if (id, m.version) in self.featured.blocked and id in self._on():
                self.switch(id, False)
                self._app.say(f"{m.name} was switched off, because something is wrong with it")

    def is_blocked(self, id: str) -> bool:
        m = self.here.get(id)
        return bool(self.featured and m and (id, m.version) in self.featured.blocked)

    # --- getting one ----------------------------------------------------------------

    def get(self, offer: Offer) -> None:
        """Download and check it. Then the person is asked, and only then it is installed."""
        if self.busy:
            return
        self.busy, self.note = offer.id, ""
        self.changed.emit()

        def done(found: Package) -> None:
            self.busy = ""
            self.changed.emit()
            self.confirm.emit(found)

        self._app.tasks.run(lambda _: featured.get_plugin(offer), done, self._failed)

    def install(self, found: Package) -> None:
        id = found.manifest.id
        was_on, was_here = self.is_on(id), id in self.here
        self._stop(id)
        try:
            package.install(found, self._root)
        except (OSError, BadPlugin) as e:
            log.warning("could not install the plugin %s: %r", id, e)
            self.note = "The plugin couldn't be installed. Please try again."
        self._look_here()
        if was_on and id in self.here:
            self._run(id)
        self.changed.emit()
        if not was_here and id in self.here:
            self.installed.emit(id)

    def remove(self, id: str) -> None:
        self.switch(id, False)
        try:
            package.remove(id, self._root)
        except OSError:
            log.warning("could not remove the plugin %s", id, exc_info=True)
            self.note = "The plugin couldn't be removed completely. Please try again."
        else:
            self._app.store.set_setting(f"plugin:{id}", None)
            self._forget(id)
        self._look_here()
        self.changed.emit()

    # --- saving a song ---------------------------------------------------------------

    def _keep(self, id: str, title: str, artist: str) -> None:
        """Looks the song up on YouTube Music, and saves it only if it is clearly that one."""
        app = self._app

        def answer(why: str) -> None:
            if id in self.hosts:
                ok = why in ("", "had")
                self.hosts[id].send("kept", title=title, artist=artist, ok=ok, why=why)

        if id in self._keeping:
            answer("busy")
            return
        if songlist.named(title, artist, app.store.tracks()):
            answer("had")
            return
        self._keeping.add(id)

        def done(found: list[Track]) -> None:
            self._keeping.discard(id)
            if not (track := songlist.named(title, artist, found)):
                answer("not found")
                return
            app.add_to_library([track])
            app.download([track])
            answer("")

        def failed(_: Exception) -> None:
            self._keeping.discard(id)
            answer("failed")

        words = f"{artist} {title}"[:200]
        app.tasks.run(lambda _: app.service.search(words, Source.YOUTUBE_MUSIC, 10), done, failed)

    # --- one asks another -----------------------------------------------------------

    def _allowed(self) -> dict[str, dict[str, bool]]:
        value = self._app.store.setting(ALLOWED)
        return value if isinstance(value, dict) else {}

    def askers(self, id: str) -> dict[str, bool]:
        """The plugins that have asked this one for something, and whether they may."""
        return {a: on is True for a, on in self._allowed().get(id, {}).items() if a in self.here}

    def allow(self, id: str, asker: str, on: bool) -> None:
        value = self._allowed()
        value.setdefault(id, {})[asker] = on
        self._app.store.set_setting(ALLOWED, value)
        self.changed.emit()

    def _forget(self, id: str) -> None:
        """A plugin that comes back has to be allowed again."""
        rest = {
            asked: {a: on for a, on in askers.items() if a != id}
            for asked, askers in self._allowed().items()
            if asked != id
        }
        self._app.store.set_setting(ALLOWED, rest)

    def _ask(self, asker: str, id: str, data: dict[str, Any]) -> None:
        refused = ""
        if id == asker or id not in self.here or not self.here[id].offers:
            refused = "unknown"
        elif asker not in self.askers(id):
            self.allow(id, asker, False)  # from now on, the asked one's page has a switch for it
            asking, asked = self.here[asker].name, self.here[id].name
            self._app.say(f"{asking} wants to use {asked}. You can allow that on its page")
            refused = "not allowed"
        elif not self.askers(id)[asker]:
            refused = "not allowed"
        elif id not in self.hosts:
            refused = "off"
        if refused:
            self.hosts[asker].send("answer", by=id, refused=refused)
            return
        self._open.add((asker, id))
        self.hosts[id].send("asked", by=asker, name=self.here[asker].name, data=data)

    def _answer(self, id: str, asker: str, data: dict[str, Any]) -> None:
        if (asker, id) in self._open:
            self._open.discard((asker, id))
            if asker in self.hosts:
                self.hosts[asker].send("answer", by=id, data=data)

    # --- the same plugin on linked devices ------------------------------------------

    def _reached(self) -> list[Peer]:
        return [d.peer for d in self._app.manager.devices() if d.connected]

    def tell_devices(self) -> None:
        """Those that may know them, if one came or went."""
        curious = [i for i, h in self.hosts.items() if "devices" in h.manifest.permissions]
        if not curious:
            return
        devices = [{"id": p.device_id, "name": p.name} for p in self._reached()]
        for id in curious:
            if self._devices.get(id) != devices:
                self._devices[id] = devices
                self.hosts[id].send("devices", devices=devices)

    def _send(self, id: str, device: str, data: dict[str, Any]) -> None:
        peer = next((p for p in self._reached() if p.device_id == device), None)
        if peer and len(json.dumps(data)) <= MAX_DATA:
            message = {"t": "plugin", "plugin": id, "data": data}
            self._app.manager.send_remote(peer.static_key, message)

    def _pass_on(self, peer: Peer, message: dict[str, Any]) -> None:
        id, data = message.get("plugin"), message.get("data")
        host = self.hosts.get(id) if isinstance(id, str) else None
        if host and "devices" in host.manifest.permissions and isinstance(data, dict):
            self.tell_devices()  # so that it knows the one that it hears from
            host.send("heard", device=peer.device_id, name=peer.name, data=data)

    # --- running --------------------------------------------------------------------

    def switch(self, id: str, on: bool) -> None:
        was = self.is_on(id)
        others = [i for i in self._on() if i != id]
        self._app.store.set_setting(ON, [*others, id] if on else others)
        if on and not was and id in self.here:
            self._run(id)
        elif not on and was:
            self._stop(id)
            if text := self.here[id].after_off:
                self._app.say(text)
        self.changed.emit()

    def _run(self, id: str) -> None:
        settings = self._app.store.setting(f"plugin:{id}")
        components = getattr(self._app.account, "components", lambda: None)()
        settings = settings if isinstance(settings, dict) else {}
        host = Host(self.here[id], self._root / id, settings, self, components)
        self.hosts[id] = host
        self._started[id] = time.monotonic()
        host.changed.connect(lambda: self.panel_changed.emit(id))
        host.updated.connect(lambda item, value: self.updated.emit(id, item, value))
        host.said.connect(self._app.say)
        host.search_wanted.connect(lambda words: self._app.open("search", words))
        host.pause_wanted.connect(self.pause_wanted)
        host.next_wanted.connect(self._app.player.next)
        host.sample_wanted.connect(lambda: host.send("sample", **self._sample()))
        host.keep_wanted.connect(lambda title, artist: self._keep(id, title, artist))
        host.cover_wanted.connect(lambda video: self._set_cover(id, video))
        host.under_wanted.connect(lambda line: self._set_under(id, line))
        host.tells.connect(lambda device, data: self._send(id, device, data))
        host.asks.connect(lambda other, data: self._ask(id, other, data))
        host.answers.connect(lambda other, data: self._answer(id, other, data))
        host.saved.connect(lambda settings: self._save(id, settings))
        host.sound_wanted.connect(lambda on: self._let_hear(id, on))
        host.ended.connect(lambda broke: self._ended(id, host, broke))
        self._tell_song()
        self.tell_devices()

    def _save(self, id: str, settings: dict[str, Any]) -> None:
        if len(repr(settings)) <= MAX_SETTINGS:
            self._app.store.set_setting(f"plugin:{id}", settings)

    def _let_hear(self, id: str, on: bool) -> None:
        self._hears.add(id) if on else self._hears.discard(id)
        self._app.player.share_sound(bool(self._hears))

    def _give_sound(self, pcm: bytes) -> None:
        for id in self._hears & self.hosts.keys():
            self.hosts[id].sound(pcm)

    def _tell_song(self, *_) -> None:
        """Those that may know it, if something of it is new."""
        curious = [i for i, h in self.hosts.items() if "song" in h.manifest.permissions]
        if not curious:
            return
        song = self._song()
        for id in curious:
            if self._told.get(id) != song:
                self._told[id] = song
                self.hosts[id].send("song", **song)

    def _song(self) -> dict[str, Any]:
        app, track = self._app, self._app.player.track
        if track is None:
            return {"id": ""}
        lyrics, cover = app.store.lyrics(track.id), app.media.covers.find(track.id)
        if lyrics is None or cover is None:
            app.extras.ask(app.store.track(track.id) or track)
        file = app.player.file_of(track.id)
        return {
            "id": track.id,
            "title": track.title,
            "artists": list(track.artists),
            "ms": track.duration_ms,
            "playing": app.player.playing,
            "file": str(file or ""),
            "cover": str(cover or ""),
            "large": self._large,
            "looking": lyrics is None and app.extras.is_finding(track.id),
            "lyrics": lyrics
            and {"timed": lyrics.timed, "source": lyrics.source, "lines": lyrics.lines()},
        }

    def _sample(self) -> dict[str, str]:
        """Any saved song, if possible not the last one again, or else one that was played."""
        app = self._app
        saved = [f.track_id for f in app.store.files()]
        random.shuffle(saved)
        saved.sort(key=lambda id: id == self._sampled)
        for id in (*saved, *(t.id for t in app.player.around())):
            if file := app.player.file_of(id):
                self._sampled, track = id, app.store.track(id)
                cover = app.media.covers.find(id)
                return {
                    "id": id,
                    "title": track.title if track else "",
                    "file": str(file),
                    "cover": str(cover) if cover else "",
                }
        return {"id": "", "title": "", "file": "", "cover": ""}

    def _stop(self, id: str) -> None:
        if host := self.hosts.get(id):
            host.stop()

    def _ended(self, id: str, host: Host, broke: bool) -> None:
        if self.hosts.get(id) is not host:
            return
        del self.hosts[id]
        host.deleteLater()
        self._let_hear(id, False)
        self._told.pop(id, None)
        self._devices.pop(id, None)
        self._set_cover(id, None)
        self._set_under(id, None)
        self._open = {pair for pair in self._open if id not in pair}
        if broke and time.monotonic() - self._started[id] > STEADY:
            self._run(id)
        elif broke:
            self._app.store.set_setting(ON, [i for i in self._on() if i != id])
            self._app.say(f"{self.here[id].name} stopped by itself, so it was switched off")
        self.panel_changed.emit(id)
        self.changed.emit()

    def stop(self) -> None:
        """TuneLink closes. They are on again next time."""
        for id in list(self.hosts):
            self._stop(id)
