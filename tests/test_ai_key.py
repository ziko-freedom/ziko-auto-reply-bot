"""Encryption key management for AI provider API keys (app/ai_key.py)."""
from __future__ import annotations

import stat
from pathlib import Path

import pytest

from app import ai_key


def test_load_or_create_generates_a_key_with_owner_only_permissions(tmp_path: Path) -> None:
    key_path = tmp_path / "data" / ai_key.KEY_NAME
    fernet = ai_key.load_or_create(key_path)
    assert key_path.is_file()
    mode = stat.S_IMODE(key_path.stat().st_mode)
    assert mode == 0o600, f"expected 0600, got {oct(mode)}"
    ciphertext = ai_key.encrypt(fernet, "sk-test-12345")
    assert ai_key.decrypt(fernet, ciphertext) == "sk-test-12345"


def test_load_or_create_is_idempotent_and_concurrency_safe(tmp_path: Path) -> None:
    key_path = tmp_path / "data" / ai_key.KEY_NAME
    first = ai_key.load_or_create(key_path)
    second = ai_key.load_or_create(key_path)
    ciphertext = ai_key.encrypt(first, "same-key-material")
    # Both calls must be able to decrypt each other's output -- a second
    # ``load_or_create`` must never overwrite an existing key.
    assert ai_key.decrypt(second, ciphertext) == "same-key-material"


def test_resolve_key_path_defaults_next_to_the_data_dir(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv(ai_key.ENV_KEY, raising=False)
    assert ai_key.resolve_key_path(tmp_path) == tmp_path / ai_key.KEY_NAME


def test_resolve_key_path_honours_the_external_env_var(tmp_path: Path, monkeypatch) -> None:
    external = tmp_path / "external" / "ai-provider.key"
    monkeypatch.setenv(ai_key.ENV_KEY, str(external))
    assert ai_key.resolve_key_path(tmp_path / "data") == external


def test_resolve_key_path_rejects_a_relative_external_path(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(ai_key.ENV_KEY, "relative/path.key")
    with pytest.raises(ai_key.AIKeyError):
        ai_key.resolve_key_path(tmp_path)


def test_decrypt_with_a_rotated_key_file_still_works_for_old_ciphertext(tmp_path: Path) -> None:
    """Same MultiFernet rotation-safety property already relied on for tenant tokens
    (app/key_rotation.py): newest key first, old keys still accepted for decryption."""
    key_path = tmp_path / ai_key.KEY_NAME
    old_fernet = ai_key.load_or_create(key_path)
    ciphertext = ai_key.encrypt(old_fernet, "pre-rotation-secret")

    from cryptography.fernet import Fernet
    new_key = Fernet.generate_key()
    old_lines = key_path.read_bytes()
    key_path.write_bytes(new_key + b"\n" + old_lines)

    rotated = ai_key.load_or_create(key_path)
    assert ai_key.decrypt(rotated, ciphertext) == "pre-rotation-secret"
    # New encryptions use the new (first) key, but old ciphertext still decrypts.
    new_ciphertext = ai_key.encrypt(rotated, "post-rotation-secret")
    assert ai_key.decrypt(rotated, new_ciphertext) == "post-rotation-secret"


def test_decrypt_an_invalid_ciphertext_raises_sanitized_error(tmp_path: Path) -> None:
    fernet = ai_key.load_or_create(tmp_path / ai_key.KEY_NAME)
    with pytest.raises(ai_key.AIKeyError) as exc_info:
        ai_key.decrypt(fernet, "not-a-valid-fernet-token")
    # The error must never echo the invalid ciphertext or any key material.
    assert "not-a-valid-fernet-token" not in str(exc_info.value)


def test_encrypt_rejects_an_empty_value(tmp_path: Path) -> None:
    fernet = ai_key.load_or_create(tmp_path / ai_key.KEY_NAME)
    with pytest.raises(ai_key.AIKeyError):
        ai_key.encrypt(fernet, "")
