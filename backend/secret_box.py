"""
secret_box.py — symmetric encryption for secrets stored at rest (broker API keys).

Key material (first available):
  1. SETTINGS_ENCRYPTION_KEY env var (any long random string)
  2. JWT_SECRET env var

Ciphertexts are prefixed with "enc:v1:" so legacy plaintext rows keep
working and get encrypted the next time they are saved. Writing a secret
without key material configured is refused — never encrypt with an
ephemeral key that would silently make saved keys unreadable after restart.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os

from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger(__name__)

_PREFIX = "enc:v1:"
_fernet: Fernet | None = None
_fernet_material: str | None = None


class EncryptionKeyUnavailable(RuntimeError):
    """Raised when trying to encrypt without a stable key configured."""


def key_material() -> str | None:
    material = (
        os.getenv("SETTINGS_ENCRYPTION_KEY", "").strip()
        or os.getenv("JWT_SECRET", "").strip()
    )
    return material or None


def has_stable_key() -> bool:
    return key_material() is not None


def is_encrypted(stored: str) -> bool:
    return bool(stored) and stored.startswith(_PREFIX)


def _get_fernet() -> Fernet:
    global _fernet, _fernet_material
    material = key_material()
    if not material:
        raise EncryptionKeyUnavailable(
            "SETTINGS_ENCRYPTION_KEY or JWT_SECRET must be set to store broker keys"
        )
    if _fernet is None or _fernet_material != material:
        digest = hashlib.sha256(material.encode("utf-8")).digest()
        _fernet = Fernet(base64.urlsafe_b64encode(digest))
        _fernet_material = material
    return _fernet


def encrypt(plain: str) -> str:
    """Return 'enc:v1:<token>' for a non-empty secret, '' for empty."""
    if not plain:
        return ""
    token = _get_fernet().encrypt(plain.encode("utf-8")).decode("ascii")
    return _PREFIX + token


def decrypt(stored: str) -> str:
    """Decrypt a stored value; legacy unprefixed values pass through."""
    if not stored:
        return ""
    if not stored.startswith(_PREFIX):
        return stored
    try:
        raw = _get_fernet().decrypt(stored[len(_PREFIX):].encode("ascii"))
        return raw.decode("utf-8")
    except EncryptionKeyUnavailable:
        log.warning("[secret_box] encryption key not configured — cannot decrypt stored secret")
        return ""
    except InvalidToken:
        log.warning("[secret_box] could not decrypt stored secret — encryption key changed?")
        return ""
