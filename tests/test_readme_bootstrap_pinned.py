from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_bootstrap_is_pinned_to_a_tag():
    version = (ROOT / "VERSION").read_text().strip()
    tag = f"v{version}"
    for name in ("README.md", "README.en.md"):
        content = (ROOT / name).read_text()
        assert "install-from-github.sh" in content
        assert "/main/scripts/install-from-github.sh" not in content, (
            f"{name} must not bootstrap the installer from a mutable branch"
        )
        assert f"/{tag}/scripts/install-from-github.sh" in content, (
            f"{name} must pin the bootstrap URL to {tag}"
        )
