"""Resolve Echo360 lessons and sections using the active cookie mode.

Runs in-process (no helper subprocess): the server's Python environment is
expected to provide ``yt-dlp`` for its cookie loader. Media URLs keep their
signed query parameters so downloads do not fail with 403.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
from datetime import timedelta

from src.echodrop import cookies
from src.echodrop.config import settings

logger = logging.getLogger(__name__)


def duration_seconds(value: str | None) -> int | None:
    """Convert an ISO 8601 duration such as PT1H2M3S to seconds."""
    if not value or not value.startswith("PT"):
        return None
    match = re.fullmatch(r"PT(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?", value)
    if not match:
        return None
    hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return int(timedelta(hours=hours, minutes=minutes, seconds=seconds).total_seconds())


def normalized_media_url(value: str | None) -> str | None:
    """Return a dedupe key for a media URL, preserving signed query params."""
    if not value:
        return None
    parsed = urllib.parse.urlsplit(value)
    return urllib.parse.urlunsplit(parsed)


def media_filename(value: str) -> str:
    """Return the stream filename such as s1_v or s2_av for a media URL."""
    name = urllib.parse.urlsplit(value).path.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name else name


def media_thumbnail(media: dict, fallback: str | None) -> str | None:
    """Return the best available thumbnail for a playable media entry."""
    thumbnail = media.get("thumbnail") or media.get("thumbnailUri") or media.get("poster")
    if isinstance(thumbnail, dict):
        thumbnail = thumbnail.get("uri")
    return thumbnail or fallback


def derived_thumbnail(value: str, fallback: str | None) -> str | None:
    """Derive a thumbnails.echo360.org.uk URL for an s<N>_v/s<N>_av stream."""
    match = re.search(r"/(s(\d+)_(?:v|av))\.m3u8$", urllib.parse.urlsplit(value).path)
    if not match:
        return fallback
    parsed = urllib.parse.urlsplit(value)
    thumbnail_path = parsed.path.rsplit("/", 1)[0] + f"/thumbnails{match.group(2)}/2160.jpg"
    return urllib.parse.urlunsplit(("https", "thumbnails.echo360.org.uk", thumbnail_path, "", ""))


def _authenticated_opener() -> urllib.request.OpenerDirector:
    """Build an opener for Echo360 requests using the active cookie mode."""
    if cookies.USE_BRAVE_COOKIES and not cookies.brave_cookie_database_found():
        raise RuntimeError("Brave cookie database was not found")
    return cookies.request_opener()


def _fetch(url: str, opener: urllib.request.OpenerDirector, timeout: int) -> str:
    request = urllib.request.Request(url, headers=cookies.request_headers())
    with opener.open(request, timeout=timeout) as response:
        return response.read().decode("utf-8")


def resolve_lesson(url: str) -> dict:
    """Resolve a single lesson page into its playable media formats."""
    timeout = settings().request_timeout
    opener = _authenticated_opener()
    html = _fetch(url, opener, timeout)
    match = re.search(r'\["echoPlayerV2FullApp"\]\("((?:\\.|[^"])*)"\)', html)
    if not match:
        raise RuntimeError("The authenticated Echo360 lesson player data was not found")
    player = json.loads(json.loads(f'"{match.group(1)}"'))
    video = player.get("video") or {}
    posters = video.get("posterMedia") or []
    thumbnail = posters[0].get("uri") if posters else None
    formats = []
    seen_urls = set()
    for media in video.get("playableMedias") or []:
        media_url = media.get("uri")
        media_key = normalized_media_url(media_url)
        if not media_url or not media_key or media_key in seen_urls:
            continue
        filename = media_filename(media_url)
        filename_match = re.fullmatch(r"s\d+_(v|a|av)\.m3u8", urllib.parse.urlsplit(media_url).path.rsplit("/", 1)[-1])
        if not filename_match:
            continue
        suffix = filename_match.group(1)
        media_type = {"v": "Video", "a": "Audio", "av": "Video + audio"}[suffix]
        seen_urls.add(media_key)
        formats.append({
            "formatId": f"echo-{media_type.lower()}-{len(formats)}",
            "type": media_type,
            "filename": filename,
            "thumbnail": media_thumbnail(media, derived_thumbnail(media_url, thumbnail)),
            "quality": ", ".join(str(item) for item in (media.get("quality") or [])) or "HLS",
            "size": None,
            "url": media_url,
        })
    return {
        "title": player.get("title") or player.get("viewEmbedInfo", {}).get("mediaName") or "Echo360 recording",
        "duration": duration_seconds(video.get("duration")),
        "thumbnail": thumbnail,
        "formats": formats,
    }


def resolve_section(url: str) -> dict:
    """Resolve a section URL into its list of recorded lessons."""
    timeout = settings().request_timeout
    opener = _authenticated_opener()
    section_id = re.search(r"/section/([^/]+)", urllib.parse.urlparse(url).path).group(1)
    syllabus = json.loads(_fetch(f"https://echo360.org.uk/section/{section_id}/syllabus", opener, timeout))
    lectures = []
    for item in syllabus.get("data", []):
        lesson_info = item.get("lesson", {})
        lesson_data = lesson_info.get("lesson", {})
        available_video = any(
            media.get("mediaType") == "Video" and media.get("isAvailable") is True
            for media in lesson_info.get("medias", [])
        )
        if not lesson_data.get("id") or not available_video:
            continue
        title = lesson_data.get("title") or lesson_data.get("name") or f"Lecture {len(lectures) + 1}"
        lesson_url = f"https://echo360.org.uk/lesson/{lesson_data['id']}/classroom?focus=Video"
        lectures.append({
            "id": f"section-{len(lectures)}",
            "url": lesson_url,
            "lessonUrl": lesson_url,
            "course": "ECHO360 SECTION",
            "title": title,
            "meta": "Click to load streams",
            "thumbnail": None,
            "sources": [],
        })
    return {"lectures": lectures}


def resolve(url: str) -> dict:
    """Resolve an Echo360 URL, dispatching on section vs lesson."""
    if "/section/" in url:
        return resolve_section(url)
    return resolve_lesson(url)