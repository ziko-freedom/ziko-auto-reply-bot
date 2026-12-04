"""SEC-03: the beta/--allow-unverified update channel must not be reachable
from any surface (updater script, CLI parser, interactive menu)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_updater_script_has_no_beta_channel():
    content = (ROOT / "scripts/update.sh").read_text()
    assert " beta " not in f' {content.lower()} ' and "'beta'" not in content.lower() and '"beta"' not in content
    assert "ALLOW_UNVERIFIED" not in content
    assert '[[ "$CHANNEL" == "stable" ]]' in content


def test_cli_parser_has_no_beta_or_allow_unverified_flags():
    content = (ROOT / "app/cli.py").read_text()
    assert '"beta"' not in content
    assert "--allow-unverified" not in content
    assert "allow_unverified" not in content


def test_interactive_menu_has_no_beta_option():
    menu = (ROOT / "app/cli_menu.py").read_text()
    assert "beta" not in menu.lower()
    cli = (ROOT / "app/cli.py").read_text()
    assert 'ui.ask("Select [0-2]")' in cli


def test_update_docs_have_no_beta_instructions():
    content = (ROOT / "app/cli_updates.py").read_text()
    assert "ziko update beta" not in content
