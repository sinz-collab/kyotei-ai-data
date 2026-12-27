from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from build_site_data import entry_lines, parse_racers
from tide_type_parser import add_tide_type


HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "venues.json"
SECURITY_CHALLENGE_EXIT = 86

OFFICIAL_VENUE_CODES = {
    "kiryu": "01",
    "toda": "02",
    "heiwajima": "04",
    "tokoname": "08",
    "biwako": "11",
    "naruto": "14",
    "shimonoseki": "19",
    "wakamatsu": "20",
    "ashiya": "21",
    "fukuoka": "22",
    "karatsu": "23",
    "omura": "24",
}


class RequestFailed(RuntimeError):
    def __init__(self, errors: list[str], http_status: int | None = None):
        super().__init__("; ".join(errors))
        self.errors = errors
        self.http_status = http_status


def today_jst() -> str:
    return datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%Y-%m-%d")


def load_venue(slug: str) -> dict:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    for venue in config["venues"]:
        if venue["slug"] == slug:
            return venue
    raise ValueError(f"unknown venue: {slug}")


def request_text(url: str, timeout: int = 30, attempts: int = 3) -> tuple[str, str]:
    errors = []
    http_status = None
    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126 Safari/537.36"
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.geturl(), response.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if isinstance(exc, urllib.error.HTTPError):
                http_status = exc.code
            errors.append(f"attempt={attempt}:{type(exc).__name__}:{exc}")
            print(f"[http retry] url={url} {errors[-1]}", flush=True)
            if attempt < attempts:
                time.sleep(5 * attempt)
    raise RequestFailed(errors, http_status=http_status)


def venue_is_open(slug: str, date: str) -> dict:
    venue_code = OFFICIAL_VENUE_CODES[slug]
    compact_date = date.replace("-", "")
    url = (
        "https://www.boatrace.jp/owpc/pc/race/racelist"
        f"?rno=1&jcd={venue_code}&hd={compact_date}"
    )
    try:
        final_url, html = request_text(url)
    except RequestFailed as exc:
        reason = (
            f"precheck_failed:http_{exc.http_status}"
            if exc.http_status is not None
            else "precheck_failed:request"
        )
        return {
            "open": False,
            "reason": reason,
            "url": url,
            "source": "BOAT RACE official",
            "httpStatus": exc.http_status,
            "error": str(exc),
        }
    except Exception as exc:
        return {
            "open": False,
            "reason": f"precheck_failed:{type(exc).__name__}",
            "url": url,
            "source": "BOAT RACE official",
            "error": f"{type(exc).__name__}:{exc}",
        }
    body_markers = ("出走表", "ボートレーサー", "モーター")
    is_open = all(marker in html for marker in body_markers)
    return {
        "open": is_open,
        "reason": "race_page_found" if is_open else "not_scheduled",
        "url": url,
        "final_url": final_url,
        "source": "BOAT RACE official",
    }


def split_values(value: object) -> list[str]:
    return [part for part in re.split(r"\s+", str(value).strip()) if part]


def next_day_tide_from_tables(tables: list, date: str) -> dict | None:
    """Read tomorrow's events from the same source's monthly forecast table."""
    target = datetime.strptime(date, "%Y-%m-%d") + timedelta(days=1)
    pattern = rf"^0?{target.month}月\s*0?{target.day}日"
    for table in tables:
        if table.shape[1] < 5:
            continue
        for row in table.itertuples(index=False, name=None):
            if not re.match(pattern, str(row[0]).strip()):
                continue
            events = []
            for kind, time_cell, level_cell in (("満潮", row[1], row[2]), ("干潮", row[3], row[4])):
                times = re.findall(r"\b(\d{1,2}:\d{2})\b", str(time_cell))
                levels = re.findall(r"(-?\d+)\s*cm", str(level_cell))
                if len(times) != len(levels):
                    return None
                for time_text, level in zip(times, levels):
                    hour, minute = map(int, time_text.split(":"))
                    if not (0 <= hour < 24 and 0 <= minute < 60):
                        return None
                    events.append({"type": kind, "time": time_text, "level": int(level)})
            if events:
                events.sort(key=lambda item: tuple(map(int, item["time"].split(":"))))
                return {"date": target.date().isoformat(), "events": events}
    return None


def fetch_tide(venue: dict, date: str, output_dir: Path) -> dict:
    url = venue.get("tide_url", "")
    if not url:
        return {"status": "not_configured"}
    try:
        _, html = request_text(url)
        tables = pd.read_html(StringIO(html))
        if len(tables) < 2:
            raise ValueError("tide table not found")
        table = tables[1]
        times = sum((split_values(table.iloc[0, col]) for col in range(1, min(5, table.shape[1]))), [])
        types = sum((split_values(table.iloc[1, col]) for col in range(1, min(5, table.shape[1]))), [])
        levels = sum((split_values(table.iloc[2, col]) for col in range(1, min(5, table.shape[1]))), [])
        events = []
        for kind, time_text, level_text in zip(types, times, levels):
            match = re.search(r"-?\d+", level_text)
            if re.fullmatch(r"\d{1,2}:\d{2}", time_text) and match:
                events.append({"type": kind, "time": time_text, "level": int(match.group(0))})
        events.sort(key=lambda item: tuple(map(int, item["time"].split(":"))))
        if not events:
            raise ValueError("tide events not found")
        payload = {
            "status": "ok",
            "title": f"{venue['name']} タイドグラフ",
            "date": date,
            "source": "潮見表",
            "sourceUrl": url,
            "events": events,
            "summary": " / ".join(
                f"{item['time']} {item['type']} {item['level']}cm" for item in events
            ),
            "raceNotes": {},
        }
        
        payload = add_tide_type(payload, html, date)
        if venue.get("slug") == "wakamatsu":
            next_day = next_day_tide_from_tables(tables, date)
            if next_day:
                payload["nextDay"] = next_day
        
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "tide_today.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return {"status": "ok", "events": len(events)}
    except Exception as exc:
        return {"status": "failed", "reason": f"{type(exc).__name__}:{exc}", "url": url}


def biwako_entry_is_valid(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        return len(parse_racers(entry_lines(path))) == 6
    except (OSError, ValueError, IndexError):
        return False


def count_entries(output_dir: Path, slug: str = "") -> int:
    race_dir = output_dir / "races"
    count = 0
    for race_no in range(1, 13):
        path = race_dir / f"race_{race_no:02d}_entry.txt"
        if slug == "biwako":
            valid = biwako_entry_is_valid(path)
        else:
            valid = path.exists() and path.stat().st_size > 500
        if valid:
            count += 1
    return count


def first_incomplete_race(output_dir: Path, slug: str = "") -> int:
    """Resume after the validated contiguous prefix in a recovery cache."""
    race_dir = output_dir / "races"
    for race_no in range(1, 13):
        entry_path = race_dir / f"race_{race_no:02d}_entry.txt"
        entry_valid = (
            biwako_entry_is_valid(entry_path)
            if slug == "biwako"
            else entry_path.is_file() and entry_path.stat().st_size > 500
        )
        companion_files = (
            race_dir / f"race_{race_no:02d}_data.txt",
            race_dir / f"race_{race_no:02d}_motor.txt",
        )
        if not entry_valid or any(
            not path.is_file() or path.stat().st_size == 0
            for path in companion_files
        ):
            return race_no
    return 13


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--venue", required=True)
    parser.add_argument("--date", default=today_jst())
    parser.add_argument("--root", default="work/races")
    args = parser.parse_args()

    venue = load_venue(args.venue)
    root = Path(args.root).resolve()
    output_dir = root / venue["name"] / args.date.replace("-", "")
    status = {
        "slug": venue["slug"],
        "name": venue["name"],
        "date": args.date,
        "open": False,
        "entryCount": 0,
        "fetchAttempts": [],
    }

    precheck = venue_is_open(venue["slug"], args.date)
    status["precheck"] = precheck
    if not precheck["open"]:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "fetch_status.json").write_text(
            json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(status, ensure_ascii=False))
        return 1 if str(precheck.get("reason", "")).startswith("precheck_failed:") else 0

    command = [
        sys.executable,
        str(HERE / "boaters_fetch.py"),
        "--stadium",
        venue["slug"],
        "--date",
        args.date,
        "--root",
        str(root),
        "--wait",
        "4",
        "--click-wait",
        "1.2",
        "--abort-after-empty-entries",
        "2",
    ]
    start_race = first_incomplete_race(output_dir, venue["slug"])
    if start_race > 12:
        status.update(
            {
                "open": True,
                "entryCount": 12,
                "fetchReturnCode": 0,
                "fetchAttempts": [],
                "tide": {"status": "reused"},
                "cacheReused": True,
            }
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "fetch_status.json").write_text(
            json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(status, ensure_ascii=False))
        return 0
    if start_race <= 12:
        command.extend(["--start-race", str(start_race)])
        if start_race > 1:
            print(
                f"[fetch resume] venue={venue['slug']} start_race={start_race}",
                flush=True,
            )
    entry_count = 0
    return_code = 1
    for attempt in range(1, 3):
        print(f"[fetch start] venue={venue['slug']} date={args.date} attempt={attempt}", flush=True)
        try:
            process = subprocess.run(
                command,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=900,
            )
            return_code = process.returncode
            error = "" if return_code == 0 else f"fetch_process_exit_{return_code}"
        except subprocess.TimeoutExpired:
            return_code = 124
            error = "timeout_after_900_seconds"
        except Exception as exc:
            return_code = 1
            error = f"{type(exc).__name__}:{exc}"
        entry_count = count_entries(output_dir, venue["slug"])
        attempt_result = {
            "attempt": attempt,
            "returnCode": return_code,
            "entryCount": entry_count,
            "error": error,
        }
        status["fetchAttempts"].append(attempt_result)
        print(f"[fetch result] {json.dumps(attempt_result, ensure_ascii=False)}", flush=True)
        if return_code == SECURITY_CHALLENGE_EXIT:
            break
        if return_code == 0 and entry_count == 12:
            break
        # A hard fetcher failure with no usable entries is not improved by
        # immediately repeating the same blocked browser session. The resume
        # workflow retries this venue later without touching successful ones.
        if return_code != 0 and entry_count == 0:
            break
        if attempt < 2:
            time.sleep(20)

    tide = (
        {"status": "skipped", "reason": "security_challenge"}
        if return_code == SECURITY_CHALLENGE_EXIT
        else fetch_tide(venue, args.date, output_dir)
    )
    status.update(
        {
            "open": return_code == 0 and entry_count == 12,
            "entryCount": entry_count,
            "fetchReturnCode": return_code,
            "tide": tide,
        }
    )
    if not status["open"]:
        status["failure"] = {
            "reason": (
                "security_challenge"
                if return_code == SECURITY_CHALLENGE_EXIT
                else "fetch_incomplete"
            ),
            "source": "boaters-boatrace.com",
            "returnCode": return_code,
            "entryCount": entry_count,
        }
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "fetch_status.json").write_text(
        json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(status, ensure_ascii=False))
    if return_code == SECURITY_CHALLENGE_EXIT:
        return SECURITY_CHALLENGE_EXIT
    return 0 if status["open"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
