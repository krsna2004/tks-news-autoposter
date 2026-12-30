#!/usr/bin/env python3
"""Plan up to 4 daily Instagram posts for TKS News (@tksnews786).

Inspects:
  - topics.json (idempotency & remaining IST slots for today)
  - .agents/state/ledger.json (used inbox files & covered story slugs)
  - media/inbox/ (priority owner-uploaded photos)
  - news.thekisanstore.in live RSS feeds (/en/feed.xml & /feed.xml) + story og:image
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import html
import json
from pathlib import Path
import re
import sys
from typing import Any
import xml.etree.ElementTree as ET

import requests

IST_TIMEZONE = timezone(timedelta(hours=5, minutes=30))
DEFAULT_SLOTS_IST = ("09:00", "13:00", "17:00", "20:30")
ALLOWED_SECTIONS = (
    "india",
    "business",
    "technology",
    "sports",
    "entertainment",
    "viral",
    "special",
)
SUPPORTED_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
TKS_EN_FEED_URL = "https://news.thekisanstore.in/en/feed.xml"
TKS_HI_FEED_URL = "https://news.thekisanstore.in/feed.xml"
HTTP_TIMEOUT_SECONDS = 15
USER_AGENT = "tks-news-autoposter/1.0 (+https://news.thekisanstore.in/)"

SECTION_MAP: dict[str, str] = {
    "india": "india",
    "desh": "india",
    "देश": "india",
    "business": "business",
    "karobar": "business",
    "कारोबार": "business",
    "technology": "technology",
    "tech": "technology",
    "टेक्नोलॉजी": "technology",
    "sports": "sports",
    "khel": "sports",
    "खेल": "sports",
    "entertainment": "entertainment",
    "manoranjan": "entertainment",
    "मनोरंजन": "entertainment",
    "viral": "viral",
    "वायरल": "viral",
    "special": "special",
}

STORY_SLUG_RE = re.compile(r"/(?:en/)?news/([^/?#]+)/?")
OG_IMAGE_PATTERNS = (
    re.compile(
        r'<meta\b[^>]*\bproperty=["\']og:image["\'][^>]*\bcontent=["\']([^"\']+)["\'][^>]*>',
        re.IGNORECASE,
    ),
    re.compile(
        r'<meta\b[^>]*\bcontent=["\']([^"\']+)["\'][^>]*\bproperty=["\']og:image["\'][^>]*>',
        re.IGNORECASE,
    ),
)


def _load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return dict(default)
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else dict(default)


def extract_story_slug(url: str) -> str:
    """Extract canonical story slug from a news.thekisanstore.in article URL."""
    match = STORY_SLUG_RE.search(url or "")
    return match.group(1).strip().lower() if match else ""


def normalize_section(category: str) -> str:
    """Map English or Hindi RSS category names to canonical section slugs."""
    cleaned = str(category or "").strip().lower()
    if cleaned in SECTION_MAP:
        return SECTION_MAP[cleaned]
    for key, slug in SECTION_MAP.items():
        if key in cleaned:
            return slug
    return "india"


def _sanitize_short_slug(value: str, max_len: int = 38) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or "story"


def parse_rss_feed(xml_text: str) -> list[dict[str, Any]]:
    """Parse an RSS 2.0 XML feed from news.thekisanstore.in."""
    root = ET.fromstring(xml_text)
    items: list[dict[str, Any]] = []
    for node in root.findall("./channel/item"):
        title = html.unescape((node.findtext("title") or "").strip())
        link = (node.findtext("link") or "").strip()
        category = html.unescape((node.findtext("category") or "").strip())
        description = html.unescape((node.findtext("description") or "").strip())
        pub_raw = (node.findtext("pubDate") or "").strip()
        slug = extract_story_slug(link)
        if not slug or not link:
            continue

        pub_utc_iso = ""
        pub_date_ist = ""
        pub_ts = 0.0
        if pub_raw:
            try:
                dt = parsedate_to_datetime(pub_raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                pub_utc_iso = dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                pub_date_ist = dt.astimezone(IST_TIMEZONE).strftime("%Y-%m-%d")
                pub_ts = dt.timestamp()
            except (TypeError, ValueError):
                pass

        items.append(
            {
                "slug": slug,
                "title": title,
                "link": link,
                "category": category,
                "section": normalize_section(category),
                "description": description,
                "pub_date_raw": pub_raw,
                "pub_utc": pub_utc_iso,
                "pub_date_ist": pub_date_ist,
                "pub_ts": pub_ts,
            }
        )
    return items


def extract_og_image(html_text: str) -> str | None:
    """Return og:image HTTPS URL from story HTML, ignoring generic share.png fallback."""
    for pattern in OG_IMAGE_PATTERNS:
        match = pattern.search(html_text or "")
        if match:
            url = html.unescape(match.group(1)).strip()
            if not url.startswith("https://"):
                return None
            if url.lower().split("?", 1)[0].endswith("/share.png"):
                return None
            return url
    return None


def _http_get_text(url: str, timeout: int = HTTP_TIMEOUT_SECONDS) -> str | None:
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
        )
        if not resp.ok:
            return None
        resp.encoding = resp.encoding or "utf-8"
        return resp.text
    except requests.RequestException:
        return None


def merge_bilingual_stories(
    en_items: list[dict[str, Any]],
    hi_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge English and Hindi RSS items by slug, ordered freshest first."""
    by_slug: dict[str, dict[str, Any]] = {}

    for item in en_items:
        slug = item["slug"]
        by_slug[slug] = {
            "slug": slug,
            "section": item["section"],
            "category_en": item["category"] or item["section"].title(),
            "title_en": item["title"],
            "summary_en": item["description"],
            "url_en": item["link"],
            "category_hi": "",
            "title_hi": "",
            "summary_hi": "",
            "url_hi": "",
            "pub_utc": item["pub_utc"],
            "pub_date_ist": item["pub_date_ist"],
            "pub_ts": item["pub_ts"],
            "cover_image_url": None,
        }

    for item in hi_items:
        slug = item["slug"]
        entry = by_slug.get(slug)
        if entry is None:
            by_slug[slug] = {
                "slug": slug,
                "section": item["section"],
                "category_en": item["section"].title(),
                "title_en": "",
                "summary_en": "",
                "url_en": "",
                "category_hi": item["category"],
                "title_hi": item["title"],
                "summary_hi": item["description"],
                "url_hi": item["link"],
                "pub_utc": item["pub_utc"],
                "pub_date_ist": item["pub_date_ist"],
                "pub_ts": item["pub_ts"],
                "cover_image_url": None,
            }
        else:
            entry["category_hi"] = item["category"]
            entry["title_hi"] = item["title"]
            entry["summary_hi"] = item["description"]
            entry["url_hi"] = item["link"]
            if not entry["pub_date_ist"] and item["pub_date_ist"]:
                entry["pub_date_ist"] = item["pub_date_ist"]
                entry["pub_utc"] = item["pub_utc"]
                entry["pub_ts"] = item["pub_ts"]

    stories = list(by_slug.values())
    stories.sort(key=lambda s: s["pub_ts"], reverse=True)
    return stories


def fetch_live_stories(
    covered_slugs: set[str],
    max_candidates: int = 12,
) -> list[dict[str, Any]]:
    """Fetch uncovered bilingual stories from news.thekisanstore.in + cover og:image."""
    en_xml = _http_get_text(TKS_EN_FEED_URL)
    hi_xml = _http_get_text(TKS_HI_FEED_URL)
    if not en_xml and not hi_xml:
        return []

    en_items: list[dict[str, Any]] = []
    hi_items: list[dict[str, Any]] = []
    if en_xml:
        try:
            en_items = parse_rss_feed(en_xml)
        except ET.ParseError:
            en_items = []
    if hi_xml:
        try:
            hi_items = parse_rss_feed(hi_xml)
        except ET.ParseError:
            hi_items = []

    merged = merge_bilingual_stories(en_items, hi_items)
    uncovered = [s for s in merged if s["slug"] not in covered_slugs][:max_candidates]

    for story in uncovered:
        page_url = story.get("url_en") or story.get("url_hi")
        if not page_url:
            continue
        html_text = _http_get_text(page_url)
        if html_text:
            story["cover_image_url"] = extract_og_image(html_text)
    return uncovered


def find_unprocessed_inbox_files(inbox_dir: Path, used_files: set[str]) -> list[str]:
    if not inbox_dir.is_dir():
        return []
    found: list[str] = []
    for entry in sorted(inbox_dir.iterdir()):
        if not entry.is_file() or entry.name.startswith("."):
            continue
        if entry.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        if entry.name not in used_files:
            found.append(entry.name)
    return found


def select_stories_for_slots(
    candidates: list[dict[str, Any]],
    count: int,
    today_ist: str,
) -> list[dict[str, Any]]:
    """Choose up to ``count`` stories favoring today's IST date and distinct sections."""
    if count <= 0 or not candidates:
        return []

    today_stories = [s for s in candidates if s.get("pub_date_ist") == today_ist]
    older_stories = [s for s in candidates if s.get("pub_date_ist") != today_ist]
    ordered_pool = today_stories + older_stories

    selected: list[dict[str, Any]] = []
    used_sections: set[str] = set()
    used_slugs: set[str] = set()

    # Pass 1: maximize distinct sections among today's stories, then older backfill.
    for pool in (today_stories, older_stories):
        for story in pool:
            if len(selected) >= count:
                return selected
            sec = str(story.get("section") or "india")
            if story["slug"] not in used_slugs and sec not in used_sections:
                selected.append(story)
                used_sections.add(sec)
                used_slugs.add(story["slug"])

    # Pass 2: fill remaining slots with freshest unused stories.
    for story in ordered_pool:
        if len(selected) >= count:
            return selected
        if story["slug"] not in used_slugs:
            selected.append(story)
            used_slugs.add(story["slug"])

    return selected


def build_plan(
    *,
    topics_path: Path,
    ledger_path: Path,
    inbox_dir: Path,
    today_ist: str | None = None,
    max_posts: int = 4,
    fetch_remote: bool = True,
) -> dict[str, Any]:
    ist_date = today_ist or datetime.now(IST_TIMEZONE).strftime("%Y-%m-%d")
    slot_cap = max(1, min(len(DEFAULT_SLOTS_IST), int(max_posts)))
    all_slots = list(DEFAULT_SLOTS_IST[:slot_cap])

    topics_data = _load_json(
        topics_path,
        {"brand": "TKS News", "handle": "@tksnews786", "website": "news.thekisanstore.in", "topics": []},
    )
    ledger = _load_json(
        ledger_path,
        {
            "version": 1,
            "posts": [],
            "used_inbox_files": [],
            "covered_story_slugs": [],
        },
    )

    topics = [t for t in topics_data.get("topics", []) if isinstance(t, dict)]
    today_topics = [
        t for t in topics if str(t.get("scheduled_date") or "").strip() == ist_date
    ]
    occupied_times = {
        str(t.get("scheduled_time_ist") or "").strip()
        for t in today_topics
        if str(t.get("scheduled_time_ist") or "").strip()
    }
    legacy_unslotted = sum(
        1 for t in today_topics if not str(t.get("scheduled_time_ist") or "").strip()
    )

    remaining_slots = [t for t in all_slots if t not in occupied_times]
    if legacy_unslotted > 0:
        remaining_slots = remaining_slots[legacy_unslotted:]

    if not remaining_slots:
        return {
            "status": "ALREADY_QUEUED",
            "date": ist_date,
            "existing_count": len(today_topics),
            "existing_ids": [t.get("id") for t in today_topics],
        }

    covered_slugs = {str(x).strip().lower() for x in ledger.get("covered_story_slugs", []) if str(x).strip()}
    for topic in topics:
        slug = str(topic.get("story_slug") or "").strip().lower()
        if not slug:
            slug = extract_story_slug(str(topic.get("story_url") or ""))
        if slug:
            covered_slugs.add(slug)

    used_inbox = {str(x) for x in ledger.get("used_inbox_files", [])}
    inbox_files = find_unprocessed_inbox_files(inbox_dir, used_inbox)

    story_candidates: list[dict[str, Any]] = []
    if fetch_remote:
        need_stories = max(0, len(remaining_slots) - len(inbox_files))
        if need_stories > 0:
            story_candidates = fetch_live_stories(covered_slugs)

    chosen_inbox = inbox_files[: len(remaining_slots)]
    chosen_stories = select_stories_for_slots(
        story_candidates,
        count=len(remaining_slots) - len(chosen_inbox),
        today_ist=ist_date,
    )

    if not chosen_inbox and not chosen_stories:
        return {
            "status": "NO_NEW_STORIES",
            "date": ist_date,
            "remaining_slots": remaining_slots,
            "covered_count": len(covered_slugs),
        }

    planned_slots: list[dict[str, Any]] = []
    inbox_idx = 0
    story_idx = 0

    for slot_time in remaining_slots:
        slot_number = DEFAULT_SLOTS_IST.index(slot_time) + 1
        if inbox_idx < len(chosen_inbox):
            fname = chosen_inbox[inbox_idx]
            inbox_idx += 1
            short = _sanitize_short_slug(Path(fname).stem)
            planned_slots.append(
                {
                    "slot_number": slot_number,
                    "scheduled_date": ist_date,
                    "scheduled_time_ist": slot_time,
                    "suggested_id": f"{ist_date}-s{slot_number}-{short}",
                    "visual_source": "inbox_photo",
                    "style": "hero",
                    "section": "special",
                    "category": "SPECIAL UPDATE",
                    "inbox_file": f"media/inbox/{fname}",
                    "story": None,
                }
            )
        elif story_idx < len(chosen_stories):
            story = chosen_stories[story_idx]
            story_idx += 1
            short = _sanitize_short_slug(story["slug"])
            has_cover = bool(story.get("cover_image_url"))
            visual_source = "news_cover" if has_cover else "ai_generated"
            if has_cover:
                style = "news_dark" if slot_number in (1, 3) else "news_light"
            else:
                style = "hero"
            planned_slots.append(
                {
                    "slot_number": slot_number,
                    "scheduled_date": ist_date,
                    "scheduled_time_ist": slot_time,
                    "suggested_id": f"{ist_date}-s{slot_number}-{short}",
                    "visual_source": visual_source,
                    "style": style,
                    "section": story["section"],
                    "category": (story.get("category_en") or story["section"]).upper(),
                    "inbox_file": None,
                    "story": story,
                }
            )

    return {
        "status": "PLAN_READY",
        "date": ist_date,
        "slots": planned_slots,
        "brand_rules": {
            "name": "TKS News",
            "parent_brand": "The Kisan Store",
            "handle": "@tksnews786",
            "website": "news.thekisanstore.in",
            "format": "1080x1350 (4:5 portrait RGB JPEG)",
            "language": "Short English/Hinglish image headline + Hinglish caption + English alt_text",
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Plan up to 4 daily Instagram slots for TKS News (@tksnews786)."
    )
    parser.add_argument("--topics-file", type=Path, default=Path("topics.json"))
    parser.add_argument("--ledger-file", type=Path, default=Path(".agents/state/ledger.json"))
    parser.add_argument("--inbox-dir", type=Path, default=Path("media/inbox"))
    parser.add_argument("--date", default=None, help="Override IST date (YYYY-MM-DD).")
    parser.add_argument("--max-posts", type=int, default=4, help="Max daily slots (1-4).")
    parser.add_argument(
        "--no-remote",
        action="store_true",
        help="Skip live RSS & og:image lookups from news.thekisanstore.in.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    plan = build_plan(
        topics_path=args.topics_file,
        ledger_path=args.ledger_file,
        inbox_dir=args.inbox_dir,
        today_ist=args.date,
        max_posts=args.max_posts,
        fetch_remote=not args.no_remote,
    )
    print(json.dumps(plan, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
