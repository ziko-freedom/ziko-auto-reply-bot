"""Encryption key management for AI provider API keys (Anthropic/OpenAI/Gemini).

Mirrors the pattern already used for child-bot tokens (app/key_location.py,
app/tenant_registry.py): a local Fernet key, 0600, generated on first use, with an
optional external location for a root-owned key outside the data directory. A
dedicated key is used here (NOT the tenant-token key) so that rotating one never
affects the other, and so a platform with no child bots does not need this key at all.

Key file format: one urlsafe-base64 Fernet key per line, newest first (same format
and rotation-safety properties as app/key_rotation.py; that script can be pointed at
this file too via its ``key_path`` argument).

Never logs or raises with key or token material in the message.
"""
from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

ENV_KEY = "ZIKO_AI_KEY_FILE"
KEY_NAME = "ai-provider.key"


class AIKeyError(RuntimeError):
    """The message never contains key or token material."""


def resolve_key_path(data_dir: Path) -> Path:
    """Return the key path: ``ZIKO_AI_KEY_FILE`` if set (external, not created here),
    otherwise ``<data_dir>/ai-provider.key`` (legacy layout, created on first use)."""
    raw = os.environ.get(ENV_KEY, "").strip()
    if not raw:
        return data_dir / KEY_NAME
    path = Path(raw)
    if not path.is_absolute():
        raise AIKeyError(f"{ENV_KEY} must be an absolute path")
    return path


def _parse_keys(raw: bytes) -> list[Fernet]:
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        raise AIKeyError("AI provider key file is empty")
    try:
        return [Fernet(line) for line in lines]
    except (ValueError, TypeError):
        raise AIKeyError("AI provider key file contains an invalid key") from None


def load_or_create(key_path: Path) -> MultiFernet:
    """Load the key, generating a fresh one (mode 0600) the first time this runs.

    Safe under concurrent callers: key creation uses O_EXCL, so only one writer ever
    succeeds; every other caller just reads the file the winner created.
    """
    key_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "wb") as stream:
            stream.write(Fernet.generate_key())
            stream.write(b"\n")
            stream.flush()
            os.fsync(stream.fileno())
    try:
        os.chmod(key_path, 0o600)
    except PermissionError:
        pass  # external key (root-owned); readable is enough
    return MultiFernet(_parse_keys(key_path.read_bytes()))


def encrypt(fernet: MultiFernet, plaintext: str) -> str:
    """Encrypt an API key for storage. Returns ASCII ciphertext safe for a TEXT column."""
    if not plaintext:
        raise AIKeyError("cannot encrypt an empty value")
    return fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(fernet: MultiFernet, ciphertext: str) -> str:
    """Decrypt a stored API key. Raises AIKeyError (never the raw cryptography error,
    which could otherwise end up in a log line) if the ciphertext cannot be decrypted
    with any configured key -- e.g. the key file was rotated or replaced out of band."""
    try:
        return fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        raise AIKeyError("stored AI provider API key could not be decrypted") from None
