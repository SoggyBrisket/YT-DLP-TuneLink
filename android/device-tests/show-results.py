"""Prints the pictures and the app's own log lines, for places that can only read the run's log."""

import base64
import io
import sys
from pathlib import Path

from PIL import Image

out = Path(sys.argv[1])
for path in sorted(out.rglob("*.png")):
    try:
        picture = Image.open(path).convert("RGB")
    except OSError as e:
        print(f"{path}: {e}")
        continue
    picture.thumbnail((1100, 1100))
    data = io.BytesIO()
    picture.save(data, "JPEG", quality=72)
    print(f"@@picture {path.relative_to(out)}")
    print(base64.b64encode(data.getvalue()).decode())
log = out / "logcat.txt"
if log.exists():
    print("@@logcat")
    words = ("AndroidRuntime", "tunelink", "TuneLink", "TestRunner", "FATAL", "python", "GmsWear", "GmsClient", "WearableService", "PackageInstaller")
    lines = [x for x in log.read_text(errors="replace").splitlines() if any(w in x for w in words)]
    print("\n".join(lines[-600:]))
