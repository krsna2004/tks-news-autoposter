---
name: tks-news-post
description: Generates clean, clutter-free, publication-ready 4:5 editorial social media news posts (1080x1350) for TKS News (news.thekisanstore.in) in English or Hindi using the official hybrid architecture (AI editorial background photo + Sharp/SVG deterministic branding overlay).
---

# TKS News Editorial Post Generator (`news.thekisanstore.in`)

Produce clean, magazine-grade, clutter-free 4:5 social media news graphics (`1080×1350` px) for **TKS News** (`@tksnews786`, by **The Kisan Store**).

## Architecture: Hybrid Pipeline

To ensure 100% sharp vector branding and error-free English and Hindi typography without AI spelling hallucinations or garbled letters:
1. **Background Visual**: Generate a clean, text-free, 4:5 (or 3:4) editorial photograph via `generate_image` (leaving dark/uncluttered breathing room at the top-left corner and lower third).
2. **Branded Overlay**: Deterministically composite the brand pill, gradient scrim, two-tone accent bar, headline, and footer via `scripts/compose_tks_post.mjs` (or `python3 scripts/compose_tks_post.py`).

---

## Visual Design Specifications

| Component | Specification |
| :--- | :--- |
| **Canvas** | `1080 × 1350` px (4:5 vertical portrait), full-bleed, no outer border or frame |
| **Top-Left Brand Pill** | Rounded pure white pill (`#FFFFFF`, height `88px`, width `304px`, radius `44px`, `72px` margin from top & left) |
| **Monogram** | Official TKS squircle monogram on left (`56×56` px 1:1 square, perfectly centered with equal `16px` top and bottom margins, `20px` left margin; `#B71C1C` crimson upper body, `#F7D02C` golden ribbon, bold white `TKS`) |
| **Pill Text** | **`TKS News`** in `Inter` Bold 700 (`#1A1A1A`, `34px` font size, vertically centered at pill midpoint, `18px` gap from monogram) |
| **Bottom Scrim** | Smooth vertical gradient fading into deep charcoal-black (`#0D0F12`) across the lower 35–40% |
| **Accent Bar** | Two-tone horizontal rule (`220px` wide, `8px` tall, `4px` rounded ends) placed `26px` above headline; left half `#B71C1C`, right half `#F7D02C` |
| **Headline** | Bold pure white (`#FFFFFF`) modern sans-serif: `Inter` Bold 700 (English) or `Noto Sans Devanagari` Bold 700 (Hindi); `64–72px` font size; line-height `~1.12–1.18`; max width `920px` (~85% canvas); wrapped into 2–3 concise lines |
| **Domain Footer** | Quiet muted light gray (`#B0B5BD`) text `news.thekisanstore.in` (`28px` Regular) placed `28px` below headline, `72px` from bottom edge |

### Strict Clutter-Free Guardrails (Never Include)
- **NO** category pills, section tags, timestamps, or read-time estimates.
- **NO** "Swipe", arrows, carousel dots, page numbers, or social media icons.
- **NO** text drop shadows, borders, or extra decorative badges.
- **NO** text, letters, or logos inside the AI background image.

---

## Reusable Reference Assets

All official brand assets and fonts are tracked in the repository:
- `assets/brand/tks-monogram.png` — Official high-resolution transparent TKS squircle monogram.
- `assets/brand/tks-pill.svg` — Standalone vector brand pill with monogram and `TKS News`.
- `assets/brand/tks-logo.png` & `assets/brand/tks-logo.svg` — Official full brand logos.
- `assets/brand/tks-reference-post.png` — Original visual reference post.
- `assets/fonts/Inter.ttf` — Modern Latin typeface for English headlines and UI.
- `assets/fonts/NotoSansDevanagari.ttf` — High-legibility Google Devanagari typeface for Hindi headlines.

---

## Step-by-Step Procedure

### Step 1: Craft the Headline
Keep headlines concise and punchy (5–12 words, 2–3 lines when rendered).
- **English Example:** `Solar-Powered Irrigation Pumps Reach Over 10 Lakh Indian Farmers Under PM-KUSUM Scheme`
- **Hindi Example:** `पीएम कुसुम योजना: देश के 10 लाख से अधिक किसानों तक पहुंचे सोलर सिंचाई पंप`

### Step 2: Generate the Text-Free Editorial Background Photo
Call `generate_image` with `AspectRatio: "3:4"`:
```text
Moody, magazine-grade photorealistic editorial photography of [SUBJECT/SCENE].
[LIGHTING & MOOD, e.g., warm golden dusk, dramatic natural directional light].
Dark moody twilight sky at the upper-left corner creating clean negative breathing room.
Rich dark foreground in the lower third with deep shadows and negative space.
Clean cinematic composition, Hasselblad medium format editorial documentary look, natural depth of field.
Strictly NO text, NO typography, NO numbers, NO logos, NO watermarks, NO symbols.
```

### Step 3: Composite the Branded Post
Run the compositor script:

#### Using Node.js:
```bash
node scripts/compose_tks_post.mjs \
  --headline "<headline>" \
  --background "<path_to_background_jpg>" \
  --output "media/posts/<output_name>.jpg"
```

#### Using Python:
```bash
python3 scripts/compose_tks_post.py \
  --headline "<headline>" \
  --background "<path_to_background_jpg>" \
  --output "media/posts/<output_name>.jpg"
```

#### Using npm:
```bash
npm run post -- --headline "<headline>" --background "<path_to_background_jpg>" --output "media/posts/<output_name>.jpg"
```

### Step 4: Verify Output
Open the resulting image with `view_file` to verify:
1. Brand pill at top-left is crisp with the official TKS squircle and `TKS News`.
2. Two-tone accent bar (red / yellow) sits directly above the headline.
3. Headline text is pure white, left-aligned, cleanly wrapped into 2–3 lines with zero overflow.
4. Hindi matras, conjuncts, and dots are perfectly rendered.
5. `news.thekisanstore.in` footer is aligned at the bottom.
6. Scrim provides effortless legibility without obscuring the background photo.
