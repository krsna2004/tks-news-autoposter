# tks-news-autoposter — TKS News (`@tksnews786`)

Self-running daily Instagram automation for **TKS News** (`news.thekisanstore.in`, by **The Kisan Store**) using **Antigravity** + **GitHub Actions** + **rolling GitHub Release (`media-staging`)** + **Meta Instagram Graph API (`v26.0`)**.

## Daily Hands-Free Flow (4 Posts / Day)

1. **6:00 AM IST — TKS News Site Automation** (`krsna2004/The-Kisan-Store-News`):
   - Publishes 4 verified bilingual (Hindi & English) news stories to `news.thekisanstore.in` with `1600×900` (16:9) cover images and live RSS feeds (`/en/feed.xml` and `/feed.xml`).
2. **8:00 AM IST — Antigravity Scheduled Run** (`.agents/skills/daily-tks-news-ig/SKILL.md`):
   - Runs `scripts/plan_next_posts.py` to fill up to 4 daily IST slots (**`09:00`, `13:00`, `17:00`, `20:30` IST**).
   - Priority: unprocessed owner photos in `media/inbox/` first, then freshest uncovered `news.thekisanstore.in` stories (maximizing distinct sections: India, Business, Technology, Sports, Entertainment, Viral).
   - Uses `scripts/compose_post.py` to render exact **`1080×1350` (4:5 portrait)** baseline sRGB JPEGs (`news_dark` / `news_light` for 16:9 covers without edge cropping, `hero` for portrait/inbox/AI visuals) with the official `TKS News` red/gold tile, section accent pill, headline, and `@tksnews786` / `news.thekisanstore.in` footer.
   - Writes Hinglish `caption` + hashtags, descriptive English `alt_text` (`≤ 1,000` chars), and `first_comment` (English & Hindi story links on `news.thekisanstore.in`, follow `@tksnews786`, discovery hashtags) into `topics.json` and `.agents/state/ledger.json`.
   - Validates with `scripts/bot_guard.py`, pushes `bot/tks-YYYY-MM-DD`, and opens a PR to `main`.
3. **Immediately on PR — `Bot PR Check`** (`.github/workflows/bot-pr-check.yml`):
   - Read-only checks: runs unit tests, validates `topics.json` schema/brand guardrails, forbids `.mp4`/`.mov` binaries in Git, enforces the `bot/*` allowlist (no deletions, 1–4 new pending topics, no duplicate slots/slugs), and verifies exact `1080×1350` JPEG pixels (or Release URL format for pre-staged media).
4. **On Check Pass — `Auto-Merge Bot Post PR`** (`.github/workflows/auto-merge-bot-pr.yml`):
   - Re-verifies the PR commit with `main`'s copy of `scripts/bot_guard.py`.
   - Uploads new local post images to the rolling **`media-staging`** GitHub Release (`--latest=false`) via `scripts/release_media.py stage-topic --remove-local`, rewrites `topics.json` to `image_url` + `release_tag` + `release_asset` + `image_path: ""` + `media_cleaned: false`, removes the local `.jpg` from the PR branch, re-verifies with `bot_guard.py`, pushes, and squash-merges while `AUTO_PUBLISH_ENABLED` is `"true"`.
   - This lets `Bot PR Check` verify real image pixels while keeping `main`'s Git history free of binary images (and avoids remote agent `uploads.github.com` token limits).
5. **9:00 AM, 1:00 PM, 5:00 PM & 8:30 PM IST — `Daily TKS News Instagram Auto-Post`** (`.github/workflows/daily_post.yml`):
   - Publishes the next due IST slot — **`IMAGE`** (`image_url`, `caption`, native `alt_text`) or **`REELS`** (`video_url`, `caption`, optional `cover_url` / `thumb_offset`, `share_to_feed`; no `alt_text`) — to `@tksnews786` via Meta Graph API `v26.0`.
   - If a fallback/normalized image is generated during publishing, it is uploaded directly to `media-staging` instead of committed to Git.
   - Posts the optional `first_comment` (non-fatal if comment scope is missing), marks `"status": "posted"` (auto-inferring `release_tag`, `release_asset`, and `cover_release_asset` from Release URLs) in `topics.json` and `.agents/state/ledger.json`, and commits back to `main`.
   - Runs **post-publish asset cleanup** on every scheduled run (even when no topic is pending) to delete `media-staging` assets for confirmed `posted` topics older than **7 days**.

## Media Staging, Reels & Auto-Cleanup

- **Rolling Release:** Tag `media-staging` (`--latest=false`) holds temporary public `.jpg`, `.mp4`, and `.mov` files outside `.git` history.
- **No video binaries in Git:** `.gitignore` ignores `*.mp4` / `*.mov` and `scripts/bot_guard.py` rejects any tracked or added video file.
- **Magic-byte verification:** GitHub Release downloads redirect (`302`) to `release-assets.githubusercontent.com` and may return `Content-Type: application/octet-stream`. `publish_ig.py` accepts `application/octet-stream` **only** after fetching bytes `0..31` (`Range: bytes=0-31`) and verifying JPEG (`\xff\xd8\xff`) or MP4/MOV (`ftyp`/`moov`/`mdat`/`wide`/`free` at bytes `4:8`) magic bytes plus size limits (`≤ 8 MB` images, `≤ 300 MB` videos).
- **Retention safety:** `scripts/release_media.py cleanup` only deletes assets belonging to this repository when `status == "posted"`, `post_id` is non-empty, `published_at` is a valid UTC timestamp older than `--retention-days` (default `7`), and `media_cleaned` is not `true`. `pending`, failed, or unconfirmed topics are never touched.

## Managing From GitHub Mobile

- **Pause / Resume automation:** Set repo variable **`AUTO_PUBLISH_ENABLED`** (**Settings → Secrets and variables → Actions → Variables**) to `false` to pause auto-merging and scheduled posts, or `true` to resume. Manual `workflow_dispatch` runs always execute.
- **Upload a custom photo:** Drop any `.jpg`/`.png`/`.webp` into `media/inbox/`. The next 8:00 AM IST run picks it up for the first open slot.
- **Manual run / Reels / Cleanup:** **Actions → Daily TKS News Instagram Auto-Post → Run workflow**:
  - `mode`: `topics` (publish next due slot + cleanup), `manual` (publish `IMAGE` or `REELS` URL + caption), or `cleanup` (delete expired `media-staging` assets only).
  - `media_type`: `IMAGE` or `REELS` (`manual` mode).
  - `video_url` / `cover_url` / `image_url` / `caption`: direct publish inputs (`manual` mode).
  - `retention_days`: default `'7'` (`'0'` for immediate cleanup of already-confirmed posted assets).
  - `dry_run`: preview validation or deletions without publishing, deleting assets, or committing changes.

## Secrets & Permissions

Required secrets:
- `IG_USER_ID` — Numeric Instagram Professional account ID for `@tksnews786`.
- `IG_ACCESS_TOKEN` — 60-day long-lived Meta token (**refresh before expiration**).
  - Needs `instagram_basic` + `instagram_content_publish` for publishing posts, Reels & `alt_text`.
  - Add **`instagram_manage_comments`** (Facebook Login) or **`instagram_business_manage_comments`** (Instagram Login) for automatic first comments. If missing, posts still publish cleanly and log a warning.

Optional secrets: `GEMINI_API_KEY`, `HF_TOKEN`, `IG_GRAPH_API_VERSION`, `IG_GRAPH_API_HOST`.

Workflows use `permissions: contents: write` (and `pull-requests: write` in `auto-merge-bot-pr.yml`) for Release uploads/deletions and queue state commits via `GITHUB_TOKEN`.

## Local Scripts & Tests

```bash
pip install -r requirements.txt

# Ensure the rolling media-staging GitHub Release exists
python scripts/release_media.py ensure

# Upload a Reel (.mp4/.mov) or JPEG cover to media-staging and print its URL
python scripts/release_media.py upload path/to/reel.mp4
python scripts/release_media.py upload path/to/cover.jpg

# Queue a Reel using Release URLs (or add --upload-release --video-path local.mp4)
python scripts/queue_post.py \
  --id 2026-12-31-s2-daily-reel \
  --date 2026-12-31 --time-ist 13:00 \
  --media-type REELS --section sports --visual-source reel_video \
  --title "Daily Sports Recap" --category SPORTS \
  --caption "Quick update on TKS News! #TKSNews #IndiaNews" \
  --first-comment "Follow @tksnews786 for daily verified updates!" \
  --video-url "https://github.com/krsna2004/tks-news-autoposter/releases/download/media-staging/2026-12-31-s2-daily-reel.mp4" \
  --cover-url "https://github.com/krsna2004/tks-news-autoposter/releases/download/media-staging/2026-12-31-s2-daily-reel-cover.jpg"

# Publish a Reel directly (dry-run preview)
python publish_ig.py --media-type REELS \
  --video-url "https://github.com/krsna2004/tks-news-autoposter/releases/download/media-staging/reel.mp4" \
  --caption "Caption #TKSNews" --dry-run

# Preview or run 7-day post-publish Release asset cleanup
python scripts/release_media.py cleanup --retention-days 7 --dry-run
python scripts/release_media.py cleanup --retention-days 7

# Plan today's 4 Instagram slots (skip remote RSS lookup with --no-remote)
python scripts/plan_next_posts.py

# Compose a branded 1080x1350 (4:5) JPEG post
python scripts/compose_post.py --background cover.jpg --headline "Your Headline" --section sports --category "SPORTS" --style news_dark --output media/posts/sample.jpg

# Validate topics.json or a bot/* PR diff
python scripts/bot_guard.py --topics-only

# Run unit tests
python -m unittest discover -s tests -v
```
