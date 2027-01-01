"""The real PC code, driven by the Kotlin tests: one JSON command per line in, one answer out."""

import ipaddress
import json
import random
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path

from tunelink.core import backup as backup_files
from tunelink.core import rank
from tunelink.core.lyrics import Lyrics
from tunelink.core.model import Position, Track
from tunelink.core.store import InvalidRecord, PullAgain, Store, valid_position
from tunelink.link import session as link
from tunelink.link.manager import LinkManager
from tunelink.link.pairing import PairingDesk
from tunelink.link.secure import HandshakeFailed, Identity
from tunelink.link.stream import SocketStream
from tunelink.media.service import MediaFolder
from tunelink.wifi import NetworkListener, WifiLinks, dial

dial.HOME_NETWORKS.append(ipaddress.ip_network("127.0.0.0/8"))  # the simulated phone is here

now = {}  # clock per store, None means the real one
stores = []


def track(t):
    return Track(t["id"], t["title"], tuple(t.get("artists", ())))


# --- stores -------------------------------------------------------------------------------


def new_store(path=":memory:"):
    n = len(stores)
    now[n] = None
    stores.append(Store(path, clock=lambda: int(time.time() * 1000) if now[n] is None else now[n]))
    return n


def backup(store, path):
    stores[store]._db.execute("VACUUM INTO ?", (path,))


def backup_file(store, path):
    backup_files.write(Path(path), backup_files.Backup(1, stores[store].backup()))


def restore_file(store, path):
    back = stores[store].restore(backup_files.read(Path(path)).records)
    return [back.tracks, back.playlists, back.items, back.votes]


def set_clock(store, ms):
    now[store] = ms


def edit(store, action, args):
    args = [track(a) if isinstance(a, dict) else a for a in args]
    return getattr(stores[store], action)(*args)


def view(store):
    s = stores[store]
    return {
        "tracks": sorted([t.id, t.title, list(t.artists)] for t in s.tracks()),
        "playlists": sorted(
            [p.id, p.name, p.track_count, p.excluded, [[i.id, i.track.id] for i in s.items(p.id)]]
            for p in s.playlists()
        ),
        "scores": s.scores(),
    }


def close(store):
    stores[store].close()


def known(store):
    at = stores[store].position()
    return {"vv": at.vv, "marks": at.marks}


def changes(store, since):
    records, at = stores[store].changes_since(valid_position(since["vv"], since.get("marks")))
    return {"records": records, "vv": at.vv, "marks": at.marks}


def merge(store, batch):
    r = stores[store].merge(batch["records"], Position(batch["vv"], batch["marks"]), True)
    return [sorted(r.tracks), sorted(r.playlists), r.items]


def valid(texts):
    def ok(text):
        try:
            Store(":memory:").merge([json.loads(text)], Position({"a": 1}))
            return True
        except ValueError:  # InvalidRecord, broken JSON, and text that can't be stored
            return False

    return [ok(t) for t in texts]


def ranks(pairs):
    return [rank.between(*p) for p in pairs]


# --- one PC that the phone connects to ------------------------------------------------------


class PC:
    def __init__(self, root):
        self.root = Path(root)
        self.store = stores[new_store(self.root / "pc.db")]
        self.media = MediaFolder(self.root / "pc-audio", self.store)
        self.identity = Identity.generate()
        self.time = 0.0
        self.desk = PairingDesk(clock=lambda: self.time)
        self.session = None
        self.changes = 0
        self.wifi_changes = 0
        self.wifi = WifiLinks(
            self.identity, self.store, self.media, "Søren's PC",
            on_library_changed=self.changed_over_wifi,
        )  # fmt: skip
        self.server = socket.create_server(("127.0.0.1", 0))
        self.answered = threading.Semaphore(0)
        threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        while True:
            stream = SocketStream(self.server.accept()[0])
            self.session = None
            try:
                s = link.listen(
                    stream, self.identity, self.store, self.media, "Søren's PC", self.desk
                )
                s.on_library_changed = self.changed
                self.wifi.attach(s)
                self.session = s.start()
            except HandshakeFailed:
                pass
            self.answered.release()

    def changed(self):
        self.changes += 1

    def changed_over_wifi(self, key):
        self.wifi_changes += 1


pc = None


def start_pc(root):
    global pc
    pc = PC(root)
    return {"store": len(stores) - 1, "port": pc.server.getsockname()[1]}


class TcpListener:
    """Stands in for the PC app's Bluetooth listener."""

    address = "AA:BB:CC:DD:EE:FF"
    state = None

    def __init__(self, on_connection, on_state):
        self.on_connection = on_connection
        self.server = socket.create_server(("127.0.0.1", 0))

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            stream = SocketStream(self.server.accept()[0])
            threading.Thread(target=self.on_connection, args=(stream,), daemon=True).start()

    def close(self):
        self.server.close()

    def set_discoverable(self, on):
        pass


class NoBluetooth(TcpListener):
    address = None


def start_app(root, network=False):
    """The PC app without its window: it syncs and copies by itself."""
    global app
    store = Store(Path(root) / "app.db")
    media = MediaFolder(Path(root) / "app", store)
    app = LinkManager(
        store, media, "Office PC", Path(root) / "app.key",
        NoBluetooth if network else TcpListener,
        network=lambda *a: NetworkListener(*a, addresses=lambda: ["127.0.0.1"]),
    )  # fmt: skip
    if network:
        app.set_network(True)
    app.on_remote = lambda key, message: (remote.append(message), play_again(key))
    app.start()
    return {"port": app._listener.server.getsockname()[1]}


headset = None  # where the plugin's messages go, and what it says about the headset


def app_headset(id, on, ok=True):
    """Stands in for the plugin on the PC. Without ok, connecting never works."""
    global headset
    headset = {"id": id, "on": on, "ok": ok, "told": []}

    def heard(peer, message):
        data = message["data"]
        headset["told"].append(data)
        if data["kind"] == "do":
            headset["on"] = data["on"] and headset["ok"]
        if data["kind"] in ("do", "ask"):
            say(peer, {"kind": "state", "headsets": [{"id": id, "name": "KZ", "on": headset["on"]}]})

    def say(peer, data):
        app.send_remote(peer.static_key, {"t": "plugin", "plugin": "headset", "data": data})

    app.on_plugin = heard
    for peer in app._store.peers():
        heard(peer, {"data": {"kind": "ask"}})


def app_headset_move(id, to):
    for peer in app._store.peers():
        data = {"kind": "move", "headset": id, "to": to}
        app.send_remote(peer.static_key, {"t": "plugin", "plugin": "headset", "data": data})


def app_headset_told():
    return headset["told"]


remote = []  # what the phone's remote control said
plays = None  # what this PC answers


def play_again(key):
    if plays is not None:
        app.send_remote(key, {"t": "remote.now", **plays})


def app_plays(now):
    """Stands in for tunelink/ui/remote.py. None: it doesn't answer."""
    global plays
    plays = now
    for peer in app._store.peers():
        play_again(peer.static_key)


def app_remote():
    return [m for m in remote if m["t"] != "remote.on"]


def app_asked():
    return len(remote)


def app_lyrics(track_id, text):
    app._store.set_lyrics(track_id, Lyrics(text, False, "Somebody"))


def app_hang_up():
    for link in list(app._links.values()):
        link.session.close()


def app_offer():
    end = time.monotonic() + 5
    while app.network_enabled and app.network_state != "READY" and time.monotonic() < end:
        time.sleep(0.01)
    # Phones only take home addresses. The test turns this one back.
    return app.show_code().to_uri().replace("127.0.0.1", "192.168.7.7")


def stop_app():
    app.stop()
    app._store.close()


def app_has():
    return [f.track_id for f in app._store.files() if app._media.find(f.track_id)]


def offer():
    # A Windows PC's name can hold anything.
    code = pc.desk.open("Søren's PC & more", pc.identity.public_key, "AA:BB:CC:DD:EE:FF")
    return code.to_uri()


def advance(seconds):
    pc.time += seconds


def connected():
    """Wait for the PC to finish a handshake. False if it refused."""
    assert pc.answered.acquire(timeout=20)
    return pc.session is not None


def peers():
    return [[p.name, p.device_id] for p in pc.store.peers()]


def closed():
    end = time.monotonic() + 5
    while not pc.session.closed and time.monotonic() < end:
        time.sleep(0.01)
    return pc.session.closed


def library_changes():
    return pc.changes


def add_song(n, size):
    t = Track(f"yt:{n:011d}", f"Song {n}")
    pc.store.add_track(t)
    source = pc.media.root / "incoming"
    source.write_bytes(random.Random(n).randbytes(size))
    f = pc.media.adopt(t.id, source, "audio/webm")
    return {"track_id": f.track_id, "sha256": f.sha256, "path": str(pc.media.find(t.id))}


def add_cover(track_id, hex):
    pc.media.covers.adopt(track_id, bytes.fromhex(hex))


def set_lyrics(track_id, text, timed):
    pc.store.set_lyrics(track_id, Lyrics(text, timed, "Somebody"))


def sync_extras():
    return list(pc.session.sync_extras())


def extras(track_id):
    cover, lyrics = pc.media.covers.find(track_id), pc.store.lyrics(track_id)
    return [cover and cover.read_bytes().hex(), lyrics and [lyrics.text, lyrics.timed, lyrics.source]]


def act_like_0_1_0():
    """Its hello said nothing about covers, and a question about them got no answer."""
    hello = {"t": "hello", "v": 1, "device_id": pc.store.device_id, "name": "Old"}
    link._hello = lambda store, name: link._encode(hello)


def damage(track_id):
    path = pc.media.find(track_id)
    path.write_bytes(bytes(path.stat().st_size))


def sync(allow=False):
    pc.session.sync_library(allow)


def notify():
    pc.session.notify_library_changed()


def copy_missing():
    return [pc.session.fetch_file(f).sha256 for f in pc.session.missing_files()]


def read_while_copying():
    """Start a bulk copy, then play. Returns the finishing order."""
    (f,) = pc.session.missing_files()
    order = []

    def run(name, *args, **kw):
        pc.session.read(f, *args, **kw)
        order.append(name)

    bulk = threading.Thread(target=run, args=("bulk", 0, 1_000_000), kwargs={"playing": False})
    bulk.start()
    time.sleep(0.05)
    run("playing", 1_000_000, 100_000)
    bulk.join(20)
    return order


def phone_key():
    return pc.session.peer.static_key


def allow_wifi(on):
    pc.wifi.set_enabled(on)


def on_wifi():
    return pc.wifi.on_wifi(phone_key())


def wifi_changes():
    return pc.wifi_changes


def copy_over_best():
    """Copy what is missing. Returns the hash of each song, and which links carried them."""
    used = []

    def progress(done, total):
        used.append(on_wifi())
        end = time.monotonic() + 5
        while not on_wifi() and time.monotonic() < end:  # give the phone time to open its door
            time.sleep(0.01)

    missing = pc.wifi.best(phone_key()).missing_files()
    done = [pc.wifi.fetch_file(phone_key(), f, progress).sha256 for f in missing]
    return {"done": done, "used": used}


def unpair_everywhere():
    pc.wifi.unpair(phone_key())


def unpair():
    pc.session.unpair()


def hang_up():
    pc.session.close()


def send_raw(hex):
    pc.session._channel.send(bytes.fromhex(hex))


COMMANDS = {f.__name__: f for f in list(globals().values()) if callable(f)}

for line in sys.stdin:
    message = json.loads(line)
    try:
        answer = {"ok": COMMANDS[message.pop("do")](**message)}
    except (InvalidRecord, PullAgain, KeyError, sqlite3.Error) as e:
        answer = {"error": type(e).__name__}
    except Exception as e:
        answer = {"error": type(e).__name__, "text": repr(e)}
    print(json.dumps(answer), flush=True)
