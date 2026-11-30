"""Manifest verification used before any platform restore or update step trusts a backup."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("verify_platform", ROOT / "scripts" / "verify_platform.py")
verify_platform = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify_platform)


def _make_manifested_tree(root: Path) -> None:
    (root / "tenants").mkdir(parents=True)
    (root / "main.sqlite3").write_bytes(b"main-bytes")
    (root / "tenant-token.key").write_bytes(b"key-bytes")
    (root / "tenants" / "bot-1.sqlite3").write_bytes(b"child-bytes")
    files = {}
    for path in root.rglob("*"):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            files[rel] = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                          "bytes": path.stat().st_size}
    manifest = {"format": "ziko-platform-backup/1", "files": files}
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_intact_tree_passes(tmp_path: Path):
    _make_manifested_tree(tmp_path)
    assert verify_platform.verify_manifest(tmp_path) == []


def test_modified_file_is_detected(tmp_path: Path):
    _make_manifested_tree(tmp_path)
    (tmp_path / "tenants" / "bot-1.sqlite3").write_bytes(b"tampered!!")
    problems = verify_platform.verify_manifest(tmp_path)
    assert any("bot-1.sqlite3" in p for p in problems)


def test_unlisted_file_is_detected(tmp_path: Path):
    _make_manifested_tree(tmp_path)
    (tmp_path / "injected.sqlite3").write_bytes(b"x")
    assert any("injected.sqlite3" in p for p in verify_platform.verify_manifest(tmp_path))


def test_missing_manifest_is_rejected(tmp_path: Path):
    _make_manifested_tree(tmp_path)
    (tmp_path / "manifest.json").unlink()
    assert verify_platform.verify_manifest(tmp_path) == ["manifest.json is missing"]



# ----------------------------------------------------------------------------
# AI provider key (app/ai_key.py): same external-key manifest pattern as tenant_key,
# added alongside the AI reply engine's backup/restore support.
# ----------------------------------------------------------------------------
def _make_tree_with_ai_key(root: Path, *, ai_key_external: bool) -> None:
    (root / "tenants").mkdir(parents=True)
    (root / "main.sqlite3").write_bytes(b"main-bytes")
    (root / "tenant-token.key").write_bytes(b"key-bytes")
    (root / "tenants" / "bot-1.sqlite3").write_bytes(b"child-bytes")
    if not ai_key_external:
        (root / "ai-provider.key").write_bytes(b"ai-key-bytes")
    files = {}
    for path in root.rglob("*"):
        if path.is_file():
            rel = path.relative_to(root).as_posix()
            files[rel] = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                          "bytes": path.stat().st_size}
    manifest = {"format": "ziko-platform-backup/1", "files": files}
    if ai_key_external:
        manifest["ai_key"] = {"location": "external", "sha256": "a" * 64}
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_internal_ai_key_included_normally_passes(tmp_path: Path) -> None:
    _make_tree_with_ai_key(tmp_path, ai_key_external=False)
    assert verify_platform.verify_manifest(tmp_path) == []


def test_valid_external_ai_key_entry_with_no_local_file_passes(tmp_path: Path) -> None:
    _make_tree_with_ai_key(tmp_path, ai_key_external=True)
    assert verify_platform.verify_manifest(tmp_path) == []


def test_malformed_ai_key_entry_is_detected(tmp_path: Path) -> None:
    _make_tree_with_ai_key(tmp_path, ai_key_external=True)
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    manifest["ai_key"] = {"location": "external", "sha256": "not-a-valid-hash"}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    problems = verify_platform.verify_manifest(tmp_path)
    assert any("malformed ai_key" in p for p in problems)


def test_external_ai_key_entry_conflicting_with_a_present_file_is_detected(tmp_path: Path) -> None:
    """If the manifest claims the AI key is kept externally, the archive must not also
    contain ai-provider.key -- the same consistency rule already enforced for tenant_key."""
    _make_tree_with_ai_key(tmp_path, ai_key_external=True)
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    (tmp_path / "ai-provider.key").write_bytes(b"should-not-be-here")
    manifest["files"]["ai-provider.key"] = {
        "sha256": hashlib.sha256(b"should-not-be-here").hexdigest(), "bytes": len(b"should-not-be-here"),
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    problems = verify_platform.verify_manifest(tmp_path)
    assert any("archive claims an external AI key but also contains ai-provider.key" in p for p in problems)
