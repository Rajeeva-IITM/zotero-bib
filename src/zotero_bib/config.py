"""Configuration and Zotero API key storage."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

ENV_API_KEY = "ZOTERO_API_KEY"


def get_config_path() -> Path:
    """Return the path to the user's config file."""
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "zotero-bib" / "config.toml"


def load_api_key(config_path: Path | None = None) -> str | None:
    """Load the saved Zotero API key from config.toml if present."""
    path = config_path or get_config_path()
    if not path.is_file():
        return None
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    key = data.get("api_key")
    if isinstance(key, str) and key.strip():
        return key.strip()
    return None


def resolve_api_key(
    cli_key: str | None = None,
    config_path: Path | None = None,
) -> tuple[str | None, str | None]:
    """Resolve API key with precedence: CLI flag > env var > config file."""
    if cli_key and cli_key.strip():
        return cli_key.strip(), "cli"

    env_key = os.environ.get(ENV_API_KEY)
    if env_key and env_key.strip():
        return env_key.strip(), "env"

    saved_key = load_api_key(config_path)
    if saved_key:
        return saved_key, "config"

    return None, None


def save_api_key(api_key: str, config_path: Path | None = None) -> Path:
    """Persist the Zotero API key to config.toml with owner-only permissions."""
    path = config_path or get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass

    escaped = api_key.strip().replace("\\", "\\\\").replace('"', '\\"')
    content = f'api_key = "{escaped}"\n'

    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception:
        raise
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path
