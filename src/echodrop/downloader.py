"""yt-dlp and ffmpeg subprocess handling for EchoDrop downloads."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
from collections import deque
from collections.abc import Callable
from pathlib import Path

from src.echodrop import cookies
from src.echodrop.config import ROOT, settings

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[float | None, str], None]


def yt_dlp_path() -> str | None:
    """Return the yt-dlp executable path, or None when not installed."""
    configured_path = settings().yt_dlp
    if configured_path:
        candidate = Path(configured_path).expanduser()
        # The executable bit is only meaningful on POSIX systems.
        if candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
            return str(candidate)
    executable = shutil.which("yt-dlp")
    if executable:
        return executable
    return None


def run_yt_dlp(
    args: list[str],
    timeout: int = 120,
    progress_callback: ProgressCallback | None = None,
) -> tuple[str, str]:
    """Run yt-dlp with the active cookie mode and return (stdout, stderr)."""
    executable = yt_dlp_path()
    if not executable:
        raise RuntimeError("yt-dlp is not installed. Install it with: python -m pip install -U yt-dlp")
    command = [executable, *cookies.cookie_args(), *args]
    with cookies.brave_home_environment() as environment:
        if progress_callback:
            process = subprocess.Popen(
                command, cwd=ROOT, env=environment, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, bufsize=1,
            )
            stdout_lines = []
            assert process.stdout is not None
            for line in process.stdout:
                stdout_lines.append(line)
                match = re.search(r"\[download\]\s+([\d.]+)%.*?at\s+(\S+/s)", line)
                if match:
                    progress_callback(float(match.group(1)), match.group(2))
            stderr = process.stderr.read() if process.stderr else ""
            process.wait(timeout=timeout)
            completed = subprocess.CompletedProcess(command, process.returncode, "".join(stdout_lines), stderr)
        else:
            completed = subprocess.run(
                command, cwd=ROOT, env=environment, capture_output=True,
                text=True, timeout=timeout, check=False,
            )
    if completed.returncode:
        detail = completed.stderr.strip().splitlines()[-1] if completed.stderr.strip() else "yt-dlp exited with an error"
        raise RuntimeError(detail)
    return completed.stdout, completed.stderr


def media_duration(path: str) -> float | None:
    """Return the duration of a media file in seconds, or None."""
    completed = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        capture_output=True, text=True, timeout=60, check=False,
    )
    try:
        return float(completed.stdout.strip())
    except ValueError:
        return None


def run_ffmpeg(
    command: list[str],
    duration: float | None,
    progress_callback: ProgressCallback | None = None,
    timeout: int = 24 * 60 * 60,
) -> subprocess.CompletedProcess:
    """Run ffmpeg with threaded progress and error readers.

    Both pipes are drained concurrently so a chatty stderr cannot deadlock
    the process while stdout is being read.
    """
    process = subprocess.Popen(
        [*command[:-1], "-progress", "pipe:1", "-nostats", command[-1]],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    progress: dict[str, str] = {}
    assert process.stdout is not None
    stderr_lines = deque(maxlen=100)

    def read_progress() -> None:
        for line in process.stdout:
            key, _, value = line.strip().partition("=")
            if not key:
                continue
            progress[key] = value
            if key == "progress" and progress_callback:
                elapsed = int(progress.get("out_time_ms", "0")) / 1_000_000
                percent = min(100, elapsed / duration * 100) if duration and duration > 0 else None
                progress_callback(percent, progress.get("speed", ""))

    def read_errors() -> None:
        if process.stderr:
            stderr_lines.extend(process.stderr)

    progress_reader = threading.Thread(target=read_progress, daemon=True)
    error_reader = threading.Thread(target=read_errors, daemon=True)
    progress_reader.start()
    error_reader.start()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise
    finally:
        progress_reader.join()
        error_reader.join()
    stderr = "".join(stderr_lines)
    return subprocess.CompletedProcess(command, process.returncode, "", stderr)


def validate_media_output(path: Path, require_video: bool, require_audio: bool) -> None:
    """Verify that a merged output file exists and contains the expected streams."""
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError("FFmpeg produced an empty output file")
    completed = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if completed.returncode:
        detail = completed.stderr.strip().splitlines()[-1] if completed.stderr.strip() else "FFmpeg output could not be read"
        raise RuntimeError(detail)
    try:
        stream_types = {stream.get("codec_type") for stream in json.loads(completed.stdout).get("streams", [])}
    except json.JSONDecodeError as error:
        raise RuntimeError("FFprobe returned invalid output metadata") from error
    if require_video and "video" not in stream_types:
        raise RuntimeError("FFmpeg output does not contain a video stream")
    if require_audio and "audio" not in stream_types:
        raise RuntimeError("FFmpeg output does not contain an audio stream")