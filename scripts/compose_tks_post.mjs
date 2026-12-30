#!/usr/bin/env node
/**
 * TKS News — Repeatable Editorial Social Media Post Compositor (4:5 / 1080x1350)
 * Official publication pipeline for news.thekisanstore.in (@tksnews786).
 *
 * Implements the hybrid architecture:
 * 1. Takes clean text-free 4:5 editorial photo (or generates via AI prompt)
 * 2. Deterministically overlays:
 *    - Smooth deep-charcoal gradient scrim (#0D0F12) over lower 35-40%
 *    - Top-left rounded white brand pill with official TKS squircle monogram + "TKS News" (Inter Bold)
 *    - Bottom-left two-tone split accent bar (#B71C1C crimson red / #F7D02C golden yellow)
 *    - Pure white bold headline (Inter Bold for English / Noto Sans Devanagari Bold for Hindi)
 *    - Muted domain footer: news.thekisanstore.in (#B0B5BD)
 *
 * Zero clutter: no timestamps, no category pills, no read times, no arrows, no extra borders.
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import sharp from 'sharp';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const ROOT_DIR = path.resolve(__dirname, '..');

// Canvas dimensions
export const CANVAS_WIDTH = 1080;
export const CANVAS_HEIGHT = 1350;
export const MARGIN = 72;
export const MAX_TEXT_WIDTH = 920; // ~85% of canvas width

// Brand Colors
export const COLOR_CRIMSON = '#B71C1C';
export const COLOR_GOLD = '#F7D02C';
export const COLOR_WHITE = '#FFFFFF';
export const COLOR_DARK_CHARCOAL = '#1A1A1A';
export const COLOR_SCRIM_BASE = '#0D0F12';
export const COLOR_MUTED_FOOTER = '#B0B5BD';

// Asset locations
const MONOGRAM_PATH = path.join(ROOT_DIR, 'assets/brand/tks-monogram.png');

/**
 * Approximate text width calculation based on font metrics.
 */
function estimateTextWidth(text, fontSize = 66, isHindi = false) {
  if (isHindi) {
    const baseChars = text.replace(/[\u093E-\u094F\u0901-\u0903\u0951-\u0954]/g, '').length;
    const allChars = text.length;
    return (baseChars * 0.95 + (allChars - baseChars) * 0.15) * fontSize * 0.65;
  }
  let w = 0;
  for (const ch of text) {
    if ('WMwm@%#&'.includes(ch)) w += 1.25;
    else if ('ilI1.,:;!\'"`()[]{}'.includes(ch)) w += 0.42;
    else if ('frtj '.includes(ch)) w += 0.55;
    else if (ch >= 'A' && ch <= 'Z') w += 1.05;
    else w += 0.92;
  }
  return w * (fontSize * 0.58);
}

/**
 * Intelligent headline wrapping algorithm with font-size auto-scaling.
 */
export function layoutHeadline(headlineText, maxWidth = MAX_TEXT_WIDTH) {
  const isHindi = /[\u0900-\u097F]/.test(headlineText);
  const words = headlineText.trim().split(/\s+/);

  // Try font sizes from 70 down to 58 to find the best 2-3 line balance
  const candidateSizes = isHindi ? [68, 64, 60, 56] : [70, 66, 62, 58];
  let best = null;

  for (const size of candidateSizes) {
    const lines = [];
    let currentWords = [];

    for (const word of words) {
      const candidate = currentWords.length ? currentWords.join(' ') + ' ' + word : word;
      const candWidth = estimateTextWidth(candidate, size, isHindi);
      if (candWidth <= maxWidth || currentWords.length === 0) {
        currentWords.push(word);
      } else {
        lines.push(currentWords.join(' '));
        currentWords = [word];
      }
    }
    if (currentWords.length) {
      lines.push(currentWords.join(' '));
    }

    if (!best || (lines.length <= 3 && lines.length < best.lines.length)) {
      best = { size, lines, isHindi };
    }
    if (lines.length <= 3) {
      break;
    }
  }

  return best;
}

/**
 * Build the SVG overlay containing:
 * - Bottom gradient scrim
 * - Top-left white brand pill with TKS monogram & "TKS News"
 * - Bottom-left two-tone split accent bar
 * - Multi-line white headline
 * - Domain footer: news.thekisanstore.in
 */
export function buildOverlaySvg({
  headline,
  monogramBase64,
  domain = 'news.thekisanstore.in',
}) {
  const { size: fontSize, lines: headlineLines, isHindi } = layoutHeadline(headline);
  const numLines = headlineLines.length;
  const lineHeight = Math.round(fontSize * (isHindi ? 1.18 : 1.12));

  // Vertical metrics (anchored from bottom)
  const footerFontSize = 28;
  const footerBaseline = CANVAS_HEIGHT - MARGIN; // 1278
  const gapHeadlineFooter = 30;

  // Baseline of last headline line
  const lastLineBaseline = footerBaseline - footerFontSize - gapHeadlineFooter + (isHindi ? 6 : 8);
  const firstLineBaseline = lastLineBaseline - (numLines - 1) * lineHeight;

  // Top of headline bounding box
  const headlineTop = firstLineBaseline - Math.round(fontSize * (isHindi ? 0.78 : 0.75));

  // Accent bar position
  const gapBarHeadline = 26;
  const barHeight = 8;
  const barWidth = 220;
  const barY = headlineTop - gapBarHeadline - barHeight;

  // Scrim starts gracefully above the accent bar
  const scrimStartY = Math.round(barY - 140);

  // Top pill layout (perfectly centered 56x56 1:1 squircle monogram)
  const pillX = MARGIN; // 72
  const pillY = MARGIN; // 72
  const pillH = 88;
  const pillRadius = 44;
  const iconSize = 56;
  const iconPadX = 20;
  const iconPadY = (pillH - iconSize) / 2; // exactly 16px top and bottom padding
  const gapIconText = 18;
  const textX = pillX + iconPadX + iconSize + gapIconText; // 72 + 20 + 56 + 18 = 166
  const textY = pillY + pillH / 2; // 72 + 44 = 116 (vertical center)
  const pillW = 304;

  const fontHeadline = isHindi
    ? '"Noto Sans Devanagari", sans-serif'
    : 'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';

  const escapedLines = headlineLines.map((l) =>
    l.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
  );

  return `
<svg width="${CANVAS_WIDTH}" height="${CANVAS_HEIGHT}" viewBox="0 0 ${CANVAS_WIDTH} ${CANVAS_HEIGHT}" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <linearGradient id="scrimGrad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="${COLOR_SCRIM_BASE}" stop-opacity="0"/>
      <stop offset="25%" stop-color="${COLOR_SCRIM_BASE}" stop-opacity="0.35"/>
      <stop offset="50%" stop-color="${COLOR_SCRIM_BASE}" stop-opacity="0.72"/>
      <stop offset="75%" stop-color="${COLOR_SCRIM_BASE}" stop-opacity="0.92"/>
      <stop offset="100%" stop-color="${COLOR_SCRIM_BASE}" stop-opacity="0.97"/>
    </linearGradient>
    <clipPath id="barClip">
      <rect x="${MARGIN}" y="${barY}" width="${barWidth}" height="${barHeight}" rx="4" ry="4"/>
    </clipPath>
  </defs>

  <!-- Smooth Bottom Scrim -->
  <rect x="0" y="${scrimStartY}" width="${CANVAS_WIDTH}" height="${CANVAS_HEIGHT - scrimStartY}" fill="url(#scrimGrad)"/>

  <!-- Top-Left Brand Pill -->
  <rect x="${pillX}" y="${pillY}" width="${pillW}" height="${pillH}" rx="${pillRadius}" ry="${pillRadius}" fill="${COLOR_WHITE}"/>
  <image href="data:image/png;base64,${monogramBase64}" x="${pillX + iconPadX}" y="${pillY + iconPadY}" width="${iconSize}" height="${iconSize}" />
  <text x="${textX}" y="${textY}" font-family="Inter, -apple-system, sans-serif" font-weight="700" font-size="34" fill="${COLOR_DARK_CHARCOAL}" dominant-baseline="central" letter-spacing="-0.3">TKS News</text>

  <!-- Two-Tone Brand Accent Bar -->
  <g clip-path="url(#barClip)">
    <rect x="${MARGIN}" y="${barY}" width="${barWidth / 2}" height="${barHeight}" fill="${COLOR_CRIMSON}"/>
    <rect x="${MARGIN + barWidth / 2}" y="${barY}" width="${barWidth / 2}" height="${barHeight}" fill="${COLOR_GOLD}"/>
  </g>

  <!-- Headline -->
  <text x="${MARGIN}" y="${firstLineBaseline}" font-family='${fontHeadline}' font-weight="700" font-size="${fontSize}" fill="${COLOR_WHITE}" letter-spacing="${isHindi ? '0' : '-0.6'}">
    ${escapedLines.map((line, idx) => `<tspan x="${MARGIN}" dy="${idx === 0 ? 0 : lineHeight}">${line}</tspan>`).join('')}
  </text>

  <!-- Domain Footer -->
  <text x="${MARGIN}" y="${footerBaseline}" font-family="Inter, -apple-system, sans-serif" font-weight="400" font-size="${footerFontSize}" fill="${COLOR_MUTED_FOOTER}" letter-spacing="0.2">${domain}</text>
</svg>
`;
}

/**
 * Composite the complete editorial post from background image and headline.
 */
export async function composeTksPost({
  headline,
  backgroundPath,
  outputPath,
  domain = 'news.thekisanstore.in',
  quality = 92,
}) {
  if (!headline || !headline.trim()) {
    throw new Error('Headline is required.');
  }

  // Load monogram asset
  if (!fs.existsSync(MONOGRAM_PATH)) {
    throw new Error(`Monogram asset not found at: ${MONOGRAM_PATH}`);
  }
  const monogramBase64 = fs.readFileSync(MONOGRAM_PATH).toString('base64');

  // Prepare background pipeline
  let basePipeline;
  if (backgroundPath && fs.existsSync(backgroundPath)) {
    basePipeline = sharp(backgroundPath).resize(CANVAS_WIDTH, CANVAS_HEIGHT, {
      fit: 'cover',
      position: 'center',
    });
  } else {
    // Default fallback: dark sophisticated charcoal texture
    basePipeline = sharp({
      create: {
        width: CANVAS_WIDTH,
        height: CANVAS_HEIGHT,
        channels: 3,
        background: { r: 18, g: 22, b: 27 },
      },
    });
  }

  // Generate SVG overlay
  const svgOverlay = buildOverlaySvg({ headline, monogramBase64, domain });

  // Ensure output directory exists
  const outDir = path.dirname(outputPath);
  if (!fs.existsSync(outDir)) {
    fs.mkdirSync(outDir, { recursive: true });
  }

  // Composite and save
  const info = await basePipeline
    .composite([{ input: Buffer.from(svgOverlay), top: 0, left: 0 }])
    .jpeg({ quality, optimizeScans: true })
    .toFile(outputPath);

  return {
    outputPath,
    width: CANVAS_WIDTH,
    height: CANVAS_HEIGHT,
    size: info.size,
  };
}

// CLI entrypoint
async function main() {
  const args = process.argv.slice(2);
  let headline = '';
  let backgroundPath = '';
  let outputPath = '';
  let subject = '';

  for (let i = 0; i < args.length; i++) {
    const arg = args[i];
    if (arg === '--headline' && i + 1 < args.length) {
      headline = args[++i];
    } else if (arg === '--background' && i + 1 < args.length) {
      backgroundPath = args[++i];
    } else if (arg === '--output' && i + 1 < args.length) {
      outputPath = args[++i];
    } else if (arg === '--subject' && i + 1 < args.length) {
      subject = args[++i];
    } else if (arg === '--help' || arg === '-h') {
      console.log(`
TKS News Editorial Post Compositor

Usage:
  node scripts/compose_tks_post.mjs --headline "<headline>" [options]

Options:
  --headline    Required. News headline in English or Hindi.
  --background  Path to clean 4:5 background image.
  --subject     Image subject/prompt description (for documentation or agent generation).
  --output      Destination .jpg path (default: media/posts/tks-editorial-<timestamp>.jpg).
  --help, -h    Show this help message.
`);
      process.exit(0);
    }
  }

  if (!headline) {
    console.error('Error: --headline is required.');
    process.exit(1);
  }

  if (!outputPath) {
    const timestamp = Date.now();
    outputPath = path.join(ROOT_DIR, `media/posts/tks-editorial-${timestamp}.jpg`);
  }

  try {
    const result = await composeTksPost({ headline, backgroundPath, outputPath });
    console.log(`Success: Composed 1080x1350 editorial post at ${result.outputPath} (${result.size} bytes)`);
  } catch (err) {
    console.error(`Error composing post: ${err.message}`);
    process.exit(1);
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main();
}
