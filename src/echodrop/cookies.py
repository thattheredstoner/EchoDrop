"""Cookie handling: Brave browser cookies or a pasted Cookie header.

EchoDrop authenticates with Echo360 in one of two ways:

- ``brave``: read cookies directly from the Brave browser profile. yt-dlp
  finds the Windows profile natively; on Linux (including Flatpak) a
  temporary HOME symlink makes the profile visible to yt-dlp.
- ``header``: send a ``Cookie`` request header captured from DevTools and
  stored in the config directory.

The active mode is persisted in ``browser-cookie-mode`` inside the config
directory and updated through ``POST /api/config``.
"""

from __future__ import annotations

import logging
import os
import tempfile
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from yt_dlp import YoutubeDL
from yt_dlp.cookies import load_cookies

from src.echodrop.config import COOKIE_MODES, cookie_file, mode_file, read_cookie_header, settings

logger = logging.getLogger(__name__)


def brave_cookie_databases() -> list[Path]:
    """Return candidate Brave cookie databases, most specific first."""
    windows = []
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if local_app_data:
            base = Path(local_app_data) / "BraveSoftware" / "Brave-Browser" / "User Data"
            windows = [base / "Default" / "Network" / "Cookies", base / "Default" / "Cookies"]
    linux = [
        Path.home() / ".config" / "BraveSoftware" / "Brave-Browser" / "Default" / "Cookies",
        Path.home() / ".var" / "app" / "com.brave.Browser" / "config" / "BraveSoftware" / "Brave-Browser" / "Default" / "Cookies",
    ]
    return windows + linux


def brave_cookie_database_found() -> bool:
    """Return True when a readable Brave cookie database exists."""
    return any(path.is_file() for path in brave_cookie_databases())


def _initial_use_brave() -> bool:
    """Resolve the startup cookie mode from the mode file or config."""
    mode_file_path = mode_file()
    if mode_file_path.is_file():
        return mode_file_path.read_text(encoding="utf-8").strip() == "brave"
    mode = settings().cookie_mode
    if mode not in COOKIE_MODES:
        msg = f"cookie_mode must be one of {COOKIE_MODES}, got {mode!r}"
        raise ValueError(msg)
    if mode == "brave":
        return True
    if mode == "header":
        return False
    return brave_cookie_database_found()  # "auto"


# Runtime auth state; updated via POST /api/config.
USE_BRAVE_COOKIES = _initial_use_brave()


def set_use_brave_cookies(use_brave: bool) -> None:
    """Update the runtime cookie mode."""
    global USE_BRAVE_COOKIES
    USE_BRAVE_COOKIES = use_brave


def save_auth(cookie: str, use_brave: bool) -> None:
    """Persist the authentication mode chosen in the UI."""
    set_use_brave_cookies(use_brave)
    directory = cookie_file().parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    cookie_file().write_text(cookie, encoding="utf-8")
    cookie_file().chmod(0o600)
    mode_file().write_text("brave" if use_brave else "header", encoding="utf-8")
    mode_file().chmod(0o600)


def cookie_args() -> list[str]:
    """Return yt-dlp CLI arguments for the active auth mode."""
    if USE_BRAVE_COOKIES:
        return ["--cookies-from-browser", f"{settings().browser}:Default"]
    cookie = read_cookie_header()
    return ["--add-header", f"Cookie:{cookie}"] if cookie else []


def request_headers() -> dict[str, str]:
    """Return HTTP headers for urllib requests in the active auth mode."""
    headers = {"User-Agent": "Mozilla/5.0"}
    if not USE_BRAVE_COOKIES:
        cookie = read_cookie_header()
        if cookie:
            headers["Cookie"] = cookie
    return headers


def request_opener():
    """Build a urllib opener authenticated the same way as yt-dlp calls."""
    if USE_BRAVE_COOKIES:
        ydl = YoutubeDL({"quiet": True})
        cookies = load_cookies(None, (settings().browser, "Default", None, None), ydl)
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))
    return urllib.request.build_opener()


@contextmanager
def brave_home_environment() -> Iterator[dict[str, str]]:
    """Yield the subprocess environment for yt-dlp cookie access.

    On Windows and in header mode this is the plain process environment:
    yt-dlp finds the Windows Brave profile natively and needs no HOME
    override. On Linux, yt-dlp looks for Brave cookies under
    ``$HOME/.config/BraveSoftware``; Flatpak stores them under
    ``~/.var/app/com.brave.Browser/config`` instead, so point yt-dlp at a
    temporary HOME whose ``.config/BraveSoftware`` is a symlink to the real
    directory.
    """
    environment = os.environ.copy()
    if os.name == "nt" or not USE_BRAVE_COOKIES:
        yield environment
        return
    brave_config = next(
        (path.parent.parent.parent.parent for path in brave_cookie_databases() if path.is_file()),
        None,
    )
    if brave_config is None:
        raise RuntimeError("Brave cookie database was not found")
    with tempfile.TemporaryDirectory(prefix="echodrop-yt-dlp-") as temporary_home:
        temporary_config = Path(temporary_home) / ".config"
        temporary_config.mkdir()
        (temporary_config / "BraveSoftware").symlink_to(brave_config / "BraveSoftware", target_is_directory=True)
        environment["HOME"] = temporary_home
        yield environment