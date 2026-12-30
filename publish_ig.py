#!/usr/bin/env python3
"""Publish image posts to Instagram for TKS News (@tksnews786) via Meta Graph API.

Supports two modes:
  1. Direct mode: pass ``--image-url`` and ``--caption`` (or positional equivalents).
  2. Queue mode: pass ``--topics-file topics.json`` to select the next due ``pending``
     slot (IST date + time gating with a 15-minute grace window), resolve or generate
     its caption and Instagram-compliant JPEG image, publish it, and mark it ``posted``
     with the returned ``post_id``.

Credentials (``IG_USER_ID`` and ``IG_ACCESS_TOKEN``) are loaded from ``.env``
or process environment variables. Optional secrets:
  - ``GEMINI_API_KEY``: generate captions when a topic's ``caption`` is empty.
  - ``HF_TOKEN``: generate images from ``image_prompt`` via Hugging Face Inference
    Router (falls back to the built-in Pillow branded card generator on error).
  - ``IG_GRAPH_API_VERSION``: override default Graph API version (``v26.0``).
  - ``IG_GRAPH_API_HOST``: override Graph API host auto-detection.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import textwrap
import time
from typing import Any

import requests
from dotenv import load_dotenv

DEFAULT_GRAPH_API_VERSION = "v26.0"
GRAPH_API_VERSION = (
    os.getenv("IG_GRAPH_API_VERSION", DEFAULT_GRAPH_API_VERSION).strip()
    or DEFAULT_GRAPH_API_VERSION
)
GRAPH_API_BASE_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_POLL_INTERVAL_SECONDS = 3.0
DEFAULT_POLL_TIMEOUT_SECONDS = 60.0
DEFAULT_REEL_POLL_INTERVAL_SECONDS = 5.0
DEFAULT_REEL_POLL_TIMEOUT_SECONDS = 300.0
ALLOWED_MEDIA_TYPES = ("IMAGE", "REELS")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 300 * 1024 * 1024
MP4_MOV_BOX_TYPES = (b"ftyp", b"moov", b"mdat", b"wide", b"free")
GITHUB_RELEASE_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/releases/download/"
    r"([^/?#\s]+)/([^/?#\s]+)$"
)
TARGET_MAX_JPEG_BYTES = int(7.5 * 1024 * 1024)
MIN_IMAGE_WIDTH = 320
MAX_IMAGE_WIDTH = 1440
PREFERRED_UPSCALE_WIDTH = 600
TARGET_SCALED_WIDTH = 1080
MIN_ASPECT_RATIO = 0.8   # 4:5 portrait
MAX_ASPECT_RATIO = 1.91  # 1.91:1 landscape
MAX_CAPTION_LENGTH = 2200
MAX_ALT_TEXT_LENGTH = 1000
MAX_HASHTAGS = 30
IST_TIMEZONE = timezone(timedelta(hours=5, minutes=30))
SCHEDULE_GRACE_MINUTES = 15
PUBLISH_RETRY_ATTEMPTS = 3
PUBLISH_RETRY_DELAY_SECONDS = 3.0
SUPPORTED_MEDIA_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
CARD_WIDTH = 1080
CARD_HEIGHT = 1350
DEFAULT_BRAND = "TKS News"
DEFAULT_HANDLE = "@tksnews786"
DEFAULT_WEBSITE = "news.thekisanstore.in"
HF_IMAGE_MODEL_URL = (
    "https://router.huggingface.co/hf-inference/models/"
    "black-forest-labs/FLUX.1-schnell"
)
GEMINI_MODEL_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "gemini-2.5-flash:generateContent"
)


class InstagramAPIError(RuntimeError):
    """Raised when the Meta Graph API returns an error response."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        subcode: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.subcode = subcode


def resolve_graph_api_base_url(
    access_token: str,
    api_version: str | None = None,
) -> str:
    """Resolve the Meta Graph API base URL for the given token and version."""
    version = (
        api_version
        or os.getenv("IG_GRAPH_API_VERSION", DEFAULT_GRAPH_API_VERSION)
    ).strip() or DEFAULT_GRAPH_API_VERSION

    host_override = os.getenv("IG_GRAPH_API_HOST", "").strip().rstrip("/")
    if host_override:
        if not host_override.startswith(("http://", "https://")):
            host_override = f"https://{host_override}"
        host = host_override
    elif access_token.startswith(("IGAA", "IGQV")):
        host = "https://graph.instagram.com"
    else:
        host = "https://graph.facebook.com"

    return f"{host}/{version}"


def infer_release_metadata(url: str) -> tuple[str, str] | None:
    """Extract (release_tag, release_asset) from a GitHub Release download URL."""
    match = GITHUB_RELEASE_URL_RE.fullmatch((url or "").strip())
    if not match:
        return None
    return match.group(2), match.group(3)


def _is_jpeg_magic(data: bytes) -> bool:
    return len(data) >= 3 and data[:3] == b"\xff\xd8\xff"


def _is_mp4_or_mov_magic(data: bytes) -> bool:
    return len(data) >= 8 and data[4:8] in MP4_MOV_BOX_TYPES


def _parse_content_range_total(header_value: str | None) -> int | None:
    if not header_value:
        return None
    match = re.search(r"/(\d+)\s*$", header_value.strip())
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _probe_magic_bytes(url: str, timeout: int = 15) -> tuple[bytes, int | None]:
    """Fetch bytes 0..31 to verify file signature behind application/octet-stream."""
    response = requests.get(
        url,
        headers={"Range": "bytes=0-31"},
        allow_redirects=True,
        stream=True,
        timeout=timeout,
    )
    try:
        if response.status_code not in (200, 206):
            raise ValueError(
                f"Media URL magic-byte probe returned HTTP {response.status_code}: {url}"
            )
        total_size = _parse_content_range_total(response.headers.get("Content-Range"))
        if total_size is None and response.status_code == 200:
            raw_len = response.headers.get("Content-Length")
            if raw_len is not None:
                try:
                    total_size = int(raw_len)
                except ValueError:
                    total_size = None

        chunks: list[bytes] = []
        collected = 0
        iter_fn = getattr(response, "iter_content", None)
        if callable(iter_fn):
            for chunk in iter_fn(chunk_size=32):
                if isinstance(chunk, (bytes, bytearray)) and chunk:
                    chunks.append(bytes(chunk))
                    collected += len(chunk)
                    if collected >= 32:
                        break
        data = b"".join(chunks)[:32]
        if not data:
            raw_content = getattr(response, "content", None)
            if isinstance(raw_content, (bytes, bytearray)):
                data = bytes(raw_content)[:32]
        return data, total_size
    finally:
        response.close()


def _validate_public_media_url(
    media_url: str,
    *,
    kind: str,
    allowed_content_types: tuple[str, ...],
    max_bytes: int,
    max_mb_label: str,
    magic_checker: Any,
    format_hint: str,
    allow_206: bool = False,
    timeout: int = 15,
    retries: int = 5,
    retry_delay: float = 3.0,
) -> str:
    cleaned = media_url.strip()
    if not cleaned:
        raise ValueError(f"{kind} URL cannot be empty.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError(
            f"{kind} URL must not contain whitespace or newlines: {cleaned!r}"
        )
    if not cleaned.startswith("https://"):
        raise ValueError(f"{kind} URL must start with https://: {cleaned!r}")

    last_error: Exception | None = None
    total_attempts = max(1, retries)
    ok_statuses = (200, 206) if allow_206 else (200,)

    for attempt in range(1, total_attempts + 1):
        try:
            response = requests.head(cleaned, allow_redirects=True, timeout=timeout)
            if response.status_code == 405:
                response.close()
                response = requests.get(
                    cleaned, allow_redirects=True, stream=True, timeout=timeout
                )
            try:
                status = response.status_code
                content_type = (
                    response.headers.get("Content-Type", "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                content_length_raw = response.headers.get("Content-Length")
            finally:
                response.close()

            if status in (404, 429, 500, 502, 503, 504) and attempt < total_attempts:
                last_error = ValueError(f"{kind} URL returned HTTP {status}: {cleaned}")
                time.sleep(retry_delay)
                continue

            if status not in ok_statuses:
                raise ValueError(
                    f"{kind} URL returned HTTP {status} (expected 200): {cleaned}"
                )

            if content_length_raw is not None:
                try:
                    content_length = int(content_length_raw)
                except ValueError:
                    content_length = 0
                if content_length > max_bytes:
                    raise ValueError(
                        f"{kind} exceeds Instagram's {max_mb_label} limit "
                        f"({content_length} bytes): {cleaned}"
                    )

            if content_type in allowed_content_types:
                return cleaned

            if content_type == "application/octet-stream":
                magic, total_size = _probe_magic_bytes(cleaned, timeout=timeout)
                if total_size is not None and total_size > max_bytes:
                    raise ValueError(
                        f"{kind} exceeds Instagram's {max_mb_label} limit "
                        f"({total_size} bytes): {cleaned}"
                    )
                if not magic_checker(magic):
                    raise ValueError(
                        f"{kind} URL served application/octet-stream with invalid "
                        f"file signature (expected {format_hint}): {cleaned}"
                    )
                return cleaned

            raise ValueError(
                f"{kind} URL must serve {allowed_content_types[0]} "
                f"(got Content-Type={content_type!r}): {cleaned}. {format_hint}"
            )
        except requests.RequestException as exc:
            last_error = exc
            if attempt < total_attempts:
                time.sleep(retry_delay)
                continue
            raise ValueError(f"Failed to reach {kind.lower()} URL {cleaned}: {exc}") from exc

    raise ValueError(f"Failed to validate {kind.lower()} URL {cleaned}: {last_error}")


def validate_public_image_url(
    image_url: str,
    timeout: int = 15,
    retries: int = 5,
    retry_delay: float = 3.0,
) -> str:
    """Validate that image_url is a clean public HTTPS URL serving a JPEG <= 8 MB."""
    return _validate_public_media_url(
        image_url,
        kind="Image",
        allowed_content_types=("image/jpeg", "image/jpg"),
        max_bytes=MAX_IMAGE_BYTES,
        max_mb_label="8 MB",
        magic_checker=_is_jpeg_magic,
        format_hint="Instagram Feed API requires JPEG format.",
        allow_206=False,
        timeout=timeout,
        retries=retries,
        retry_delay=retry_delay,
    )


def validate_public_video_url(
    video_url: str,
    timeout: int = 15,
    retries: int = 5,
    retry_delay: float = 3.0,
) -> str:
    """Validate that video_url is a public HTTPS URL serving MP4/MOV <= 300 MB."""
    return _validate_public_media_url(
        video_url,
        kind="Video",
        allowed_content_types=("video/mp4", "video/quicktime"),
        max_bytes=MAX_VIDEO_BYTES,
        max_mb_label="300 MB",
        magic_checker=_is_mp4_or_mov_magic,
        format_hint="Instagram Reels API requires MP4 or MOV format.",
        allow_206=True,
        timeout=timeout,
        retries=retries,
        retry_delay=retry_delay,
    )


def load_credentials(env_path: Path | None = None) -> tuple[str, str]:
    """Load IG_USER_ID and IG_ACCESS_TOKEN from .env / environment variables."""
    if env_path is not None:
        load_dotenv(dotenv_path=env_path)
    else:
        script_env = Path(__file__).resolve().parent / ".env"
        if script_env.exists():
            load_dotenv(dotenv_path=script_env)
        load_dotenv()

    ig_user_id = os.getenv("IG_USER_ID", "").strip()
    ig_access_token = os.getenv("IG_ACCESS_TOKEN", "").strip()

    missing = [
        name
        for name, value in (
            ("IG_USER_ID", ig_user_id),
            ("IG_ACCESS_TOKEN", ig_access_token),
        )
        if not value
    ]
    if missing:
        raise ValueError(
            f"Missing required environment variable(s) in .env: {', '.join(missing)}"
        )

    return ig_user_id, ig_access_token


def _parse_graph_response(response: requests.Response) -> dict[str, Any]:
    """Parse a Graph API JSON response and raise InstagramAPIError on failure."""
    try:
        payload: dict[str, Any] = response.json()
    except ValueError as exc:
        raise InstagramAPIError(
            f"Graph API returned non-JSON response (HTTP {response.status_code}): "
            f"{response.text[:300]}"
        ) from exc

    if not response.ok or "error" in payload:
        err = payload.get("error", {})
        message = err.get("message", response.reason or "Unknown Graph API error")
        err_type = err.get("type", "UnknownError")
        code = err.get("code")
        subcode = err.get("error_subcode")
        fbtrace_id = err.get("fbtrace_id")
        details = f"{err_type} (HTTP {response.status_code}, code={code}"
        if subcode is not None:
            details += f", subcode={subcode}"
        if fbtrace_id:
            details += f", fbtrace_id={fbtrace_id}"
        details += f"): {message}"
        raise InstagramAPIError(details, code=code, subcode=subcode)

    return payload


def create_media_container(
    ig_user_id: str,
    access_token: str,
    image_url: str,
    caption: str,
    alt_text: str | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """Step 1: Create an Instagram image media container via POST /{id}/media."""
    base_url = resolve_graph_api_base_url(access_token)
    url = f"{base_url}/{ig_user_id}/media"
    data = {
        "image_url": image_url,
        "caption": caption,
        "access_token": access_token,
    }
    if alt_text is not None:
        cleaned_alt = alt_text.strip()
        if cleaned_alt:
            if len(cleaned_alt) > MAX_ALT_TEXT_LENGTH:
                cleaned_alt = cleaned_alt[: MAX_ALT_TEXT_LENGTH - 1].rstrip() + "…"
            data["alt_text"] = cleaned_alt
    response = requests.post(url, data=data, timeout=timeout)
    payload = _parse_graph_response(response)

    creation_id = payload.get("id")
    if not creation_id:
        raise InstagramAPIError(
            f"Media container response did not include an 'id': {payload}"
        )
    return str(creation_id)


def wait_for_container_ready(
    creation_id: str,
    access_token: str,
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    poll_timeout: float = DEFAULT_POLL_TIMEOUT_SECONDS,
    request_timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> None:
    """Poll GET /{creation_id}?fields=status_code,status until FINISHED."""
    base_url = resolve_graph_api_base_url(access_token)
    url = f"{base_url}/{creation_id}"
    headers = {"Authorization": f"Bearer {access_token}"}
    params = {"fields": "status_code,status"}
    deadline = time.monotonic() + poll_timeout

    while True:
        response = requests.get(
            url, headers=headers, params=params, timeout=request_timeout
        )
        payload = _parse_graph_response(response)
        status_code = str(payload.get("status_code", "")).upper()

        if status_code == "":
            time.sleep(3.0)
            return
        if status_code in ("FINISHED", "PUBLISHED"):
            return
        if status_code in ("ERROR", "EXPIRED"):
            raise InstagramAPIError(
                f"Media container {creation_id} failed with status_code="
                f"{status_code}: {payload.get('status', '')}"
            )
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Timed out waiting for media container {creation_id} "
                f"(last status_code={status_code})"
            )
        time.sleep(poll_interval)


def publish_media_container(
    ig_user_id: str,
    access_token: str,
    creation_id: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    max_retries: int = PUBLISH_RETRY_ATTEMPTS,
    retry_delay: float = PUBLISH_RETRY_DELAY_SECONDS,
) -> str:
    """Step 2: Publish a ready media container via POST /{id}/media_publish."""
    base_url = resolve_graph_api_base_url(access_token)
    url = f"{base_url}/{ig_user_id}/media_publish"
    data = {
        "creation_id": creation_id,
        "access_token": access_token,
    }

    for attempt in range(max_retries + 1):
        response = requests.post(url, data=data, timeout=timeout)
        try:
            payload = _parse_graph_response(response)
            break
        except InstagramAPIError as exc:
            is_not_ready = (
                exc.code == 9007
                or exc.subcode == 2207027
                or "not ready to be published" in str(exc).lower()
            )
            if is_not_ready and attempt < max_retries:
                time.sleep(retry_delay)
                continue
            raise

    media_id = payload.get("id")
    if not media_id:
        raise InstagramAPIError(
            f"Media publish response did not include an 'id': {payload}"
        )
    return str(media_id)


def post_first_comment(
    media_id: str,
    access_token: str,
    message: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Post an optional first comment on a published IG media object (non-fatal)."""
    cleaned = message.strip()
    if not cleaned:
        return {"status": "skipped", "comment_id": None, "error": None}
    if len(cleaned) > MAX_CAPTION_LENGTH:
        cleaned = cleaned[: MAX_CAPTION_LENGTH - 1].rstrip() + "…"

    base_url = resolve_graph_api_base_url(access_token)
    url = f"{base_url}/{media_id}/comments"
    data = {
        "message": cleaned,
        "access_token": access_token,
    }
    try:
        response = requests.post(url, data=data, timeout=timeout)
        payload = _parse_graph_response(response)
        comment_id = payload.get("id")
        if not comment_id:
            raise InstagramAPIError(
                f"Comment response did not include an 'id': {payload}"
            )
        return {"status": "posted", "comment_id": str(comment_id), "error": None}
    except (InstagramAPIError, requests.RequestException) as exc:
        err_text = str(exc)
        perm_hint = ""
        if (
            isinstance(exc, InstagramAPIError)
            and (
                exc.code in (10, 190, 200)
                or "permission" in err_text.lower()
                or "manage_comments" in err_text.lower()
            )
        ):
            perm_hint = (
                " (Hint: ensure IG_ACCESS_TOKEN includes instagram_manage_comments "
                "or instagram_business_manage_comments permission.)"
            )
        print(
            f"Warning: first comment failed for media_id={media_id}: {err_text}{perm_hint}",
            file=sys.stderr,
        )
        return {"status": "failed", "comment_id": None, "error": err_text}


def publish_image(
    image_url: str,
    caption: str,
    *,
    alt_text: str | None = None,
    first_comment: str | None = None,
    env_path: Path | None = None,
    wait_for_ready: bool = True,
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
    poll_timeout: float = DEFAULT_POLL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """End-to-end helper to create and publish an Instagram image post."""
    validated_url = validate_public_image_url(image_url)
    ig_user_id, access_token = load_credentials(env_path=env_path)

    creation_id = create_media_container(
        ig_user_id=ig_user_id,
        access_token=access_token,
        image_url=validated_url,
        caption=caption,
        alt_text=alt_text,
    )

    if wait_for_ready:
        wait_for_container_ready(
            creation_id=creation_id,
            access_token=access_token,
            poll_interval=poll_interval,
            poll_timeout=poll_timeout,
        )

    media_id = publish_media_container(
        ig_user_id=ig_user_id,
        access_token=access_token,
        creation_id=creation_id,
    )

    comment_result: dict[str, Any] = {
        "status": "skipped",
        "comment_id": None,
        "error": None,
    }
    if first_comment and first_comment.strip():
        comment_result = post_first_comment(
            media_id=media_id,
            access_token=access_token,
            message=first_comment,
        )

    return {
        "creation_id": creation_id,
        "media_id": media_id,
        "first_comment_status": comment_result["status"],
        "first_comment_id": comment_result["comment_id"],
        "first_comment_error": comment_result["error"],
    }


def create_reel_container(
    ig_user_id: str,
    access_token: str,
    video_url: str,
    caption: str,
    *,
    share_to_feed: bool = True,
    cover_url: str | None = None,
    thumb_offset: int | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    """Step 1 (Reels): Create an Instagram REELS container via POST /{id}/media."""
    if thumb_offset is not None and int(thumb_offset) < 0:
        raise ValueError(f"thumb_offset must be >= 0 (got {thumb_offset}).")

    base_url = resolve_graph_api_base_url(access_token)
    url = f"{base_url}/{ig_user_id}/media"
    data = {
        "media_type": "REELS",
        "video_url": video_url,
        "caption": caption,
        "share_to_feed": "true" if share_to_feed else "false",
        "access_token": access_token,
    }
    if cover_url is not None and cover_url.strip():
        data["cover_url"] = cover_url.strip()
    if thumb_offset is not None:
        data["thumb_offset"] = str(int(thumb_offset))

    # Do NOT send alt_text for Reels.
    response = requests.post(url, data=data, timeout=timeout)
    payload = _parse_graph_response(response)

    creation_id = payload.get("id")
    if not creation_id:
        raise InstagramAPIError(
            f"Reel container response did not include an 'id': {payload}"
        )
    return str(creation_id)


def publish_reel(
    video_url: str,
    caption: str,
    *,
    cover_url: str | None = None,
    thumb_offset: int | None = None,
    share_to_feed: bool = True,
    first_comment: str | None = None,
    env_path: Path | None = None,
    wait_for_ready: bool = True,
    poll_interval: float = DEFAULT_REEL_POLL_INTERVAL_SECONDS,
    poll_timeout: float = DEFAULT_REEL_POLL_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """End-to-end helper to create, poll, and publish an Instagram Reel."""
    validated_video_url = validate_public_video_url(video_url)
    validated_cover_url: str | None = None
    if cover_url and cover_url.strip():
        validated_cover_url = validate_public_image_url(cover_url)

    ig_user_id, access_token = load_credentials(env_path=env_path)

    creation_id = create_reel_container(
        ig_user_id=ig_user_id,
        access_token=access_token,
        video_url=validated_video_url,
        caption=caption,
        share_to_feed=share_to_feed,
        cover_url=validated_cover_url,
        thumb_offset=thumb_offset,
    )

    if wait_for_ready:
        wait_for_container_ready(
            creation_id=creation_id,
            access_token=access_token,
            poll_interval=poll_interval,
            poll_timeout=poll_timeout,
        )

    media_id = publish_media_container(
        ig_user_id=ig_user_id,
        access_token=access_token,
        creation_id=creation_id,
    )

    comment_result: dict[str, Any] = {
        "status": "skipped",
        "comment_id": None,
        "error": None,
    }
    if first_comment and first_comment.strip():
        comment_result = post_first_comment(
            media_id=media_id,
            access_token=access_token,
            message=first_comment,
        )

    return {
        "media_type": "REELS",
        "creation_id": creation_id,
        "media_id": media_id,
        "first_comment_status": comment_result["status"],
        "first_comment_id": comment_result["comment_id"],
        "first_comment_error": comment_result["error"],
    }


# ---------------------------------------------------------------------------
# Topics queue, multi-slot IST scheduling, caption resolution & media prep
# ---------------------------------------------------------------------------


def _sanitize_topic_id(topic_id: str) -> str:
    """Validate and sanitize a topic id for safe use in generated filenames."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(topic_id).strip()).strip(".-")
    if not cleaned:
        raise ValueError(f"Invalid topic id: {topic_id!r}")
    return cleaned


def _parse_hhmm_minutes(value: str) -> int | None:
    """Parse HH:MM (24-hour) string into minutes since midnight."""
    match = re.fullmatch(r"(\d{2}):(\d{2})", value.strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour * 60 + minute
    return None


def load_topics(topics_path: Path) -> dict[str, Any]:
    """Load and lightly validate topics.json."""
    data = json.loads(topics_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("topics"), list):
        raise ValueError(
            f"Invalid topics file structure in {topics_path}: expected object with 'topics' list."
        )
    return data


def save_topics(topics_path: Path, data: dict[str, Any]) -> None:
    """Persist topics.json formatted cleanly in UTF-8 with a trailing newline."""
    topics_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    topics_path.write_text(serialized, encoding="utf-8")


def find_next_pending_topic(
    data: dict[str, Any],
    topic_id: str | None = None,
    today_ist: str | None = None,
    now_ist: datetime | None = None,
    ignore_time: bool = False,
) -> dict[str, Any] | None:
    """Return the requested pending topic by id, or the next eligible due IST slot.

    When ``now_ist`` is provided (or inferred from the current clock when ``today_ist``
    is omitted), a topic scheduled for today with ``scheduled_time_ist`` (``HH:MM``)
    becomes eligible once ``scheduled_time_ist <= now_ist + SCHEDULE_GRACE_MINUTES``.
    Today's eligible slots always take priority over older unposted slots, ordered by
    ``scheduled_time_ist``.
    """
    topics = [
        t
        for t in data.get("topics", [])
        if isinstance(t, dict) and t.get("status") == "pending"
    ]
    if topic_id is not None:
        for topic in topics:
            if topic.get("id") == topic_id:
                return topic
        return None

    if now_ist is not None:
        current_dt: datetime | None = now_ist
        ist_date = today_ist or now_ist.strftime("%Y-%m-%d")
        effective_ignore_time = ignore_time
    elif today_ist is not None:
        # Backward compatibility for date-only callers.
        current_dt = None
        ist_date = today_ist
        effective_ignore_time = True
    else:
        current_dt = datetime.now(IST_TIMEZONE)
        ist_date = current_dt.strftime("%Y-%m-%d")
        effective_ignore_time = ignore_time

    current_minutes = (
        current_dt.hour * 60 + current_dt.minute if current_dt is not None else 0
    )

    eligible_today: list[dict[str, Any]] = []
    eligible_other: list[dict[str, Any]] = []

    for topic in topics:
        sched_date = str(topic.get("scheduled_date") or "").strip()
        sched_time = str(topic.get("scheduled_time_ist") or "").strip()

        if not sched_date:
            eligible_other.append(topic)
            continue
        if sched_date > ist_date:
            continue
        if sched_date < ist_date:
            eligible_other.append(topic)
            continue

        # Scheduled for today (IST)
        if effective_ignore_time or not sched_time:
            eligible_today.append(topic)
            continue
        sched_minutes = _parse_hhmm_minutes(sched_time)
        if sched_minutes is None or sched_minutes <= current_minutes + SCHEDULE_GRACE_MINUTES:
            eligible_today.append(topic)

    if eligible_today:
        eligible_today.sort(
            key=lambda t: (
                0 if str(t.get("scheduled_time_ist") or "").strip() else 1,
                str(t.get("scheduled_time_ist") or ""),
            )
        )
        return eligible_today[0]

    if not eligible_other:
        return None

    eligible_other.sort(
        key=lambda t: (
            0 if str(t.get("scheduled_date") or "").strip() else 1,
            str(t.get("scheduled_date") or ""),
            str(t.get("scheduled_time_ist") or ""),
        )
    )
    return eligible_other[0]


def resolve_alt_text(topic: dict[str, Any], brand: str = DEFAULT_BRAND) -> str:
    """Return topic alt_text (<= 1000 chars), or generate a concise fallback description."""
    existing = str(topic.get("alt_text") or "").strip()
    if existing:
        if len(existing) > MAX_ALT_TEXT_LENGTH:
            return existing[: MAX_ALT_TEXT_LENGTH - 1].rstrip() + "…"
        return existing

    title = str(topic.get("title") or "Daily news update").strip()
    category = str(topic.get("category") or topic.get("section") or "India News").strip()
    fallback = (
        f"Branded news graphic from {brand} ({DEFAULT_HANDLE}) featuring "
        f"{title} ({category}). Read the full verified story in Hindi and English "
        f"at {DEFAULT_WEBSITE}."
    )
    if len(fallback) > MAX_ALT_TEXT_LENGTH:
        fallback = fallback[: MAX_ALT_TEXT_LENGTH - 1].rstrip() + "…"
    return fallback


def _trim_caption(caption: str) -> str:
    """Ensure caption respects Instagram's 2200-char and 30-hashtag limits."""
    text = caption.strip()
    seen_hashtags = 0

    def _keep_hashtag(match: re.Match[str]) -> str:
        nonlocal seen_hashtags
        seen_hashtags += 1
        return match.group(0) if seen_hashtags <= MAX_HASHTAGS else ""

    text = re.sub(r"(?<!\w)#[A-Za-z0-9_]+", _keep_hashtag, text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if len(text) > MAX_CAPTION_LENGTH:
        text = text[: MAX_CAPTION_LENGTH - 1].rstrip() + "…"
    return text


def _build_slug_tag(value: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", value)
    return "".join(w if w.isupper() and len(w) <= 5 else w.capitalize() for w in words)


def resolve_caption(topic: dict[str, Any], brand: str = DEFAULT_BRAND) -> str:
    """Resolve a post caption: existing caption -> optional Gemini -> fallback template."""
    existing = str(topic.get("caption") or "").strip()
    if existing:
        return _trim_caption(existing)

    title = str(topic.get("title") or "Daily News Update").strip()
    category = str(topic.get("category") or topic.get("section") or "India News").strip()
    story_url = str(topic.get("story_url") or f"https://{DEFAULT_WEBSITE}/").strip()

    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if gemini_api_key:
        prompt = (
            f"Write an engaging, factual Hinglish Instagram caption (under 150 words) for "
            f"{brand} ({DEFAULT_HANDLE}), the bilingual Hindi & English news portal at "
            f"{DEFAULT_WEBSITE} by The Kisan Store.\n"
            f"Headline: {title}\n"
            f"Category: {category}\n"
            "End with a short call to action to read the full story on news.thekisanstore.in "
            "and 8-12 relevant hashtags including #TKSNews. Return only the caption text."
        )
        try:
            resp = requests.post(
                GEMINI_MODEL_URL,
                headers={"x-goog-api-key": gemini_api_key},
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=DEFAULT_TIMEOUT_SECONDS,
            )
            if resp.ok:
                payload = resp.json()
                candidates = payload.get("candidates") or []
                parts = (
                    candidates[0].get("content", {}).get("parts", [])
                    if candidates
                    else []
                )
                generated = "".join(str(p.get("text", "")) for p in parts).strip()
                if generated:
                    return _trim_caption(generated)
            else:
                print(
                    f"Warning: Gemini caption generation returned HTTP {resp.status_code}; "
                    "falling back to template caption.",
                    file=sys.stderr,
                )
        except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
            print(
                f"Warning: Gemini caption generation failed ({exc}); "
                "falling back to template caption.",
                file=sys.stderr,
            )

    brand_tag = _build_slug_tag(brand) or "TKSNews"
    category_tag = _build_slug_tag(category)
    hashtags = [
        f"#{brand_tag}",
        "#IndiaNews",
        "#HindiNews",
        "#NewsUpdate",
        "#TheKisanStore",
        "#DailyNews",
    ]
    if category_tag and f"#{category_tag}" not in hashtags:
        hashtags.insert(1, f"#{category_tag}")

    fallback = (
        f"{title}\n\n"
        f"{category} ki taaza aur verified khabar {brand} par. "
        f"Poori story Hindi & English mein padhne ke liye visit karein {DEFAULT_WEBSITE} "
        f"({story_url}) aur follow karein {DEFAULT_HANDLE}.\n\n"
        + " ".join(hashtags[:MAX_HASHTAGS])
    )
    return _trim_caption(fallback)


def is_instagram_compliant_jpeg(image_path: Path) -> bool:
    """Return True if image_path already satisfies Instagram Feed API JPEG specs."""
    if not image_path.is_file():
        return False
    if image_path.stat().st_size > MAX_IMAGE_BYTES:
        return False

    from PIL import Image

    try:
        with Image.open(image_path) as im:
            if im.format != "JPEG":
                return False
            if im.mode != "RGB":
                return False
            exif = im.getexif()
            orientation = exif.get(274, 1) if exif else 1
            if orientation != 1:
                return False
            width, height = im.size
            if width < MIN_IMAGE_WIDTH or width > MAX_IMAGE_WIDTH or height <= 0:
                return False
            ratio = width / height
            if ratio < MIN_ASPECT_RATIO or ratio > MAX_ASPECT_RATIO:
                return False
    except OSError:
        return False

    return True


def _convert_to_rgb(im: Any) -> Any:
    """Convert any PIL image mode to RGB, compositing transparency onto white."""
    from PIL import Image

    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
    return im.convert("RGB")


def _crop_to_aspect_range(im: Any) -> Any:
    """Center-crop image if its aspect ratio falls outside [4:5, 1.91:1]."""
    width, height = im.size
    ratio = width / height
    if ratio < MIN_ASPECT_RATIO:
        target_height = max(1, int(round(width / MIN_ASPECT_RATIO)))
        top = max(0, (height - target_height) // 2)
        return im.crop((0, top, width, top + target_height))
    if ratio > MAX_ASPECT_RATIO:
        target_width = max(1, int(round(height * MAX_ASPECT_RATIO)))
        left = max(0, (width - target_width) // 2)
        return im.crop((left, 0, left + target_width, height))
    return im


def normalize_image_to_jpeg(src_path: Path, dst_path: Path) -> Path:
    """Normalize an image into an Instagram-compliant baseline sRGB JPEG."""
    from PIL import Image, ImageOps

    with Image.open(src_path) as raw_im:
        im = ImageOps.exif_transpose(raw_im)
        rgb = _convert_to_rgb(im)
        cropped = _crop_to_aspect_range(rgb)

        width, height = cropped.size
        if width > MAX_IMAGE_WIDTH:
            scale = TARGET_SCALED_WIDTH / width
            new_size = (TARGET_SCALED_WIDTH, max(1, int(round(height * scale))))
            cropped = cropped.resize(new_size, Image.Resampling.LANCZOS)
        elif width < PREFERRED_UPSCALE_WIDTH:
            scale = PREFERRED_UPSCALE_WIDTH / width
            new_size = (PREFERRED_UPSCALE_WIDTH, max(1, int(round(height * scale))))
            cropped = cropped.resize(new_size, Image.Resampling.LANCZOS)

        cropped = _crop_to_aspect_range(cropped)

        dst_path.parent.mkdir(parents=True, exist_ok=True)
        for quality in (90, 82, 74, 65, 55):
            cropped.save(
                dst_path,
                format="JPEG",
                quality=quality,
                optimize=True,
                progressive=False,
            )
            if dst_path.stat().st_size <= TARGET_MAX_JPEG_BYTES:
                break

    if dst_path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(
            f"Normalized JPEG still exceeds Instagram's 8 MB limit: {dst_path}"
        )
    return dst_path


def find_prepared_media_file(
    topic: dict[str, Any],
    media_dir: Path,
    repo_root: Path,
) -> Path | None:
    """Locate a pre-uploaded image for the topic."""
    explicit_path = str(topic.get("image_path") or "").strip()
    if explicit_path:
        candidate = Path(explicit_path)
        if not candidate.is_absolute():
            candidate = repo_root / candidate
        if candidate.is_file():
            return candidate

    topic_id = str(topic.get("id") or "").strip()
    if not topic_id or not media_dir.is_dir():
        return None

    target_stem = topic_id.lower()
    matches: list[Path] = []
    for entry in sorted(media_dir.iterdir()):
        if not entry.is_file():
            continue
        if (
            entry.stem.lower() == target_stem
            and entry.suffix.lower() in SUPPORTED_MEDIA_EXTENSIONS
        ):
            matches.append(entry)

    matches.sort(
        key=lambda p: SUPPORTED_MEDIA_EXTENSIONS.index(p.suffix.lower())
    )
    return matches[0] if matches else None


def _extract_caption_excerpt(caption: str) -> str:
    """Return the main body text of a caption without trailing hashtag lines."""
    body_lines: list[str] = []
    for raw_line in caption.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            if body_lines:
                break
            continue
        if stripped.startswith("#"):
            break
        cleaned = re.sub(r"\s*#[A-Za-z0-9_]+", "", stripped).strip()
        if cleaned:
            body_lines.append(cleaned)
    return " ".join(body_lines)


def _try_hf_generate_image(prompt: str, dst_path: Path, hf_token: str) -> bool:
    """Attempt optional image generation via Hugging Face Inference Router."""
    tmp_path = dst_path.with_suffix(".hf_tmp")
    try:
        resp = requests.post(
            HF_IMAGE_MODEL_URL,
            headers={"Authorization": f"Bearer {hf_token}"},
            json={"inputs": prompt},
            timeout=90,
        )
        if not resp.ok or not resp.content:
            print(
                f"Warning: HF image generation returned HTTP {resp.status_code}; "
                "falling back to branded Pillow card.",
                file=sys.stderr,
            )
            return False
        content_type = resp.headers.get("Content-Type", "").lower()
        if not content_type.startswith("image/"):
            print(
                f"Warning: HF image generation returned non-image Content-Type={content_type!r}; "
                "falling back to branded Pillow card.",
                file=sys.stderr,
            )
            return False
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_bytes(resp.content)
        normalize_image_to_jpeg(tmp_path, dst_path)
        return True
    except (requests.RequestException, OSError, ValueError) as exc:
        print(
            f"Warning: HF image generation failed ({exc}); "
            "falling back to branded Pillow card.",
            file=sys.stderr,
        )
        return False
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def generate_branded_card_jpeg(
    topic: dict[str, Any],
    brand: str,
    dst_path: Path,
) -> Path:
    """Generate a 1080x1350 (4:5) branded JPEG post for TKS News."""
    hf_token = os.getenv("HF_TOKEN", "").strip()
    image_prompt = str(topic.get("image_prompt") or "").strip()
    raw_bg: Path | None = None
    tmp_hf = dst_path.with_suffix(".hf_bg.jpg")
    if hf_token and image_prompt:
        if _try_hf_generate_image(image_prompt, tmp_hf, hf_token):
            raw_bg = tmp_hf

    title = str(topic.get("title") or "Verified News, Simple Words").strip()
    section = str(topic.get("section") or "").strip().lower()
    category = str(topic.get("category") or section or "INDIA NEWS").strip().upper()
    style = str(topic.get("style") or "news_dark").strip()
    if style not in ("news_dark", "news_light", "hero"):
        style = "news_dark"

    resolved_caption = resolve_caption(topic, brand)
    excerpt = _extract_caption_excerpt(resolved_caption)
    if not excerpt:
        excerpt = textwrap.shorten(
            f"Verified Hindi and English updates from {brand} ({DEFAULT_WEBSITE}).",
            width=140,
            placeholder="…",
        )
    else:
        excerpt = textwrap.shorten(excerpt, width=140, placeholder="…")

    try:
        scripts_dir = Path(__file__).resolve().parent / "scripts"
        if str(scripts_dir) not in sys.path and (scripts_dir / "compose_post.py").is_file():
            sys.path.insert(0, str(scripts_dir))
        import compose_post  # type: ignore[import-not-found]

        return compose_post.compose_post_image(
            output_path=dst_path,
            headline=title,
            subheadline=excerpt,
            category=category,
            section=section,
            background_path=raw_bg,
            style=style,
            cta_badge=str(topic.get("cta_badge") or "").strip(),
        )
    finally:
        if tmp_hf.exists():
            try:
                tmp_hf.unlink()
            except OSError:
                pass


def _to_repo_relative_posix(path: Path, repo_root: Path) -> str:
    resolved_root = repo_root.resolve()
    resolved_path = path.resolve()
    try:
        return resolved_path.relative_to(resolved_root).as_posix()
    except ValueError:
        return path.as_posix().lstrip("./")


def prepare_topic(
    topics_path: Path,
    media_dir: Path,
    repo: str,
    ref: str,
    topic_id: str | None = None,
    repo_root: Path | None = None,
    ignore_time: bool = False,
) -> dict[str, Any]:
    """Select the next due pending topic and resolve/prepare its caption and media."""
    root = (repo_root or topics_path.resolve().parent).resolve()
    data = load_topics(topics_path)
    brand = str(data.get("brand") or DEFAULT_BRAND).strip()
    topic = find_next_pending_topic(
        data,
        topic_id=topic_id,
        ignore_time=ignore_time,
    )
    if topic is None:
        return {"has_pending": False}

    raw_id = str(topic.get("id") or "").strip()
    safe_id = _sanitize_topic_id(raw_id)
    title = str(topic.get("title") or "").strip()
    caption = resolve_caption(topic, brand)
    media_type = str(topic.get("media_type") or "IMAGE").strip().upper() or "IMAGE"

    if media_type == "REELS":
        video_url = str(topic.get("video_url") or "").strip()
        cover_url = str(topic.get("cover_url") or "").strip()
        if not video_url.startswith("https://"):
            raise ValueError(
                f"REELS topic {raw_id!r} requires an HTTPS video_url (got {video_url!r})."
            )
        return {
            "has_pending": True,
            "topic_id": raw_id,
            "media_type": "REELS",
            "title": title,
            "caption": caption,
            "image_url": "",
            "video_url": video_url,
            "cover_url": cover_url,
            "asset_rel_path": "",
            "needs_asset_push": False,
            "source": "video_url",
        }

    existing_url = str(topic.get("image_url") or "").strip()
    if existing_url.startswith("https://"):
        return {
            "has_pending": True,
            "topic_id": raw_id,
            "media_type": "IMAGE",
            "title": title,
            "caption": caption,
            "image_url": existing_url,
            "video_url": "",
            "cover_url": "",
            "asset_rel_path": "",
            "needs_asset_push": False,
            "source": "image_url",
        }

    prepared_file = find_prepared_media_file(topic, media_dir=media_dir, repo_root=root)
    generated_dst = media_dir / "generated" / f"{safe_id}.jpg"

    if prepared_file is not None:
        if is_instagram_compliant_jpeg(prepared_file):
            rel_path = _to_repo_relative_posix(prepared_file, root)
            raw_url = (
                f"https://raw.githubusercontent.com/{repo}/{ref}/{rel_path}"
                if repo and ref
                else ""
            )
            return {
                "has_pending": True,
                "topic_id": raw_id,
                "media_type": "IMAGE",
                "title": title,
                "caption": caption,
                "image_url": raw_url,
                "video_url": "",
                "cover_url": "",
                "asset_rel_path": rel_path,
                "needs_asset_push": False,
                "source": "prepared_media",
            }

        normalize_image_to_jpeg(prepared_file, generated_dst)
        rel_path = _to_repo_relative_posix(generated_dst, root)
        return {
            "has_pending": True,
            "topic_id": raw_id,
            "media_type": "IMAGE",
            "title": title,
            "caption": caption,
            "image_url": "",
            "video_url": "",
            "cover_url": "",
            "asset_rel_path": rel_path,
            "needs_asset_push": True,
            "source": "normalized_media",
        }

    generate_branded_card_jpeg(topic, brand, generated_dst)
    rel_path = _to_repo_relative_posix(generated_dst, root)
    return {
        "has_pending": True,
        "topic_id": raw_id,
        "media_type": "IMAGE",
        "title": title,
        "caption": caption,
        "image_url": "",
        "video_url": "",
        "cover_url": "",
        "asset_rel_path": rel_path,
        "needs_asset_push": True,
        "source": "generated_card",
    }


def _sync_ledger_posted(
    repo_root: Path,
    topic_id: str,
    post_id: str,
    published_at: str,
    first_comment_status: str | None = None,
    first_comment_id: str | None = None,
    *,
    media_type: str | None = None,
    release_tag: str | None = None,
    release_asset: str | None = None,
    cover_release_tag: str | None = None,
    cover_release_asset: str | None = None,
    media_cleaned: bool | None = None,
) -> None:
    """Keep .agents/state/ledger.json in sync when a topic is posted."""
    ledger_path = repo_root / ".agents" / "state" / "ledger.json"
    if not ledger_path.is_file():
        return
    try:
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        if not isinstance(ledger, dict):
            return
        posts = ledger.setdefault("posts", [])
        if not isinstance(posts, list):
            return
        extra: dict[str, Any] = {}
        if first_comment_status:
            extra["first_comment_status"] = first_comment_status
        if first_comment_id:
            extra["first_comment_id"] = str(first_comment_id)
        if media_type:
            extra["media_type"] = media_type
        if release_tag:
            extra["release_tag"] = release_tag
        if release_asset:
            extra["release_asset"] = release_asset
        if cover_release_tag:
            extra["cover_release_tag"] = cover_release_tag
        if cover_release_asset:
            extra["cover_release_asset"] = cover_release_asset
        if media_cleaned is not None:
            extra["media_cleaned"] = media_cleaned

        matched = False
        for entry in posts:
            if isinstance(entry, dict) and entry.get("id") == topic_id:
                entry["status"] = "posted"
                entry["post_id"] = str(post_id)
                entry["published_at"] = published_at
                entry.update(extra)
                matched = True
                break
        if not matched:
            record: dict[str, Any] = {
                "id": topic_id,
                "status": "posted",
                "post_id": str(post_id),
                "published_at": published_at,
            }
            record.update(extra)
            posts.append(record)
        ledger_path.write_text(
            json.dumps(ledger, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except (OSError, ValueError) as exc:
        print(f"Warning: failed to update ledger.json ({exc})", file=sys.stderr)


def mark_topic_posted(
    topics_path: Path,
    topic_id: str,
    post_id: str,
    image_url: str = "",
    caption: str = "",
    *,
    alt_text: str | None = None,
    first_comment_status: str | None = None,
    first_comment_id: str | None = None,
    media_type: str | None = None,
    video_url: str | None = None,
    cover_url: str | None = None,
    release_tag: str | None = None,
    release_asset: str | None = None,
) -> dict[str, Any]:
    """Update a topic's status to posted and persist topics.json (+ ledger.json if present)."""
    data = load_topics(topics_path)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    matched: dict[str, Any] | None = None
    sync_kwargs: dict[str, Any] = {}

    for topic in data.get("topics", []):
        if isinstance(topic, dict) and topic.get("id") == topic_id:
            effective_media_type = (
                (media_type or str(topic.get("media_type") or "IMAGE")).strip().upper()
                or "IMAGE"
            )
            topic["status"] = "posted"
            topic["post_id"] = str(post_id)
            topic["media_id"] = str(post_id)
            topic["published_at"] = timestamp
            if caption:
                topic["caption"] = caption
            if media_type or "media_type" in topic:
                topic["media_type"] = effective_media_type

            if effective_media_type == "REELS":
                effective_video_url = (
                    video_url if video_url is not None else str(topic.get("video_url") or "")
                ).strip()
                effective_cover_url = (
                    cover_url if cover_url is not None else str(topic.get("cover_url") or "")
                ).strip()
                topic["video_url"] = effective_video_url
                if effective_cover_url or "cover_url" in topic:
                    topic["cover_url"] = effective_cover_url
                if image_url:
                    topic["image_url"] = image_url
                primary_url = effective_video_url
            else:
                effective_image_url = (
                    image_url if image_url != "" else str(topic.get("image_url") or "")
                ).strip()
                topic["image_url"] = effective_image_url
                effective_cover_url = (cover_url or "").strip()
                primary_url = effective_image_url

            if alt_text:
                topic["alt_text"] = alt_text
            if first_comment_status:
                topic["first_comment_status"] = first_comment_status
            if first_comment_id:
                topic["first_comment_id"] = str(first_comment_id)

            inferred = infer_release_metadata(primary_url)
            final_release_tag = (
                (release_tag or "").strip()
                or (inferred[0] if inferred else "")
                or str(topic.get("release_tag") or "").strip()
            )
            final_release_asset = (
                (release_asset or "").strip()
                or (inferred[1] if inferred else "")
                or str(topic.get("release_asset") or "").strip()
            )
            if final_release_tag:
                topic["release_tag"] = final_release_tag
            if final_release_asset:
                topic["release_asset"] = final_release_asset

            cover_inferred = (
                infer_release_metadata(effective_cover_url) if effective_cover_url else None
            )
            cover_release_tag = ""
            cover_release_asset = str(topic.get("cover_release_asset") or "").strip()
            if cover_inferred:
                cover_release_tag, cover_release_asset = cover_inferred
                topic["cover_release_asset"] = cover_release_asset
                if cover_release_tag and cover_release_tag != final_release_tag:
                    topic["cover_release_tag"] = cover_release_tag

            has_release_asset = bool(final_release_asset or cover_release_asset)
            if has_release_asset:
                topic.setdefault("media_cleaned", False)

            sync_kwargs = {
                "media_type": effective_media_type if (media_type or "media_type" in topic) else None,
                "release_tag": final_release_tag or None,
                "release_asset": final_release_asset or None,
                "cover_release_tag": (
                    cover_release_tag
                    if (cover_release_tag and cover_release_tag != final_release_tag)
                    else None
                ),
                "cover_release_asset": cover_release_asset or None,
                "media_cleaned": topic.get("media_cleaned") if has_release_asset else None,
            }
            matched = topic
            break

    if matched is None:
        raise ValueError(f"Topic id {topic_id!r} not found in {topics_path}.")

    save_topics(topics_path, data)
    _sync_ledger_posted(
        topics_path.resolve().parent,
        topic_id=topic_id,
        post_id=str(post_id),
        published_at=timestamp,
        first_comment_status=first_comment_status,
        first_comment_id=first_comment_id,
        **sync_kwargs,
    )
    return matched


def write_github_output(output_path: Path, values: dict[str, str]) -> None:
    """Append safe single-line key=value outputs for GitHub Actions."""
    lines: list[str] = []
    for key, value in values.items():
        clean_value = str(value).replace("\r", " ").replace("\n", " ")
        lines.append(f"{key}={clean_value}\n")
    with output_path.open("a", encoding="utf-8") as fh:
        fh.writelines(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Publish an image/Reel URL + caption or the next due pending topic from "
            "topics.json to Instagram (@tksnews786) via Meta Graph API."
        )
    )
    parser.add_argument(
        "positional_image_url",
        nargs="?",
        metavar="IMAGE_URL",
        help="Optional positional HTTPS URL of the JPEG image to publish.",
    )
    parser.add_argument(
        "positional_caption",
        nargs="?",
        metavar="CAPTION",
        help="Optional positional caption text for the Instagram post.",
    )
    parser.add_argument(
        "--media-type",
        dest="media_type",
        type=str.upper,
        choices=ALLOWED_MEDIA_TYPES,
        default=None,
        help="Instagram media type: IMAGE (default) or REELS.",
    )
    parser.add_argument(
        "--image-url",
        dest="image_url",
        default=None,
        help="Publicly accessible HTTPS URL of the JPEG image to publish.",
    )
    parser.add_argument(
        "--video-url",
        dest="video_url",
        default=None,
        help="Publicly accessible HTTPS URL of the MP4/MOV video to publish as a Reel.",
    )
    parser.add_argument(
        "--cover-url",
        dest="cover_url",
        default=None,
        help="Optional public HTTPS JPEG cover URL for Reels.",
    )
    parser.add_argument(
        "--thumb-offset",
        dest="thumb_offset",
        type=int,
        default=None,
        help="Optional Reels thumbnail offset in milliseconds.",
    )
    parser.add_argument(
        "--no-share-to-feed",
        dest="no_share_to_feed",
        action="store_true",
        help="Do not share the Reel to the main Instagram feed grid.",
    )
    parser.add_argument(
        "--release-tag",
        dest="release_tag",
        default=None,
        help="Optional GitHub Release tag override recorded on posted topic.",
    )
    parser.add_argument(
        "--release-asset",
        dest="release_asset",
        default=None,
        help="Optional GitHub Release asset name override recorded on posted topic.",
    )
    parser.add_argument(
        "--caption",
        dest="caption",
        default=None,
        help="Caption text (including hashtags) for the Instagram post.",
    )
    parser.add_argument(
        "--alt-text",
        dest="alt_text",
        default=None,
        help="Optional native Instagram alt text (<= 1000 chars) for IMAGE posts.",
    )
    parser.add_argument(
        "--first-comment",
        dest="first_comment",
        default=None,
        help="Optional first comment text to post after publishing (non-fatal).",
    )
    parser.add_argument(
        "--topics-file",
        type=Path,
        default=None,
        help="Path to topics.json for automated queue publishing.",
    )
    parser.add_argument(
        "--media-dir",
        type=Path,
        default=Path("media"),
        help="Directory holding prepared media files (default: media).",
    )
    parser.add_argument(
        "--topic-id",
        default=None,
        help="Optional specific pending topic id to select from topics.json.",
    )
    parser.add_argument(
        "--ignore-schedule-time",
        action="store_true",
        help="Ignore scheduled_time_ist gating when selecting a pending topic for today.",
    )
    parser.add_argument(
        "--repo",
        default=os.getenv("GITHUB_REPOSITORY", ""),
        help="GitHub owner/repo used to construct raw image URLs.",
    )
    parser.add_argument(
        "--ref",
        default=(
            os.getenv("GITHUB_SHA")
            or os.getenv("GITHUB_REF_NAME")
            or "main"
        ),
        help="Git branch or commit SHA used in raw GitHub image URLs.",
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="Resolve/generate media and caption for the next due topic without publishing.",
    )
    parser.add_argument(
        "--github-output",
        type=Path,
        default=None,
        help="Optional path to GitHub Actions $GITHUB_OUTPUT file.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Optional path to a .env file (defaults to .env in script/cwd).",
    )
    parser.add_argument(
        "--no-wait",
        action="store_true",
        help="Skip polling container status before calling /media_publish.",
    )
    parser.add_argument(
        "--poll-timeout",
        type=float,
        default=None,
        help=(
            f"Max seconds to wait for container readiness "
            f"(default: {DEFAULT_POLL_TIMEOUT_SECONDS}s for IMAGE, "
            f"{DEFAULT_REEL_POLL_TIMEOUT_SECONDS}s for REELS)."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs without calling the Meta Graph API or modifying topics.json.",
    )
    return parser


def _resolve_poll_timeout(poll_timeout: float | None, media_type: str) -> float:
    if poll_timeout is not None:
        return poll_timeout
    return (
        DEFAULT_REEL_POLL_TIMEOUT_SECONDS
        if media_type == "REELS"
        else DEFAULT_POLL_TIMEOUT_SECONDS
    )


def _handle_topics_mode(args: argparse.Namespace) -> int:
    topics_path: Path = args.topics_file
    media_dir: Path = args.media_dir
    repo_root = topics_path.resolve().parent

    if args.prepare_only:
        summary = prepare_topic(
            topics_path=topics_path,
            media_dir=media_dir,
            repo=args.repo,
            ref=args.ref,
            topic_id=args.topic_id,
            repo_root=repo_root,
            ignore_time=args.ignore_schedule_time,
        )
        if args.github_output is not None:
            if not summary["has_pending"]:
                write_github_output(
                    args.github_output,
                    {
                        "has_pending": "false",
                        "topic_id": "",
                        "media_type": "",
                        "image_url": "",
                        "video_url": "",
                        "cover_url": "",
                        "asset_rel_path": "",
                        "needs_asset_push": "false",
                    },
                )
            else:
                write_github_output(
                    args.github_output,
                    {
                        "has_pending": "true",
                        "topic_id": summary["topic_id"],
                        "media_type": summary["media_type"],
                        "image_url": summary["image_url"],
                        "video_url": summary.get("video_url", ""),
                        "cover_url": summary.get("cover_url", ""),
                        "asset_rel_path": summary["asset_rel_path"],
                        "needs_asset_push": (
                            "true" if summary["needs_asset_push"] else "false"
                        ),
                    },
                )

        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    data = load_topics(topics_path)
    brand = str(data.get("brand") or DEFAULT_BRAND).strip()
    topic = find_next_pending_topic(
        data,
        topic_id=args.topic_id,
        ignore_time=args.ignore_schedule_time,
    )
    if topic is None:
        print("No pending topics found.")
        return 0

    selected_id = str(topic.get("id") or "").strip()
    title = str(topic.get("title") or "").strip()
    media_type = (
        (args.media_type or str(topic.get("media_type") or "IMAGE")).strip().upper()
        or "IMAGE"
    )
    if media_type not in ALLOWED_MEDIA_TYPES:
        raise ValueError(
            f"Topic {selected_id!r} has unsupported media_type {media_type!r}."
        )

    caption = (
        args.caption
        if args.caption is not None
        else resolve_caption(topic, brand)
    )
    alt_text = (
        args.alt_text
        if args.alt_text is not None
        else ("" if media_type == "REELS" else resolve_alt_text(topic, brand))
    )
    first_comment = (
        args.first_comment
        if args.first_comment is not None
        else str(topic.get("first_comment") or "").strip()
    )
    image_url = (args.image_url or str(topic.get("image_url") or "")).strip()
    video_url = (args.video_url or str(topic.get("video_url") or "")).strip()
    cover_url = (args.cover_url or str(topic.get("cover_url") or "")).strip()
    thumb_offset = (
        args.thumb_offset
        if args.thumb_offset is not None
        else topic.get("thumb_offset")
    )
    if isinstance(thumb_offset, str) and thumb_offset.strip():
        thumb_offset = int(thumb_offset)
    elif thumb_offset == "":
        thumb_offset = None
    share_to_feed = (
        False if args.no_share_to_feed else bool(topic.get("share_to_feed", True))
    )
    poll_timeout = _resolve_poll_timeout(args.poll_timeout, media_type)

    if args.dry_run:
        local_asset = ""
        if media_type == "REELS":
            if video_url.startswith("https://"):
                try:
                    video_url = validate_public_video_url(video_url, retries=1)
                except ValueError as exc:
                    print(
                        f"Dry run note: video URL not yet live or invalid ({exc})",
                        file=sys.stderr,
                    )
            if cover_url.startswith("https://"):
                try:
                    cover_url = validate_public_image_url(cover_url, retries=1)
                except ValueError as exc:
                    print(
                        f"Dry run note: cover URL not yet live or invalid ({exc})",
                        file=sys.stderr,
                    )
            payload: dict[str, Any] = {
                "dry_run": True,
                "topic_id": selected_id,
                "media_type": "REELS",
                "scheduled_date": topic.get("scheduled_date"),
                "scheduled_time_ist": topic.get("scheduled_time_ist"),
                "title": title,
                "video_url": video_url,
                "cover_url": cover_url,
                "thumb_offset": thumb_offset,
                "share_to_feed": share_to_feed,
                "caption_length": len(caption),
                "caption": caption,
                "first_comment": first_comment,
            }
        else:
            if image_url:
                if image_url.startswith("https://"):
                    try:
                        image_url = validate_public_image_url(image_url, retries=1)
                    except ValueError as exc:
                        print(
                            f"Dry run note: URL not yet live or invalid ({exc})",
                            file=sys.stderr,
                        )
            else:
                safe_id = _sanitize_topic_id(selected_id)
                generated_path = media_dir / "generated" / f"{safe_id}.jpg"
                prepared = find_prepared_media_file(
                    topic, media_dir=media_dir, repo_root=repo_root
                )
                if generated_path.is_file():
                    local_asset = _to_repo_relative_posix(generated_path, repo_root)
                elif prepared is not None:
                    local_asset = _to_repo_relative_posix(prepared, repo_root)
            payload = {
                "dry_run": True,
                "topic_id": selected_id,
                "scheduled_date": topic.get("scheduled_date"),
                "scheduled_time_ist": topic.get("scheduled_time_ist"),
                "title": title,
                "image_url": image_url,
                "local_asset": local_asset,
                "caption_length": len(caption),
                "caption": caption,
                "alt_text": alt_text,
                "first_comment": first_comment,
            }

        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    if media_type == "REELS":
        if not video_url:
            raise ValueError(
                f"REELS topic {selected_id!r} has no public --video-url ready for publishing."
            )
        result = publish_reel(
            video_url=video_url,
            caption=caption,
            cover_url=cover_url or None,
            thumb_offset=thumb_offset,
            share_to_feed=share_to_feed,
            first_comment=first_comment or None,
            env_path=args.env_file,
            wait_for_ready=not args.no_wait,
            poll_timeout=poll_timeout,
        )
        post_id = result["media_id"]
        mark_topic_posted(
            topics_path=topics_path,
            topic_id=selected_id,
            post_id=post_id,
            image_url=image_url,
            caption=caption,
            first_comment_status=result.get("first_comment_status"),
            first_comment_id=result.get("first_comment_id"),
            media_type="REELS",
            video_url=video_url,
            cover_url=cover_url or None,
            release_tag=args.release_tag,
            release_asset=args.release_asset,
        )
    else:
        if not image_url:
            raise ValueError(
                f"Topic {selected_id!r} has no public --image-url ready for publishing. "
                "Run --prepare-only and upload any generated asset first."
            )
        result = publish_image(
            image_url=image_url,
            caption=caption,
            alt_text=alt_text,
            first_comment=first_comment or None,
            env_path=args.env_file,
            wait_for_ready=not args.no_wait,
            poll_timeout=poll_timeout,
        )
        post_id = result["media_id"]
        mark_topic_posted(
            topics_path=topics_path,
            topic_id=selected_id,
            post_id=post_id,
            image_url=image_url,
            caption=caption,
            alt_text=alt_text,
            first_comment_status=result.get("first_comment_status"),
            first_comment_id=result.get("first_comment_id"),
            media_type="IMAGE",
            release_tag=args.release_tag,
            release_asset=args.release_asset,
        )

    if args.github_output is not None:
        write_github_output(
            args.github_output,
            {
                "topic_id": selected_id,
                "media_type": media_type,
                "post_id": post_id,
                "first_comment_status": str(result.get("first_comment_status") or "skipped"),
            },
        )

    print(
        f"Published topic {selected_id} ({media_type}) successfully! "
        f"creation_id={result['creation_id']} post_id={post_id} "
        f"first_comment_status={result.get('first_comment_status')}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.topics_file is not None:
            return _handle_topics_mode(args)

        media_type = (
            args.media_type
            or ("REELS" if args.video_url else "IMAGE")
        ).upper()
        caption = (
            args.caption if args.caption is not None else args.positional_caption
        )
        poll_timeout = _resolve_poll_timeout(args.poll_timeout, media_type)

        if media_type == "REELS":
            missing = []
            if not args.video_url:
                missing.append("--video-url")
            if caption is None:
                missing.append("--caption")
            if missing:
                parser.error(
                    f"the following arguments are required for REELS: {', '.join(missing)}"
                )

            if args.dry_run:
                validated_video = validate_public_video_url(args.video_url)
                validated_cover = (
                    validate_public_image_url(args.cover_url)
                    if args.cover_url
                    else ""
                )
                print(
                    f"Dry run OK: media_type=REELS video_url={validated_video} "
                    f"cover_url={validated_cover} "
                    f"share_to_feed={not args.no_share_to_feed} "
                    f"thumb_offset={args.thumb_offset} "
                    f"caption_length={len(caption)} "
                    f"has_first_comment={bool((args.first_comment or '').strip())}"
                )
                return 0

            result = publish_reel(
                video_url=args.video_url,
                caption=caption,
                cover_url=args.cover_url,
                thumb_offset=args.thumb_offset,
                share_to_feed=not args.no_share_to_feed,
                first_comment=args.first_comment,
                env_path=args.env_file,
                wait_for_ready=not args.no_wait,
                poll_timeout=poll_timeout,
            )
        else:
            image_url = (
                args.image_url
                if args.image_url is not None
                else args.positional_image_url
            )
            missing = []
            if not image_url:
                missing.append("--image-url")
            if caption is None:
                missing.append("--caption")
            if missing:
                parser.error(f"the following arguments are required: {', '.join(missing)}")

            if args.dry_run:
                validated_url = validate_public_image_url(image_url)
                print(
                    f"Dry run OK: image_url={validated_url} "
                    f"caption_length={len(caption)} "
                    f"alt_text_length={len(args.alt_text or '')} "
                    f"has_first_comment={bool((args.first_comment or '').strip())}"
                )
                return 0

            result = publish_image(
                image_url=image_url,
                caption=caption,
                alt_text=args.alt_text,
                first_comment=args.first_comment,
                env_path=args.env_file,
                wait_for_ready=not args.no_wait,
                poll_timeout=poll_timeout,
            )
    except (ValueError, InstagramAPIError, TimeoutError, requests.RequestException) as exc:
        print(f"Error publishing to Instagram: {exc}", file=sys.stderr)
        return 1

    print(
        f"Published successfully! creation_id={result['creation_id']} "
        f"media_id={result['media_id']} "
        f"first_comment_status={result.get('first_comment_status')}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
