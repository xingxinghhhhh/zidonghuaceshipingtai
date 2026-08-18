"""Application-local AEAD protection for environment secrets."""

from __future__ import annotations

import base64
import hashlib
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import get_settings

KEY_VERSION = "local-v1"
NONCE_BYTES = 12


class SecretKeyUnavailable(RuntimeError):
    """The service cannot safely encrypt or decrypt a secret."""


def _raw_master_key() -> str | None:
    settings = get_settings()
    if settings.secret_master_key:
        return settings.secret_master_key
    if settings.execution_mode != "celery" and settings.app_env in {"development", "test"}:
        # Inline tests and local-only development never use this key in service mode.
        return "testops-inline-development-key"
    return None


def master_key() -> bytes:
    raw = _raw_master_key()
    if not raw:
        raise SecretKeyUnavailable("secret master key is not configured")
    try:
        decoded = base64.urlsafe_b64decode(raw.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        decoded = b""
    if len(decoded) == 32:
        return decoded
    return hashlib.sha256(raw.encode("utf-8")).digest()


def assert_key_configured() -> None:
    settings = get_settings()
    if settings.execution_mode == "celery" and not settings.secret_master_key:
        raise SecretKeyUnavailable("secret master key is not configured")


def encrypt_secret(environment_id: str, name: str, value: str) -> tuple[str, str, str]:
    nonce = secrets.token_bytes(NONCE_BYTES)
    associated_data = f"testops:environment-secret:{environment_id}:{name}".encode()
    ciphertext = AESGCM(master_key()).encrypt(nonce, value.encode("utf-8"), associated_data)
    return (
        base64.urlsafe_b64encode(ciphertext).decode("ascii"),
        base64.urlsafe_b64encode(nonce).decode("ascii"),
        KEY_VERSION,
    )


def decrypt_secret(environment_id: str, name: str, ciphertext: str, nonce: str, key_version: str) -> str:
    if key_version != KEY_VERSION:
        raise SecretKeyUnavailable("unsupported secret key version")
    associated_data = f"testops:environment-secret:{environment_id}:{name}".encode()
    try:
        plaintext = AESGCM(master_key()).decrypt(
            base64.urlsafe_b64decode(nonce.encode("ascii")),
            base64.urlsafe_b64decode(ciphertext.encode("ascii")),
            associated_data,
        )
    except Exception as exc:
        raise SecretKeyUnavailable("secret decryption failed") from exc
    return plaintext.decode("utf-8")
