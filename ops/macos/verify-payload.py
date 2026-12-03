"""Authenticate the encrypted transfer before asking LibreSSL to decrypt it."""

import hashlib
import hmac
import sys
from pathlib import Path


def payload_digest(payload, passphrase):
    key = hmac.digest(passphrase, b"Icarus handoff archive authentication v1", "sha256")
    with payload.open("rb") as stream:
        return hashlib.file_digest(stream, lambda: hmac.new(key, digestmod=hashlib.sha256)).hexdigest()


if __name__ == "__main__":
    payload, key_file, signature = (Path(arg) for arg in sys.argv[1:])
    actual = payload_digest(payload, key_file.read_bytes().splitlines()[0])
    if not hmac.compare_digest(actual, signature.read_text().strip()):
        sys.exit("Could not authenticate the handoff. Check that the ZIP and unlock key belong together.")
