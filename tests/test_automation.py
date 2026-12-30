from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bot_guard  # noqa: E402
import compose_post  # noqa: E402
import plan_next_posts  # noqa: E402
import publish_ig  # noqa: E402
import queue_post  # noqa: E402


def _mock_resp(
    status_code: int = 200,
    json_data: dict | None = None,
    headers: dict | None = None,
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.headers = headers or {}
    resp.reason = "OK" if resp.ok else "Bad Request"
    resp.text = json.dumps(json_data) if json_data is not None else ""
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    resp.close.return_value = None
    return resp


SAMPLE_EN_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>TKS News</title>
<item><title>India wins series</title><link>https://news.thekisanstore.in/en/news/india-wins-series/</link><pubDate>Wed, 30 Dec 2026 00:34:57 GMT</pubDate><category>Sports</category><description>India clinched the series 2-1.</description></item>
<item><title>RBI updates rules</title><link>https://news.thekisanstore.in/en/news/rbi-updates-rules/</link><pubDate>Wed, 30 Dec 2026 00:34:42 GMT</pubDate><category>Business</category><description>New cyber safety directions issued.</description></item>
<item><title>DRDO rocket test</title><link>https://news.thekisanstore.in/en/news/drdo-rocket-test/</link><pubDate>Wed, 30 Dec 2026 00:34:47 GMT</pubDate><category>India</category><description>Pinaka tested at max range.</description></item>
<item><title>Meerut student AIR 169</title><link>https://news.thekisanstore.in/en/news/meerut-student-air-169/</link><pubDate>Wed, 30 Dec 2026 00:34:52 GMT</pubDate><category>Viral</category><description>Prince Verma cycled 34 km daily.</description></item>
<item><title>Old business story</title><link>https://news.thekisanstore.in/en/news/old-business-story/</link><pubDate>Mon, 28 Dec 2026 10:00:00 GMT</pubDate><category>Business</category><description>Older report.</description></item>
</channel></rss>"""

SAMPLE_HI_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>TKS News</title>
<item><title>भारत ने सीरीज जीती</title><link>https://news.thekisanstore.in/news/india-wins-series/</link><pubDate>Wed, 30 Dec 2026 00:34:57 GMT</pubDate><category>खेल</category><description>भारत ने 2-1 से सीरीज जीती।</description></item>
<item><title>आरबीआई ने नियम बदले</title><link>https://news.thekisanstore.in/news/rbi-updates-rules/</link><pubDate>Wed, 30 Dec 2026 00:34:42 GMT</pubDate><category>कारोबार</category><description>साइबर सुरक्षा नियम अपडेट।</description></item>
</channel></rss>"""


class TestPublishExtensions(unittest.TestCase):
    def test_alt_text_sent_and_capped_at_1000(self) -> None:
        long_alt = "A" * 1200
        create_resp = _mock_resp(200, json_data={"id": "c_1"})
        with patch("publish_ig.requests.post", return_value=create_resp) as mock_post:
            publish_ig.create_media_container(
                ig_user_id="123",
                access_token="EAAGtoken",
                image_url="https://example.com/a.jpg",
                caption="Hello",
                alt_text=long_alt,
            )
        sent_data = mock_post.call_args.kwargs["data"]
        self.assertIn("alt_text", sent_data)
        self.assertEqual(len(sent_data["alt_text"]), 1000)

    def test_first_comment_success_and_non_fatal_permission_error(self) -> None:
        head_ok = _mock_resp(200, headers={"Content-Type": "image/jpeg", "Content-Length": "1000"})
        create_ok = _mock_resp(200, json_data={"id": "c_1"})
        status_ok = _mock_resp(200, json_data={"status_code": "FINISHED"})
        pub_ok = _mock_resp(200, json_data={"id": "m_1"})
        comment_ok = _mock_resp(200, json_data={"id": "cmt_1"})

        with patch.dict(os.environ, {"IG_USER_ID": "1", "IG_ACCESS_TOKEN": "EAAGt"}, clear=True), \
                patch("publish_ig.requests.head", return_value=head_ok), \
                patch("publish_ig.requests.get", return_value=status_ok), \
                patch("publish_ig.requests.post", side_effect=[create_ok, pub_ok, comment_ok]):
            res = publish_ig.publish_image(
                "https://example.com/a.jpg",
                "Cap",
                alt_text="Alt",
                first_comment="Story link",
            )
        self.assertEqual(res["media_id"], "m_1")
        self.assertEqual(res["first_comment_status"], "posted")
        self.assertEqual(res["first_comment_id"], "cmt_1")

        perm_err = _mock_resp(
            403,
            json_data={"error": {"message": "Permissions error", "type": "OAuthException", "code": 200}},
        )
        with patch.dict(os.environ, {"IG_USER_ID": "1", "IG_ACCESS_TOKEN": "EAAGt"}, clear=True), \
                patch("publish_ig.requests.head", return_value=head_ok), \
                patch("publish_ig.requests.get", return_value=status_ok), \
                patch("publish_ig.requests.post", side_effect=[create_ok, pub_ok, perm_err]):
            res2 = publish_ig.publish_image(
                "https://example.com/a.jpg",
                "Cap",
                first_comment="Story link",
            )
        self.assertEqual(res2["media_id"], "m_1")
        self.assertEqual(res2["first_comment_status"], "failed")
        self.assertIsNone(res2["first_comment_id"])

    def test_ledger_sync_on_mark_posted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger_path = root / ".agents" / "state" / "ledger.json"
            ledger_path.parent.mkdir(parents=True)
            ledger_path.write_text(
                json.dumps({"version": 1, "posts": [{"id": "slot1", "status": "pending"}]}),
                encoding="utf-8",
            )
            topics_path = root / "topics.json"
            publish_ig.save_topics(
                topics_path,
                {"brand": "TKS News", "topics": [{"id": "slot1", "status": "pending"}]},
            )
            publish_ig.mark_topic_posted(
                topics_path,
                "slot1",
                "999888",
                "https://example.com/slot1.jpg",
                "Cap",
                alt_text="Alt desc",
                first_comment_status="posted",
                first_comment_id="777",
            )
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            self.assertEqual(ledger["posts"][0]["status"], "posted")
            self.assertEqual(ledger["posts"][0]["post_id"], "999888")
            self.assertEqual(ledger["posts"][0]["first_comment_id"], "777")


class TestComposePlanQueueGuard(unittest.TestCase):
    def test_compose_all_styles_and_section_colors_with_16x9_and_exif(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cover_16x9 = tmp_dir / "cover16x9.jpg"
            Image.new("RGB", (1600, 900), (28, 70, 120)).save(cover_16x9, "JPEG")

            rotated = tmp_dir / "rotated.jpg"
            im = Image.new("RGB", (1600, 1000), (40, 110, 55))
            exif = im.getexif()
            exif[274] = 6
            im.save(rotated, "JPEG", exif=exif)

            sections = list(compose_post.SECTION_COLORS.keys())
            for idx, section in enumerate(sections):
                style = "news_dark" if idx % 3 == 0 else ("news_light" if idx % 3 == 1 else "hero")
                bg = rotated if style == "hero" else cover_16x9
                out = tmp_dir / f"{section}_{style}.jpg"
                compose_post.compose_post_image(
                    out,
                    "RBI Updates Digital Banking Directions to Curb Cyber Fraud in India",
                    subheadline="Banks asked to strengthen monitoring, alerts and faster response protocols across online channels.",
                    category=section.upper(),
                    section=section,
                    background_path=bg,
                    style=style,
                    cta_badge="TOP STORY • 30 DEC",
                )
                self.assertEqual(bot_guard.validate_image_4x5(out), [])

    def test_plan_next_posts_rss_merge_og_image_diversity_and_partial_slots(self) -> None:
        en_items = plan_next_posts.parse_rss_feed(SAMPLE_EN_RSS)
        hi_items = plan_next_posts.parse_rss_feed(SAMPLE_HI_RSS)
        merged = plan_next_posts.merge_bilingual_stories(en_items, hi_items)
        self.assertEqual(len(merged), 5)
        by_slug = {s["slug"]: s for s in merged}
        self.assertEqual(by_slug["india-wins-series"]["title_hi"], "भारत ने सीरीज जीती")
        self.assertEqual(by_slug["india-wins-series"]["section"], "sports")
        self.assertEqual(by_slug["rbi-updates-rules"]["category_hi"], "कारोबार")

        self.assertEqual(
            plan_next_posts.extract_og_image(
                '<meta property="og:image" content="https://news.thekisanstore.in/media/abc/1600.jpg">'
            ),
            "https://news.thekisanstore.in/media/abc/1600.jpg",
        )
        self.assertEqual(
            plan_next_posts.extract_og_image(
                '<meta content="https://news.thekisanstore.in/media/xyz/1600.jpg" property="og:image" />'
            ),
            "https://news.thekisanstore.in/media/xyz/1600.jpg",
        )
        self.assertIsNone(
            plan_next_posts.extract_og_image(
                '<meta property="og:image" content="https://news.thekisanstore.in/static/share.png">'
            )
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox = root / "media" / "inbox"
            inbox.mkdir(parents=True)
            (inbox / "breaking-pic.jpg").write_bytes(b"fake")
            topics_path = root / "topics.json"
            ledger_path = root / ".agents" / "state" / "ledger.json"
            ledger_path.parent.mkdir(parents=True)

            # Slot 1 already filled -> 3 remaining slots (13:00, 17:00, 20:30).
            topics_path.write_text(
                json.dumps(
                    {
                        "brand": "TKS News",
                        "topics": [
                            {
                                "id": "2026-12-30-s1-done",
                                "scheduled_date": "2026-12-30",
                                "scheduled_time_ist": "09:00",
                                "story_slug": "rbi-updates-rules",
                                "status": "posted",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            ledger_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "posts": [],
                        "used_inbox_files": [],
                        "covered_story_slugs": [],
                    }
                ),
                encoding="utf-8",
            )

            mock_stories = [
                {
                    **s,
                    "cover_image_url": (
                        f"https://news.thekisanstore.in/media/{s['slug']}/1600.jpg"
                        if s["slug"] != "drdo-rocket-test"
                        else None
                    ),
                }
                for s in merged
                if s["slug"] != "rbi-updates-rules"
            ]
            with patch("plan_next_posts.fetch_live_stories", return_value=mock_stories):
                plan = plan_next_posts.build_plan(
                    topics_path=topics_path,
                    ledger_path=ledger_path,
                    inbox_dir=inbox,
                    today_ist="2026-12-30",
                    max_posts=4,
                    fetch_remote=True,
                )

            self.assertEqual(plan["status"], "PLAN_READY")
            self.assertEqual(len(plan["slots"]), 3)
            self.assertEqual([s["scheduled_time_ist"] for s in plan["slots"]], ["13:00", "17:00", "20:30"])
            # First remaining slot picks inbox photo first.
            self.assertEqual(plan["slots"][0]["visual_source"], "inbox_photo")
            self.assertEqual(plan["slots"][0]["style"], "hero")
            # Next 2 slots pick today's distinct sections before older backfill.
            chosen_sections = [s["section"] for s in plan["slots"][1:]]
            self.assertEqual(len(set(chosen_sections)), 2)
            # Slot without cover falls back to ai_generated + hero; with cover uses news_dark/news_light.
            for slot in plan["slots"][1:]:
                if slot["story"]["cover_image_url"]:
                    self.assertEqual(slot["visual_source"], "news_cover")
                    self.assertIn(slot["style"], ("news_dark", "news_light"))
                else:
                    self.assertEqual(slot["visual_source"], "ai_generated")
                    self.assertEqual(slot["style"], "hero")

            # All 4 slots filled -> ALREADY_QUEUED.
            full_topics = [
                {"id": f"s{i}", "scheduled_date": "2026-12-30", "scheduled_time_ist": t, "status": "pending"}
                for i, t in enumerate(plan_next_posts.DEFAULT_SLOTS_IST, start=1)
            ]
            topics_path.write_text(json.dumps({"brand": "TKS News", "topics": full_topics}), encoding="utf-8")
            dup = plan_next_posts.build_plan(
                topics_path=topics_path,
                ledger_path=ledger_path,
                inbox_dir=inbox,
                today_ist="2026-12-30",
                max_posts=4,
                fetch_remote=False,
            )
            self.assertEqual(dup["status"], "ALREADY_QUEUED")

    def test_queue_post_and_bot_guard_four_post_and_negative_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)

            (root / "media" / "posts").mkdir(parents=True)
            (root / ".agents" / "state").mkdir(parents=True)
            topics_path = root / "topics.json"
            ledger_path = root / ".agents" / "state" / "ledger.json"
            topics_path.write_text(
                json.dumps({"brand": "TKS News", "handle": "@tksnews786", "topics": []}),
                encoding="utf-8",
            )
            ledger_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "posts": [],
                        "used_inbox_files": [],
                        "covered_story_slugs": [],
                    }
                ),
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

            # Valid 4-post bot PR
            subprocess.run(["git", "checkout", "-b", "bot/tks-2026-12-30"], cwd=root, check=True, capture_output=True)
            slots = [
                ("09:00", "sports", "news_dark", "story-1"),
                ("13:00", "business", "news_light", "story-2"),
                ("17:00", "india", "news_dark", "story-3"),
                ("20:30", "viral", "news_light", "story-4"),
            ]
            for idx, (slot_time, section, style, slug) in enumerate(slots, start=1):
                pid = f"2026-12-30-s{idx}-{slug}"
                post_img = root / "media" / "posts" / f"{pid}.jpg"
                compose_post.compose_post_image(
                    post_img,
                    f"Verified {section.title()} Headline {idx}",
                    section=section,
                    category=section.upper(),
                    style=style,
                )
                queue_post.queue_post(
                    post_id=pid,
                    scheduled_date="2026-12-30",
                    scheduled_time_ist=slot_time,
                    section=section,
                    style=style,
                    title=f"Verified {section.title()} Headline {idx}",
                    category=section.upper(),
                    story_slug=slug,
                    story_url=f"https://news.thekisanstore.in/en/news/{slug}/",
                    caption="Verified news from TKS News by The Kisan Store! #TKSNews #IndiaNews",
                    alt_text="Branded graphic from TKS News featuring a verified news update.",
                    first_comment=f"Read full story: https://news.thekisanstore.in/en/news/{slug}/ Follow @tksnews786",
                    image_path=f"media/posts/{pid}.jpg",
                    visual_source="news_cover",
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo_root=root,
                )

            # Duplicate slot & duplicate slug rejected by queue_post
            with self.assertRaises(ValueError):
                queue_post.queue_post(
                    post_id="dup-slot",
                    scheduled_date="2026-12-30",
                    scheduled_time_ist="09:00",
                    section="india",
                    title="Dup",
                    category="INDIA",
                    caption="Valid #TKSNews",
                    alt_text="Alt",
                    first_comment="Link",
                    image_path="media/posts/2026-12-30-s1-story-1.jpg",
                    visual_source="news_cover",
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo_root=root,
                )
            with self.assertRaises(ValueError):
                queue_post.queue_post(
                    post_id="dup-slug",
                    scheduled_date="2026-12-31",
                    scheduled_time_ist="09:00",
                    section="india",
                    title="Dup",
                    category="INDIA",
                    story_slug="story-1",
                    caption="Valid #TKSNews",
                    alt_text="Alt",
                    first_comment="Link",
                    image_path="media/posts/2026-12-30-s1-story-1.jpg",
                    visual_source="news_cover",
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo_root=root,
                )

            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "queue 4 posts"], cwd=root, check=True, capture_output=True)
            self.assertEqual(bot_guard.validate_bot_diff("main", "HEAD", "bot/tks-2026-12-30", root), [])

            # 5th post in same PR fails bot_guard
            extra_img = root / "media" / "posts" / "2026-12-31-s1-extra.jpg"
            compose_post.compose_post_image(extra_img, "Fifth Story", section="india")
            queue_post.queue_post(
                post_id="2026-12-31-s1-extra",
                scheduled_date="2026-12-31",
                scheduled_time_ist="09:00",
                section="india",
                title="Fifth Story",
                category="INDIA",
                story_slug="story-5",
                caption="Too many #TKSNews",
                alt_text="Alt",
                first_comment="Link",
                image_path="media/posts/2026-12-31-s1-extra.jpg",
                visual_source="news_cover",
                topics_file=topics_path,
                ledger_file=ledger_path,
                repo_root=root,
            )
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "add 5th"], cwd=root, check=True, capture_output=True)
            errs_5 = bot_guard.validate_bot_diff("main", "HEAD", "bot/tks-2026-12-30", root)
            self.assertTrue(any("at most 4" in e for e in errs_5))

            # Brand & guardrail negative checks
            self.assertTrue(bot_guard.has_bare_kisan_store("By Kisan Store today"))
            self.assertFalse(
                bot_guard.has_bare_kisan_store(
                    "By The Kisan Store #TheKisanStore news.thekisanstore.in @tksnews786"
                )
            )
            bad_topic = {
                "id": "bad",
                "scheduled_date": "2026-12-30",
                "scheduled_time_ist": "25:99",
                "section": "invalid_section",
                "title": "Kisan Store TODO",
                "caption": "Call 9607340112 <IMAGE_URL>",
                "alt_text": "x" * 1005,
                "first_comment": "ok",
                "image_path": "media/posts/missing.jpg",
                "status": "pending",
            }
            joined = "\n".join(bot_guard.validate_topic_fields(bad_topic, root, require_full_schema=True))
            self.assertIn("invalid section", joined)
            self.assertIn("invalid scheduled_time_ist", joined)
            self.assertIn("bare 'Kisan Store'", joined)
            self.assertIn("9607340112", joined)
            self.assertIn("TODO", joined)
            self.assertIn("1000", joined)
            self.assertIn("missing", joined)

            # Disallowed file edit fails bot_guard
            (root / "evil.txt").write_text("nope", encoding="utf-8")
            subprocess.run(["git", "add", "evil.txt"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "bad file"], cwd=root, check=True, capture_output=True)
            errs_file = bot_guard.validate_bot_diff("main", "HEAD", "bot/tks-2026-12-30", root)
            self.assertTrue(any("evil.txt" in e for e in errs_file))


if __name__ == "__main__":
    unittest.main()
