"""Tests for locating the application directory."""

from echo_journal.app_paths import discover_app_dir


def test_discover_app_dir_uses_cwd_assets(tmp_path, monkeypatch):
    """Discovery should fall back to the CWD in container-like installs."""
    (tmp_path / "templates").mkdir()
    (tmp_path / "static").mkdir()
    (tmp_path / "prompts.yaml").write_text("anchors: []\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    fake_module = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    fake_module = fake_module / "echo_journal" / "config.py"
    fake_module.parent.mkdir(parents=True)
    fake_module.write_text("", encoding="utf-8")

    assert discover_app_dir(str(fake_module)) == tmp_path
