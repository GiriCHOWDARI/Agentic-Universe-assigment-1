"""
PII-at-rest protection.

Fields marked "pii": true (customer_name, phone) are never stored in
plaintext. Two separate keys are used so the two purposes stay independent:

- `enc_key` (Fernet / AES-128-CBC + HMAC): reversible, used only to recover the
  original value for internal admin tooling. The pipeline itself never needs
  to decrypt a phone number to do its job.
- `hmac_key`: one-way. We compute HMAC-SHA256(hmac_key, canonical_phone) and
  store that instead of the phone, so we can still match an event to a lead
  by phone *without* ever holding the plaintext phone in a lookup index.

Both keys live in a local keyfile next to the database, generated on first
run and never committed (see .gitignore). Losing the keyfile makes the
encrypted columns unrecoverable but does not stop the pipeline from running:
report output never needs to decrypt anything (phone_masked is built from the
last 4 digits, which are stored unencrypted on their own, and + the
four digits alone aren't considered identifying per the schema's PII
annotations).
"""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path

from cryptography.fernet import Fernet


class KeyRing:
    def __init__(self, enc_key: bytes, hmac_key: bytes):
        self._fernet = Fernet(enc_key)
        self._hmac_key = hmac_key

    @classmethod
    def load_or_create(cls, keyfile: Path) -> "KeyRing":
        keyfile.parent.mkdir(parents=True, exist_ok=True)
        if keyfile.exists():
            lines = keyfile.read_text().splitlines()
            enc_key = lines[0].encode()
            hmac_key = bytes.fromhex(lines[1])
        else:
            enc_key = Fernet.generate_key()
            hmac_key = os.urandom(32)
            keyfile.write_text(enc_key.decode() + "\n" + hmac_key.hex() + "\n")
            try:
                os.chmod(keyfile, 0o600)
            except OSError:
                pass  # best-effort on platforms without POSIX permissions
        return cls(enc_key, hmac_key)

    def encrypt(self, plaintext: str) -> bytes:
        return self._fernet.encrypt(plaintext.encode())

    def decrypt(self, token: bytes) -> str:
        return self._fernet.decrypt(token).decode()

    def phone_hash(self, canonical_phone: str) -> str:
        return hmac.new(self._hmac_key, canonical_phone.encode(), hashlib.sha256).hexdigest()
