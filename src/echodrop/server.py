"""Local EchoDrop API and static-file server.

The browser never receives the cookie. The API reads authentication state
from the local config directory and supplies it to yt-dlp or urllib only
for the duration of a request.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import threading
import uuid
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from src.echodrop import cookies, downloader, resolver
from src.echodrop.config import ROOT, settings

logger = logging.getLogger(__name__)

DOWNLOAD_DIR = settings().download_dir.expanduser()
DOWNLOAD_JOBS: dict[str, dict] = {}
DOWNLOAD_JOBS_LOCK = threading.Lock()


class EchoDropHandler(BaseHTTPRequestHandler):
    """HTTP request handler for the EchoDrop API and static files."""

    server_version = "EchoDrop/0.1"

    def log_message(self, format: str, *args: object) -> None:
        logger.info("%s - %s", self.address_string(), format % args)

    def send_json(self, payload: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length > settings().max_request_size:
            raise ValueError("Request body is too large")
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/status":
            self.send_json({
                "configured": cookies.USE_BRAVE_COOKIES or bool(cookies.read_cookie_header()),
                "ytDlpInstalled": bool(downloader.yt_dlp_path()),
                "ytDlpPath": downloader.yt_dlp_path(),
                "downloadDir": str(DOWNLOAD_DIR),
                "braveCookiesDetected": cookies.brave_cookie_database_found(),
                "useBraveCookies": cookies.USE_BRAVE_COOKIES,
            })
            return
        if parsed.path == "/api/jobs":
            with DOWNLOAD_JOBS_LOCK:
                self.send_json({"jobs": list(DOWNLOAD_JOBS.values())})
            return
        self.serve_static(parsed.path)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        try:
            data = self.read_json()
            if parsed.path == "/api/config":
                self.save_config(data)
            elif parsed.path == "/api/resolve":
                self.resolve_recording(data)
            elif parsed.path == "/api/resolve-section":
                self.resolve_section(data)
            elif parsed.path == "/api/resolve-lesson":
                self.resolve_lesson(data)
            elif parsed.path == "/api/download":
                self.start_download(data)
            else:
                self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except (ValueError, json.JSONDecodeError) as error:
            self.send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except RuntimeError as error:
            self.send_json({"error": str(error)}, HTTPStatus.BAD_GATEWAY)

    def save_config(self, data: dict) -> None:
        global DOWNLOAD_DIR
        cookie = data.get("cookie", "").strip()
        download_dir = data.get("downloadDir", str(DOWNLOAD_DIR)).strip()
        use_brave_cookies = bool(data.get("useBraveCookies", False))
        if use_brave_cookies and not cookies.brave_cookie_database_found():
            raise ValueError("Brave Cookies database was not found")
        if cookie and ("\n" in cookie or "\r" in cookie):
            raise ValueError("Cookie header must be a single line")
        cookies.save_auth(cookie, use_brave_cookies)
        DOWNLOAD_DIR = Path(download_dir).expanduser()
        self.send_json({"ok": True, "configured": use_brave_cookies or bool(cookie), "downloadDir": str(DOWNLOAD_DIR)})

    def resolve_recording(self, data: dict) -> None:
        url = str(data.get("url", "")).strip()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Enter a valid http(s) Echo360 recording URL")
        if "echo360.org" in parsed.netloc:
            info = resolver.resolve(url)
        else:
            output, _ = downloader.run_yt_dlp(["--dump-single-json", "--no-warnings", "--skip-download", url])
            info = json.loads(output)
        if "formats" in info and info["formats"] and str(info["formats"][0].get("formatId", "")).startswith("echo-"):
            self.send_json(info)
            return
        formats = [
            {
                "formatId": item.get("format_id"),
                "type": "Audio" if item.get("vcodec") == "none" else "Video",
                "quality": item.get("format_note") or item.get("resolution") or item.get("acodec") or "Source",
                "size": item.get("filesize") or item.get("filesize_approx"),
                "url": item.get("url"),
            }
            for item in info.get("formats", [])
            if item.get("url") and (item.get("vcodec") == "none" or item.get("acodec") == "none" or item.get("vcodec"))
        ]
        self.send_json({"title": info.get("title", "Echo360 recording"), "duration": info.get("duration"), "thumbnail": info.get("thumbnail"), "formats": formats})

    def resolve_section(self, data: dict) -> None:
        url = str(data.get("url", "")).strip()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or "echo360.org" not in parsed.netloc or not parsed.path.startswith("/section/"):
            raise ValueError("Enter an Echo360 section URL such as https://echo360.org.uk/section/.../home")
        info = resolver.resolve(url)
        self.send_json(info)

    def resolve_lesson(self, data: dict) -> None:
        url = str(data.get("url") or data.get("lessonUrl") or "").strip()
        parsed = urllib.parse.urlparse(url)
        path_parts = [part for part in parsed.path.split("/") if part]
        if (
            parsed.scheme not in {"http", "https"}
            or "echo360.org" not in parsed.netloc
            or "lesson" not in path_parts
            or path_parts.index("lesson") + 1 >= len(path_parts)
        ):
            raise ValueError("A valid Echo360 lesson URL is required")
        self.send_json(resolver.resolve(url))

    def start_download(self, data: dict) -> None:
        url = str(data.get("url", "")).strip()
        if not url:
            raise ValueError("A recording URL is required")
        DOWNLOAD_DIR.mkdir(mode=0o755, parents=True, exist_ok=True)
        title = str(data.get("title", "")).strip() or "echo360-recording"
        safe_title = "".join(character if character.isalnum() or character in " ._-" else "_" for character in title).strip(" .")
        output_path = str(DOWNLOAD_DIR / f"{safe_title or 'echo360-recording'}.mp4")
        video_url = str(data.get("videoUrl", "")).strip()
        audio_url = str(data.get("audioUrl", "")).strip()
        if video_url or audio_url:
            thread_args = (video_url, audio_url, output_path)
        else:
            video_id = str(data.get("videoFormatId", "")).strip()
            audio_id = str(data.get("audioFormatId", "")).strip()
            format_selector = f"{video_id}+{audio_id}" if video_id and audio_id and video_id != audio_id else video_id or audio_id
            args = ["--newline", "--no-warnings", "--merge-output-format", "mp4"]
            if format_selector:
                args.extend(["-f", format_selector])
            args.extend(["-o", output_path, url])
            thread_args = (args,)
        job_id = uuid.uuid4().hex
        job = {"id": job_id, "title": title, "status": "Starting", "path": output_path}
        with DOWNLOAD_JOBS_LOCK:
            DOWNLOAD_JOBS[job_id] = job
        thread = threading.Thread(target=self.download_worker, args=(*thread_args, job_id), daemon=True)
        thread.start()
        self.send_json({"accepted": True, "message": "Download started", "job": job})

    @staticmethod
    def download_worker(*args: object) -> None:
        job_id = str(args[-1])
        download_args = args[:-1]

        def update(status: str) -> None:
            with DOWNLOAD_JOBS_LOCK:
                if job_id in DOWNLOAD_JOBS:
                    DOWNLOAD_JOBS[job_id]["status"] = status

        def update_progress(percent: float | None, speed: str, phase: str) -> None:
            with DOWNLOAD_JOBS_LOCK:
                if job_id in DOWNLOAD_JOBS:
                    DOWNLOAD_JOBS[job_id]["status"] = phase
                    if percent is not None:
                        DOWNLOAD_JOBS[job_id]["progress"] = round(percent, 1)
                    if speed:
                        DOWNLOAD_JOBS[job_id]["speed"] = speed

        temporary_output = None
        try:
            update("Downloading")
            if len(download_args) == 1:
                downloader.run_yt_dlp(download_args[0], timeout=24 * 60 * 60, progress_callback=lambda percent, speed: update_progress(percent, speed, "Downloading"))
                update("Completed")
                return
            video_url, audio_url, output_path = download_args
            same_source = bool(video_url and audio_url and video_url == audio_url)
            with tempfile.TemporaryDirectory(prefix="echodrop-media-") as directory:
                inputs = []
                if video_url:
                    video_path = str(Path(directory) / "video.%(ext)s")
                    downloader.run_yt_dlp(["--newline", "--no-warnings", "-o", video_path, str(video_url)], timeout=24 * 60 * 60, progress_callback=lambda percent, speed: update_progress(percent, speed, "Video"))
                    video_file = next(Path(directory).glob("video.*"))
                    inputs.extend(["-i", str(video_file)])
                if audio_url and not same_source:
                    audio_path = str(Path(directory) / "audio.%(ext)s")
                    downloader.run_yt_dlp(["--newline", "--no-warnings", "-o", audio_path, str(audio_url)], timeout=24 * 60 * 60, progress_callback=lambda percent, speed: update_progress(percent, speed, "Audio"))
                    audio_file = next(Path(directory).glob("audio.*"))
                    inputs.extend(["-i", str(audio_file)])
                destination_path = Path(output_path)
                temporary_output = destination_path.with_name(f"{destination_path.stem}.{job_id}.tmp.mp4")
                destination = str(temporary_output)
                if video_url:
                    command = ["ffmpeg", "-y", *inputs, "-map", "0:v:0"]
                    if same_source:
                        command.extend(["-map", "0:a:0?"])
                    elif audio_url:
                        command.extend(["-map", "1:a:0"])
                    command.extend(["-c:v", "copy", "-c:a", "aac", destination])
                else:
                    command = ["ffmpeg", "-y", *inputs, "-map", "0:a:0", "-vn", "-c:a", "aac", destination]
                update("Merging")
                duration = downloader.media_duration(str(video_file if video_url else audio_file))
                completed = downloader.run_ffmpeg(
                    command,
                    duration,
                    lambda percent, speed: update_progress(percent, speed, "Merging"),
                )
                if completed.returncode:
                    raise RuntimeError(completed.stderr.strip().splitlines()[-1] if completed.stderr.strip() else "ffmpeg merge failed")
                downloader.validate_media_output(
                    temporary_output,
                    require_video=bool(video_url),
                    require_audio=bool(audio_url),
                )
                os.replace(temporary_output, destination_path)
            update("Completed")
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            logger.exception("Download failed: %s", error)
            update(f"Failed: {error}")
        finally:
            if temporary_output is not None:
                temporary_output.unlink(missing_ok=True)

    def serve_static(self, path: str) -> None:
        relative = urllib.parse.unquote(path.lstrip("/")) or "index.html"
        candidate = (ROOT / relative).resolve()
        if ROOT not in candidate.parents and candidate != ROOT:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if not candidate.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        content_type = "text/html; charset=utf-8" if candidate.suffix == ".html" else "text/css; charset=utf-8" if candidate.suffix == ".css" else "application/javascript; charset=utf-8"
        body = candidate.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve() -> None:
    """Start the EchoDrop HTTP server."""
    config = settings()
    DOWNLOAD_DIR.mkdir(mode=0o755, parents=True, exist_ok=True)
    logger.info("EchoDrop running at http://%s:%s", config.ip, config.port)
    ThreadingHTTPServer((config.ip, config.port), EchoDropHandler).serve_forever()