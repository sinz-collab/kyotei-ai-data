from __future__ import annotations

import argparse
import json
import math
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from apply_karatsu_v1 import ENGINE_ID, atomic_write_json, site_prediction


REQUIRED_LIVE_DOCUMENTS = ("direct", "exhibition", "original_exhibition")


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def complete_live_documents(race_dir: Path) -> dict[str, dict] | None:
    documents: dict[str, dict] = {}
    for name in REQUIRED_LIVE_DOCUMENTS:
        path = race_dir / f"{name}.json"
        if not path.is_file():
            return None
        document = load_json(path)
        if document.get("complete") is not True or document.get("status") != "complete":
            return None
        if not isinstance(document.get("data"), dict):
            return None
        documents[name] = document

    def six_lanes(rows: list[dict]) -> bool:
        try:
            return len(rows) == 6 and {int(row.get("lane")) for row in rows} == set(range(1, 7))
        except (AttributeError, TypeError, ValueError):
            return False

    direct = documents["direct"]["data"]
    if not six_lanes(direct.get("racers") or []):
        return None
    if sorted(direct.get("actual_entry") or []) != list(range(1, 7)):
        return None
    if not six_lanes(documents["exhibition"]["data"].get("entries") or []):
        return None
    if not six_lanes(documents["original_exhibition"]["data"].get("entries") or []):
        return None
    original = documents["original_exhibition"]["data"]
    if original.get("lap_time_missing") is True:
        def positive(value):
            try:
                n = float(value)
                return math.isfinite(n) and n > 0
            except (TypeError, ValueError):
                return False
        rows = original["entries"]
        ex_rows = documents["exhibition"]["data"]["entries"]
        if not any(row.get("lap_time") is None for row in rows):
            return None
        if not all(positive(row.get(k)) for row in rows for k in ("turn_time", "straight_time")):
            return None
        if not all(positive(row.get("exhibition_time")) for row in ex_rows):
            return None
    return documents


def before_cutoff(documents: dict, target_date: str, race_no: int, deadline: str) -> bool:
    try:
        cutoff = datetime.fromisoformat(f"{target_date}T{deadline}:00").replace(tzinfo=ZoneInfo("Asia/Tokyo"))
        for d in documents.values():
            if d.get("venue") != "karatsu" or d.get("date") != target_date or int(d.get("race_no")) != race_no or d.get("deadline") != deadline:
                return False
            captured = datetime.fromisoformat(str(d.get("fetched_at") or "").replace("Z", "+00:00"))
            if captured.tzinfo is None or captured >= cutoff or captured.astimezone(cutoff.tzinfo).date().isoformat() != target_date:
                return False
        return True
    except (TypeError, ValueError):
        return False


def probability_map(prediction: dict, position: str) -> dict[str, float]:
    source = prediction.get(position)
    if not isinstance(source, dict):
        source = (prediction.get("probabilities") or {}).get(position)
    if not isinstance(source, dict):
        raise RuntimeError(f"karatsu_probability_missing:{position}")
    values = {}
    for lane in range(1, 7):
        value = source.get(str(lane), source.get(lane))
        if not isinstance(value, (int, float)):
            raise RuntimeError(f"karatsu_probability_invalid:{position}:{lane}")
        values[str(lane)] = float(value)
    if not 99.0 <= sum(values.values()) <= 101.0:
        raise RuntimeError(f"karatsu_probability_sum_invalid:{position}")
    return values


def prediction_snapshot(prediction: dict, stage: str, generated_at: str | None) -> dict:
    return {
        "snapshotVersion": "karatsu_prediction_snapshot_v1",
        "stage": stage,
        "generatedAt": generated_at,
        "engine": prediction.get("engine"),
        "engineVersion": prediction.get("engineVersion"),
        "sab": prediction.get("sab"),
        "probabilities": {
            key: probability_map(prediction, key)
            for key in ("win", "second", "third")
        },
        "ai": deepcopy(prediction.get("ai") or []),
        "aiUpset": deepcopy(prediction.get("aiUpset") or []),
        "normalTickets": deepcopy(prediction.get("normalTickets") or []),
        "lane1FlyProbability": prediction.get("lane1FlyProbability"),
        "flyPrediction": deepcopy(prediction.get("flyPrediction") or {}),
    }


def append_history(final: dict, morning: dict, previous: Any, generated_at: str) -> None:
    history = deepcopy(
        previous.get("prediction_history")
        if isinstance(previous, dict)
        else {}
    )
    if not isinstance(history, dict):
        history = {}
    if not isinstance(history.get("morning"), list) or not history["morning"]:
        history["morning"] = [prediction_snapshot(morning, "morning", None)]
    live = history.get("live")
    if not isinstance(live, list):
        live = []
    snapshot = prediction_snapshot(final, "final", generated_at)
    if not live or live[-1] != snapshot:
        live.append(snapshot)
    history["live"] = live
    final["prediction_history"] = history


def probability_review(morning: dict, final: dict) -> dict:
    morning_maps = {
        position: probability_map(morning, position)
        for position in ("win", "second", "third")
    }
    final_maps = {
        position: probability_map(final, position)
        for position in ("win", "second", "third")
    }
    review = {}
    for lane in range(1, 7):
        key = str(lane)
        review[key] = {}
        for position, label in (("win", "Win"), ("second", "Second"), ("third", "Third")):
            before = morning_maps[position][key]
            after = final_maps[position][key]
            review[key][f"morning{label}"] = before
            review[key][position] = after
            review[key][f"delta{label}"] = round(after - before, 1)
    return review


def apply_live_race(payload: dict, race_no: int, documents: dict[str, dict]) -> dict:
    races = payload.get("races") or []
    race = next((item for item in races if int(item.get("race") or 0) == race_no), None)
    if race is None:
        raise RuntimeError(f"karatsu_race_missing:{race_no}")

    previous = race.get("prediction")
    morning = deepcopy(race.get("predictionPre") or previous or (payload.get("preds") or {}).get(str(race_no)))
    if not isinstance(morning, dict) or morning.get("engine") != ENGINE_ID:
        raise RuntimeError(f"karatsu_morning_prediction_missing:{race_no}")

    direct = documents["direct"]["data"]
    exhibition = documents["exhibition"]["data"]
    original = documents["original_exhibition"]["data"]
    generated_at = max(
        str(document.get("fetched_at") or "")
        for document in documents.values()
    )
    if generated_at:
        datetime.fromisoformat(generated_at)

    race["live"] = {
        **deepcopy(race.get("live") or {}),
        "actual_entry": deepcopy(direct.get("actual_entry") or []),
        "entry_changed": bool(direct.get("entry_changed")),
        "weather": {
            "weather": direct.get("weather"),
            "air_temperature": direct.get("air_temperature"),
            "water_temperature": direct.get("water_temperature"),
            "wind_direction": direct.get("wind_direction"),
            "wind_speed": direct.get("wind_speed"),
            "wave_height": direct.get("wave_height"),
        },
        "exhibition": deepcopy(exhibition),
        "original": deepcopy(original),
    }

    final = site_prediction(payload, race, live_fetched_at=generated_at)
    final.update({
        "phase": "final",
        "finalPredictionStatus": "complete",
        "generatedAt": generated_at,
        "predictionStage": {
            "code": "final",
            "label": "本予想",
            "badge": "本予想",
            "statusText": "直前・展示・オリ展示を反映して唐津v1.2で再精査済み",
        },
        "probabilityReviewStatus": "reviewed",
        "probabilityFlow": {
            "required": True,
            "baseApplied": True,
            "realtimeApplied": True,
            "reviewed": True,
            "adjustedRequired": True,
        },
        "liveInput": {
            "required": list(REQUIRED_LIVE_DOCUMENTS),
            "complete": True,
            "fetchedAt": generated_at,
        },
    })
    if original.get("lap_time_missing") is True:
        final["predictionStage"]["statusText"] += "（一周欠損：直線・回り足・展示で代替評価）"
        final["liveInput"]["lapTimeMissing"] = True
    final["probabilityReview"] = probability_review(morning, final)
    append_history(final, morning, previous, generated_at)

    race["predictionPre"] = morning
    race["predictionFinal"] = deepcopy(final)
    race["prediction"] = deepcopy(final)
    predictions = payload.setdefault("preds", {})
    predictions[str(race_no)] = deepcopy(final)
    payload["predictionStatus"] = "ready"
    payload["predictionReason"] = ""
    return final


def run(target_date: str, race_no: int, data_root: Path, race_dir: Path) -> dict:
    compact = target_date.replace("-", "")
    dated_path = data_root / "venues" / "karatsu" / f"{compact}.json"
    latest_path = dated_path.with_name("latest.json")
    payload = load_json(dated_path)
    if payload.get("venueId") != "karatsu" or payload.get("date") != target_date:
        raise RuntimeError("karatsu_payload_identity_invalid")

    documents = complete_live_documents(race_dir)
    if documents is None:
        return {"status": "skipped", "reason": "required_live_data_incomplete", "race": race_no}

    race = next((item for item in payload.get("races") or [] if int(item.get("race") or 0) == race_no), None)
    if not race or not before_cutoff(documents, target_date, race_no, str(race.get("deadline") or "")):
        return {"status": "skipped", "reason": "live_input_cutoff_or_identity_invalid", "race": race_no}

    final = apply_live_race(payload, race_no, documents)
    atomic_write_json(dated_path, payload)
    atomic_write_json(latest_path, payload)
    if dated_path.read_bytes() != latest_path.read_bytes():
        raise RuntimeError("karatsu_dated_latest_mismatch")
    return {
        "status": "complete",
        "race": race_no,
        "generatedAt": final["generatedAt"],
        "sab": final["sab"],
        "tickets": len(final["ai"]) + len(final["aiUpset"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True)
    parser.add_argument("--race", type=int, required=True, choices=range(1, 13))
    parser.add_argument("--data-root", type=Path, default=Path("data"))
    parser.add_argument("--live-root", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.date, args.race, args.data_root, args.live_root), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
