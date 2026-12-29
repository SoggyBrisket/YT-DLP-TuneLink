import hashlib
import io
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from tunelink import releases as module
from tunelink.releases import Releases, UpdateError, installer_name, newest, numbers, sign

INSTALLER = b"MZ" + bytes(600_000)


def release(version, names=None, size=600_002, **more):
    setup = installer_name(version)
    names = [setup, setup + ".sig"] if names is None else names
    assets = [
        {"name": n, "size": size, "browser_download_url": f"https://files.test/{version}/{n}"}
        for n in names
    ]
    return {
        "tag_name": f"v{version}",
        "draft": False,
        "prerelease": False,
        "assets": assets,
        **more,
    }


def test_the_newest_release_with_an_installer_wins():
    found = newest(
        [
            release("1.0.0", names=[]),  # made by hand, with nothing in it
            release("0.9.0", names=["TuneLink-0.9.0.apk"]),
            release("0.8.0", names=[installer_name("0.8.0")]),  # not signed
            release("0.7.0", draft=True),
            release("0.6.0", prerelease=True),
            release("0.3.0"),
            release("0.10.0", size=0),
            release("0.4.0"),
        ],
        "0.2.0",
    )
    assert found.version == "0.4.0"
    assert found.page.endswith("/releases/tag/v0.4.0")


def test_versions_compare_as_numbers():
    assert numbers("0.10") > numbers("0.9.9")
    assert numbers("1.0") == numbers("1.0.0")
    assert newest([release("0.2.0"), release("0.1.9")], "0.2") is None


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"message": "API rate limit exceeded"},
        [None, 3, {}, {"tag_name": None}],
        [release("9"), release("9.9-beta"), release("../../9.9"), release("9.9.9.9.9")],
        [release("0.3.0", size="big")],
    ],
)
def test_answers_that_make_no_sense_are_no_update(answer):
    assert newest(answer, "0.2.0") is None


def test_only_https_files():
    entry = release("0.3.0")
    entry["assets"][1]["browser_download_url"] = "http://files.test/x"
    assert newest([entry], "0.2.0") is None


@pytest.fixture(scope="module")
def keys():
    return [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2)]


def public(key):
    kind = serialization.PublicFormat.SubjectPublicKeyInfo
    return key.public_key().public_bytes(serialization.Encoding.PEM, kind)


@pytest.fixture
def web(monkeypatch, tmp_path, keys):
    """What the releases page serves: a signed 0.3.0."""
    file = tmp_path / "made.exe"
    file.write_bytes(INSTALLER)
    name = f"https://files.test/0.3.0/{installer_name('0.3.0')}"
    pages = {name: INSTALLER, name + ".sig": sign(keys[0], "0.3.0", file).encode()}
    monkeypatch.setattr(module, "_open", lambda url: io.BytesIO(pages[url]))
    pages["installer"], pages["signature"] = name, name + ".sig"
    return pages


@pytest.fixture
def updates(tmp_path, keys):
    return Releases(tmp_path / "update", "0.2.0", public(keys[0]))


def left(updates) -> list[Path]:
    return list(updates._folder.iterdir())


def test_a_signed_installer_is_kept(web, updates):
    seen = []
    path = updates.download(newest([release("0.3.0")], "0.2.0"), lambda *a: seen.append(a))
    assert path.read_bytes() == INSTALLER
    assert seen[-1] == (len(INSTALLER), len(INSTALLER))


def test_a_changed_installer_is_not_kept(web, updates):
    web[web["installer"]] = INSTALLER[:-1] + b"!"
    with pytest.raises(UpdateError, match="isn't signed"):
        updates.download(newest([release("0.3.0")], "0.2.0"), lambda *a: None)
    assert left(updates) == []


def test_another_key_or_garbage_is_not_accepted(web, updates, keys, tmp_path):
    for bad in (sign(keys[1], "0.3.0", tmp_path / "made.exe").encode(), b"", b"\xff\xfe", b"AAAA"):
        web[web["signature"]] = bad
        with pytest.raises(UpdateError, match="isn't signed"):
            updates.download(newest([release("0.3.0")], "0.2.0"), lambda *a: None)
    assert left(updates) == []


def test_an_old_installer_cannot_pose_as_a_new_one(web, updates):
    new = f"https://files.test/0.4.0/{installer_name('0.4.0')}"
    web[new], web[new + ".sig"] = web[web["installer"]], web[web["signature"]]
    with pytest.raises(UpdateError, match="isn't signed"):
        updates.download(newest([release("0.4.0")], "0.2.0"), lambda *a: None)


@pytest.mark.parametrize("size", [len(INSTALLER) + 1, len(INSTALLER) - 1])
def test_a_download_of_the_wrong_size_is_not_kept(web, updates, size):
    with pytest.raises(UpdateError, match="incomplete"):
        updates.download(newest([release("0.3.0", size=size)], "0.2.0"), lambda *a: None)
    assert left(updates) == []


def test_closing_the_app_stops_the_download(web, updates):
    with pytest.raises(UpdateError, match="stopped"):
        updates.download(newest([release("0.3.0")], "0.2.0"), lambda *a: updates.stop())
    assert left(updates) == []


def test_the_used_installer_is_removed_at_the_next_start(web, updates):
    path = updates.download(newest([release("0.3.0")], "0.2.0"), lambda *a: None)
    Releases(updates._folder)
    assert not path.exists()


def test_the_built_in_key_is_the_one_that_signs_the_phone_app():
    key = serialization.load_pem_public_key(module.PUBLIC_KEY)
    der = key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    assert key.key_size == 4096
    assert (
        hashlib.sha256(der).hexdigest()
        == "afaeaa643c1697bc8531e6c72868e905d20c859fb98afe52eb2cbf156fc91afa"
    )
