"""Builds rnnoise.dll from the official release of RNNoise 0.2. Needs mingw-w64 on Linux.

    python noise-filter/build_library.py

It also makes a librnnoise.so for the tests, in build/, which isn't part of the plugin.
"""

import hashlib
import io
import subprocess
import tarfile
import urllib.request
from pathlib import Path

URL = "https://github.com/xiph/rnnoise/releases/download/v0.2/rnnoise-0.2.tar.gz"
SHA256 = "90fce4b00b9ff24c08dbfe31b82ffd43bae383d85c5535676d28b0a2b11c0d37"
HERE = Path(__file__).resolve().parent
NAMES = "denoise rnn pitch kiss_fft celt_lpc nnet nnet_default parse_lpcnet_weights rnnoise_data"
# SSE4.1 for every PC, which Qt needs too. AVX would be quicker, but gcc for Windows misaligns it.
FLAGS = [
    "-O3",
    "-msse4.1",
    "-shared",
    "-s",
    "-DRNNOISE_BUILD",
    "-DDISABLE_DEBUG_FLOAT",
    "-Iinclude",
    "-Isrc",
]


def main() -> None:
    build = HERE.parent / "build"
    source = build / "rnnoise-0.2"
    if not source.exists():
        raw = urllib.request.urlopen(URL).read()
        if hashlib.sha256(raw).hexdigest() != SHA256:
            raise SystemExit("the download does not match its checksum")
        with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
            tar.extractall(build, filter="data")
    files = [f"src/{n}.c" for n in [*NAMES.split(), "rnnoise_tables"]]
    dll = ["x86_64-w64-mingw32-gcc", *FLAGS, "-DWIN32", "-DDLL_EXPORT", "-static-libgcc"]
    dll += ["-Wl,--no-insert-timestamp", "-o", str(HERE / "rnnoise.dll")]
    so = ["gcc", *FLAGS, "-fPIC", "-fvisibility=hidden", "-o", str(build / "librnnoise.so")]
    for command in (dll, so):
        subprocess.run([*command, *files, "-lm"], cwd=source, check=True)
    (HERE / "RNNOISE-LICENSE.txt").write_bytes((source / "COPYING").read_bytes())


if __name__ == "__main__":
    main()
