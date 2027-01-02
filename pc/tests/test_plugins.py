"""Checking a plugin must never run any of it. The trap plugins here would each leave a mark."""

import base64
import hashlib
import io
import json
import os
import pickle
import stat
import sys
import time
import zipfile
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget
from simulated import Phone
from test_ui import app, window  # noqa: F401
from test_ui_podcasts import until

from tunelink.core.lyrics import Lyrics
from tunelink.core.model import Track
from tunelink.plugins import featured, package, signing
from tunelink.plugins.host import checked_items
from tunelink.plugins.package import API, BadPlugin, Need
from tunelink.ui.cards import Switch
from tunelink.ui.controller import Route
from tunelink.ui.plugins import PUBLIC_KEY, PluginPage
from tunelink.ui.window import _COUNT, _ON

MANIFEST = {
    "tunelink_plugin": 1,
    "id": "small",
    "name": "Small one",
    "version": "1.0.0",
    "about": "For the tests.",
    "permissions": ["sound"],
    "need": {"text": "Needs a cable first.", "link": "https://vb-audio.com/Cable/"},
}
PROGRAM = """
import json, struct, sys
def tell(**m): print(json.dumps(m), flush=True)
while True:
    head = sys.stdin.buffer.read(5)
    if len(head) < 5: sys.exit()
    raw = sys.stdin.buffer.read(struct.unpack("<I", head[1:])[0])
    if head[:1] == b"S":
        tell(t="update", id="heard", value=len(raw))
        continue
    m = json.loads(raw)
    if m["t"] == "hello":
        print("this isn't JSON", flush=True)
        tell(t="panel", items=[
            {"kind": "switch", "id": "a", "text": "A switch", 
             "value": m["settings"].get("a", False)},
            {"kind": "meter", "id": "heard", "text": "Heard", "value": 0},
            {"kind": "link", "id": "bad", "text": "Bad", "url": "file:///C:/Windows/calc.exe"},
            {"kind": "unknown", "id": "u"}])
        tell(t="sound", on=True)
    elif m["t"] == "set":
        tell(t="save", settings={m["id"]: m["value"]})
        tell(t="badge", text="Somebody can hear you")
    elif m["t"] == "press" and m["id"] == "find":
        tell(t="search", text="some  words")
        tell(t="search", text="more words")
    elif m["t"] == "press" and m["id"] == "ask":
        tell(t="ask", plugin="other", data={"n": 1})
    elif m["t"] == "press" and m["id"] == "next":
        tell(t="next")
    elif m["t"] == "song":
        words = m.get("lyrics") and m["lyrics"]["lines"]
        tell(t="badge", text=json.dumps([m["id"], m.get("title"), m.get("playing"), words]))
    elif m["t"] == "press":
        raise SystemExit(3)
    elif m["t"] in ("devices", "heard"):
        tell(t="badge", text=json.dumps(m.get("data") or [d["name"] for d in m["devices"]]))
        if m["t"] == "heard":
            tell(t="tell", device=m["device"], data={"back": m["name"]})
            tell(t="tell", device=m["device"], data={"long": "x" * 5000})
            tell(t="tell", device="nobody", data={})
    elif m["t"] == "asked":
        tell(t="answer", plugin=m["by"], data={"got": m["data"]})
        tell(t="answer", plugin="nobody", data={})
    elif m["t"] == "answer":
        tell(t="badge", text=m.get("refused") or json.dumps(m["data"]))
"""


def packed(files=None, manifest=MANIFEST, program=PROGRAM):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        if manifest is not None:
            z.writestr("plugin.json", json.dumps(manifest))
        if program is not None:
            z.writestr("main.py", program)
        for name, data in (files or {}).items():
            z.writestr(name, data)
    return out.getvalue()


class Trap:
    def __init__(self, mark):
        self.mark = mark

    def __reduce__(self):
        return open, (self.mark, "w")


def test_checking_and_installing_runs_nothing(tmp_path, monkeypatch):
    mark, root = tmp_path / "mark", tmp_path / "plugins"
    code = f"open({str(mark)!r}, 'w')\n"
    names = ["json.py", "__init__.py", "sitecustomize.py", "setup.py", "conftest.py", "stat.py"]
    files = dict.fromkeys(names, code)
    files |= {
        "trap.pth": "import os; " + code,
        "install.bat": f"echo x > {mark}",
        "settings.pickle": pickle.dumps(Trap(str(mark))),
        "tunelink/__init__.py": code,
    }
    raw = packed(files, program=code)
    path, modules = list(sys.path), set(sys.modules)
    root.mkdir()
    monkeypatch.chdir(root)
    found = package.read_package(raw)
    target = package.install(found, root)
    monkeypatch.chdir(target)  # the worst place to be in
    assert package.installed(root)["small"].name == "Small one"
    monkeypatch.chdir(root)  # Windows doesn't replace a folder that somebody is in
    package.install(package.read_package(raw), root)
    assert not mark.exists()
    assert sys.path == path and not {m for m in set(sys.modules) - modules if "tunelink" in m}
    assert {p.name for p in tmp_path.iterdir()} == {"plugins"}
    assert [p.name for p in root.iterdir()] == ["small"]
    monkeypatch.chdir(tmp_path)
    package.remove("small", root)
    assert not mark.exists() and list(root.iterdir()) == []


@pytest.mark.parametrize(
    "name",
    ["../out.py", "a/../../out.py", "/out.py", "C:/out.py", "C:out.py", "a\\..\\out.py", "a//b",
     "nul.txt", "COM1", "x.", "x ", ".hidden", "MAIN.PY", "main.py/x", "a" * 130],
)  # fmt: skip
def test_file_names_that_are_refused(name):
    with pytest.raises(BadPlugin):
        package.read_package(packed({name: "x"}))


def test_a_name_with_a_zero_byte_is_refused():
    raw = packed({"aQQ.py": ""}).replace(b"aQQ.py", b"a\0Q.py")
    with pytest.raises(BadPlugin):
        package.read_package(raw)


def test_links_bombs_and_damage_are_refused(monkeypatch):
    link = zipfile.ZipInfo("link")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    out = io.BytesIO(packed())
    with zipfile.ZipFile(out, "a") as z:
        z.writestr(link, "/etc/passwd")
    bad = [
        out.getvalue(),
        b"",
        b"no zip",
        packed()[:-40],
        packed({f"f{i}": "" for i in range(300)}),
    ]
    bad.append(packed({"big": bytes(package.MAX_UNPACKED + 1)}))
    for raw in bad:
        with pytest.raises(BadPlugin):
            package.read_package(raw)


@pytest.mark.parametrize(
    "change",
    [{"tunelink_plugin": API + 1}, {"tunelink_plugin": True},
     {"id": "../x"}, {"id": "Big"}, {"version": "1"}, {"name": 5},
     {"name": ""}, {"permissions": ["files"]}, {"permissions": "sound"},
     {"need": {"text": "x", "link": "http://example.com/"}},
     {"need": {"text": "x", "link": "file:///x"}}],
)  # fmt: skip
def test_bad_manifests_are_refused(change):
    with pytest.raises(BadPlugin):
        package.read_package(packed(manifest=MANIFEST | change))


def test_kind_goes_by_the_files_not_by_what_it_says():
    assert not package.runs_code({"recipe.json"})
    for names in ({"recipe.json", "main.py"}, {"recipe.json", "x"}, {"main.py"}, set()):
        assert package.runs_code(names)


def signed(plugins, number=1, blocked=(), key=None):
    key = key or Ed25519PrivateKey.generate()
    text = json.dumps({"number": number, "plugins": plugins, "blocked": list(blocked)})
    signature = base64.b64encode(key.sign(featured.signed_text(text))).decode()
    public = base64.b64encode(key.public_key().public_bytes_raw()).decode()
    return json.dumps({"list": text, "signature": signature}).encode(), public


def entry(raw, **more):
    keys = ("id", "name", "version", "about", "need")
    digest = hashlib.sha256(raw).hexdigest()
    return {k: MANIFEST[k] for k in keys} | {"api": 1, "sha256": digest} | more


def sealed(key, files=None, **more):
    """A package with a signature inside, and that signature."""
    found = package.read_package(packed(files, **more)).files
    signature = base64.b64encode(key.sign(signing.signed_files(found))).decode()
    return packed((files or {}) | {signing.SIGNATURE: signature}, **more), signature


@pytest.fixture
def plugin_key(monkeypatch):
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes_raw()).decode()
    monkeypatch.setattr(signing, "PUBLIC_KEY", public)
    return key


def test_a_signature_is_for_every_file(plugin_key):
    raw, signature = sealed(plugin_key, {"more.py": "1"})
    assert signing.is_signed(package.read_package(raw).files)
    sig = {signing.SIGNATURE: signature}
    for files, more in [
        ({"more.py": "2"}, {}),
        ({}, {}),
        ({"more.py": "1", "extra.py": ""}, {}),
        ({"more.py": "1", "__pycache__/more.cpython-313.pyc": ""}, {}),
        ({"More.py": "1"}, {}),
        ({"more.py": "1"}, {"program": PROGRAM + "#"}),
        ({"more.py": "1"}, {"manifest": MANIFEST | {"name": "Signed by TuneLink"}}),
    ]:
        assert not signing.is_signed(package.read_package(packed(files | sig, **more)).files)
    for bad in ("", "x", "\xe9", signature + "\n", signature[:-4]):
        changed = packed({"more.py": "1", signing.SIGNATURE: bad})
        assert not signing.is_signed(package.read_package(changed).files)
    by_another = sealed(Ed25519PrivateKey.generate())[0]
    assert not signing.is_signed(package.read_package(by_another).files)
    assert not signing.is_signed(package.read_package(packed()).files)


def test_an_installed_plugin_loses_its_signature_when_it_changes(plugin_key, tmp_path):
    raw, signature = sealed(plugin_key, {"more.py": "1"})
    folder = package.install(package.read_package(raw), tmp_path)
    assert signing.check_installed(folder)
    cache = folder / "__pycache__"  # from TuneLink up to 0.15. It could hold anything
    cache.mkdir()
    (cache / "more.cpython-313.pyc").write_bytes(b"x")
    assert signing.check_installed(folder) and not cache.exists()
    (folder / "extra.txt").write_text("")
    assert not signing.check_installed(folder) and not signing.check_installed(folder, signature)
    (folder / "extra.txt").unlink()
    (folder / "more.py").write_text("2")
    assert not signing.check_installed(folder) and not signing.check_installed(folder, signature)


def test_an_unsigned_plugin_is_left_as_it_is(plugin_key, tmp_path):
    folder = package.install(package.read_package(packed({"__pycache__/x.pyc": "x"})), tmp_path)
    before = sorted(folder.rglob("*"))
    assert not signing.check_installed(folder) and sorted(folder.rglob("*")) == before


def test_list_has_to_be_signed():
    raw, public = signed([entry(packed()), entry(b"", api=API + 1), entry(b"", id="../x")])
    assert [o.id for o in featured.read_list(raw, public).offers] == ["small"]
    other = signed([])[1]
    for bad in (raw.replace(b"Small", b"Smell"), b"{}", b"[]", b"x"):
        with pytest.raises(BadPlugin):
            featured.read_list(bad, public)
    with pytest.raises(BadPlugin):
        featured.read_list(raw, other)
    with pytest.raises(BadPlugin):
        featured.read_list(raw)  # with the key in the app


class Branch:
    """In place of GitHub."""

    def __init__(self, monkeypatch):
        self.files, self.key = {}, Ed25519PrivateKey.generate()
        self.offer(packed())
        public = base64.b64encode(self.key.public_key().public_bytes_raw()).decode()
        read = featured.read_list
        monkeypatch.setattr(featured, "read_list", lambda raw: read(raw, public))
        monkeypatch.setattr(featured, "_get", lambda name, most: self.files[name])

    def offer(self, raw, number=1, blocked=(), **more):
        e = entry(raw, **more)
        self.files[f"small-{e['version']}.zip"] = raw
        self.files["featured.json"] = signed([e], number, blocked, self.key)[0]


@pytest.fixture
def branch(monkeypatch):
    return Branch(monkeypatch)


@pytest.fixture
def page(app, branch, window, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(
        "tunelink.ui.window.confirm_install", lambda _, found: asked.append(found) or True
    )
    window.open(Route("plugins"))
    page = window.page
    page.asked, page.window_ = asked, window
    until(app, lambda: page.desk.offers())
    yield page
    page.desk.stop()


def install(app, page):  # noqa: F811
    """And gives the plugin's own page, which opens then."""
    page.rows["small"].get.click()
    until(app, lambda: "small" in page.desk.here)
    own = page.window_.page
    assert isinstance(own, PluginPage) and own.id == "small"
    return own


def test_offered_plugin_can_only_be_installed(app, page):  # noqa: F811
    row = page.rows["small"]
    assert "Runs code" in row.kind.text()
    assert row.open.isHidden() and row.remove.isHidden() and not row.get.isHidden()
    own = install(app, page)
    row = page.rows["small"]
    assert not row.open.isHidden() and not row.remove.isHidden() and row.get.isHidden()
    texts = [w.text() for w in own.findChildren(type(own.name)) if not w.isHidden()]
    assert "Needs a cable first." in texts and not own.on.isChecked()


def test_badge_only_on_signed_plugins_and_with_the_key(app, page, branch, plugin_key):  # noqa: F811
    own = install(app, page)
    row = page.rows["small"]
    assert own.signed.isHidden() and row.signed.isHidden()
    # A later list has the signature of the version that is here already.
    branch.offer(packed(), 2, signature=sealed(plugin_key)[1])
    page.desk.look()
    until(app, lambda: not page.desk.busy)
    assert not own.signed.isHidden() and not row.signed.isHidden()
    assert signing.PUBLIC_KEY != PUBLIC_KEY and PUBLIC_KEY in own.signed.toolTip()
    page.desk.switch("small", True)
    until(app, lambda: page.desk.hosts["small"].items)
    page.desk.switch("small", False)
    page.desk.featured = None  # without the list it goes by what lies there
    page.desk._look_here()
    assert page.desk.is_signed("small") and "Not from" not in row.kind.text()
    (page.desk._root / "small" / "main.py").write_text(PROGRAM + "#")
    page.desk.look()
    until(app, lambda: not page.desk.busy)
    assert own.signed.isHidden() and row.signed.isHidden()
    assert "Not from TuneLink" in row.kind.text()


def test_badge_on_one_that_is_only_offered(app, page, branch, plugin_key):  # noqa: F811
    raw, signature = sealed(plugin_key)
    assert page.rows["small"].signed.isHidden()
    branch.offer(raw, 2, signature=signature)
    page.desk.look()
    until(app, lambda: not page.desk.busy)
    assert not page.rows["small"].signed.isHidden()
    assert not install(app, page).signed.isHidden()


def place(window, name):  # noqa: F811
    places = window.places
    return next(i for n in range(places.count()) if (i := places.item(n)).text() == name)


def test_the_sidebar_switches_and_opens_an_installed_plugin(app, page):  # noqa: F811
    w = page.window_
    w.show()
    install(app, page)
    w.open(Route("home"))

    def press(right):
        box = w.places.visualItemRect(place(w, "Small one"))
        at = box.center()
        at.setX(box.right() - 30 if right else box.left() + 60)
        QTest.mouseClick(w.places.viewport(), Qt.MouseButton.LeftButton, pos=at)
        app.processEvents()

    assert place(w, "Small one").data(_ON) is False
    press(right=True)
    until(app, lambda: page.desk.is_on("small"))
    assert place(w, "Small one").data(_ON) is True and w.route.page == "home"
    press(right=True)
    until(app, lambda: not page.desk.is_on("small"))
    press(right=False)
    until(app, lambda: w.route == Route("plugin", "small"))
    assert not page.desk.is_on("small")
    w.places.setCurrentItem(place(w, "Small one"))
    QTest.keyClick(w.places, Qt.Key.Key_Space)
    until(app, lambda: page.desk.is_on("small"))


def cut_off(page):
    """The texts of a page that don't fit in the place they got."""
    inside, bad = page.widget(), []
    for w in inside.findChildren(QWidget):
        if not w.isVisibleTo(inside) or not hasattr(w, "text"):
            continue
        right = w.mapTo(inside, w.rect().topRight()).x()
        high = (
            w.heightForWidth(w.width()) if w.hasHeightForWidth() else w.minimumSizeHint().height()
        )
        if (
            right > page.viewport().width()
            or w.height() < high
            or w.width() < w.minimumSizeHint().width()
        ):
            bad.append((w.text(), w.geometry(), high))
    return bad


@pytest.mark.parametrize("width", [780, 1000, 1240, 1900])
def test_nothing_is_cut_off_in_narrow_and_wide_windows(app, page, width):  # noqa: F811
    long = (
        "A sentence that somebody wrote for a plugin of their own, and it goes on for a while. " * 4
    )
    word = "https://example.org/" + "x" * 200
    w = page.window_
    own = install(app, page)
    own.on.click()
    until(app, lambda: page.desk.hosts["small"].items)
    host = page.desk.hosts["small"]
    host.items = checked_items([
        {"kind": "text", "id": "1", "text": long},
        {"kind": "switch", "id": "2", "text": long, "value": True},
        {"kind": "slider", "id": "3", "text": long, "value": 5},
        {"kind": "choice", "id": "4", "text": long, "value": "a", "options": [["a", long]]},
        {"kind": "button", "id": "5", "text": long},
        {"kind": "text", "id": "6", "text": word},
        {"kind": "link", "id": "7", "text": word, "url": "https://example.org"},
        {"kind": "warning", "id": "8", "text": long},
    ])  # fmt: skip
    m = page.desk.here["small"]
    page.desk._signed.add("small")
    page.desk.here["small"] = replace(m, name="Name " * 11, about=long, need=Need(long, word))
    host.badge = long
    host.changed.emit()
    page.desk.changed.emit()
    w.resize(width, 700)
    app.processEvents()
    width = w.width()  # Windows makes it no wider than the screen
    tabs = ("playback", "podcasts", "account", "devices", "storage", "appearance", "about")
    settings = [Route("settings", tab) for tab in tabs]
    for route in (Route("plugin", "small"), Route("plugins"), *settings):
        w.open(route)
        for _ in range(6):
            app.processEvents()
        assert w.width() == width
        assert cut_off(w.page) == []


def test_removing_a_plugin_takes_it_out_of_the_sidebar_and_leaves_its_page(app, page):  # noqa: F811
    w = page.window_
    install(app, page)
    assert w.route.page == "plugin"
    page.desk.remove("small")
    assert w.route.page == "plugins"
    names = [w.places.item(n).text() for n in range(w.places.count())]
    assert "Small one" not in names and "Get plugins" in names
    assert all(r.page != "plugin" for r in w._history)


def test_install_switch_on_use_and_off(app, page):  # noqa: F811
    desk, music = page.desk, page.desk._app
    own = install(app, page)
    assert page.asked and not desk.hosts and desk._on() == []  # here, but not on
    own.on.click()
    until(app, lambda: desk.hosts["small"].items)
    assert [i["id"] for i in desk.hosts["small"].items] == ["a", "heard"]
    until(app, lambda: desk._hears)
    music.player.sound.emit(bytes(50))
    until(app, lambda: desk.hosts["small"].items[1]["value"] == 50)
    own.panel.findChild(Switch).click()
    until(app, lambda: desk.badges == ["Somebody can hear you"])
    assert music.store.setting("plugin:small") == {"a": True}
    own.on.click()
    until(app, lambda: not desk.hosts)
    assert desk._on() == [] and desk.badges == [] and not desk._hears
    own.on.click()  # it still knows its settings
    until(app, lambda: desk.hosts["small"].items)
    assert desk.hosts["small"].items[0]["value"] is True


def test_one_that_breaks_is_switched_off(app, page):  # noqa: F811
    install(app, page)
    page.desk.switch("small", True)
    until(app, lambda: page.desk.hosts["small"].items)
    page.desk.hosts["small"].send("press", id="x")
    until(app, lambda: not page.desk.hosts)
    assert page.desk._on() == []


def test_changed_download_is_refused(app, page, branch):  # noqa: F811
    branch.files["small-1.0.0.zip"] = packed({"more.py": ""})
    page.rows["small"].get.click()
    until(app, lambda: page.desk.note)
    assert not page.asked and not page.desk.here


def test_saying_no_installs_nothing(app, page, monkeypatch):  # noqa: F811
    monkeypatch.setattr("tunelink.ui.window.confirm_install", lambda *_: False)
    page.rows["small"].get.click()
    until(app, lambda: not page.desk.busy)
    assert not page.desk.here


def test_update_asks_again_and_an_old_list_is_ignored(app, page, branch):  # noqa: F811
    install(app, page)
    old = branch.files["featured.json"]
    branch.offer(packed(manifest=MANIFEST | {"version": "1.1.0"}), 2, version="1.1.0")
    page.desk.look()
    until(app, lambda: page.desk.update_for("small"))
    assert page.rows["small"].get.text() == "Update"
    assert place(page.window_, "Get plugins").data(_COUNT) == "1"
    page.rows["small"].get.click()
    until(app, lambda: page.desk.here["small"].version == "1.1.0")
    assert len(page.asked) == 2
    branch.files["featured.json"] = old
    page.desk.look()
    until(app, lambda: not page.desk.busy)
    assert page.desk.offers()[0].version == "1.1.0"


def test_a_bad_version_is_switched_off(app, page, branch):  # noqa: F811
    own = install(app, page)
    page.desk.switch("small", True)
    branch.offer(packed(), 2, [{"id": "small", "version": "1.0.0"}])
    page.desk.look()
    until(app, lambda: not page.desk.hosts)
    assert not own.on.isEnabled() and "wrong" in own.trouble.text()


def test_a_plugin_that_hangs_does_not_hold_up_closing(app, page, branch):  # noqa: F811
    branch.offer(packed(program="import time\nwhile True: time.sleep(9)"))
    page.desk.look()
    until(app, lambda: not page.desk.busy)
    install(app, page)
    page.desk.switch("small", True)
    app.processEvents()
    began = time.monotonic()
    page.desk.stop()
    assert time.monotonic() - began < 4 and not page.desk.hosts


def test_search_only_right_after_a_press(app, page):  # noqa: F811
    install(app, page)
    opened = []
    page.desk._app.opened.connect(opened.append)
    page.desk.switch("small", True)
    host = page.desk.hosts["small"]
    until(app, lambda: host.items)
    host._take({"t": "search", "text": "nobody pressed"})
    assert not opened
    host.press("find")
    until(app, lambda: opened)
    host.press("ask")  # and let the second search arrive too
    until(app, lambda: host.badge)
    assert [(r.page, r.value) for r in opened] == [("search", "some words")]


def test_one_plugin_asks_another_only_once_it_is_allowed(app, page):  # noqa: F811
    install(app, page)
    desk = page.desk
    other = MANIFEST | {"id": "other", "name": "Other one", "offers": "do a thing"}
    desk.install(package.read_package(packed(manifest=other)))
    desk.switch("small", True)
    host = desk.hosts["small"]

    def ask():
        host.badge = ""
        host.press("ask")
        until(app, lambda: host.badge)
        return host.badge

    assert desk.askers("other") == {}
    assert ask() == "not allowed"
    assert desk.askers("other") == {"small": False}  # its switch is there now, and off
    page.window_.open(Route("plugin", "other"))
    other_page = page.window_.page
    switch = other_page._asking["small"]
    assert switch.text() == "Let Small one do a thing" and not switch.isChecked()
    assert ask() == "not allowed"
    switch.click()
    assert ask() == "off"  # being allowed doesn't switch the other one on
    desk.switch("other", True)
    assert ask() == '{"got": {"n": 1}}'
    other_page._asking["small"].click()
    assert ask() == "not allowed"
    desk.allow("other", "small", True)
    desk.remove("small")
    desk.install(package.read_package(packed()))
    assert desk.askers("other") == {}  # it has to be allowed again


def test_a_plugin_that_offers_nothing_cannot_be_asked(app, page):  # noqa: F811
    install(app, page)
    desk = page.desk
    desk.install(package.read_package(packed(manifest=MANIFEST | {"id": "other"})))
    desk.switch("small", True)
    desk.hosts["small"].press("ask")
    until(app, lambda: desk.badges == ["unknown"])
    assert desk.askers("other") == {}


def test_a_plugin_with_sound_of_its_own_pauses_the_music(app, page, monkeypatch):  # noqa: F811
    install(app, page)
    paused = []
    monkeypatch.setattr(type(page.desk._app.player), "pause", lambda _: paused.append(1))
    desk = type(page.desk)(page.desk._app, page.desk._root)  # connected to the stand-in
    desk.switch("small", True)
    desk.hosts["small"]._take({"t": "pause"})
    assert paused == [1]
    desk.stop()


def test_a_plugin_saves_only_the_song_it_named(app, page, monkeypatch):  # noqa: F811
    install(app, page)
    desk = page.desk
    saver = MANIFEST | {"id": "saver", "permissions": ["save"]}
    desk.install(package.read_package(packed(manifest=saver)))
    desk.switch("saver", True)
    desk.switch("small", True)
    got, fetched = [], []
    host = desk.hosts["saver"]
    monkeypatch.setattr(host, "send", lambda t, **m: got.append((m["ok"], m["why"])))
    wrong = Track(id="yt:aaaaaaaaaaa", title="Paper Boats", artists=("Someone else",))
    right = Track(id="yt:bbbbbbbbbbb", title="Paper Boats (feat. Ann)", artists=("Rosa",))
    found = [[wrong], [wrong, right]]
    controller = desk._app
    monkeypatch.setattr(controller.service, "search", lambda *_: found.pop(0), raising=False)
    monkeypatch.setattr(type(controller), "download", lambda _, tracks: fetched.extend(tracks))
    ask = {"t": "keep", "title": "paper boats", "artist": "Rosa & Ann"}
    desk.hosts["small"]._take(ask)  # it has no permission to save
    for answers in (1, 2, 3):
        host._take(ask)
        until(app, lambda n=answers: len(got) == n)
    assert got == [(False, "not found"), (True, ""), (True, "had")]
    assert fetched == [right] and [t.id for t in controller.store.tracks()] == [right.id]


def test_only_one_that_may_know_the_song_is_told(app, page, monkeypatch):  # noqa: F811
    install(app, page)
    player_type, skipped = type(page.desk._app.player), []
    monkeypatch.setattr(player_type, "next", lambda _: skipped.append(1))
    desk = type(page.desk)(page.desk._app, page.desk._root)  # connected to the stand-in
    curious = MANIFEST | {"id": "curious", "permissions": ["song"]}
    desk.install(package.read_package(packed(manifest=curious)))
    monkeypatch.setattr(desk._app.extras, "ask", lambda _: None)
    for id in ("small", "curious"):
        desk.switch(id, True)
    small, host = desk.hosts["small"], desk.hosts["curious"]
    song = Track(id="yt:abcdefghijk", title="Paper Boats", artists=("Rosa",), duration_ms=200_000)
    desk._app.player.track = song
    desk._app.player.changed.emit()
    until(app, lambda: "Paper Boats" in host.badge)
    assert json.loads(host.badge) == ["yt:abcdefghijk", "Paper Boats", False, None]
    desk._app.store.set_lyrics(song.id, Lyrics("[00:01.50]Row", True, "LRCLIB"))
    desk._app.extras_changed.emit(song.id)
    until(app, lambda: "Row" in host.badge)
    assert json.loads(host.badge)[3] == [[1500, "Row"]]
    for h in (small, host):
        h.press("next")
    until(app, lambda: skipped)
    small._take({"t": "next"})
    assert skipped == [1] and "Paper" not in small.badge
    desk.stop()


def test_the_same_plugin_on_a_linked_device(app, page, tmp_path):  # noqa: F811
    install(app, page)
    desk, manager = page.desk, page.desk._app.manager
    far = MANIFEST | {"id": "far", "permissions": ["devices"]}
    desk.install(package.read_package(packed(manifest=far)))
    for id in ("small", "far"):
        desk.switch(id, True)
    small, host = desk.hosts["small"], desk.hosts["far"]
    until(app, lambda: host.badge == "[]")
    phone, heard = Phone(tmp_path, "Pixel"), []
    session = phone.join(manager._listener, manager.show_code().to_uri())
    session.on_remote = heard.append
    until(app, lambda: host.badge == '["Pixel"]')
    for id in ("far", "small", "nothing", 5):
        session.send_remote({"t": "plugin", "plugin": id, "data": {"n": 1}})
    session.send_remote({"t": "plugin", "plugin": "far", "data": "no object"})
    until(app, lambda: heard)
    assert host.badge == '{"n": 1}' and small.badge == ""
    small._take({"t": "tell", "device": phone.store.device_id, "data": {"n": 2}})
    session.sync_library()  # anything sent before is here by now
    assert heard == [{"t": "plugin", "plugin": "far", "data": {"back": "Pixel"}}]
    phone.close()
    until(app, lambda: host.badge == "[]")


def test_the_song_brings_its_saved_cover(app, page, monkeypatch):  # noqa: F811
    desk, song = page.desk, Track(id="yt:abcdefghijk", title="Paper Boats", artists=("Rosa",))
    asked = []
    monkeypatch.setattr(desk._app.extras, "ask", asked.append)
    desk._app.store.set_lyrics(song.id, Lyrics("[00:01.50]Row", True, "LRCLIB"))
    desk._app.player.track = song  # only streamed: not in the library, and no file with tags
    assert desk._song()["cover"] == "" and asked == [song]  # asked for, although lyrics are here
    saved = desk._app.media.covers.adopt(song.id, b"\xff\xd8\xff\xe0" + bytes(100))
    assert desk._song()["cover"] == str(desk._app.media.covers.root / saved.path)
    assert asked == [song]


def test_a_page_that_is_gone_does_not_listen_any_more(app, page, capfd):  # noqa: F811
    install(app, page)
    page.desk.switch("small", True)
    until(app, lambda: page.desk.hosts["small"].items)
    page.window_._leave({"plugin:small"})
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    page.desk.hosts["small"].changed.emit()
    page.desk.changed.emit()
    assert "already deleted" not in capfd.readouterr().err
