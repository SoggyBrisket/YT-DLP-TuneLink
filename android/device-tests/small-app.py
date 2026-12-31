"""Has the watch app that is open on the virtual watch update itself. Usage: small-app.py <folder for pictures>"""

import re
import subprocess
import sys
import time
from pathlib import Path

# A real release, which stays on GitHub.
VERSION, BYTES = "0.11.0", 28_313_224
SHA256 = "897ed302eced3e7857259349ca9d6cb491ab0afdcc2d0bbb0d066227842dde2c"


def adb(*words: str) -> str:
    return subprocess.run(["adb", *words], check=False, capture_output=True, text=True, timeout=60).stdout


def texts() -> dict[str, tuple[int, int]]:
    """What the screen says, and where."""
    adb("shell", "uiautomator", "dump", "/data/local/tmp/w.xml")
    found = {}
    for text, *box in re.findall(r'text="([^"]+)".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', adb("shell", "cat", "/data/local/tmp/w.xml")):
        left, top, right, bottom = map(int, box)
        found[text] = ((left + right) // 2, (top + bottom) // 2)
    return found


def wait_for(pattern: str, seconds: float, swipes: bool = False) -> tuple[str, tuple[int, int]]:
    end = time.monotonic() + seconds
    seen = {}
    while time.monotonic() < end:
        seen = texts()
        for text, place in seen.items():
            if re.search(pattern, text):
                print(f"the watch says: {text}")
                return text, place
        if swipes:
            adb("shell", "input", "swipe", "225", "300", "225", "150", "200")
    sys.exit(f"::error::waited for {pattern!r}, but the watch says {list(seen)}")


def picture(name: str) -> None:
    adb("shell", "screencap", "-p", "/data/local/tmp/s.png")
    adb("pull", "/data/local/tmp/s.png", str(Path(sys.argv[1]) / f"small-{name}.png"))


def open_app() -> None:
    print(adb("shell", "am", "start", "-W", "-n", "app.tunelink/tunelink.watch.android.WatchActivity"))


def remember_release() -> None:
    """As if the app had found this release by itself. GitHub often refuses the question to its own machines, which all
    share a few addresses, and the app then installs the version that it knows."""
    choices = {"update-checked": str(int(time.time() * 1000)), "update-found": f"{VERSION} {BYTES} {SHA256}"}
    lines = "".join(f'<string name="{name}">{value}</string>' for name, value in choices.items())
    data = "/data/data/app.tunelink"
    adb("root")
    adb("wait-for-device")
    adb("shell", "am", "force-stop", "app.tunelink")
    adb("shell", f"mkdir -p {data}/shared_prefs && echo '<map>{lines}</map>' > {data}/shared_prefs/settings.xml")
    adb("shell", f"chown -R $(stat -c %u:%g {data}) {data}/shared_prefs && restorecon -R {data}/shared_prefs")
    open_app()


def use_wifi() -> None:
    adb("shell", "svc", "wifi", "enable")
    for _ in range(20):
        adb("shell", "cmd", "wifi", "connect-network", "AndroidWifi", "open")
        time.sleep(2)
        status = adb("shell", "cmd", "wifi", "status")
        if "is connected to" in status:
            break
    print(status)


remember_release()
use_wifi()
wait_for("phone isn.t connected", 60)
picture("start")
_, (x, y) = wait_for("^Update to ", 60, swipes=True)  # at the end of the page
adb("logcat", "-c")
start = time.monotonic()
adb("shell", "input", "tap", str(x), str(y))
# Android only installs in silence if the last update of the app is more than 30 seconds ago.
said, _ = wait_for("refused the update|^UPDATE$", 90)
if said == "UPDATE":
    # Someone opens TuneLink again instead. The question is then behind it, and the app must not wait for it for ever.
    open_app()
    wait_for("Installing", 5)
    wait_for("Press to install", 30)
    _, (x, y) = wait_for("^Update to ", 10)
    adb("shell", "input", "tap", str(x), str(y))
    said, (x, y) = wait_for("refused the update|^UPDATE$", 90)
if said == "UPDATE":
    adb("shell", "input", "tap", str(x), str(y))
    time.sleep(3)
    open_app()  # after the question, the watch may show the time
    wait_for("refused the update", 60)
print(f"after {time.monotonic() - start:.0f} s")
picture("refused")
wait_for(r"\(INSTALL_FAILED_", 10)  # Android's own reason
log = adb("logcat", "-d", "-s", "TuneLink", "AndroidRuntime")
print(log)
if "comes over Wi-Fi" not in log or "didn't come" in log:
    sys.exit("::error::the update didn't come over Wi-Fi")
