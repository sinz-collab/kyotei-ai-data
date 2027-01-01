"""Wakamatsu reduced-LIVE validation. Raw missing lap times remain missing."""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
LANES = set(range(1, 7))
LIVE_KINDS = ("direct", "exhibition", "original_exhibition")


def positive_time(value):
    if isinstance(value, bool):
        return False
    try:
        value = float(value)
        return math.isfinite(value) and value > 0
    except (TypeError, ValueError):
        return False


def read_wrapper(path):
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        return result if isinstance(result, dict) else {}
    except (OSError, ValueError):
        return {}


def missing_lap(original):
    rows = original.get("entries") or []
    return original.get("lap_time_missing") is True or bool(
        rows and any(not positive_time(row.get("lap_time")) for row in rows)
    )


def rows_by_lane(data):
    rows = data.get("entries") or []
    if len(rows) != 6 or any(not isinstance(row, dict) for row in rows):
        return {}
    by_lane = {row.get("lane"): row for row in rows}
    return by_lane if set(by_lane) == LANES else {}


def reduced_times(original, exhibition):
    """Comparable measured sum, not an imputed lap or an official SUM."""
    original_rows = rows_by_lane(original)
    show_rows = rows_by_lane(exhibition)
    if not original_rows or not show_rows or not missing_lap(original):
        return {}
    result = {}
    for lane in LANES:
        values = (original_rows[lane].get("turn_time"),
                  original_rows[lane].get("straight_time"),
                  show_rows[lane].get("exhibition_time"))
        if not all(positive_time(value) for value in values):
            return {}
        result[lane] = sum(float(value) for value in values)
    return result


def reduced_live_eligible(documents, target_date, deadline, race_no, *, now=None):
    """No new reduced final after closing; all measurements must predate cutoff."""
    try:
        cutoff = datetime.fromisoformat(f"{target_date}T{deadline}").replace(tzinfo=JST)
        current = (now or datetime.now(JST)).astimezone(JST)
        if current >= cutoff:
            return False
        for name in LIVE_KINDS:
            wrapper = documents[name]
            if wrapper.get("status") != "complete" or wrapper.get("complete") is not True:
                return False
            if (wrapper.get("date") != target_date or wrapper.get("venue") != "wakamatsu"
                    or wrapper.get("race_no") != race_no):
                return False
            fetched = datetime.fromisoformat(wrapper["fetched_at"])
            if fetched.tzinfo is None or not cutoff.replace(hour=0, minute=0, second=0) <= fetched <= current:
                return False
        original = documents["original_exhibition"]["data"]
        direct = documents["direct"]["data"]
        exhibition = documents["exhibition"]["data"]
        return (original.get("lap_time_missing") is True
                and sorted(direct.get("actual_entry") or []) == list(range(1, 7))
                and bool(reduced_times(original, exhibition)))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def raw_live_root(data_root):
    vps = Path("/opt/sinz-edge/data/live")
    return vps if vps.exists() else data_root / "live"
