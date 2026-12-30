#!/usr/bin/env python3
"""Python entrypoint / wrapper for the official TKS News editorial post compositor.

Calls scripts/compose_tks_post.mjs with Node.js and Sharp, ensuring 100% identical
rendering across environments.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
NODE_SCRIPT = SCRIPT_DIR / "compose_tks_post.mjs"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compose official 4:5 editorial social media posts for TKS News."
    )
    parser.add_argument("--headline", required=True, help="News headline in English or Hindi.")
    parser.add_argument("--background", help="Path to clean 4:5 background image.")
    parser.add_argument("--subject", help="Image subject description for documentation or AI generation.")
    parser.add_argument("--output", help="Destination path for the composed JPEG.")
    parser.add_argument("--lang", default="auto", choices=["auto", "en", "hi"], help="Language code.")

    args = parser.parse_args(argv)

    cmd = ["node", str(NODE_SCRIPT), "--headline", args.headline]
    if args.background:
        cmd.extend(["--background", args.background])
    if args.subject:
        cmd.extend(["--subject", args.subject])
    if args.output:
        cmd.extend(["--output", args.output])

    proc = subprocess.run(cmd, cwd=str(ROOT_DIR))
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
