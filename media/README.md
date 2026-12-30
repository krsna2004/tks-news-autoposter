# Media Folders (`@tksnews786`)

- **`media/inbox/`** — Upload any custom photo, graphic, or breaking news image here from **GitHub Mobile** (`.jpg`, `.jpeg`, `.png`, or `.webp`). On the next **8:00 AM IST** run, the daily automation picks unprocessed inbox photos first, designs a branded **`1080×1350` (4:5 portrait)** post around them, writes the Hinglish caption + English `alt_text` + `first_comment`, and records the filename in `.agents/state/ledger.json` so it isn't reused.
- **`media/posts/`** — Final composed `1080×1350` baseline sRGB JPEGs produced by `scripts/compose_post.py` for scheduled posts (referenced by `topics.json`). Do not edit or delete posted images here.
- **`media/generated/`** — Optional temporary/auto-normalized assets created by `publish_ig.py` for fallback runs.
