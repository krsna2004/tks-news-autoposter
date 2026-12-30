from __future__ import annotations

from datetime import datetime, timezone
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
import publish_ig  # noqa: E402
import queue_post  # noqa: E402
import release_media  # noqa: E402


def _mock_resp(
    status_code: int = 200,
    json_data: dict | None = None,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.headers = headers or {}
    resp.reason = "OK" if resp.ok else "Bad Request"
    resp.content = body
    resp.text = json.dumps(json_data) if json_data is not None else ""
    if body:
        resp.iter_content.return_value = iter([body])
    else:
        resp.iter_content.return_value = iter([])
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    resp.close.return_value = None
    return resp


def _cp(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["gh"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


class TestOctetStreamAndVideoValidation(unittest.TestCase):
    def test_image_octet_stream_magic_bytes_accept_and_reject(self) -> None:
        head_octet = _mock_resp(
            200,
            headers={"Content-Type": "application/octet-stream", "Content-Length": "4096"},
        )
        valid_jpeg_probe = _mock_resp(
            206,
            headers={"Content-Range": "bytes 0-31/4096"},
            body=b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01",
        )
        with patch("publish_ig.requests.head", return_value=head_octet), patch(
            "publish_ig.requests.get", return_value=valid_jpeg_probe
        ) as mock_get:
            url = publish_ig.validate_public_image_url(
                "https://github.com/krsna2004/tks-news-autoposter/releases/download/media-staging/post.jpg",
                retries=1,
            )
        self.assertTrue(url.endswith("/post.jpg"))
        self.assertEqual(mock_get.call_args.kwargs["headers"], {"Range": "bytes=0-31"})

        # Spoofed PNG behind application/octet-stream must fail.
        spoofed_probe = _mock_resp(
            206,
            headers={"Content-Range": "bytes 0-31/4096"},
            body=b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
        )
        with patch("publish_ig.requests.head", return_value=head_octet), patch(
            "publish_ig.requests.get", return_value=spoofed_probe
        ):
            with self.assertRaises(ValueError) as ctx:
                publish_ig.validate_public_image_url(
                    "https://github.com/krsna2004/tks-news-autoposter/releases/download/media-staging/spoof.jpg",
                    retries=1,
                )
            self.assertIn("invalid file signature", str(ctx.exception))

        # Oversized via Content-Range even when HEAD lacked Content-Length.
        head_no_len = _mock_resp(200, headers={"Content-Type": "application/octet-stream"})
        huge_probe = _mock_resp(
            206,
            headers={"Content-Range": f"bytes 0-31/{9 * 1024 * 1024}"},
            body=b"\xff\xd8\xff\xe0\x00\x10JFIF",
        )
        with patch("publish_ig.requests.head", return_value=head_no_len), patch(
            "publish_ig.requests.get", return_value=huge_probe
        ):
            with self.assertRaises(ValueError) as ctx:
                publish_ig.validate_public_image_url("https://example.com/huge.jpg", retries=1)
            self.assertIn("8 MB", str(ctx.exception))

        # Oversized via Content-Length.
        head_huge = _mock_resp(
            200,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Length": str(9 * 1024 * 1024),
            },
        )
        with patch("publish_ig.requests.head", return_value=head_huge):
            with self.assertRaises(ValueError):
                publish_ig.validate_public_image_url("https://example.com/huge2.jpg", retries=1)

    def test_video_url_validation_mp4_mov_octet_stream_and_rejections(self) -> None:
        # Reject non-HTTPS and whitespace URLs.
        with self.assertRaises(ValueError):
            publish_ig.validate_public_video_url("http://example.com/v.mp4", retries=1)
        with self.assertRaises(ValueError):
            publish_ig.validate_public_video_url("https://example.com/v 1.mp4", retries=1)

        # Direct video/mp4 and video/quicktime accepted.
        for ctype in ("video/mp4", "video/quicktime"):
            head_ok = _mock_resp(200, headers={"Content-Type": ctype, "Content-Length": "10240"})
            with patch("publish_ig.requests.head", return_value=head_ok):
                self.assertEqual(
                    publish_ig.validate_public_video_url("https://example.com/clip.mp4", retries=1),
                    "https://example.com/clip.mp4",
                )

        # All allowed MP4/MOV box types accepted behind application/octet-stream.
        head_octet = _mock_resp(
            200,
            headers={"Content-Type": "application/octet-stream", "Content-Length": "100000"},
        )
        for box in (b"ftyp", b"moov", b"mdat", b"wide", b"free"):
            probe = _mock_resp(
                206,
                headers={"Content-Range": "bytes 0-31/100000"},
                body=b"\x00\x00\x00\x18" + box + b"isom\x00\x00\x02\x00",
            )
            with patch("publish_ig.requests.head", return_value=head_octet), patch(
                "publish_ig.requests.get", return_value=probe
            ):
                self.assertEqual(
                    publish_ig.validate_public_video_url(
                        "https://github.com/o/r/releases/download/media-staging/reel.mp4",
                        retries=1,
                    ),
                    "https://github.com/o/r/releases/download/media-staging/reel.mp4",
                )

        # 405 HEAD fallback -> GET with octet-stream valid magic bytes.
        head_405 = _mock_resp(405)
        get_meta = _mock_resp(
            200,
            headers={"Content-Type": "application/octet-stream", "Content-Length": "50000"},
        )
        get_probe = _mock_resp(
            206,
            headers={"Content-Range": "bytes 0-31/50000"},
            body=b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00",
        )
        with patch("publish_ig.requests.head", return_value=head_405), patch(
            "publish_ig.requests.get", side_effect=[get_meta, get_probe]
        ):
            self.assertEqual(
                publish_ig.validate_public_video_url("https://example.com/reel.mov", retries=1),
                "https://example.com/reel.mov",
            )

        # Spoofed HTML bytes behind application/octet-stream must fail.
        bad_probe = _mock_resp(
            206,
            headers={"Content-Range": "bytes 0-31/1024"},
            body=b"<!DOCTYPE html><html>not video",
        )
        with patch("publish_ig.requests.head", return_value=head_octet), patch(
            "publish_ig.requests.get", return_value=bad_probe
        ):
            with self.assertRaises(ValueError) as ctx:
                publish_ig.validate_public_video_url("https://example.com/fake.mp4", retries=1)
            self.assertIn("invalid file signature", str(ctx.exception))

        # Oversized (> 300 MB) must fail.
        head_big = _mock_resp(
            200,
            headers={"Content-Type": "video/mp4", "Content-Length": str(301 * 1024 * 1024)},
        )
        with patch("publish_ig.requests.head", return_value=head_big):
            with self.assertRaises(ValueError) as ctx:
                publish_ig.validate_public_video_url("https://example.com/big.mp4", retries=1)
            self.assertIn("300 MB", str(ctx.exception))


class TestReelsPublishingAndQueueFlow(unittest.TestCase):
    def test_publish_reel_end_to_end_no_alt_text_polling_retry_comment_and_release_inference(self) -> None:
        video_url = "https://github.com/krsna2004/tks-news-autoposter/releases/download/media-staging/r1.mp4"
        cover_url = "https://github.com/krsna2004/tks-news-autoposter/releases/download/media-staging/r1-cover.jpg"

        video_head = _mock_resp(200, headers={"Content-Type": "video/mp4", "Content-Length": "500000"})
        cover_head = _mock_resp(200, headers={"Content-Type": "image/jpeg", "Content-Length": "12000"})
        create_ok = _mock_resp(200, json_data={"id": "reel_container_1"})
        in_progress = _mock_resp(200, json_data={"status_code": "IN_PROGRESS"})
        finished = _mock_resp(200, json_data={"status_code": "FINISHED"})
        not_ready = _mock_resp(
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
        publish_ok = _mock_resp(200, json_data={"id": "reel_media_42"})
        comment_ok = _mock_resp(200, json_data={"id": "comment_7"})

        with patch.dict(
            os.environ,
            {"IG_USER_ID": "99", "IG_ACCESS_TOKEN": "EAAGtoken"},
            clear=True,
        ), patch("publish_ig.requests.head", side_effect=[video_head, cover_head]), patch(
            "publish_ig.requests.get", side_effect=[in_progress, finished]
        ), patch(
            "publish_ig.requests.post",
            side_effect=[create_ok, not_ready, publish_ok, comment_ok],
        ) as mock_post, patch("publish_ig.time.sleep") as mock_sleep:
            result = publish_ig.publish_reel(
                video_url=video_url,
                caption="Reel caption #TKSNews",
                cover_url=cover_url,
                thumb_offset=1500,
                share_to_feed=False,
                first_comment="Follow @tksnews786",
            )

        self.assertEqual(result["media_type"], "REELS")
        self.assertEqual(result["media_id"], "reel_media_42")
        self.assertEqual(result["first_comment_status"], "posted")
        self.assertEqual(result["first_comment_id"], "comment_7")

        # Verify container payload contains REELS fields and NEVER sends alt_text.
        container_data = mock_post.call_args_list[0].kwargs["data"]
        self.assertEqual(container_data["media_type"], "REELS")
        self.assertEqual(container_data["video_url"], video_url)
        self.assertEqual(container_data["cover_url"], cover_url)
        self.assertEqual(container_data["thumb_offset"], "1500")
        self.assertEqual(container_data["share_to_feed"], "false")
        self.assertNotIn("alt_text", container_data)
        self.assertGreaterEqual(mock_sleep.call_count, 2)

        # Verify prepare_topic, mark_topic_posted release inference, and ledger sync.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topics_path = root / "topics.json"
            ledger_dir = root / ".agents" / "state"
            ledger_dir.mkdir(parents=True)
            ledger_path = ledger_dir / "ledger.json"
            ledger_path.write_text(
                json.dumps({"version": 1, "posts": [{"id": "r1", "status": "pending"}]}),
                encoding="utf-8",
            )
            publish_ig.save_topics(
                topics_path,
                {
                    "brand": "TKS News",
                    "topics": [
                        {
                            "id": "r1",
                            "media_type": "REELS",
                            "title": "Test Reel",
                            "caption": "Cap #TKSNews",
                            "video_url": video_url,
                            "cover_url": cover_url,
                            "status": "pending",
                        }
                    ],
                },
            )
            prep = publish_ig.prepare_topic(
                topics_path, root / "media", "krsna2004/tks-news-autoposter", "main", repo_root=root
            )
            self.assertEqual(prep["media_type"], "REELS")
            self.assertEqual(prep["video_url"], video_url)
            self.assertEqual(prep["cover_url"], cover_url)
            self.assertFalse(prep["needs_asset_push"])

            updated = publish_ig.mark_topic_posted(
                topics_path,
                "r1",
                "reel_media_42",
                "",
                "Cap #TKSNews",
                media_type="REELS",
                video_url=video_url,
                cover_url=cover_url,
                first_comment_status="posted",
                first_comment_id="comment_7",
            )
            self.assertEqual(updated["release_tag"], "media-staging")
            self.assertEqual(updated["release_asset"], "r1.mp4")
            self.assertEqual(updated["cover_release_asset"], "r1-cover.jpg")
            self.assertFalse(updated["media_cleaned"])

            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            self.assertEqual(ledger["posts"][0]["media_type"], "REELS")
            self.assertEqual(ledger["posts"][0]["release_asset"], "r1.mp4")
            self.assertEqual(ledger["posts"][0]["cover_release_asset"], "r1-cover.jpg")

    def test_parser_reels_flags_and_default_poll_timeouts(self) -> None:
        parser = publish_ig.build_parser()
        args = parser.parse_args(
            [
                "--media-type",
                "REELS",
                "--video-url",
                "https://example.com/a.mp4",
                "--cover-url",
                "https://example.com/a.jpg",
                "--thumb-offset",
                "2000",
                "--no-share-to-feed",
                "--release-tag",
                "media-staging",
                "--release-asset",
                "a.mp4",
                "--caption",
                "Reel cap",
            ]
        )
        self.assertEqual(args.media_type, "REELS")
        self.assertEqual(args.video_url, "https://example.com/a.mp4")
        self.assertEqual(args.cover_url, "https://example.com/a.jpg")
        self.assertEqual(args.thumb_offset, 2000)
        self.assertTrue(args.no_share_to_feed)
        self.assertEqual(args.release_tag, "media-staging")
        self.assertEqual(args.release_asset, "a.mp4")
        self.assertEqual(publish_ig._resolve_poll_timeout(None, "REELS"), 300.0)
        self.assertEqual(publish_ig._resolve_poll_timeout(None, "IMAGE"), 60.0)


class TestReleaseMediaStagingAndCleanup(unittest.TestCase):
    def test_stage_topic_to_release_swaps_url_and_removes_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            posts_dir = root / "media" / "posts"
            posts_dir.mkdir(parents=True)
            img_file = posts_dir / "slot1.jpg"
            compose_post.compose_post_image(img_file, "Headline", section="india")

            ledger_dir = root / ".agents" / "state"
            ledger_dir.mkdir(parents=True)
            ledger_path = ledger_dir / "ledger.json"
            ledger_path.write_text(
                json.dumps({"version": 1, "posts": [{"id": "slot1", "status": "pending"}]}),
                encoding="utf-8",
            )
            topics_path = root / "topics.json"
            topics_path.write_text(
                json.dumps(
                    {
                        "brand": "TKS News",
                        "topics": [
                            {
                                "id": "slot1",
                                "status": "pending",
                                "image_path": "media/posts/slot1.jpg",
                                "image_url": "",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with patch("release_media.ensure_release", return_value={"created": False}), patch(
                "release_media.upload_asset",
                return_value={
                    "repo": "krsna2004/tks-news-autoposter",
                    "tag": "media-staging",
                    "asset": "slot1.jpg",
                    "url": "https://github.com/krsna2004/tks-news-autoposter/releases/download/media-staging/slot1.jpg",
                },
            ):
                # remove_local=False keeps local file
                res_keep = release_media.stage_topic_to_release(
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo="krsna2004/tks-news-autoposter",
                    remove_local=False,
                    repo_root=root,
                )
                self.assertEqual(res_keep["staged_count"], 1)
                self.assertTrue(img_file.is_file())

                # Reset image_path and run with remove_local=True
                td = json.loads(topics_path.read_text(encoding="utf-8"))
                td["topics"][0]["image_path"] = "media/posts/slot1.jpg"
                topics_path.write_text(json.dumps(td), encoding="utf-8")

                res_rm = release_media.stage_topic_to_release(
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo="krsna2004/tks-news-autoposter",
                    remove_local=True,
                    repo_root=root,
                )

            self.assertEqual(res_rm["staged_count"], 1)
            self.assertFalse(img_file.is_file())
            updated = json.loads(topics_path.read_text(encoding="utf-8"))["topics"][0]
            self.assertEqual(updated["image_path"], "")
            self.assertEqual(updated["release_tag"], "media-staging")
            self.assertEqual(updated["release_asset"], "slot1.jpg")
            self.assertFalse(updated["media_cleaned"])
            self.assertTrue(updated["image_url"].endswith("/media-staging/slot1.jpg"))

            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            self.assertEqual(ledger["posts"][0]["release_asset"], "slot1.jpg")
            self.assertFalse(ledger["posts"][0]["media_cleaned"])

    def test_delete_asset_404_is_idempotent(self) -> None:
        with patch(
            "release_media._run_cmd",
            return_value=_cp(returncode=1, stderr="release asset not found (HTTP 404)"),
        ):
            res = release_media.delete_asset(
                "missing.jpg",
                repo="krsna2004/tks-news-autoposter",
            )
        self.assertFalse(res["deleted"])
        self.assertTrue(res["already_absent"])

    def test_cleanup_expired_assets_retention_safety_cover_dry_run_and_ledger(self) -> None:
        now = datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)
        repo = "krsna2004/tks-news-autoposter"

        topics_payload = {
            "brand": "TKS News",
            "topics": [
                {
                    # Eligible: posted > 7 days ago with primary + cover assets.
                    "id": "old-reel",
                    "media_type": "REELS",
                    "status": "posted",
                    "post_id": "101",
                    "published_at": "2026-12-20T12:00:00Z",
                    "video_url": f"https://github.com/{repo}/releases/download/media-staging/old-reel.mp4",
                    "cover_url": f"https://github.com/{repo}/releases/download/media-staging/old-reel-cover.jpg",
                    "release_tag": "media-staging",
                    "release_asset": "old-reel.mp4",
                    "cover_release_asset": "old-reel-cover.jpg",
                    "media_cleaned": False,
                },
                {
                    # Ignored: recent (< 7 days).
                    "id": "recent-img",
                    "status": "posted",
                    "post_id": "102",
                    "published_at": "2026-12-27T12:00:00Z",
                    "image_url": f"https://github.com/{repo}/releases/download/media-staging/recent.jpg",
                    "release_tag": "media-staging",
                    "release_asset": "recent.jpg",
                },
                {
                    # Ignored: pending.
                    "id": "pending-img",
                    "status": "pending",
                    "post_id": None,
                    "published_at": None,
                    "image_url": f"https://github.com/{repo}/releases/download/media-staging/pending.jpg",
                    "release_tag": "media-staging",
                    "release_asset": "pending.jpg",
                },
                {
                    # Ignored: missing confirmed post_id.
                    "id": "unconfirmed",
                    "status": "posted",
                    "post_id": "",
                    "published_at": "2026-12-10T12:00:00Z",
                    "image_url": f"https://github.com/{repo}/releases/download/media-staging/unconfirmed.jpg",
                    "release_tag": "media-staging",
                    "release_asset": "unconfirmed.jpg",
                },
                {
                    # Ignored: foreign repo asset must never be deleted.
                    "id": "foreign-repo",
                    "status": "posted",
                    "post_id": "105",
                    "published_at": "2026-12-10T12:00:00Z",
                    "image_url": "https://github.com/other-org/other-repo/releases/download/media-staging/foreign.jpg",
                    "release_tag": "media-staging",
                    "release_asset": "foreign.jpg",
                },
                {
                    # Ignored: already cleaned.
                    "id": "already-cleaned",
                    "status": "posted",
                    "post_id": "106",
                    "published_at": "2026-12-10T12:00:00Z",
                    "image_url": f"https://github.com/{repo}/releases/download/media-staging/done.jpg",
                    "release_tag": "media-staging",
                    "release_asset": "done.jpg",
                    "media_cleaned": True,
                },
            ],
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            topics_path = root / "topics.json"
            ledger_dir = root / ".agents" / "state"
            ledger_dir.mkdir(parents=True)
            ledger_path = ledger_dir / "ledger.json"
            topics_path.write_text(json.dumps(topics_payload, indent=2), encoding="utf-8")
            ledger_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "posts": [{"id": t["id"], "status": t["status"]} for t in topics_payload["topics"]],
                    }
                ),
                encoding="utf-8",
            )

            # Dry run makes zero delete calls and leaves files untouched.
            with patch("release_media.delete_asset") as mock_del:
                dry_res = release_media.cleanup_expired_assets(
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo=repo,
                    retention_days=7,
                    now_utc=now,
                    dry_run=True,
                    repo_root=root,
                )
            mock_del.assert_not_called()
            self.assertEqual(dry_res["cleaned_topic_ids"], ["old-reel"])
            self.assertEqual(
                {a["asset"] for a in dry_res["deleted_assets"]},
                {"old-reel.mp4", "old-reel-cover.jpg"},
            )
            self.assertFalse(
                json.loads(topics_path.read_text(encoding="utf-8"))["topics"][0]["media_cleaned"]
            )

            # Live run with 7-day retention cleans only old-reel.
            with patch(
                "release_media.delete_asset",
                side_effect=lambda asset, repo=None, tag="media-staging", cwd=None: {
                    "repo": repo,
                    "tag": tag,
                    "asset": asset,
                    "deleted": True,
                    "already_absent": False,
                },
            ) as mock_del:
                live_res = release_media.cleanup_expired_assets(
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo=repo,
                    retention_days=7,
                    now_utc=now,
                    dry_run=False,
                    repo_root=root,
                )

            self.assertEqual(live_res["cleaned_topic_ids"], ["old-reel"])
            self.assertEqual(
                [c.args[0] for c in mock_del.call_args_list],
                ["old-reel.mp4", "old-reel-cover.jpg"],
            )
            after_topics = json.loads(topics_path.read_text(encoding="utf-8"))["topics"]
            self.assertTrue(after_topics[0]["media_cleaned"])
            self.assertEqual(after_topics[0]["media_cleaned_at"], "2026-12-30T12:00:00Z")
            self.assertFalse(after_topics[1].get("media_cleaned", False))
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            self.assertTrue(ledger["posts"][0]["media_cleaned"])

            # Retention 0 days immediately cleans recent-img too.
            with patch(
                "release_media.delete_asset",
                side_effect=lambda asset, repo=None, tag="media-staging", cwd=None: {
                    "repo": repo,
                    "tag": tag,
                    "asset": asset,
                    "deleted": True,
                    "already_absent": False,
                },
            ) as mock_del_zero:
                zero_res = release_media.cleanup_expired_assets(
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo=repo,
                    retention_days=0,
                    now_utc=now,
                    dry_run=False,
                    repo_root=root,
                )
            self.assertEqual(zero_res["cleaned_topic_ids"], ["recent-img"])
            self.assertEqual([c.args[0] for c in mock_del_zero.call_args_list], ["recent.jpg"])


class TestQueueAndGuardReleaseAndReels(unittest.TestCase):
    def test_queue_and_guard_accept_release_image_and_reels_and_reject_videos_in_git(self) -> None:
        repo = "krsna2004/tks-news-autoposter"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)

            (root / ".agents" / "state").mkdir(parents=True)
            topics_path = root / "topics.json"
            ledger_path = root / ".agents" / "state" / "ledger.json"
            topics_path.write_text(
                json.dumps({"brand": "TKS News", "topics": []}), encoding="utf-8"
            )
            ledger_path.write_text(
                json.dumps({"version": 1, "posts": [], "used_inbox_files": [], "covered_story_slugs": []}),
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

            subprocess.run(["git", "checkout", "-b", "bot/tks-2026-12-31"], cwd=root, check=True, capture_output=True)

            # 1. Release-staged IMAGE post (image_path="" + Release .jpg URL)
            queue_post.queue_post(
                post_id="2026-12-31-s1-staged",
                scheduled_date="2026-12-31",
                scheduled_time_ist="09:00",
                section="india",
                title="Staged Image Story",
                category="INDIA",
                story_slug="staged-story",
                caption="Verified update by The Kisan Store! #TKSNews",
                alt_text="Branded TKS News card for staged story.",
                first_comment="Follow @tksnews786",
                image_url=f"https://github.com/{repo}/releases/download/media-staging/2026-12-31-s1-staged.jpg",
                visual_source="news_cover",
                topics_file=topics_path,
                ledger_file=ledger_path,
                repo_root=root,
            )

            # 2. REELS post via Release video_url + cover_url (empty alt_text allowed)
            queue_post.queue_post(
                post_id="2026-12-31-s2-reel",
                scheduled_date="2026-12-31",
                scheduled_time_ist="13:00",
                media_type="REELS",
                section="sports",
                title="Daily Sports Reel",
                category="SPORTS",
                story_slug="sports-reel",
                caption="Quick match recap on TKS News! #TKSNews #Cricket",
                first_comment="Follow @tksnews786",
                video_url=f"https://github.com/{repo}/releases/download/media-staging/2026-12-31-s2-reel.mp4",
                cover_url=f"https://github.com/{repo}/releases/download/media-staging/2026-12-31-s2-reel-cover.jpg",
                visual_source="reel_video",
                topics_file=topics_path,
                ledger_file=ledger_path,
                repo_root=root,
            )

            # 3. REELS upload via --upload-release flag
            local_vid = root / "tmp_clip.mp4"
            local_vid.write_bytes(b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00" + b"0" * 32)
            local_cov = root / "tmp_cover.jpg"
            Image.new("RGB", (1080, 1920), (15, 45, 90)).save(local_cov, "JPEG")

            with self.assertRaises(ValueError):
                # Without upload_release, local video must be rejected.
                queue_post.queue_post(
                    post_id="2026-12-31-s3-blocked",
                    scheduled_date="2026-12-31",
                    scheduled_time_ist="17:00",
                    media_type="REELS",
                    section="viral",
                    title="Blocked Local Video",
                    category="VIRAL",
                    caption="Cap #TKSNews",
                    first_comment="Comment",
                    video_path=str(local_vid),
                    visual_source="reel_video",
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo_root=root,
                )

            with patch(
                "release_media.upload_asset",
                side_effect=lambda fp, repo=None, tag="media-staging", asset_name=None, cwd=None: {
                    "repo": repo or "krsna2004/tks-news-autoposter",
                    "tag": tag,
                    "asset": asset_name or fp.name,
                    "url": f"https://github.com/krsna2004/tks-news-autoposter/releases/download/{tag}/{asset_name or fp.name}",
                },
            ):
                rec = queue_post.queue_post(
                    post_id="2026-12-31-s3-upload",
                    scheduled_date="2026-12-31",
                    scheduled_time_ist="17:00",
                    media_type="REELS",
                    section="viral",
                    title="Uploaded Reel",
                    category="VIRAL",
                    story_slug="uploaded-reel",
                    caption="Uploaded via release #TKSNews",
                    first_comment="Follow @tksnews786",
                    video_path=str(local_vid),
                    cover_path=str(local_cov),
                    upload_release=True,
                    remove_local=True,
                    repo=repo,
                    visual_source="reel_video",
                    topics_file=topics_path,
                    ledger_file=ledger_path,
                    repo_root=root,
                )
            self.assertEqual(rec["release_asset"], "2026-12-31-s3-upload.mp4")
            self.assertEqual(rec["cover_release_asset"], "2026-12-31-s3-upload-cover.jpg")
            self.assertFalse(local_vid.exists())
            self.assertFalse(local_cov.exists())

            subprocess.run(["git", "add", "topics.json", ".agents/state/ledger.json"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "queue staged and reels"], cwd=root, check=True, capture_output=True)
            self.assertEqual(bot_guard.validate_bot_diff("main", "HEAD", "bot/tks-2026-12-31", root), [])

            # Negative topic checks: REELS with local image_path, IMAGE with non-Release image_url or missing alt_text.
            bad_reel = {
                "id": "bad-reel",
                "media_type": "REELS",
                "scheduled_date": "2026-12-31",
                "scheduled_time_ist": "20:30",
                "section": "sports",
                "title": "Bad Reel",
                "caption": "Cap",
                "first_comment": "Link",
                "image_path": "media/posts/nope.jpg",
                "video_url": "http://example.com/nope.avi",
                "status": "pending",
            }
            reel_errs = "\n".join(bot_guard.validate_topic_fields(bad_reel, root, require_full_schema=True))
            self.assertIn("empty 'image_path'", reel_errs)
            self.assertIn("video_url", reel_errs)

            bad_img = {
                "id": "bad-img",
                "media_type": "IMAGE",
                "scheduled_date": "2026-12-31",
                "scheduled_time_ist": "20:30",
                "section": "india",
                "title": "Bad Img",
                "caption": "Cap",
                "alt_text": "",
                "first_comment": "Link",
                "image_path": "",
                "image_url": "https://raw.githubusercontent.com/a/b/main/x.jpg",
                "status": "pending",
            }
            img_errs = "\n".join(bot_guard.validate_topic_fields(bad_img, root, require_full_schema=True))
            self.assertIn("alt_text", img_errs)
            self.assertIn("GitHub Release .jpg URL", img_errs)

            # Committing an .mp4 binary into Git must fail bot_guard.
            bad_mp4 = root / "media" / "posts" / "bad.mp4"
            bad_mp4.parent.mkdir(parents=True, exist_ok=True)
            bad_mp4.write_bytes(b"\x00\x00\x00\x18ftypisom")
            subprocess.run(["git", "add", "-f", "media/posts/bad.mp4"], cwd=root, check=True)
            subprocess.run(["git", "commit", "-m", "bad video"], cwd=root, check=True, capture_output=True)
            vid_errs = "\n".join(bot_guard.validate_bot_diff("main", "HEAD", "bot/tks-2026-12-31", root))
            self.assertIn("bad.mp4", vid_errs)
            self.assertIn("must not be tracked in Git", vid_errs)


if __name__ == "__main__":
    unittest.main()
