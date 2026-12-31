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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_ui import app, window  # noqa: F401
from test_ui_podcasts import until

from tunelink.plugins import featured, package
from tunelink.plugins.package import BadPlugin
from tunelink.ui.cards import Switch
from tunelink.ui.plugins import PluginsPage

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
    elif m["t"] == "press":
        raise SystemExit(3)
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
    [{"tunelink_plugin": 3}, {"tunelink_plugin": True},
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


def test_list_has_to_be_signed():
    raw, public = signed([entry(packed()), entry(b"", api=3), entry(b"", id="../x")])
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
        "tunelink.ui.plugins.confirm_install", lambda _, found: asked.append(found) or True
    )
    page = PluginsPage(window.app)
    page.asked = asked
    until(app, lambda: page.desk.offers())
    yield page
    page.desk.stop()
    page.deleteLater()


def install(app, page):  # noqa: F811
    page.cards["small"].get.click()
    until(app, lambda: "small" in page.desk.here)


def test_offered_plugin_says_what_it_needs_before_it_is_here(page):
    card = page.cards["small"]
    texts = [w.text() for w in card.findChildren(type(card.name)) if not w.isHidden()]
    assert "Needs a cable first." in texts
    assert "Runs code" in card.kind.text()
    assert card.on.isHidden() and not card.get.isHidden()


def test_install_switch_on_use_and_off(app, page):  # noqa: F811
    desk, music = page.desk, page.desk._app
    install(app, page)
    assert page.asked and not desk.hosts and desk._on() == []  # here, but not on
    page.cards["small"].on.click()
    until(app, lambda: desk.hosts["small"].items)
    assert [i["id"] for i in desk.hosts["small"].items] == ["a", "heard"]
    until(app, lambda: desk._hears)
    music.player.sound.emit(bytes(50))
    until(app, lambda: desk.hosts["small"].items[1]["value"] == 50)
    page.cards["small"].panel.findChild(Switch).click()
    until(app, lambda: desk.badges == ["Somebody can hear you"])
    assert music.store.setting("plugin:small") == {"a": True}
    page.cards["small"].on.click()
    until(app, lambda: not desk.hosts)
    assert desk._on() == [] and desk.badges == [] and not desk._hears
    page.cards["small"].on.click()  # it still knows its settings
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
    page.cards["small"].get.click()
    until(app, lambda: page.desk.note)
    assert not page.asked and not page.desk.here


def test_saying_no_installs_nothing(app, page, monkeypatch):  # noqa: F811
    monkeypatch.setattr("tunelink.ui.plugins.confirm_install", lambda *_: False)
    page.cards["small"].get.click()
    until(app, lambda: not page.desk.busy)
    assert not page.desk.here


def test_update_asks_again_and_an_old_list_is_ignored(app, page, branch):  # noqa: F811
    install(app, page)
    old = branch.files["featured.json"]
    branch.offer(packed(manifest=MANIFEST | {"version": "1.1.0"}), 2, version="1.1.0")
    page.desk.look()
    until(app, lambda: page.desk.update_for("small"))
    assert "1.1.0" in page.cards["small"].get.text()
    page.cards["small"].get.click()
    until(app, lambda: page.desk.here["small"].version == "1.1.0")
    assert len(page.asked) == 2
    branch.files["featured.json"] = old
    page.desk.look()
    until(app, lambda: not page.desk.busy)
    assert page.desk.offers()[0].version == "1.1.0"


def test_a_bad_version_is_switched_off(app, page, branch):  # noqa: F811
    install(app, page)
    page.desk.switch("small", True)
    branch.offer(packed(), 2, [{"id": "small", "version": "1.0.0"}])
    page.desk.look()
    until(app, lambda: not page.desk.hosts)
    page.refresh()
    assert not page.cards["small"].on.isEnabled()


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
    switch = page.cards["other"]._asking["small"]
    assert switch.text() == "Let Small one do a thing" and not switch.isChecked()
    assert ask() == "not allowed"
    switch.click()
    assert ask() == "off"  # being allowed doesn't switch the other one on
    desk.switch("other", True)
    assert ask() == '{"got": {"n": 1}}'
    page.cards["other"]._asking["small"].click()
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


def test_cards_that_were_replaced_do_not_listen_any_more(app, page, capfd):  # noqa: F811
    install(app, page)
    page.desk.switch("small", True)
    old = page.cards["small"]
    page.desk.install(package.read_package(packed(manifest=MANIFEST | {"id": "another"})))
    assert page.cards["small"] is not old
    until(app, lambda: page.desk.hosts["small"].items)
    page.desk.hosts["small"].changed.emit()
    assert "already deleted" not in capfd.readouterr().err
