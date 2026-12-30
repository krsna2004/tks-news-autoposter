from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image
import requests

import publish_ig


def _make_response(
    status_code: int = 200,
    json_data: dict | None = None,
    headers: dict[str, str] | None = None,
    text: str = "",
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.headers = headers or {}
    resp.reason = "OK" if resp.ok else "Bad Request"
    resp.text = text or (json.dumps(json_data) if json_data is not None else "")
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    resp.close.return_value = None
    return resp


class TestPublishIg(unittest.TestCase):
    def test_build_parser_supports_named_positional_topics_and_ignore_time_flags(self) -> None:
        parser = publish_ig.build_parser()

        named = parser.parse_args(
            ["--image-url", "https://example.com/a.jpg", "--caption", "Hi"]
        )
        self.assertEqual(named.image_url, "https://example.com/a.jpg")
        self.assertEqual(named.caption, "Hi")

        pos = parser.parse_args(["https://example.com/b.jpg", "Hello"])
        self.assertEqual(pos.positional_image_url, "https://example.com/b.jpg")
        self.assertEqual(pos.positional_caption, "Hello")

        topics = parser.parse_args(
            [
                "--topics-file",
                "topics.json",
                "--media-dir",
                "media",
                "--topic-id",
                "tks-001",
                "--ignore-schedule-time",
                "--repo",
                "krsna2004/tks-news-autoposter",
                "--ref",
                "main",
                "--prepare-only",
                "--dry-run",
            ]
        )
        self.assertEqual(topics.topics_file, Path("topics.json"))
        self.assertEqual(topics.media_dir, Path("media"))
        self.assertEqual(topics.topic_id, "tks-001")
        self.assertTrue(topics.ignore_schedule_time)
        self.assertEqual(topics.repo, "krsna2004/tks-news-autoposter")
        self.assertEqual(topics.ref, "main")
        self.assertTrue(topics.prepare_only)
        self.assertTrue(topics.dry_run)

    def test_resolve_graph_api_base_url(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                publish_ig.resolve_graph_api_base_url("EAAGtesttoken"),
                "https://graph.facebook.com/v26.0",
            )
            self.assertEqual(
                publish_ig.resolve_graph_api_base_url("IGAAtesttoken"),
                "https://graph.instagram.com/v26.0",
            )
            self.assertEqual(
                publish_ig.resolve_graph_api_base_url("IGQVtesttoken"),
                "https://graph.instagram.com/v26.0",
            )

        with patch.dict(
            os.environ,
            {
                "IG_GRAPH_API_HOST": "https://custom.graph.example/",
                "IG_GRAPH_API_VERSION": "v27.0",
            },
            clear=True,
        ):
            self.assertEqual(
                publish_ig.resolve_graph_api_base_url("EAAGtesttoken"),
                "https://custom.graph.example/v27.0",
            )

    def test_validate_public_image_url(self) -> None:
        with self.assertRaises(ValueError):
            publish_ig.validate_public_image_url("http://example.com/a.jpg", retries=1)

        with self.assertRaises(ValueError):
            publish_ig.validate_public_image_url(
                "https://example.com/a\nb.jpg", retries=1
            )

        png_resp = _make_response(200, headers={"Content-Type": "image/png"})
        with patch("publish_ig.requests.head", return_value=png_resp):
            with self.assertRaises(ValueError) as ctx:
                publish_ig.validate_public_image_url(
                    "https://example.com/a.png", retries=1
                )
            self.assertIn("image/png", str(ctx.exception))

        big_resp = _make_response(
            200,
            headers={
                "Content-Type": "image/jpeg",
                "Content-Length": str(9 * 1024 * 1024),
            },
        )
        with patch("publish_ig.requests.head", return_value=big_resp):
            with self.assertRaises(ValueError) as ctx:
                publish_ig.validate_public_image_url(
                    "https://example.com/big.jpg", retries=1
                )
            self.assertIn("8 MB", str(ctx.exception))

        ok_resp = _make_response(
            200,
            headers={"Content-Type": "image/jpeg; charset=binary", "Content-Length": "12345"},
        )
        with patch("publish_ig.requests.head", return_value=ok_resp):
            self.assertEqual(
                publish_ig.validate_public_image_url(
                    " https://example.com/ok.jpg ", retries=1
                ),
                "https://example.com/ok.jpg",
            )

        method_not_allowed = _make_response(405)
        with patch("publish_ig.requests.head", return_value=method_not_allowed), patch(
            "publish_ig.requests.get", return_value=ok_resp
        ) as mock_get:
            self.assertEqual(
                publish_ig.validate_public_image_url(
                    "https://example.com/ok.jpg", retries=1
                ),
                "https://example.com/ok.jpg",
            )
            mock_get.assert_called_once()

    def test_four_slot_ist_date_and_time_gating(self) -> None:
        data = {
            "brand": "TKS News",
            "topics": [
                {
                    "id": "past-slot",
                    "scheduled_date": "2026-12-29",
                    "scheduled_time_ist": "20:30",
                    "status": "pending",
                },
                {
                    "id": "s2-1300",
                    "scheduled_date": "2026-12-30",
                    "scheduled_time_ist": "13:00",
                    "status": "pending",
                },
                {
                    "id": "s1-0900",
                    "scheduled_date": "2026-12-30",
                    "scheduled_time_ist": "09:00",
                    "status": "pending",
                },
                {
                    "id": "s3-1700",
                    "scheduled_date": "2026-12-30",
                    "scheduled_time_ist": "17:00",
                    "status": "pending",
                },
                {
                    "id": "s4-2030",
                    "scheduled_date": "2026-12-30",
                    "scheduled_time_ist": "20:30",
                    "status": "pending",
                },
                {
                    "id": "future-slot",
                    "scheduled_date": "2026-12-31",
                    "scheduled_time_ist": "09:00",
                    "status": "pending",
                },
            ],
        }

        # At 09:02 IST, slot 1 (09:00) beats both past-slot and future slots of today.
        t_0902 = datetime(2026, 12, 30, 9, 2, tzinfo=publish_ig.IST_TIMEZONE)
        self.assertEqual(
            publish_ig.find_next_pending_topic(data, now_ist=t_0902)["id"],
            "s1-0900",
        )

        # Grace window: at 08:48 IST (12 mins before 09:00 <= 15 min grace), slot 1 is due!
        t_0848 = datetime(2026, 12, 30, 8, 48, tzinfo=publish_ig.IST_TIMEZONE)
        self.assertEqual(
            publish_ig.find_next_pending_topic(data, now_ist=t_0848)["id"],
            "s1-0900",
        )

        # At 08:30 IST (30 mins before 09:00), today's slots aren't due yet -> falls back to past-slot.
        t_0830 = datetime(2026, 12, 30, 8, 30, tzinfo=publish_ig.IST_TIMEZONE)
        self.assertEqual(
            publish_ig.find_next_pending_topic(data, now_ist=t_0830)["id"],
            "past-slot",
        )

        # Mark s1 posted -> at 09:02 IST, slot 2 (13:00) is NOT due, so past-slot is next.
        data["topics"][2]["status"] = "posted"
        self.assertEqual(
            publish_ig.find_next_pending_topic(data, now_ist=t_0902)["id"],
            "past-slot",
        )

        # With ignore_time=True at 09:02 IST, today's earliest remaining slot (13:00) beats past-slot!
        self.assertEqual(
            publish_ig.find_next_pending_topic(data, now_ist=t_0902, ignore_time=True)["id"],
            "s2-1300",
        )

        # Remove past-slot -> at 09:02 IST, nothing is due yet.
        data["topics"] = [t for t in data["topics"] if t["id"] != "past-slot"]
        self.assertIsNone(publish_ig.find_next_pending_topic(data, now_ist=t_0902))

        # At 13:00 IST, slot 2 (13:00) is due.
        t_1300 = datetime(2026, 12, 30, 13, 0, tzinfo=publish_ig.IST_TIMEZONE)
        self.assertEqual(
            publish_ig.find_next_pending_topic(data, now_ist=t_1300)["id"],
            "s2-1300",
        )

        # Backward-compat date-only lookup ignores clock time.
        self.assertEqual(
            publish_ig.find_next_pending_topic(data, today_ist="2026-12-30")["id"],
            "s2-1300",
        )

    def test_normalize_image_to_jpeg_handles_rgba_ratios_exif_and_resize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            rgba_path = tmp_dir / "rgba.png"
            Image.new("RGBA", (800, 800), (20, 120, 40, 128)).save(rgba_path, "PNG")
            out1 = tmp_dir / "out1.jpg"
            publish_ig.normalize_image_to_jpeg(rgba_path, out1)
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(out1))

            tall_path = tmp_dir / "tall.png"
            Image.new("RGB", (900, 1600), (10, 60, 30)).save(tall_path, "PNG")
            out2 = tmp_dir / "out2.jpg"
            publish_ig.normalize_image_to_jpeg(tall_path, out2)
            with Image.open(out2) as im:
                self.assertAlmostEqual(im.width / im.height, 0.8, delta=0.02)
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(out2))

            wide_path = tmp_dir / "wide.png"
            Image.new("RGB", (2400, 800), (200, 150, 50)).save(wide_path, "PNG")
            out3 = tmp_dir / "out3.jpg"
            publish_ig.normalize_image_to_jpeg(wide_path, out3)
            with Image.open(out3) as im:
                self.assertLessEqual(im.width, 1440)
                self.assertAlmostEqual(im.width / im.height, 1.91, delta=0.02)
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(out3))

            exif_path = tmp_dir / "exif.jpg"
            base = Image.new("RGB", (1000, 800), (80, 90, 100))
            exif = base.getexif()
            exif[274] = 6
            base.save(exif_path, "JPEG", exif=exif)
            self.assertFalse(publish_ig.is_instagram_compliant_jpeg(exif_path))
            out4 = tmp_dir / "out4.jpg"
            publish_ig.normalize_image_to_jpeg(exif_path, out4)
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(out4))
            with Image.open(out4) as im:
                self.assertEqual(im.size, (800, 1000))

    def test_generate_branded_card_jpeg_compliant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "card.jpg"
            topic = {
                "id": "tks-001",
                "section": "technology",
                "style": "news_dark",
                "title": "DRDO Successfully Tests Advanced Pinaka Guided Rocket",
                "category": "TECHNOLOGY",
                "caption": (
                    "Odisha ke Chandipur se DRDO ne advanced guided Pinaka rocket ka safal "
                    "parikshan kiya.\n\n#TKSNews #DRDO"
                ),
            }
            with patch.dict(os.environ, {}, clear=True):
                publish_ig.generate_branded_card_jpeg(topic, "TKS News", dst)
            self.assertTrue(dst.is_file())
            self.assertLess(dst.stat().st_size, publish_ig.MAX_IMAGE_BYTES)
            self.assertTrue(publish_ig.is_instagram_compliant_jpeg(dst))
            with Image.open(dst) as im:
                self.assertEqual(im.size, (1080, 1350))
                self.assertEqual(im.format, "JPEG")
                self.assertEqual(im.mode, "RGB")

    def test_prepare_topic_priority_order_and_empty_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media_dir = root / "media"
            media_dir.mkdir()
            topics_path = root / "topics.json"

            topics_data = {
                "brand": "TKS News",
                "topics": [
                    {
                        "id": "t1",
                        "title": "Topic 1",
                        "section": "india",
                        "caption": "Caption 1",
                        "image_url": "https://cdn.example.com/t1.jpg",
                        "status": "pending",
                    },
                    {
                        "id": "t2",
                        "title": "Topic 2",
                        "section": "sports",
                        "caption": "",
                        "image_url": "",
                        "status": "pending",
                    },
                ],
            }
            publish_ig.save_topics(topics_path, topics_data)
            res1 = publish_ig.prepare_topic(
                topics_path,
                media_dir,
                "krsna2004/tks-news-autoposter",
                "abc123",
                repo_root=root,
            )
            self.assertEqual(res1["topic_id"], "t1")
            self.assertEqual(res1["source"], "image_url")
            self.assertFalse(res1["needs_asset_push"])

            publish_ig.mark_topic_posted(
                topics_path, "t1", "post-1", res1["image_url"], res1["caption"]
            )
            with patch.dict(os.environ, {}, clear=True):
                res2 = publish_ig.prepare_topic(
                    topics_path,
                    media_dir,
                    "krsna2004/tks-news-autoposter",
                    "abc123",
                    repo_root=root,
                )
            self.assertEqual(res2["topic_id"], "t2")
            self.assertEqual(res2["source"], "generated_card")
            self.assertTrue(res2["needs_asset_push"])
            self.assertIn("#TKSNews", res2["caption"])
            self.assertIn("news.thekisanstore.in", res2["caption"])
            self.assertTrue(
                publish_ig.is_instagram_compliant_jpeg(root / res2["asset_rel_path"])
            )

            publish_ig.mark_topic_posted(
                topics_path, "t2", "post-2", "https://example.com/t2.jpg", res2["caption"]
            )
            res_empty = publish_ig.prepare_topic(
                topics_path,
                media_dir,
                "krsna2004/tks-news-autoposter",
                "abc123",
                repo_root=root,
            )
            self.assertEqual(res_empty, {"has_pending": False})

    def test_publish_image_end_to_end_retries_transient_2207027(self) -> None:
        head_ok = _make_response(
            200, headers={"Content-Type": "image/jpeg", "Content-Length": "50000"}
        )
        create_ok = _make_response(200, json_data={"id": "container_1"})
        status_ok = _make_response(200, json_data={"status_code": "FINISHED"})
        not_ready = _make_response(
            400,
            json_data={
                "error": {
                    "message": "Media ID is not available (not ready to be published)",
                    "type": "OAuthException",
                    "code": 9007,
                    "error_subcode": 2207027,
                }
            },
        )
        publish_ok = _make_response(200, json_data={"id": "media_999"})

        with patch.dict(
            os.environ,
            {"IG_USER_ID": "123", "IG_ACCESS_TOKEN": "EAAGtoken"},
            clear=True,
        ), patch("publish_ig.requests.head", return_value=head_ok), patch(
            "publish_ig.requests.get", return_value=status_ok
        ), patch(
            "publish_ig.requests.post", side_effect=[create_ok, not_ready, publish_ok]
        ) as mock_post, patch("publish_ig.time.sleep") as mock_sleep:
            result = publish_ig.publish_image(
                "https://example.com/post.jpg", "Test caption"
            )

        self.assertEqual(result["media_id"], "media_999")
        self.assertEqual(result["first_comment_status"], "skipped")
        self.assertEqual(mock_post.call_count, 3)
        mock_sleep.assert_called()

    def test_topics_dry_run_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topics_path = root / "topics.json"
            original = {
                "brand": "TKS News",
                "topics": [
                    {
                        "id": "tks-001",
                        "scheduled_date": "2026-12-28",
                        "scheduled_time_ist": "09:00",
                        "section": "india",
                        "title": "Test Story",
                        "caption": "Verified news! #TKSNews",
                        "image_url": "",
                        "status": "pending",
                        "published_at": None,
                        "media_id": None,
                    }
                ],
            }
            publish_ig.save_topics(topics_path, original)
            before_text = topics_path.read_text(encoding="utf-8")

            with patch("publish_ig.publish_image") as mock_pub:
                rc = publish_ig.main(
                    [
                        "--topics-file",
                        str(topics_path),
                        "--media-dir",
                        str(root / "media"),
                        "--dry-run",
                    ]
                )

            self.assertEqual(rc, 0)
            mock_pub.assert_not_called()
            self.assertEqual(topics_path.read_text(encoding="utf-8"), before_text)


if __name__ == "__main__":
    unittest.main()
