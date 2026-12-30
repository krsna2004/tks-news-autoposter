#!/usr/bin/env python3
"""Deterministic guard validating topics.json and bot/* PRs for TKS News (@tksnews786)."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from PIL import Image

ALLOWED_SECTIONS = {
    "india",
    "business",
    "technology",
    "sports",
    "entertainment",
    "viral",
    "special",
}
ALLOWED_BOT_PATHS = {"topics.json", ".agents/state/ledger.json"}
ALLOWED_MEDIA_TYPES = {"IMAGE", "REELS"}
POST_IMAGE_RE = re.compile(r"^media/posts/[A-Za-z0-9._-]+\.jpg$")
FORBIDDEN_VIDEO_RE = re.compile(r"\.(?:mp4|mov)$", re.IGNORECASE)
RELEASE_IMAGE_URL_RE = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/releases/download/"
    r"[^/?#\s]+/[A-Za-z0-9._-]+\.jpg$",
    re.IGNORECASE,
)
HTTPS_VIDEO_URL_RE = re.compile(r"^https://[^\s?#]+\.(?:mp4|mov)$", re.IGNORECASE)
HTTPS_JPG_URL_RE = re.compile(r"^https://[^\s?#]+\.jpg$", re.IGNORECASE)
TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
GARBLED_PHONES = ("9607340112",)
PLACEHOLDER_TOKENS = ("<IMAGE_URL>", "<PUBLIC_IMAGE_URL>", "<CAPTION>")
PLACEHOLDER_WORD_RE = re.compile(r"\b(?:TODO|TBD)\b")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
EXPECTED_SIZE = (1080, 1350)
MAX_CAPTION_LENGTH = 2200
MAX_ALT_TEXT_LENGTH = 1000
MAX_HASHTAGS = 30
MAX_NEW_TOPICS_PER_PR = 4


def has_bare_kisan_store(text: str) -> bool:
    """Return True if text mentions 'Kisan Store' without 'The ' (ignoring hashtags, domains, handles)."""
    cleaned = re.sub(r"(?<!\w)#[A-Za-z0-9_]+", " ", text)
    cleaned = re.sub(r"(?i)https?://\S+", " ", cleaned)
    cleaned = re.sub(r"(?i)(?:news\.)?thekisanstore\.in\S*", " ", cleaned)
    cleaned = re.sub(r"(?i)@thekisanstore\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\bthe\s+kisan\s+store\b", " ", cleaned)
    return bool(re.search(r"(?i)\bkisan\s+store\b", cleaned))


def validate_image_4x5(image_path: Path) -> list[str]:
    errors: list[str] = []
    if not image_path.is_file():
        return [f"Image file missing: {image_path}"]
    if image_path.stat().st_size > MAX_IMAGE_BYTES:
        errors.append(
            f"Image exceeds 8 MB limit ({image_path.stat().st_size} bytes): {image_path}"
        )
    try:
        with Image.open(image_path) as im:
            if im.format != "JPEG":
                errors.append(f"Image must be JPEG (got {im.format}): {image_path}")
            if im.mode != "RGB":
                errors.append(f"Image must be RGB mode (got {im.mode}): {image_path}")
            if im.size != EXPECTED_SIZE:
                errors.append(
                    f"Image must be {EXPECTED_SIZE[0]}x{EXPECTED_SIZE[1]} (4:5 portrait), "
                    f"got {im.width}x{im.height}: {image_path}"
                )
            exif = im.getexif()
            if exif and exif.get(274, 1) != 1:
                errors.append(f"Image must have EXIF orientation 1: {image_path}")
    except OSError as exc:
        errors.append(f"Cannot read image {image_path}: {exc}")
    return errors


def validate_no_tracked_videos(repo_root: Path) -> list[str]:
    """Fail if any .mp4 or .mov binary is tracked in Git."""
    proc = _git("ls-files", cwd=repo_root)
    if proc.returncode != 0:
        return []
    errors: list[str] = []
    for line in proc.stdout.splitlines():
        rel = line.strip()
        if rel and FORBIDDEN_VIDEO_RE.search(rel):
            errors.append(
                f"Video binary must not be tracked in Git: '{rel}' "
                "(upload .mp4/.mov files to GitHub Release media-staging instead)."
            )
    return errors


def validate_topic_fields(
    topic: dict[str, Any],
    repo_root: Path,
    *,
    require_full_schema: bool = True,
) -> list[str]:
    errors: list[str] = []
    tid = str(topic.get("id") or "").strip()
    if not tid:
        errors.append("Topic is missing 'id'.")
        return errors

    raw_media_type = str(topic.get("media_type") or "IMAGE").strip().upper() or "IMAGE"
    if raw_media_type not in ALLOWED_MEDIA_TYPES:
        errors.append(
            f"Topic {tid}: invalid media_type '{raw_media_type}' "
            f"(allowed: {sorted(ALLOWED_MEDIA_TYPES)})."
        )

    img_rel = str(topic.get("image_path") or "").strip()
    img_url = str(topic.get("image_url") or "").strip()
    video_url = str(topic.get("video_url") or "").strip()
    cover_url = str(topic.get("cover_url") or "").strip()

    if require_full_schema:
        required = (
            "scheduled_date",
            "scheduled_time_ist",
            "section",
            "title",
            "caption",
            "first_comment",
            "status",
        )
        for field in required:
            if not str(topic.get(field) or "").strip():
                errors.append(f"Topic {tid}: missing required field '{field}'.")

        sched = str(topic.get("scheduled_date") or "").strip()
        if sched:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", sched):
                errors.append(
                    f"Topic {tid}: invalid scheduled_date '{sched}' (expected YYYY-MM-DD)."
                )
            else:
                try:
                    datetime.strptime(sched, "%Y-%m-%d")
                except ValueError:
                    errors.append(f"Topic {tid}: invalid calendar date '{sched}'.")

        sched_time = str(topic.get("scheduled_time_ist") or "").strip()
        if sched_time and not TIME_RE.fullmatch(sched_time):
            errors.append(
                f"Topic {tid}: invalid scheduled_time_ist '{sched_time}' (expected HH:MM)."
            )

        section = str(topic.get("section") or "").strip().lower()
        if section and section not in ALLOWED_SECTIONS:
            errors.append(
                f"Topic {tid}: invalid section '{section}' (allowed: {sorted(ALLOWED_SECTIONS)})."
            )

        if topic.get("status") != "pending":
            errors.append(
                f"Topic {tid}: new topic status must be 'pending' (got {topic.get('status')!r})."
            )

        if raw_media_type == "IMAGE":
            if not str(topic.get("alt_text") or "").strip():
                errors.append(f"Topic {tid}: missing required field 'alt_text'.")
            if video_url:
                errors.append(f"Topic {tid}: IMAGE topic must not set 'video_url'.")
            if img_rel and img_url:
                errors.append(
                    f"Topic {tid}: IMAGE topic must set either 'image_path' or Release 'image_url', not both."
                )
            elif img_rel:
                if not POST_IMAGE_RE.fullmatch(img_rel):
                    errors.append(
                        f"Topic {tid}: image_path '{img_rel}' must match media/posts/<id>.jpg."
                    )
                else:
                    errors.extend(validate_image_4x5(repo_root / img_rel))
            elif img_url:
                if not RELEASE_IMAGE_URL_RE.fullmatch(img_url):
                    errors.append(
                        f"Topic {tid}: image_url '{img_url}' must be a GitHub Release .jpg URL."
                    )
            else:
                errors.append(
                    f"Topic {tid}: IMAGE topic requires either 'image_path' or Release 'image_url'."
                )
        elif raw_media_type == "REELS":
            if img_rel:
                errors.append(f"Topic {tid}: REELS topic must have empty 'image_path'.")
            if not video_url or not HTTPS_VIDEO_URL_RE.fullmatch(video_url):
                errors.append(
                    f"Topic {tid}: REELS topic requires an HTTPS .mp4/.mov 'video_url' (got '{video_url}')."
                )
            if cover_url and not HTTPS_JPG_URL_RE.fullmatch(cover_url):
                errors.append(
                    f"Topic {tid}: REELS cover_url '{cover_url}' must be an HTTPS .jpg URL."
                )
    else:
        if raw_media_type == "REELS":
            if img_rel:
                errors.append(f"Topic {tid}: REELS topic must have empty 'image_path'.")
            status = str(topic.get("status") or "").strip().lower()
            if status == "pending" or video_url:
                if not HTTPS_VIDEO_URL_RE.fullmatch(video_url):
                    errors.append(
                        f"Topic {tid}: REELS topic requires an HTTPS .mp4/.mov 'video_url' (got '{video_url}')."
                    )
            if cover_url and not HTTPS_JPG_URL_RE.fullmatch(cover_url):
                errors.append(
                    f"Topic {tid}: REELS cover_url '{cover_url}' must be an HTTPS .jpg URL."
                )

    caption = str(topic.get("caption") or "")
    alt_text = str(topic.get("alt_text") or "")
    first_comment = str(topic.get("first_comment") or "")
    title = str(topic.get("title") or "")

    if len(caption) > MAX_CAPTION_LENGTH:
        errors.append(
            f"Topic {tid}: caption exceeds {MAX_CAPTION_LENGTH} chars ({len(caption)})."
        )
    hashtag_count = len(re.findall(r"(?<!\w)#[A-Za-z0-9_]+", caption))
    if hashtag_count > MAX_HASHTAGS:
        errors.append(
            f"Topic {tid}: caption has {hashtag_count} hashtags (max {MAX_HASHTAGS})."
        )
    if len(alt_text) > MAX_ALT_TEXT_LENGTH:
        errors.append(
            f"Topic {tid}: alt_text exceeds {MAX_ALT_TEXT_LENGTH} chars ({len(alt_text)})."
        )
    if len(first_comment) > MAX_CAPTION_LENGTH:
        errors.append(
            f"Topic {tid}: first_comment exceeds {MAX_CAPTION_LENGTH} chars ({len(first_comment)})."
        )

    for field_name, value in (
        ("title", title),
        ("caption", caption),
        ("alt_text", alt_text),
        ("first_comment", first_comment),
    ):
        if not value:
            continue
        if has_bare_kisan_store(value):
            errors.append(
                f"Topic {tid}: {field_name} contains bare 'Kisan Store' — always write 'The Kisan Store'."
            )
        for bad_phone in GARBLED_PHONES:
            if bad_phone in value:
                errors.append(
                    f"Topic {tid}: {field_name} contains garbled phone number '{bad_phone}'."
                )
        for token in PLACEHOLDER_TOKENS:
            if token in value:
                errors.append(
                    f"Topic {tid}: {field_name} contains placeholder token '{token}'."
                )
        if PLACEHOLDER_WORD_RE.search(value):
            errors.append(
                f"Topic {tid}: {field_name} contains TODO/TBD placeholder."
            )

    return errors


def _git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )


def validate_topics_file(topics_path: Path, repo_root: Path) -> list[str]:
    errors: list[str] = []
    errors.extend(validate_no_tracked_videos(repo_root))
    if not topics_path.is_file():
        return errors + [f"topics file missing: {topics_path}"]
    try:
        data = json.loads(topics_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return errors + [f"Invalid JSON in {topics_path}: {exc}"]
    if not isinstance(data, dict) or not isinstance(data.get("topics"), list):
        return errors + [f"{topics_path} must be a JSON object with a 'topics' list."]

    seen_ids: set[str] = set()
    seen_slots: set[tuple[str, str]] = set()
    for idx, topic in enumerate(data["topics"]):
        if not isinstance(topic, dict):
            errors.append(f"topics[{idx}] must be an object.")
            continue
        tid = str(topic.get("id") or "").strip()
        if not tid:
            errors.append(f"topics[{idx}] is missing 'id'.")
            continue
        if tid in seen_ids:
            errors.append(f"Duplicate topic id '{tid}' in {topics_path}.")
        seen_ids.add(tid)

        sched_date = str(topic.get("scheduled_date") or "").strip()
        sched_time = str(topic.get("scheduled_time_ist") or "").strip()
        if sched_date and sched_time:
            slot = (sched_date, sched_time)
            if slot in seen_slots:
                errors.append(f"Duplicate scheduled slot {sched_date} {sched_time} IST in {topics_path}.")
            seen_slots.add(slot)

        errors.extend(validate_topic_fields(topic, repo_root, require_full_schema=False))
    return errors


def validate_bot_diff(base_ref: str, head_ref: str, branch: str, repo_root: Path) -> list[str]:
    errors: list[str] = []
    if not branch.startswith("bot/"):
        errors.append(f"Expected bot/* branch, got '{branch}'.")

    errors.extend(validate_no_tracked_videos(repo_root))

    deleted = _git("diff", "--name-only", "--diff-filter=D", f"{base_ref}...{head_ref}", cwd=repo_root)
    if deleted.returncode != 0:
        return errors + [f"git diff failed: {deleted.stderr.strip()}"]
    deleted_files = [line.strip() for line in deleted.stdout.splitlines() if line.strip()]
    if deleted_files:
        errors.append(f"bot/* PR must not delete files: {deleted_files}")

    changed = _git("diff", "--name-only", f"{base_ref}...{head_ref}", cwd=repo_root)
    if changed.returncode != 0:
        return errors + [f"git diff failed: {changed.stderr.strip()}"]
    changed_files = [line.strip() for line in changed.stdout.splitlines() if line.strip()]
    if not changed_files:
        errors.append("bot/* PR contains no changed files.")
        return errors

    for rel in changed_files:
        if FORBIDDEN_VIDEO_RE.search(rel):
            errors.append(
                f"Video binary file forbidden in Git / bot/* PR: '{rel}' "
                "(upload .mp4/.mov files to GitHub Release media-staging instead)."
            )
        if rel not in ALLOWED_BOT_PATHS and not POST_IMAGE_RE.fullmatch(rel):
            errors.append(
                f"Disallowed file changed in bot/* PR: '{rel}' "
                "(only topics.json, .agents/state/ledger.json, media/posts/<id>.jpg allowed)."
            )

    base_topics_proc = _git("show", f"{base_ref}:topics.json", cwd=repo_root)
    head_topics_proc = _git("show", f"{head_ref}:topics.json", cwd=repo_root)
    if base_topics_proc.returncode != 0:
        return errors + [
            f"Could not read base topics.json from {base_ref}: {base_topics_proc.stderr.strip()}"
        ]
    if head_topics_proc.returncode != 0:
        return errors + [
            f"Could not read head topics.json from {head_ref}: {head_topics_proc.stderr.strip()}"
        ]

    try:
        base_data = json.loads(base_topics_proc.stdout)
        head_data = json.loads(head_topics_proc.stdout)
    except ValueError as exc:
        return errors + [f"Invalid topics.json JSON: {exc}"]

    if not isinstance(head_data, dict) or not isinstance(head_data.get("topics"), list):
        return errors + ["head topics.json must contain a 'topics' list."]

    base_topics = [t for t in base_data.get("topics", []) if isinstance(t, dict)]
    head_topics = [t for t in head_data.get("topics", []) if isinstance(t, dict)]

    base_by_id = {str(t.get("id")): t for t in base_topics}
    base_slugs = {
        str(t.get("story_slug") or "").strip().lower()
        for t in base_topics
        if str(t.get("story_slug") or "").strip()
    }
    head_by_id: dict[str, dict[str, Any]] = {}
    seen_slots: set[tuple[str, str]] = set()
    for t in head_topics:
        tid = str(t.get("id") or "")
        if tid in head_by_id:
            errors.append(f"Duplicate topic id '{tid}' in head topics.json.")
        head_by_id[tid] = t
        sd = str(t.get("scheduled_date") or "").strip()
        st = str(t.get("scheduled_time_ist") or "").strip()
        if sd and st:
            slot = (sd, st)
            if slot in seen_slots:
                errors.append(f"Duplicate scheduled slot {sd} {st} IST in head topics.json.")
            seen_slots.add(slot)

    for tid, base_topic in base_by_id.items():
        if tid not in head_by_id:
            errors.append(f"Existing topic '{tid}' was removed in bot/* PR.")
        elif head_by_id[tid] != base_topic:
            errors.append(f"Existing topic '{tid}' was modified in bot/* PR.")

    new_topics = [t for t in head_topics if str(t.get("id") or "") not in base_by_id]
    if len(new_topics) > MAX_NEW_TOPICS_PER_PR:
        errors.append(
            f"bot/* PR may add at most {MAX_NEW_TOPICS_PER_PR} new topics (found {len(new_topics)})."
        )
    if not new_topics:
        errors.append("bot/* PR did not add any new topic to topics.json.")

    new_slugs: set[str] = set()
    for topic in new_topics:
        tid = str(topic.get("id") or "")
        slug = str(topic.get("story_slug") or "").strip().lower()
        if slug:
            if slug in base_slugs or slug in new_slugs:
                errors.append(f"Topic {tid}: duplicate story_slug '{slug}'.")
            new_slugs.add(slug)
        errors.extend(validate_topic_fields(topic, repo_root, require_full_schema=True))

    return errors


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate topics.json and bot/* PR changes.")
    parser.add_argument("--base", default=None, help="Base git ref (e.g. origin/main).")
    parser.add_argument("--head", default="HEAD", help="Head git ref (default: HEAD).")
    parser.add_argument("--branch", default="", help="PR head branch name.")
    parser.add_argument("--topics-only", action="store_true", help="Validate topics.json schema only.")
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = args.repo_root.resolve()

    if args.topics_only or not args.base:
        errors = validate_topics_file(root / "topics.json", root)
    else:
        errors = validate_bot_diff(args.base, args.head, args.branch, root)

    if errors:
        print("bot_guard FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("bot_guard OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
