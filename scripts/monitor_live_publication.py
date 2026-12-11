from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from live_common import ROOT, load_config, resolve_root


def run(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False)


def open_venues(repo_root: Path) -> tuple[str, list[str]]:
    path = repo_root / "data" / "manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "", []
    date = str(manifest.get("date") or "")
    venues = [
        str(item.get("slug"))
        for item in manifest.get("venues") or []
        if isinstance(item, dict) and item.get("open") is True and item.get("slug")
    ]
    return date, venues


def newest_source_mtime(live_root: Path, date: str, venues: list[str]) -> float:
    date_root = live_root / date
    newest = 0.0
    for venue in venues:
        venue_root = date_root / venue
        if not venue_root.is_dir():
            continue
        for path in venue_root.rglob("*.json"):
            if path.is_file():
                newest = max(newest, path.stat().st_mtime)
    return newest


def remote_publication_time(repo_root: Path, date: str, venues: list[str]) -> float:
    paths = ["data/manifest.json"]
    for venue in venues:
        paths.extend((f"data/venues/{venue}/latest.json", f"data/live/{date}/{venue}"))
    result = run(["git", "log", "-1", "--format=%ct", "origin/main", "--", *paths], repo_root)
    try:
        return float(result.stdout.strip()) if result.returncode == 0 else 0.0
    except ValueError:
        return 0.0


def repository_has_pending_data(repo_root: Path) -> bool:
    status = run(["git", "status", "--porcelain", "--untracked-files=no"], repo_root)
    if status.returncode == 0 and status.stdout.strip():
        return True
    ahead = run(["git", "rev-list", "--count", "origin/main..HEAD"], repo_root)
    try:
        return ahead.returncode == 0 and int(ahead.stdout.strip()) > 0
    except ValueError:
        return False


def publication_stale(
    *,
    now: float,
    newest_source: float,
    remote_publication: float,
    has_pending_data: bool,
    threshold_seconds: int,
) -> bool:
    pending = has_pending_data or newest_source > remote_publication
    return pending and now - remote_publication >= threshold_seconds


def main() -> int:
    parser = argparse.ArgumentParser(description="Recover stalled LIVE publication")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--threshold-seconds", type=int, default=300)
    args = parser.parse_args()
    config = load_config()
    repo_root = resolve_root(config, "publish_repo_root")
    live_root = resolve_root(config, "live_output_root")
    if not (repo_root / ".git").is_dir():
        print("publication_monitor_repo_missing", file=sys.stderr)
        return 2

    date, venues = open_venues(repo_root)
    if not date or not venues:
        print("publication_monitor_no_open_venues")
        return 0
    newest_source = newest_source_mtime(live_root, date, venues)
    remote_time = remote_publication_time(repo_root, date, venues)
    pending = repository_has_pending_data(repo_root)
    stale = publication_stale(
        now=time.time(),
        newest_source=newest_source,
        remote_publication=remote_time,
        has_pending_data=pending,
        threshold_seconds=max(60, args.threshold_seconds),
    )
    print(json.dumps({
        "date": date,
        "open_venues": venues,
        "newest_source": newest_source,
        "remote_publication": remote_time,
        "pending": pending,
        "stale": stale,
    }, sort_keys=True))
    if not stale or not args.recover:
        return 0
    publisher = ROOT / "scripts" / "publish_live_data.py"
    recovered = subprocess.run([sys.executable, str(publisher), "--push"], cwd=ROOT, check=False)
    return recovered.returncode


if __name__ == "__main__":
    raise SystemExit(main())
