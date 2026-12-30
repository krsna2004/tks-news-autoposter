#!/usr/bin/env python3
"""Manage temporary Instagram media stored on a rolling GitHub Release.

Uses a single non-latest GitHub Release (default tag: ``media-staging``) as
public HTTPS storage outside Git history, and automatically deletes published
assets after a configurable retention window (default: 7 days).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

DEFAULT_RELEASE_TAG = "media-staging"
DEFAULT_RELEASE_TITLE = "Media Staging (Temporary Instagram Assets)"
DEFAULT_RELEASE_NOTES = (
    "Rolling temporary storage for TKS News (@tksnews786) Instagram media "
    "outside Git history. Published assets are automatically deleted after "
    "the retention window."
)
DEFAULT_RETENTION_DAYS = 7
ALLOWED_UPLOAD_EXTENSIONS = (".jpg", ".mp4", ".mov")
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.(?:jpg|mp4|mov)$", re.IGNORECASE)
GITHUB_RELEASE_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/releases/download/"
    r"([^/?#\s]+)/([^/?#\s]+)$"
)
REMOTE_URL_PATTERNS = (
    re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$"),
    re.compile(r"^git@github\.com:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$"),
    re.compile(r"^ssh://git@github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$"),
)


def _run_cmd(
    args: list[str],
    *,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )


def _is_not_found(text: str) -> bool:
    low = (text or "").lower()
    return "404" in low or "not found" in low or "release not found" in low


def _is_graphql_forbidden(text: str) -> bool:
    low = (text or "").lower()
    return "graphql" in low and ("403" in low or "forbidden" in low)


def resolve_repo(repo: str | None = None, cwd: Path | None = None) -> str:
    """Resolve OWNER/REPO from explicit arg, GITHUB_REPOSITORY, or git remote."""
    candidates = [
        (repo or "").strip(),
        os.getenv("GITHUB_REPOSITORY", "").strip(),
    ]
    for candidate in candidates:
        if candidate:
            if not REPO_NAME_RE.fullmatch(candidate):
                raise ValueError(
                    f"Invalid GitHub repository {candidate!r}; expected OWNER/REPO."
                )
            return candidate

    proc = _run_cmd(["git", "config", "--get", "remote.origin.url"], cwd=cwd)
    if proc.returncode == 0:
        remote_url = proc.stdout.strip()
        for pattern in REMOTE_URL_PATTERNS:
            match = pattern.match(remote_url)
            if match:
                resolved = match.group(1)
                if REPO_NAME_RE.fullmatch(resolved):
                    return resolved

    raise ValueError(
        "Could not determine GitHub repository (OWNER/REPO). "
        "Pass --repo OWNER/REPO or set GITHUB_REPOSITORY."
    )


def build_release_download_url(
    repo: str,
    asset_name: str,
    tag: str = DEFAULT_RELEASE_TAG,
) -> str:
    """Return canonical public GitHub Release asset download URL."""
    return f"https://github.com/{repo}/releases/download/{tag}/{asset_name}"


def parse_release_download_url(url: str) -> dict[str, str] | None:
    """Parse a GitHub Release download URL into repo, tag, and asset."""
    match = GITHUB_RELEASE_URL_RE.fullmatch((url or "").strip())
    if not match:
        return None
    return {
        "repo": match.group(1),
        "tag": match.group(2),
        "asset": match.group(3),
    }


def _sanitize_asset_stem(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "").strip()).strip(".-")
    return cleaned or "asset"


def ensure_release(
    *,
    repo: str | None = None,
    tag: str = DEFAULT_RELEASE_TAG,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Create the rolling media-staging GitHub Release (--latest=false) if missing."""
    resolved_repo = resolve_repo(repo, cwd=cwd)
    clean_tag = tag.strip()
    if not clean_tag or any(ch.isspace() for ch in clean_tag) or "/" in clean_tag:
        raise ValueError(f"Invalid release tag: {tag!r}")

    check_proc = _run_cmd(
        ["gh", "api", f"repos/{resolved_repo}/releases/tags/{clean_tag}"],
        cwd=cwd,
    )
    if check_proc.returncode == 0:
        return {"repo": resolved_repo, "tag": clean_tag, "created": False}

    combined_check = f"{check_proc.stdout}\n{check_proc.stderr}"
    if not _is_not_found(combined_check):
        raise RuntimeError(
            f"Failed to check release '{clean_tag}' on {resolved_repo}: "
            f"{(check_proc.stderr or check_proc.stdout).strip()}"
        )

    create_proc = _run_cmd(
        [
            "gh",
            "release",
            "create",
            clean_tag,
            "-R",
            resolved_repo,
            "--title",
            DEFAULT_RELEASE_TITLE,
            "--notes",
            DEFAULT_RELEASE_NOTES,
            "--latest=false",
        ],
        cwd=cwd,
    )
    if create_proc.returncode == 0:
        return {"repo": resolved_repo, "tag": clean_tag, "created": True}

    combined_create = f"{create_proc.stdout}\n{create_proc.stderr}"
    if "already exists" in combined_create.lower() or "already_exists" in combined_create.lower():
        return {"repo": resolved_repo, "tag": clean_tag, "created": False}

    if _is_graphql_forbidden(combined_create):
        rest_proc = _run_cmd(
            [
                "gh",
                "api",
                "-X",
                "POST",
                f"repos/{resolved_repo}/releases",
                "-f",
                f"tag_name={clean_tag}",
                "-f",
                f"name={DEFAULT_RELEASE_TITLE}",
                "-f",
                f"body={DEFAULT_RELEASE_NOTES}",
                "-f",
                "make_latest=false",
            ],
            cwd=cwd,
        )
        if rest_proc.returncode == 0:
            return {"repo": resolved_repo, "tag": clean_tag, "created": True}
        rest_combined = f"{rest_proc.stdout}\n{rest_proc.stderr}"
        if "already_exists" in rest_combined.lower() or "422" in rest_combined:
            return {"repo": resolved_repo, "tag": clean_tag, "created": False}
        raise RuntimeError(
            f"Failed to create release '{clean_tag}' via REST on {resolved_repo}: "
            f"{(rest_proc.stderr or rest_proc.stdout).strip()}"
        )

    raise RuntimeError(
        f"Failed to create release '{clean_tag}' on {resolved_repo}: "
        f"{(create_proc.stderr or create_proc.stdout).strip()}"
    )


def upload_asset(
    file_path: Path,
    *,
    repo: str | None = None,
    tag: str = DEFAULT_RELEASE_TAG,
    asset_name: str | None = None,
    ensure: bool = True,
    cwd: Path | None = None,
) -> dict[str, str]:
    """Upload a local .jpg, .mp4, or .mov file to the staging GitHub Release."""
    resolved_repo = resolve_repo(repo, cwd=cwd)
    clean_tag = tag.strip()
    if not file_path.is_file():
        raise ValueError(f"Asset file not found: {file_path}")
    if file_path.stat().st_size <= 0:
        raise ValueError(f"Asset file is empty: {file_path}")

    target_name = (asset_name or file_path.name).strip()
    ext = Path(target_name).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS or not ASSET_NAME_RE.fullmatch(target_name):
        raise ValueError(
            f"Invalid asset name {target_name!r}; allowed extensions are "
            f"{ALLOWED_UPLOAD_EXTENSIONS} with [A-Za-z0-9._-] characters only."
        )

    if ensure:
        ensure_release(repo=resolved_repo, tag=clean_tag, cwd=cwd)

    def _run_upload(upload_path: Path) -> None:
        proc = _run_cmd(
            [
                "gh",
                "release",
                "upload",
                clean_tag,
                str(upload_path),
                "--clobber",
                "-R",
                resolved_repo,
            ],
            cwd=cwd,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"Failed to upload '{target_name}' to release '{clean_tag}' on "
                f"{resolved_repo}: {(proc.stderr or proc.stdout).strip()}"
            )

    if target_name != file_path.name:
        with tempfile.TemporaryDirectory() as tmp_dir:
            staged_copy = Path(tmp_dir) / target_name
            shutil.copy2(file_path, staged_copy)
            _run_upload(staged_copy)
    else:
        _run_upload(file_path)

    return {
        "repo": resolved_repo,
        "tag": clean_tag,
        "asset": target_name,
        "url": build_release_download_url(resolved_repo, target_name, clean_tag),
    }


def _delete_asset_via_rest(
    resolved_repo: str,
    tag: str,
    asset_name: str,
    cwd: Path | None = None,
) -> dict[str, Any]:
    rel_proc = _run_cmd(
        ["gh", "api", f"repos/{resolved_repo}/releases/tags/{tag}"],
        cwd=cwd,
    )
    if rel_proc.returncode != 0:
        combined = f"{rel_proc.stdout}\n{rel_proc.stderr}"
        if _is_not_found(combined):
            return {
                "repo": resolved_repo,
                "tag": tag,
                "asset": asset_name,
                "deleted": False,
                "already_absent": True,
            }
        raise RuntimeError(
            f"Failed to fetch release '{tag}' on {resolved_repo}: "
            f"{(rel_proc.stderr or rel_proc.stdout).strip()}"
        )

    try:
        release_data = json.loads(rel_proc.stdout)
    except ValueError as exc:
        raise RuntimeError(
            f"Invalid JSON returned for release '{tag}' on {resolved_repo}: {exc}"
        ) from exc

    asset_id: Any = None
    for item in release_data.get("assets", []) or []:
        if isinstance(item, dict) and item.get("name") == asset_name:
            asset_id = item.get("id")
            break

    if asset_id is None:
        return {
            "repo": resolved_repo,
            "tag": tag,
            "asset": asset_name,
            "deleted": False,
            "already_absent": True,
        }

    del_proc = _run_cmd(
        ["gh", "api", "-X", "DELETE", f"repos/{resolved_repo}/releases/assets/{asset_id}"],
        cwd=cwd,
    )
    if del_proc.returncode == 0:
        return {
            "repo": resolved_repo,
            "tag": tag,
            "asset": asset_name,
            "deleted": True,
            "already_absent": False,
        }
    del_combined = f"{del_proc.stdout}\n{del_proc.stderr}"
    if _is_not_found(del_combined):
        return {
            "repo": resolved_repo,
            "tag": tag,
            "asset": asset_name,
            "deleted": False,
            "already_absent": True,
        }
    raise RuntimeError(
        f"Failed to delete asset '{asset_name}' (id={asset_id}) on {resolved_repo}: "
        f"{(del_proc.stderr or del_proc.stdout).strip()}"
    )


def delete_asset(
    asset_name: str,
    *,
    repo: str | None = None,
    tag: str = DEFAULT_RELEASE_TAG,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Idempotently delete a GitHub Release asset (404/absent counts as success)."""
    resolved_repo = resolve_repo(repo, cwd=cwd)
    clean_tag = tag.strip()
    clean_asset = (asset_name or "").strip()
    if not clean_asset or "/" in clean_asset or any(ch.isspace() for ch in clean_asset):
        raise ValueError(f"Invalid asset name: {asset_name!r}")

    proc = _run_cmd(
        [
            "gh",
            "release",
            "delete-asset",
            clean_tag,
            clean_asset,
            "--yes",
            "-R",
            resolved_repo,
        ],
        cwd=cwd,
    )
    if proc.returncode == 0:
        return {
            "repo": resolved_repo,
            "tag": clean_tag,
            "asset": clean_asset,
            "deleted": True,
            "already_absent": False,
        }

    combined = f"{proc.stdout}\n{proc.stderr}"
    if _is_not_found(combined):
        return {
            "repo": resolved_repo,
            "tag": clean_tag,
            "asset": clean_asset,
            "deleted": False,
            "already_absent": True,
        }

    if _is_graphql_forbidden(combined):
        return _delete_asset_via_rest(resolved_repo, clean_tag, clean_asset, cwd=cwd)

    raise RuntimeError(
        f"Failed to delete asset '{clean_asset}' from release '{clean_tag}' on "
        f"{resolved_repo}: {(proc.stderr or proc.stdout).strip()}"
    )


def _save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _load_base_topic_ids(base_ref: str, repo_root: Path) -> set[str]:
    proc = _run_cmd(["git", "show", f"{base_ref}:topics.json"], cwd=repo_root)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Could not read topics.json from {base_ref}: {(proc.stderr or proc.stdout).strip()}"
        )
    data = json.loads(proc.stdout)
    return {
        str(t.get("id") or "").strip()
        for t in data.get("topics", [])
        if isinstance(t, dict) and str(t.get("id") or "").strip()
    }


def _sync_ledger_entries(
    ledger_path: Path,
    updates_by_id: dict[str, dict[str, Any]],
) -> None:
    if not updates_by_id or not ledger_path.is_file():
        return
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    if not isinstance(ledger, dict) or not isinstance(ledger.get("posts"), list):
        return
    changed = False
    for entry in ledger["posts"]:
        if not isinstance(entry, dict):
            continue
        tid = str(entry.get("id") or "").strip()
        if tid in updates_by_id:
            entry.update(updates_by_id[tid])
            changed = True
    if changed:
        _save_json(ledger_path, ledger)


def stage_topic_to_release(
    *,
    topics_file: Path = Path("topics.json"),
    ledger_file: Path | None = None,
    topic_id: str | None = None,
    repo: str | None = None,
    tag: str = DEFAULT_RELEASE_TAG,
    remove_local: bool = False,
    repo_root: Path | None = None,
    base_ref: str | None = None,
) -> dict[str, Any]:
    """Upload pending topic local image(s) to media-staging and rewrite queue entries."""
    root = (repo_root or topics_file.resolve().parent).resolve()
    effective_ledger = (
        ledger_file
        if ledger_file is not None
        else (root / ".agents" / "state" / "ledger.json")
    )
    resolved_repo = resolve_repo(repo, cwd=root)
    clean_tag = tag.strip()

    topics_data = json.loads(topics_file.read_text(encoding="utf-8"))
    topics_list = topics_data.get("topics", [])
    if not isinstance(topics_list, list):
        raise ValueError(f"Invalid topics file structure in {topics_file}")

    base_ids: set[str] | None = None
    if base_ref:
        base_ids = _load_base_topic_ids(base_ref, root)

    targets: list[dict[str, Any]] = []
    if topic_id is not None:
        matched = next(
            (
                t
                for t in topics_list
                if isinstance(t, dict) and str(t.get("id") or "").strip() == topic_id
            ),
            None,
        )
        if matched is None:
            raise ValueError(f"Topic id {topic_id!r} not found in {topics_file}.")
        if matched.get("status") != "pending":
            raise ValueError(
                f"Topic {topic_id!r} must be 'pending' to stage (got {matched.get('status')!r})."
            )
        img_rel = str(matched.get("image_path") or "").strip()
        img_url = str(matched.get("image_url") or "").strip()
        if not img_rel:
            if img_url.startswith("https://"):
                return {
                    "staged_count": 0,
                    "staged": [],
                    "repo": resolved_repo,
                    "tag": clean_tag,
                }
            raise ValueError(
                f"Pending topic {topic_id!r} has neither image_path nor image_url."
            )
        targets.append(matched)
    else:
        for topic in topics_list:
            if not isinstance(topic, dict):
                continue
            if topic.get("status") != "pending":
                continue
            tid = str(topic.get("id") or "").strip()
            if base_ids is not None and tid in base_ids:
                continue
            if str(topic.get("image_path") or "").strip():
                targets.append(topic)

    if not targets:
        return {
            "staged_count": 0,
            "staged": [],
            "repo": resolved_repo,
            "tag": clean_tag,
        }

    ensure_release(repo=resolved_repo, tag=clean_tag, cwd=root)

    staged_results: list[dict[str, Any]] = []
    local_paths_to_remove: list[Path] = []
    ledger_updates: dict[str, dict[str, Any]] = {}

    for topic in targets:
        tid = str(topic.get("id") or "").strip()
        raw_img = str(topic.get("image_path") or "").strip()
        img_path = Path(raw_img)
        abs_img = img_path if img_path.is_absolute() else (root / img_path)
        if not abs_img.is_file():
            raise ValueError(f"Topic {tid!r} image file not found: {abs_img}")

        asset_name = abs_img.name
        if not ASSET_NAME_RE.fullmatch(asset_name):
            asset_name = f"{_sanitize_asset_stem(tid)}.jpg"

        uploaded = upload_asset(
            abs_img,
            repo=resolved_repo,
            tag=clean_tag,
            asset_name=asset_name,
            ensure=False,
            cwd=root,
        )
        topic["image_url"] = uploaded["url"]
        topic["release_tag"] = clean_tag
        topic["release_asset"] = uploaded["asset"]
        topic["image_path"] = ""
        topic["media_cleaned"] = False

        local_paths_to_remove.append(abs_img)
        ledger_updates[tid] = {
            "image_url": uploaded["url"],
            "release_tag": clean_tag,
            "release_asset": uploaded["asset"],
            "media_cleaned": False,
        }
        staged_results.append(
            {
                "id": tid,
                "previous_image_path": raw_img,
                "image_url": uploaded["url"],
                "release_tag": clean_tag,
                "release_asset": uploaded["asset"],
            }
        )

    _save_json(topics_file, topics_data)
    _sync_ledger_entries(effective_ledger, ledger_updates)

    if remove_local:
        still_referenced: set[Path] = set()
        for topic in topics_list:
            if not isinstance(topic, dict):
                continue
            rem = str(topic.get("image_path") or "").strip()
            if rem:
                p = Path(rem)
                still_referenced.add((p if p.is_absolute() else root / p).resolve())
        for abs_img in local_paths_to_remove:
            if abs_img.resolve() not in still_referenced and abs_img.is_file():
                abs_img.unlink()

    return {
        "staged_count": len(staged_results),
        "staged": staged_results,
        "repo": resolved_repo,
        "tag": clean_tag,
    }


def _parse_utc_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def _has_confirmed_post_id(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    return bool(str(value).strip())


def _collect_repo_release_assets(
    topic: dict[str, Any],
    resolved_repo: str,
) -> list[tuple[str, str]]:
    """Return deduplicated (tag, asset) pairs belonging strictly to resolved_repo."""
    topic_tag = str(topic.get("release_tag") or "").strip()
    cover_tag = str(topic.get("cover_release_tag") or topic_tag or DEFAULT_RELEASE_TAG).strip()
    default_topic_tag = topic_tag or DEFAULT_RELEASE_TAG

    collected: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    foreign_assets: set[str] = set()

    def _add(tag_name: str, asset_name: str) -> None:
        clean_t = tag_name.strip()
        clean_a = asset_name.strip()
        if not clean_t or not clean_a:
            return
        key = (clean_t, clean_a)
        if key not in seen:
            seen.add(key)
            collected.append(key)

    for url_field in ("image_url", "video_url", "cover_url"):
        raw_url = str(topic.get(url_field) or "").strip()
        if not raw_url:
            continue
        parsed = parse_release_download_url(raw_url)
        if parsed is None:
            continue
        if parsed["repo"].lower() != resolved_repo.lower():
            foreign_assets.add(parsed["asset"])
            continue
        if parsed["tag"] == DEFAULT_RELEASE_TAG or (topic_tag and parsed["tag"] == topic_tag):
            _add(parsed["tag"], parsed["asset"])

    release_asset = str(topic.get("release_asset") or "").strip()
    if release_asset and release_asset not in foreign_assets:
        _add(default_topic_tag, release_asset)

    cover_release_asset = str(topic.get("cover_release_asset") or "").strip()
    if cover_release_asset and cover_release_asset not in foreign_assets:
        _add(cover_tag or DEFAULT_RELEASE_TAG, cover_release_asset)

    return collected


def cleanup_expired_assets(
    *,
    topics_file: Path = Path("topics.json"),
    ledger_file: Path | None = None,
    repo: str | None = None,
    retention_days: float = DEFAULT_RETENTION_DAYS,
    now_utc: datetime | None = None,
    dry_run: bool = False,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Delete media-staging release assets for confirmed posted topics past retention."""
    if retention_days < 0:
        raise ValueError(f"retention_days must be >= 0 (got {retention_days}).")

    root = (repo_root or topics_file.resolve().parent).resolve()
    effective_ledger = (
        ledger_file
        if ledger_file is not None
        else (root / ".agents" / "state" / "ledger.json")
    )
    resolved_repo = resolve_repo(repo, cwd=root)
    current_utc = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = current_utc - timedelta(days=retention_days)
    cleaned_at = current_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    topics_data = json.loads(topics_file.read_text(encoding="utf-8"))
    topics_list = topics_data.get("topics", [])
    if not isinstance(topics_list, list):
        raise ValueError(f"Invalid topics file structure in {topics_file}")

    eligible: list[tuple[dict[str, Any], list[tuple[str, str]]]] = []
    active_assets: set[tuple[str, str]] = set()

    for topic in topics_list:
        if not isinstance(topic, dict):
            continue
        assets = _collect_repo_release_assets(topic, resolved_repo)
        if not assets:
            continue
        status = str(topic.get("status") or "").strip().lower()
        published_dt = _parse_utc_timestamp(topic.get("published_at"))
        is_eligible = (
            status == "posted"
            and _has_confirmed_post_id(topic.get("post_id"))
            and published_dt is not None
            and published_dt <= cutoff
            and topic.get("media_cleaned") is not True
        )
        if is_eligible:
            eligible.append((topic, assets))
        else:
            active_assets.update(assets)

    cleaned_topic_ids: list[str] = []
    deleted_assets: list[dict[str, Any]] = []
    ledger_updates: dict[str, dict[str, Any]] = {}

    for topic, assets in eligible:
        tid = str(topic.get("id") or "").strip()
        for tag_name, asset_name in assets:
            if (tag_name, asset_name) in active_assets:
                continue
            if dry_run:
                deleted_assets.append(
                    {
                        "topic_id": tid,
                        "repo": resolved_repo,
                        "tag": tag_name,
                        "asset": asset_name,
                        "dry_run": True,
                    }
                )
            else:
                res = delete_asset(
                    asset_name,
                    repo=resolved_repo,
                    tag=tag_name,
                    cwd=root,
                )
                deleted_assets.append({"topic_id": tid, **res})

        cleaned_topic_ids.append(tid)
        if not dry_run:
            topic["media_cleaned"] = True
            topic["media_cleaned_at"] = cleaned_at
            ledger_updates[tid] = {
                "media_cleaned": True,
                "media_cleaned_at": cleaned_at,
            }

    if not dry_run and cleaned_topic_ids:
        _save_json(topics_file, topics_data)
        _sync_ledger_entries(effective_ledger, ledger_updates)

    return {
        "dry_run": dry_run,
        "repo": resolved_repo,
        "retention_days": retention_days,
        "cleaned_count": len(cleaned_topic_ids),
        "cleaned_topic_ids": cleaned_topic_ids,
        "deleted_assets": deleted_assets,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Stage and clean up TKS News Instagram assets on GitHub Releases."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ensure = sub.add_parser("ensure", help="Create rolling media-staging release if missing.")
    p_ensure.add_argument("--repo", default=None, help="GitHub OWNER/REPO.")
    p_ensure.add_argument("--tag", default=DEFAULT_RELEASE_TAG)

    p_upload = sub.add_parser("upload", help="Upload a .jpg/.mp4/.mov asset and print its URL.")
    p_upload.add_argument("file", type=Path, help="Local asset file (.jpg, .mp4, or .mov).")
    p_upload.add_argument("--repo", default=None, help="GitHub OWNER/REPO.")
    p_upload.add_argument("--tag", default=DEFAULT_RELEASE_TAG)
    p_upload.add_argument("--name", default=None, help="Optional remote asset filename override.")

    p_stage = sub.add_parser(
        "stage-topic",
        help="Upload pending topic image(s) to media-staging and rewrite topics.json.",
    )
    p_stage.add_argument("--topic-id", default=None, help="Specific pending topic id to stage.")
    p_stage.add_argument("--topics-file", type=Path, default=Path("topics.json"))
    p_stage.add_argument("--ledger-file", type=Path, default=None)
    p_stage.add_argument("--repo-root", type=Path, default=None)
    p_stage.add_argument("--repo", default=None, help="GitHub OWNER/REPO.")
    p_stage.add_argument("--tag", default=DEFAULT_RELEASE_TAG)
    p_stage.add_argument("--base", dest="base_ref", default=None, help="Skip topics present in base git ref.")
    p_stage.add_argument("--remove-local", action="store_true", help="Delete local image after upload.")

    p_delete = sub.add_parser("delete", help="Idempotently delete a release asset.")
    p_delete.add_argument("asset", help="Asset filename on the release.")
    p_delete.add_argument("--repo", default=None, help="GitHub OWNER/REPO.")
    p_delete.add_argument("--tag", default=DEFAULT_RELEASE_TAG)

    p_cleanup = sub.add_parser(
        "cleanup",
        help="Delete release assets for confirmed posted topics older than retention window.",
    )
    p_cleanup.add_argument("--topics-file", type=Path, default=Path("topics.json"))
    p_cleanup.add_argument("--ledger-file", type=Path, default=None)
    p_cleanup.add_argument("--repo-root", type=Path, default=None)
    p_cleanup.add_argument("--repo", default=None, help="GitHub OWNER/REPO.")
    p_cleanup.add_argument(
        "--retention-days",
        type=float,
        default=DEFAULT_RETENTION_DAYS,
        help=f"Days to retain published assets before deletion (default: {DEFAULT_RETENTION_DAYS}).",
    )
    p_cleanup.add_argument("--dry-run", action="store_true", help="Preview deletions without mutating state.")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "ensure":
            result = ensure_release(repo=args.repo, tag=args.tag)
            print(json.dumps(result, indent=2))
            return 0
        if args.command == "upload":
            uploaded = upload_asset(
                args.file,
                repo=args.repo,
                tag=args.tag,
                asset_name=args.name,
            )
            print(uploaded["url"])
            return 0
        if args.command == "stage-topic":
            result = stage_topic_to_release(
                topics_file=args.topics_file,
                ledger_file=args.ledger_file,
                topic_id=args.topic_id,
                repo=args.repo,
                tag=args.tag,
                remove_local=args.remove_local,
                repo_root=args.repo_root,
                base_ref=args.base_ref,
            )
            print(json.dumps(result, indent=2))
            return 0
        if args.command == "delete":
            result = delete_asset(args.asset, repo=args.repo, tag=args.tag)
            print(json.dumps(result, indent=2))
            return 0
        if args.command == "cleanup":
            result = cleanup_expired_assets(
                topics_file=args.topics_file,
                ledger_file=args.ledger_file,
                repo=args.repo,
                retention_days=args.retention_days,
                dry_run=args.dry_run,
                repo_root=args.repo_root,
            )
            print(json.dumps(result, indent=2))
            return 0
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"release_media error: {exc}", file=sys.stderr)
        return 1

    print(f"Unknown command: {args.command}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
