#!/usr/bin/env python3
"""Validate and append a prepared TKS News post or Reel into topics.json and ledger.json."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any

from PIL import Image

ALLOWED_SECTIONS = (
    "india",
    "business",
    "technology",
    "sports",
    "entertainment",
    "viral",
    "special",
)
ALLOWED_MEDIA_TYPES = ("IMAGE", "REELS")
ALLOWED_VISUAL_SOURCES = ("inbox_photo", "news_cover", "ai_generated", "reel_video")
ALLOWED_STYLES = ("news_dark", "news_light", "hero")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 300 * 1024 * 1024
MP4_MOV_BOX_TYPES = (b"ftyp", b"moov", b"mdat", b"wide", b"free")
EXPECTED_WIDTH = 1080
EXPECTED_HEIGHT = 1350
MAX_CAPTION_LENGTH = 2200
MAX_ALT_TEXT_LENGTH = 1000
MAX_HASHTAGS = 30
DEFAULT_RELEASE_TAG = "media-staging"
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
RELEASE_DOWNLOAD_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/releases/download/"
    r"([^/?#\s]+)/([A-Za-z0-9._-]+)$"
)
RELEASE_IMAGE_URL_RE = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/releases/download/"
    r"[^/?#\s]+/[A-Za-z0-9._-]+\.jpg$",
    re.IGNORECASE,
)
HTTPS_VIDEO_URL_RE = re.compile(r"^https://[^\s?#]+\.(?:mp4|mov)$", re.IGNORECASE)
HTTPS_JPG_URL_RE = re.compile(r"^https://[^\s?#]+\.jpg$", re.IGNORECASE)


def _load_release_media() -> Any:
    scripts_dir = Path(__file__).resolve().parent
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import release_media  # type: ignore[import-not-found]

    return release_media


def _parse_release_url(url: str) -> tuple[str, str] | None:
    match = RELEASE_DOWNLOAD_URL_RE.fullmatch((url or "").strip())
    if not match:
        return None
    return match.group(2), match.group(3)


def _validate_image(image_path: Path) -> None:
    if not image_path.is_file():
        raise ValueError(f"Post image not found: {image_path}")
    if image_path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(f"Post image exceeds 8 MB limit: {image_path}")
    with Image.open(image_path) as im:
        if im.format != "JPEG":
            raise ValueError(f"Post image must be JPEG (got {im.format}): {image_path}")
        if im.mode != "RGB":
            raise ValueError(f"Post image must be RGB mode (got {im.mode}): {image_path}")
        if im.size != (EXPECTED_WIDTH, EXPECTED_HEIGHT):
            raise ValueError(
                f"Post image must be {EXPECTED_WIDTH}x{EXPECTED_HEIGHT} (4:5 portrait), "
                f"got {im.width}x{im.height}: {image_path}"
            )
        exif = im.getexif()
        if exif and exif.get(274, 1) != 1:
            raise ValueError(f"Post image has non-1 EXIF orientation: {image_path}")


def _validate_cover_image(cover_path: Path) -> None:
    if not cover_path.is_file():
        raise ValueError(f"Cover image not found: {cover_path}")
    if cover_path.suffix.lower() not in (".jpg", ".jpeg"):
        raise ValueError(f"Cover image must be a .jpg file: {cover_path}")
    size = cover_path.stat().st_size
    if size <= 0:
        raise ValueError(f"Cover image is empty: {cover_path}")
    if size > MAX_IMAGE_BYTES:
        raise ValueError(f"Cover image exceeds 8 MB limit: {cover_path}")
    with Image.open(cover_path) as im:
        if im.format != "JPEG":
            raise ValueError(f"Cover image must be JPEG (got {im.format}): {cover_path}")
        if im.mode != "RGB":
            raise ValueError(f"Cover image must be RGB mode (got {im.mode}): {cover_path}")
        exif = im.getexif()
        if exif and exif.get(274, 1) != 1:
            raise ValueError(f"Cover image has non-1 EXIF orientation: {cover_path}")


def _validate_video_file(video_path: Path) -> None:
    if not video_path.is_file():
        raise ValueError(f"Video file not found: {video_path}")
    ext = video_path.suffix.lower()
    if ext not in (".mp4", ".mov"):
        raise ValueError(f"Video file must be .mp4 or .mov (got {ext!r}): {video_path}")
    size = video_path.stat().st_size
    if size <= 0:
        raise ValueError(f"Video file is empty: {video_path}")
    if size > MAX_VIDEO_BYTES:
        raise ValueError(f"Video file exceeds 300 MB limit ({size} bytes): {video_path}")
    with video_path.open("rb") as fh:
        header = fh.read(16)
    if len(header) < 8 or header[4:8] not in MP4_MOV_BOX_TYPES:
        raise ValueError(
            f"Video file does not have a valid MP4/MOV header signature: {video_path}"
        )


def _to_repo_rel_posix(path: Path, repo_root: Path) -> str:
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix().lstrip("./")


def queue_post(
    *,
    post_id: str,
    scheduled_date: str,
    scheduled_time_ist: str,
    section: str,
    title: str,
    category: str,
    caption: str,
    first_comment: str,
    visual_source: str,
    alt_text: str = "",
    image_path: str = "",
    image_url: str = "",
    media_type: str = "IMAGE",
    video_url: str = "",
    video_path: str = "",
    cover_url: str = "",
    cover_path: str = "",
    thumb_offset: int | None = None,
    share_to_feed: bool = True,
    upload_release: bool = False,
    repo: str | None = None,
    release_tag: str = DEFAULT_RELEASE_TAG,
    remove_local: bool = False,
    style: str = "news_dark",
    story_slug: str = "",
    story_url: str = "",
    source_ref: str = "",
    topics_file: Path = Path("topics.json"),
    ledger_file: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    root = (repo_root or topics_file.resolve().parent).resolve()
    effective_ledger = (
        ledger_file
        if ledger_file is not None
        else (root / ".agents" / "state" / "ledger.json")
    )

    if not re.fullmatch(r"[A-Za-z0-9._-]+", post_id):
        raise ValueError(f"Invalid post id {post_id!r}; use letters, digits, ., _, - only.")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", scheduled_date):
        raise ValueError(f"Invalid --date {scheduled_date!r}; expected YYYY-MM-DD.")
    datetime.strptime(scheduled_date, "%Y-%m-%d")
    if not TIME_RE.fullmatch(scheduled_time_ist.strip()):
        raise ValueError(f"Invalid --time-ist {scheduled_time_ist!r}; expected HH:MM (00:00..23:59).")
    clean_time = scheduled_time_ist.strip()

    clean_media_type = (media_type or "IMAGE").strip().upper()
    if clean_media_type not in ALLOWED_MEDIA_TYPES:
        raise ValueError(
            f"Invalid media_type {media_type!r}; expected one of {ALLOWED_MEDIA_TYPES}."
        )
    clean_section = section.strip().lower()
    if clean_section not in ALLOWED_SECTIONS:
        raise ValueError(f"Invalid section {section!r}; expected one of {ALLOWED_SECTIONS}.")
    if visual_source not in ALLOWED_VISUAL_SOURCES:
        raise ValueError(
            f"Invalid visual source {visual_source!r}; expected one of {ALLOWED_VISUAL_SOURCES}."
        )
    if style not in ALLOWED_STYLES:
        raise ValueError(f"Invalid style {style!r}; expected one of {ALLOWED_STYLES}.")

    cleaned_title = title.strip()
    cleaned_category = category.strip() or clean_section.upper()
    cleaned_caption = caption.strip()
    cleaned_alt = alt_text.strip()
    cleaned_comment = first_comment.strip()
    clean_slug = story_slug.strip().lower()
    clean_url = story_url.strip()
    clean_img_path = image_path.strip()
    clean_img_url = image_url.strip()
    clean_vid_url = video_url.strip()
    clean_vid_path = video_path.strip()
    clean_cov_url = cover_url.strip()
    clean_cov_path = cover_path.strip()
    clean_release_tag = (release_tag or DEFAULT_RELEASE_TAG).strip() or DEFAULT_RELEASE_TAG

    if not cleaned_title:
        raise ValueError("Title cannot be empty.")
    if not cleaned_caption or len(cleaned_caption) > MAX_CAPTION_LENGTH:
        raise ValueError(f"Caption must be 1..{MAX_CAPTION_LENGTH} characters.")
    if len(re.findall(r"(?<!\w)#[A-Za-z0-9_]+", cleaned_caption)) > MAX_HASHTAGS:
        raise ValueError(f"Caption exceeds {MAX_HASHTAGS} hashtags limit.")
    if len(cleaned_comment) > MAX_CAPTION_LENGTH:
        raise ValueError(f"first_comment exceeds {MAX_CAPTION_LENGTH} characters.")
    if len(cleaned_alt) > MAX_ALT_TEXT_LENGTH:
        raise ValueError(f"alt_text exceeds {MAX_ALT_TEXT_LENGTH} characters.")

    if thumb_offset is not None and int(thumb_offset) < 0:
        raise ValueError(f"thumb_offset must be >= 0 (got {thumb_offset}).")

    # Validate duplicate ID / slot / slug before uploading any release assets.
    topics_data = json.loads(topics_file.read_text(encoding="utf-8"))
    topics_list = topics_data.setdefault("topics", [])
    for existing in topics_list:
        if not isinstance(existing, dict):
            continue
        if existing.get("id") == post_id:
            raise ValueError(f"Duplicate topic id {post_id!r} already exists in {topics_file}.")
        if (
            str(existing.get("scheduled_date") or "").strip() == scheduled_date
            and str(existing.get("scheduled_time_ist") or "").strip() == clean_time
        ):
            raise ValueError(
                f"Duplicate slot {scheduled_date} {clean_time} IST already exists in {topics_file}."
            )
        if clean_slug and str(existing.get("story_slug") or "").strip().lower() == clean_slug:
            raise ValueError(
                f"Story slug {clean_slug!r} is already queued/posted in {topics_file}."
            )

    if effective_ledger.is_file():
        ledger = json.loads(effective_ledger.read_text(encoding="utf-8"))
    else:
        ledger = {
            "version": 1,
            "posts": [],
            "used_inbox_files": [],
            "covered_story_slugs": [],
        }

    existing_covered = {
        str(x).strip().lower()
        for x in ledger.get("covered_story_slugs", [])
        if str(x).strip()
    }
    if clean_slug and clean_slug in existing_covered:
        raise ValueError(f"Story slug {clean_slug!r} is already recorded in {effective_ledger}.")

    # Media validation & optional GitHub Release upload
    rel_img = ""
    final_img_url = ""
    final_vid_url = ""
    final_cov_url = ""
    recorded_release_tag = ""
    recorded_release_asset = ""
    recorded_cover_tag = ""
    recorded_cover_asset = ""
    local_files_to_remove: list[Path] = []

    if clean_media_type == "IMAGE":
        if not cleaned_alt:
            raise ValueError(f"alt_text must be 1..{MAX_ALT_TEXT_LENGTH} characters for IMAGE posts.")
        if clean_vid_url or clean_vid_path:
            raise ValueError("IMAGE posts must not specify video_url or video_path.")
        if clean_img_path and clean_img_url:
            raise ValueError("Specify either image_path or image_url for IMAGE posts, not both.")
        if not clean_img_path and not clean_img_url:
            raise ValueError("IMAGE posts require either image_path or a Release image_url.")

        if clean_img_path:
            raw_img = Path(clean_img_path)
            abs_img = raw_img if raw_img.is_absolute() else root / raw_img
            if upload_release:
                _validate_image(abs_img)
                release_media = _load_release_media()
                uploaded = release_media.upload_asset(
                    abs_img,
                    repo=repo,
                    tag=clean_release_tag,
                    asset_name=f"{post_id}.jpg",
                    cwd=root,
                )
                final_img_url = uploaded["url"]
                recorded_release_tag = uploaded["tag"]
                recorded_release_asset = uploaded["asset"]
                rel_img = ""
                if remove_local:
                    local_files_to_remove.append(abs_img)
            else:
                rel_img = _to_repo_rel_posix(abs_img, root)
                if not re.fullmatch(r"media/posts/[A-Za-z0-9._-]+\.jpg", rel_img):
                    raise ValueError(
                        f"image_path must be under media/posts/*.jpg (got {rel_img!r})."
                    )
                _validate_image(abs_img)
        else:
            if not RELEASE_IMAGE_URL_RE.fullmatch(clean_img_url):
                raise ValueError(
                    "image_url for IMAGE posts must be a GitHub Release .jpg URL "
                    f"(got {clean_img_url!r})."
                )
            final_img_url = clean_img_url
            parsed = _parse_release_url(final_img_url)
            if parsed:
                recorded_release_tag, recorded_release_asset = parsed
    else:
        # REELS
        if clean_img_path:
            raise ValueError("REELS posts must not specify a local image_path.")
        if clean_vid_path and clean_vid_url:
            raise ValueError("Specify either video_path (with --upload-release) or video_url, not both.")
        if clean_cov_path and clean_cov_url:
            raise ValueError("Specify either cover_path (with --upload-release) or cover_url, not both.")
        if clean_vid_path and not upload_release:
            raise ValueError(
                "Local video binaries (.mp4/.mov) must never be committed to Git. "
                "Pass --upload-release to upload to media-staging or provide --video-url."
            )
        if clean_cov_path and not upload_release:
            raise ValueError(
                "Passing --cover-path requires --upload-release (or pass a public --cover-url)."
            )

        if clean_vid_path:
            raw_vid = Path(clean_vid_path)
            abs_vid = raw_vid if raw_vid.is_absolute() else root / raw_vid
            _validate_video_file(abs_vid)
            release_media = _load_release_media()
            uploaded_vid = release_media.upload_asset(
                abs_vid,
                repo=repo,
                tag=clean_release_tag,
                asset_name=f"{post_id}{abs_vid.suffix.lower()}",
                cwd=root,
            )
            final_vid_url = uploaded_vid["url"]
            recorded_release_tag = uploaded_vid["tag"]
            recorded_release_asset = uploaded_vid["asset"]
            if remove_local:
                local_files_to_remove.append(abs_vid)
        else:
            final_vid_url = clean_vid_url

        if not final_vid_url or not HTTPS_VIDEO_URL_RE.fullmatch(final_vid_url):
            raise ValueError(
                "REELS posts require an HTTPS .mp4 or .mov video_url "
                f"(got {final_vid_url!r})."
            )
        if not recorded_release_asset:
            parsed_vid = _parse_release_url(final_vid_url)
            if parsed_vid:
                recorded_release_tag, recorded_release_asset = parsed_vid

        if clean_cov_path:
            raw_cov = Path(clean_cov_path)
            abs_cov = raw_cov if raw_cov.is_absolute() else root / raw_cov
            _validate_cover_image(abs_cov)
            release_media = _load_release_media()
            uploaded_cov = release_media.upload_asset(
                abs_cov,
                repo=repo,
                tag=clean_release_tag,
                asset_name=f"{post_id}-cover.jpg",
                cwd=root,
            )
            final_cov_url = uploaded_cov["url"]
            recorded_cover_tag = uploaded_cov["tag"]
            recorded_cover_asset = uploaded_cov["asset"]
            if remove_local:
                local_files_to_remove.append(abs_cov)
        elif clean_cov_url:
            if not HTTPS_JPG_URL_RE.fullmatch(clean_cov_url):
                raise ValueError(
                    f"cover_url must be an HTTPS .jpg URL (got {clean_cov_url!r})."
                )
            final_cov_url = clean_cov_url
            parsed_cov = _parse_release_url(final_cov_url)
            if parsed_cov:
                recorded_cover_tag, recorded_cover_asset = parsed_cov

    created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    topic_record: dict[str, Any] = {
        "id": post_id,
        "scheduled_date": scheduled_date,
        "scheduled_time_ist": clean_time,
        "section": clean_section,
        "style": style,
        "title": cleaned_title,
        "category": cleaned_category,
        "story_slug": clean_slug,
        "story_url": clean_url,
        "caption": cleaned_caption,
        "alt_text": cleaned_alt,
        "first_comment": cleaned_comment,
        "image_path": rel_img,
        "image_url": final_img_url,
        "visual_source": visual_source,
        "source_ref": source_ref.strip(),
        "status": "pending",
        "created_at": created_at,
        "published_at": None,
        "media_id": None,
        "post_id": None,
    }
    if clean_media_type == "REELS":
        topic_record["media_type"] = "REELS"
        topic_record["video_url"] = final_vid_url
        topic_record["cover_url"] = final_cov_url
        topic_record["share_to_feed"] = bool(share_to_feed)
        if thumb_offset is not None:
            topic_record["thumb_offset"] = int(thumb_offset)
        topic_record["media_cleaned"] = False
    if recorded_release_tag:
        topic_record["release_tag"] = recorded_release_tag
    if recorded_release_asset:
        topic_record["release_asset"] = recorded_release_asset
        topic_record["media_cleaned"] = False
    if recorded_cover_asset:
        topic_record["cover_release_asset"] = recorded_cover_asset
        if recorded_cover_tag and recorded_cover_tag != recorded_release_tag:
            topic_record["cover_release_tag"] = recorded_cover_tag

    topics_list.append(topic_record)
    topics_file.write_text(
        json.dumps(topics_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    ledger_entry: dict[str, Any] = {
        "id": post_id,
        "scheduled_date": scheduled_date,
        "scheduled_time_ist": clean_time,
        "section": clean_section,
        "style": style,
        "title": cleaned_title,
        "story_slug": clean_slug,
        "visual_source": visual_source,
        "source_ref": source_ref.strip(),
        "status": "pending",
        "created_at": created_at,
        "post_id": None,
        "published_at": None,
    }
    if clean_media_type == "REELS":
        ledger_entry["media_type"] = "REELS"
        ledger_entry["video_url"] = final_vid_url
        ledger_entry["cover_url"] = final_cov_url
    if recorded_release_tag:
        ledger_entry["release_tag"] = recorded_release_tag
    if recorded_release_asset:
        ledger_entry["release_asset"] = recorded_release_asset
        ledger_entry["media_cleaned"] = False
    if recorded_cover_asset:
        ledger_entry["cover_release_asset"] = recorded_cover_asset
        if recorded_cover_tag and recorded_cover_tag != recorded_release_tag:
            ledger_entry["cover_release_tag"] = recorded_cover_tag

    ledger.setdefault("posts", []).append(ledger_entry)

    ref_clean = source_ref.strip()
    if ref_clean and visual_source == "inbox_photo":
        name = Path(ref_clean).name
        if name not in ledger.setdefault("used_inbox_files", []):
            ledger["used_inbox_files"].append(name)
    if clean_slug and clean_slug not in ledger.setdefault("covered_story_slugs", []):
        ledger["covered_story_slugs"].append(clean_slug)

    effective_ledger.parent.mkdir(parents=True, exist_ok=True)
    effective_ledger.write_text(
        json.dumps(ledger, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    for local_file in local_files_to_remove:
        if local_file.is_file():
            local_file.unlink()

    return topic_record


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Queue a composed TKS News Instagram post or Reel into topics.json and ledger.json."
    )
    parser.add_argument("--id", dest="post_id", required=True)
    parser.add_argument("--date", dest="scheduled_date", required=True, help="YYYY-MM-DD (IST).")
    parser.add_argument("--time-ist", dest="scheduled_time_ist", required=True, help="HH:MM (IST).")
    parser.add_argument("--media-type", type=str.upper, default="IMAGE", choices=ALLOWED_MEDIA_TYPES)
    parser.add_argument("--section", required=True, choices=ALLOWED_SECTIONS)
    parser.add_argument("--style", default="news_dark", choices=ALLOWED_STYLES)
    parser.add_argument("--title", required=True)
    parser.add_argument("--category", default="")
    parser.add_argument("--story-slug", default="")
    parser.add_argument("--story-url", default="")
    parser.add_argument("--caption", required=True)
    parser.add_argument("--alt-text", default="", help="Required for IMAGE posts; optional for REELS.")
    parser.add_argument("--first-comment", default="")
    parser.add_argument("--image-path", default="", help="Local 1080x1350 JPEG under media/posts/*.jpg.")
    parser.add_argument("--image-url", default="", help="GitHub Release .jpg URL for pre-staged IMAGE posts.")
    parser.add_argument("--video-url", default="", help="HTTPS .mp4/.mov URL for REELS posts.")
    parser.add_argument("--video-path", default="", help="Local .mp4/.mov to upload with --upload-release.")
    parser.add_argument("--cover-url", default="", help="Optional HTTPS .jpg cover URL for REELS.")
    parser.add_argument("--cover-path", default="", help="Optional local .jpg cover to upload with --upload-release.")
    parser.add_argument("--thumb-offset", type=int, default=None, help="Optional Reels thumbnail offset (ms).")
    parser.add_argument("--no-share-to-feed", action="store_true", help="Do not share Reel to main feed grid.")
    parser.add_argument("--upload-release", action="store_true", help="Upload local media to media-staging Release.")
    parser.add_argument("--remove-local", action="store_true", help="Delete local file after Release upload.")
    parser.add_argument("--repo", default=None, help="GitHub OWNER/REPO override for Release uploads.")
    parser.add_argument("--release-tag", default=DEFAULT_RELEASE_TAG, help="GitHub Release tag (default: media-staging).")
    parser.add_argument("--visual-source", required=True, choices=ALLOWED_VISUAL_SOURCES)
    parser.add_argument("--source-ref", default="")
    parser.add_argument("--topics-file", type=Path, default=Path("topics.json"))
    parser.add_argument("--ledger-file", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        record = queue_post(
            post_id=args.post_id,
            scheduled_date=args.scheduled_date,
            scheduled_time_ist=args.scheduled_time_ist,
            media_type=args.media_type,
            section=args.section,
            style=args.style,
            title=args.title,
            category=args.category,
            story_slug=args.story_slug,
            story_url=args.story_url,
            caption=args.caption,
            alt_text=args.alt_text,
            first_comment=args.first_comment,
            image_path=args.image_path,
            image_url=args.image_url,
            video_url=args.video_url,
            video_path=args.video_path,
            cover_url=args.cover_url,
            cover_path=args.cover_path,
            thumb_offset=args.thumb_offset,
            share_to_feed=not args.no_share_to_feed,
            upload_release=args.upload_release,
            remove_local=args.remove_local,
            repo=args.repo,
            release_tag=args.release_tag,
            visual_source=args.visual_source,
            source_ref=args.source_ref,
            topics_file=args.topics_file,
            ledger_file=args.ledger_file,
        )
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Error queuing post: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": "queued",
                "id": record["id"],
                "media_type": record.get("media_type", "IMAGE"),
                "scheduled_date": record["scheduled_date"],
                "scheduled_time_ist": record["scheduled_time_ist"],
                "image_path": record["image_path"],
                "image_url": record["image_url"],
                "video_url": record.get("video_url", ""),
                "cover_url": record.get("cover_url", ""),
                "release_asset": record.get("release_asset", ""),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
