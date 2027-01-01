"""When a song is fetched with the person's account, and when not. YouTube was not asked."""

import http.server
import sys
import threading

import pytest

from tunelink.media import account as account_module
from tunelink.media.account import SIGNED_IN, SIGNED_OUT, Account, SignIn, SignInExpired
from tunelink.media.fetch import MOST, Fetcher, Resting, checked_most, most_to_keep, risk_text
from tunelink.media.ytdlp import Cancelled, SignInEnded, SignInNeeded, YtDlp, YtDlpError, _error

BOT = "ERROR: [youtube] abc: Sign in to confirm you\u2019re not a bot. Use --cookies-from-browser"
AGE = "ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate"
RATE = "ERROR: [youtube] abc: Video unavailable. This session has been rate-limited by YouTube"
GONE = "ERROR: [youtube] abc: Video unavailable. This video has been removed"
URL = "https://www.youtube.com/watch?v=abcdefghijk"


class FakeYtDlp:
    def __init__(self, guest=None, member=None):
        self.answers = {False: guest, True: member}
        self.asked = []

    def download_audio(self, url, folder, on_progress=None, cancel=None, *, cookies=None):
        self.asked.append(cookies)
        assert list(folder.iterdir()) == []
        (folder / "audio.m4a.part").touch()
        if stderr := self.answers[cookies is not None]:
            raise _error(stderr)
        return folder / "audio.m4a"


class FakeAccount:
    state = SIGNED_IN

    def lend(self, work):
        return work("cookies")


def ask(tmp_path, ytdlp, account=None, **how):
    fetcher = Fetcher(ytdlp, account or FakeAccount())
    fetcher.uses_account = how.pop("allowed", True)
    return fetcher.download_audio(URL, tmp_path, **how)


@pytest.mark.parametrize(
    ("stderr", "kind", "refused", "sign_in"),
    [
        (BOT, SignInNeeded, True, True),
        (AGE, SignInNeeded, False, True),
        ("ERROR: Private video. Sign in if you've been granted access", SignInNeeded, False, True),
        (RATE, YtDlpError, True, False),
        ("ERROR: unable to download: HTTP Error 429: Too Many Requests", YtDlpError, True, False),
        (GONE, YtDlpError, False, False),
        ("ERROR: HTTP Error 403: Forbidden", YtDlpError, False, False),
        (f"WARNING: account cookies are no longer valid\n{BOT}", SignInEnded, False, False),
    ],
)
def test_what_yt_dlp_says_is_sorted(stderr, kind, refused, sign_in):
    e = _error(stderr)
    assert (type(e), e.refused, e.sign_in) == (kind, refused, sign_in)
    assert "--cookies" not in str(e)


def test_a_song_that_guests_get_never_uses_the_account(tmp_path):
    ytdlp = FakeYtDlp()
    ask(tmp_path, ytdlp)
    assert ytdlp.asked == [None]


@pytest.mark.parametrize("why", [BOT, AGE])
def test_the_account_is_asked_when_youtube_wants_a_sign_in(tmp_path, why):
    ytdlp = FakeYtDlp(guest=why)
    assert ask(tmp_path, ytdlp).name == "audio.m4a"
    assert ytdlp.asked == [None, "cookies"]


@pytest.mark.parametrize("why", [RATE, GONE])
def test_other_refusals_are_not_moved_to_the_account(tmp_path, why):
    ytdlp = FakeYtDlp(guest=why)
    with pytest.raises(YtDlpError):
        ask(tmp_path, ytdlp)
    assert ytdlp.asked == [None]


def test_not_when_switched_off_nor_signed_out(tmp_path):
    out = FakeAccount()
    out.state = SIGNED_OUT
    for account, how, says, sign_in in (
        (None, {"allowed": False}, "switched off", False),
        (out, {}, "sign in under Settings", True),
    ):
        ytdlp = FakeYtDlp(guest=BOT)
        with pytest.raises(YtDlpError, match=says) as e:
            ask(tmp_path, ytdlp, account, **how)
        assert (ytdlp.asked, e.value.refused, e.value.sign_in) == ([None], True, sign_in)
        for left in tmp_path.iterdir():
            left.unlink()


def test_the_account_is_used_for_so_many_songs_in_an_hour(tmp_path):
    now = [0.0]
    ytdlp = FakeYtDlp(guest=AGE)
    fetcher = Fetcher(ytdlp, FakeAccount(), clock=lambda: now[0])

    def fetch():
        for left in tmp_path.iterdir():
            left.unlink()
        fetcher.download_audio(URL, tmp_path)

    for _ in range(MOST):
        fetch()
    now[0] = 1800
    with pytest.raises(YtDlpError, match="in 30 minutes") as e:
        fetch()
    assert e.value.refused and ytdlp.asked.count("cookies") == MOST
    now[0] = 3600
    fetch()
    assert ytdlp.asked.count("cookies") == MOST + 1


def test_downloads_leave_some_of_the_hour_to_playing(tmp_path):
    now = [0.0]
    ytdlp = FakeYtDlp(guest=BOT)
    fetcher = Fetcher(ytdlp, FakeAccount(), clock=lambda: now[0])

    def fetch(**how):
        for left in tmp_path.iterdir():
            left.unlink()
        fetcher.download_audio(URL, tmp_path, **how)

    for minute in range(20):
        now[0] = minute * 60
        fetch(to_keep=True)
    with pytest.raises(Resting) as e:
        fetch(to_keep=True)
    assert e.value.seconds == 3600 - 19 * 60
    for _ in range(10):
        fetch()
    with pytest.raises(Resting):
        fetch()
    now[0] = 3600 + 10 * 60  # 11 of the 20 are over, and the 10 that were played still count
    fetch(to_keep=True)
    with pytest.raises(Resting) as e:
        fetch(to_keep=True)
    assert e.value.seconds == 60
    assert [most_to_keep(n) for n in (10, 30, 60, 100)] == [7, 20, 40, 80]


def test_the_person_chooses_how_many(tmp_path):
    now = [0.0]
    ytdlp = FakeYtDlp(guest=AGE)
    fetcher = Fetcher(ytdlp, FakeAccount(), clock=lambda: now[0])
    fetcher.most = 40

    def fetch():
        for left in tmp_path.iterdir():
            left.unlink()
        fetcher.download_audio(URL, tmp_path)

    for minute in range(40):
        now[0] = minute * 60
        fetch()
    with pytest.raises(YtDlpError, match="in 21 minutes"):
        fetch()
    fetcher.most = 10  # those 40 still count, so it waits until only 9 of them are left
    with pytest.raises(YtDlpError, match="in 51 minutes"):
        fetch()
    now[0] = 3600 + 30 * 60
    fetch()
    assert ytdlp.asked.count("cookies") == 41


def test_only_numbers_of_the_slider_count():
    assert [checked_most(v) for v in (None, "many", True, 30, 100, 10)] == [30, 30, 30, 30, 100, 10]
    assert checked_most(5000) == 100 and checked_most(0) == 10
    assert len({risk_text(n) for n in range(10, 101, 10)}) == 3


def test_a_refused_account_is_not_tried_again(tmp_path):
    ytdlp = FakeYtDlp(guest=BOT, member=BOT)
    with pytest.raises(YtDlpError, match="still signed in.*VPN") as e:
        ask(tmp_path, ytdlp)
    assert e.value.refused and ytdlp.asked == [None, "cookies"] and not e.value.sign_in
    with pytest.raises(YtDlpError, match="didn't accept your sign-in"):
        other = tmp_path / "other"
        other.mkdir()
        ask(other, FakeYtDlp(guest=AGE, member=AGE))


@pytest.fixture
def signed_in(tmp_path):
    class Music:
        def get_account_info(self):
            return {"accountName": "Ann"}

    a = Account(tmp_path / "account.bin", music=lambda s: Music())
    a._sign_in, a._state = SignIn({account_module.NEEDED: "s3cret"}, name="Ann"), SIGNED_IN
    return a


def test_an_ended_sign_in_is_told(signed_in, tmp_path):
    folder = tmp_path / "song"
    folder.mkdir()
    ytdlp = FakeYtDlp(guest=BOT, member=f"WARNING: cookies are no longer valid\n{BOT}")
    with pytest.raises(SignInExpired) as e:
        ask(folder, ytdlp, signed_in)
    assert e.value.sign_in
    assert signed_in.state == "expired"


def test_errors_and_cancelling_pass_through_the_account(signed_in):
    for error in (Cancelled(), YtDlpError("gone")):

        def work(cookies, error=error):
            assert "__Secure-3PAPISID\ts3cret" in cookies
            raise error

        with pytest.raises(type(error)):
            signed_in.lend(work)
    assert signed_in.state == SIGNED_IN


def test_the_real_yt_dlp_gets_the_cookies_out_of_sight(tmp_path, monkeypatch):
    got = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            got.append(self.headers.get("Cookie"))
            data = b"\x00\x00\x00\x1cftypM4A " + bytes(1000)
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Type", "audio/mp4")
            self.end_headers()
            self.wfile.write(data)

        do_HEAD = do_GET

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    commands = []
    ytdlp = YtDlp()
    real = ytdlp._signed_in
    ytdlp._signed_in = lambda: commands.append(real()) or commands[-1]
    cookies = "# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/\tFALSE\t2147483647\tname\ts3cret\n"
    folder = tmp_path / "song"
    folder.mkdir()
    seen = []
    url = f"http://127.0.0.1:{server.server_port}/a.m4a"
    path = ytdlp.download_audio(url, folder, lambda *p: seen.append(p), cookies=cookies)
    server.shutdown()
    assert path.stat().st_size == 1012 and seen[-1] == (1012, 1012)
    assert got[-1] == "name=s3cret" and "s3cret" not in str(commands)
    assert [p.name for p in folder.iterdir()] == ["audio.m4a"]


def test_the_log_tells_why_but_never_the_sign_in(tmp_path, monkeypatch, caplog):
    program = "import sys; sys.stderr.write('ERROR: [youtube] abc: odd s3cret\\n'); sys.exit(1)"
    command = [sys.executable, "-c", program]
    ytdlp = YtDlp(lambda: command, lambda: command)
    monkeypatch.setattr(ytdlp, "version", lambda: "2026.12.12")
    for cookies in (None, ".youtube.com\tTRUE\t/\tTRUE\t1\tname\ts3cret\n"):
        with pytest.raises(YtDlpError, match="odd"):
            ytdlp.download_audio(URL, tmp_path, cookies=cookies)
        for thread in threading.enumerate():
            if thread.name == "versions":
                thread.join(30)
    guest, about, member = [r.getMessage() for r in caplog.records]
    assert guest == "yt-dlp failed as a guest: ERROR: [youtube] abc: odd s3cret"
    assert about.startswith("that was yt-dlp 2026.12.12; JavaScript with ")
    assert member == "yt-dlp failed as the signed-in person: ERROR: [youtube] abc: odd …"
