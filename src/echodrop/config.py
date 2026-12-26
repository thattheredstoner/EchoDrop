"""Configuration management for EchoDrop.

Settings are resolved in this order of precedence:

1. Environment variables (``ECHODROP_CONFIG_DIR``, ``ECHODROP_DOWNLOAD_DIR``,
   ``ECHODROP_PORT``, ``ECHODROP_YT_DLP``)
2. ``config.toml`` inside the EchoDrop config directory (see
   ``config.toml.example`` in the repository root)
3. Built-in defaults

The config directory is platform-aware:

- Windows: ``%LOCALAPPDATA%\\EchoDrop``
- Linux/macOS: ``~/.config/echodrop``
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]

COOKIE_MODES = ("auto", "brave", "header")


@dataclass
class Settings:
    """Resolved EchoDrop settings."""

    browser: str = "brave"
    cookie_mode: str = "auto"
    download_dir: Path = field(default_factory=lambda: Path.home() / "Downloads" / "Lectures")
    ip: str = "127.0.0.1"
    port: int = 8787
    request_timeout: int = 30
    max_request_size: int = 1024 * 1024
    yt_dlp: str = ""
    server_version: str = "0.1"


@cache
def config_dir() -> Path:
    """Return the per-user EchoDrop config directory."""
    override = os.environ.get("ECHODROP_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return base / "EchoDrop"
    return Path.home() / ".config" / "echodrop"


@cache
def cookie_file() -> Path:
    """Return the path of the stored Cookie header file."""
    return config_dir() / "cookie-header.txt"


@cache
def mode_file() -> Path:
    """Return the path of the stored browser-cookie-mode file."""
    return config_dir() / "browser-cookie-mode"


def read_cookie_header() -> str:
    """Return the stored Cookie header, or an empty string."""
    try:
        return cookie_file().read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


@cache
def settings() -> Settings:
    """Load settings from config.toml, then apply environment overrides."""
    result = Settings()
    path = config_dir() / "config.toml"
    if path.is_file():
        with path.open("rb") as handle:
            data = tomllib.load(handle)
        for key in ("browser", "cookie_mode", "ip", "yt_dlp", "server_version"):
            value = data.get(key)
            if isinstance(value, str) and value:
                setattr(result, key, value)
        value = data.get("download_dir")
        if isinstance(value, str) and value:
            result.download_dir = Path(value).expanduser()
        for key in ("port", "request_timeout", "max_request_size"):
            value = data.get(key)
            if isinstance(value, int):
                setattr(result, key, value)
    else:
        logger.debug("No config.toml at %s; using built-in defaults", path)
    if result.cookie_mode not in COOKIE_MODES:
        msg = f"cookie_mode must be one of {COOKIE_MODES}, got {result.cookie_mode!r}"
        raise ValueError(msg)
    # Environment variables take precedence over config.toml.
    if os.environ.get("ECHODROP_DOWNLOAD_DIR"):
        result.download_dir = Path(os.environ["ECHODROP_DOWNLOAD_DIR"]).expanduser()
    if os.environ.get("ECHODROP_PORT"):
        result.port = int(os.environ["ECHODROP_PORT"])
    if os.environ.get("ECHODROP_YT_DLP"):
        result.yt_dlp = os.environ["ECHODROP_YT_DLP"]
    return result