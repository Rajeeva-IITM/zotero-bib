"""Tests for API key configuration loading and persistence."""

from __future__ import annotations

import stat
from pathlib import Path

from zotero_bib.config import ENV_API_KEY, load_api_key, resolve_api_key, save_api_key


def test_save_and_load_api_key_permissions(tmp_path: Path) -> None:
    cfg = tmp_path / "zotero-bib" / "config.toml"
    saved_path = save_api_key("my-secret-key-123", config_path=cfg)

    assert saved_path == cfg
    assert load_api_key(config_path=cfg) == "my-secret-key-123"
    mode = stat.S_IMODE(cfg.stat().st_mode)
    assert mode == 0o600


def test_resolve_api_key_precedence(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "config.toml"
    save_api_key("from-config", config_path=cfg)

    monkeypatch.delenv(ENV_API_KEY, raising=False)
    assert resolve_api_key(None, config_path=cfg) == ("from-config", "config")

    monkeypatch.setenv(ENV_API_KEY, "from-env")
    assert resolve_api_key(None, config_path=cfg) == ("from-env", "env")
    assert resolve_api_key("from-cli", config_path=cfg) == ("from-cli", "cli")


def test_load_missing_or_corrupt_config(tmp_path: Path, monkeypatch) -> None:
    missing = tmp_path / "does-not-exist.toml"
    monkeypatch.delenv(ENV_API_KEY, raising=False)
    assert resolve_api_key(None, config_path=missing) == (None, None)

    corrupt = tmp_path / "corrupt.toml"
    corrupt.write_text("not = [valid toml", encoding="utf-8")
    assert load_api_key(config_path=corrupt) is None
