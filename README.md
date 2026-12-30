# tks-news-autoposter — TKS News (`@tksnews786`)

Self-running daily Instagram automation for **TKS News** (`news.thekisanstore.in`, by **The Kisan Store**) using **Antigravity** + **GitHub Actions** + **Meta Instagram Graph API (`v26.0`)**.

## Daily Hands-Free Flow (4 Posts / Day)

1. **6:00 AM IST — TKS News Site Automation** (`krsna2004/The-Kisan-Store-News`):
   - Publishes 4 verified bilingual (Hindi & English) news stories to `news.thekisanstore.in` with `1600×900` (16:9) cover images and live RSS feeds (`/en/feed.xml` and `/feed.xml`).
2. **8:00 AM IST — Antigravity Scheduled Run** (`.agents/skills/daily-tks-news-ig/SKILL.md`):
   - Runs `scripts/plan_next_posts.py` to fill up to 4 daily IST slots (**`09:00`, `13:00`, `17:00`, `20:30` IST**).
   - Priority: unprocessed owner photos in `media/inbox/` first, then freshest uncovered `news.thekisanstore.in` stories (maximizing distinct sections: India, Business, Technology, Sports, Entertainment, Viral).
   - Uses `scripts/compose_post.py` to render exact **`1080×1350` (4:5 portrait)** baseline sRGB JPEGs (`news_dark` / `news_light` for 16:9 covers without edge cropping, `hero` for portrait/inbox/AI visuals) with the official `TKS News` red/gold tile, section accent pill, headline, and `@tksnews786` / `news.thekisanstore.in` footer.
   - Writes Hinglish `caption` + hashtags, descriptive English `alt_text` (`≤ 1,000` chars), and `first_comment` (English & Hindi story links on `news.thekisanstore.in`, follow `@tksnews786`, local/topic hashtags) into `topics.json` and `.agents/state/ledger.json`.
   - Validates with `scripts/bot_guard.py`, pushes `bot/tks-YYYY-MM-DD`, and opens a PR to `main`.
3. **Immediately on PR — `Bot PR Check`** (`.github/workflows/bot-pr-check.yml`):
   - Read-only checks: runs unit tests, validates `topics.json` schema/brand guardrails, enforces the `bot/*` allowlist (no deletions, 1–4 new pending topics, no duplicate slots/slugs), and verifies exact `1080×1350` JPEG specs.
4. **On Check Pass — `Auto-Merge Bot Post PR`** (`.github/workflows/auto-merge-bot-pr.yml`):
   - Re-verifies the PR commit with `main`'s copy of `scripts/bot_guard.py` and squash-merges `bot/*` PRs while repository variable `AUTO_PUBLISH_ENABLED` is `"true"`.
5. **9:00 AM, 1:00 PM, 5:00 PM & 8:30 PM IST — `Daily TKS News Instagram Auto-Post`** (`.github/workflows/daily_post.yml`):
   - Publishes the next due IST slot (`image_url`, `caption`, native `alt_text`) to `@tksnews786` via Meta Graph API `v26.0`, posts the `first_comment` (non-fatal if comment scope is missing), marks `"status": "posted"` in `topics.json` and `.agents/state/ledger.json`, and commits back to `main`.

## Managing From GitHub Mobile

- **Pause / Resume automation:** Set repo variable **`AUTO_PUBLISH_ENABLED`** (**Settings → Secrets and variables → Actions → Variables**) to `false` to pause auto-merging and scheduled posts, or `true` to resume. Manual `workflow_dispatch` runs always execute.
- **Upload a custom photo:** Drop any `.jpg`/`.png`/`.webp` into `media/inbox/`. The next 8:00 AM IST run picks it up for the first open slot.
- **Manual run / dry-run preview:** **Actions → Daily TKS News Instagram Auto-Post → Run workflow** (`mode`: `topics` or `manual`, optional `topic_id`, `ignore_schedule_time`, `dry_run`: `true`/`false`).

## Secrets & Permissions

Required secrets:
- `IG_USER_ID` — Numeric Instagram Professional account ID for `@tksnews786`.
- `IG_ACCESS_TOKEN` — 60-day long-lived Meta token (**refresh before expiration**).
  - Needs `instagram_basic` + `instagram_content_publish` for publishing posts & `alt_text`.
  - Add **`instagram_manage_comments`** (Facebook Login) or **`instagram_business_manage_comments`** (Instagram Login) for automatic first comments. If missing, posts still publish cleanly and log a warning.

Optional secrets: `GEMINI_API_KEY`, `HF_TOKEN`, `IG_GRAPH_API_VERSION`, `IG_GRAPH_API_HOST`.

## Local Scripts & Tests

```bash
pip install -r requirements.txt

# Plan today's 4 Instagram slots (skip remote RSS lookup with --no-remote)
python scripts/plan_next_posts.py

# Compose a branded 1080x1350 (4:5) JPEG post
python scripts/compose_post.py --background cover.jpg --headline "Your Headline" --section sports --category "SPORTS" --style news_dark --output media/posts/sample.jpg

# Validate topics.json or a bot/* PR diff
python scripts/bot_guard.py --topics-only

# Run unit tests
python -m unittest discover -s tests -v
```
