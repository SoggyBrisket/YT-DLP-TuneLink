"""Signs the Windows installer, so that TuneLink accepts it as an update.

    python packaging/sign_update.py TuneLink-1.2.3-setup.exe

Needs TUNELINK_KEY_FILE (a PKCS12 file) and TUNELINK_KEY_PASSWORD, the same key as the Android
app. Writes the signature beside the installer, and fails if the app wouldn't accept it.
"""

import hashlib
import os
import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives.serialization.pkcs12 import load_pkcs12

from tunelink.releases import PUBLIC_KEY, check_signature, installer_name, sign

installer = Path(sys.argv[1])
version = re.fullmatch(r"TuneLink-([0-9.]+)-setup\.exe", installer.name)[1]
key = load_pkcs12(
    Path(os.environ["TUNELINK_KEY_FILE"]).read_bytes(),
    os.environ["TUNELINK_KEY_PASSWORD"].strip().encode(),
).key
signature = sign(key, version, installer)
check_signature(signature, version, hashlib.sha256(installer.read_bytes()).hexdigest(), PUBLIC_KEY)
installer.with_name(installer_name(version) + ".sig").write_text(signature + "\n", "ascii")
print(f"signed {installer.name}")
