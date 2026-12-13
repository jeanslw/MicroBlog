"""Sensitive-field encrypt/decrypt utilities.

The key is derived from SECRET_KEY, which must be persisted. Changing it makes existing
encrypted values (such as the mail password) impossible to decrypt.
"""

import base64
import hashlib

from cryptography.fernet import Fernet
from flask import current_app

# Fernet token prefix signature (version byte 0x80 -> "gA", followed by a timestamp, always starts with "gAAAA")
_FERNET_PREFIX = "gAAAA"


def _key() -> bytes:
    secret = current_app.config.get("SECRET_KEY") or ""
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a sensitive value; empty values return an empty string."""
    if not plaintext:
        return ""
    return Fernet(_key()).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str) -> str:
    """Decrypt a secret; return empty for empty input/failure and preserve legacy plaintext."""
    if not value:
        return ""
    if not value.startswith(_FERNET_PREFIX):
        return value  # compatible with legacy plaintext
    try:
        return Fernet(_key()).decrypt(value.encode("ascii")).decode("utf-8")
    except Exception:
        return ""
