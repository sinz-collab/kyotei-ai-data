from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from copy import deepcopy
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "engines" / "omura" / "omura_attack_v1"
if str(MODULE) not in sys.path:
    sys.path.insert(0, str(MODULE))

from omura_attack import evaluate_omura_attack  # noqa: E402


DATES = ("2026-12-04", "2026-12-05", "2026-12-06")


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def result_order(root: Path, date: str, race_no: int) -> list[int]:
    path = root / "data" / "live" / date / "omura" / f"{race_no:02d}" / "result.json"
    document = load(path)
    return [int(value) for value in (document.get("data") or {}).get("order") or []]


def old_prediction(race: dict) -> dict:
    return race.get("predictionPre") or race.get("prediction") or {}


def morning_copy(race: dict) -> dict:
    candidate = deepcopy(race)
    candidate.pop("live", None)
    # Stored post-race JSON contains final exhibition fields. Morning replay
    # removes only those fields; the saved JSON itself remains untouched.
    for racer in candidate.get("racers") or []:
        racer.pop("exhibition", None)
        racer.pop("tilt", None)
    return candidate


def brier(rows: list[dict], probability_key: str, actual_key: str) -> float:
    return round(sum(((row[probability_key] / 100.0) - row[actual_key]) ** 2 for row in rows) / len(rows), 6)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, default=ROOT / "validation" / "omura_attack_v1_20261204_06")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    source_paths = [args.root / "data" / "venues" / "omura" / f"{date.replace('-', '')}.json" for date in DATES]
    before = {path.relative_to(args.root).as_posix(): checksum(path) for path in source_paths}
    rows = []
    for date, path in zip(DATES, source_paths):
        payload = load(path)
        for race in payload["races"]:
            race_no = int(race["race"])
            order = result_order(args.root, date, race_no)
            if len(order) < 3:
                raise RuntimeError(f"missing result: {date} {race_no}R")
            morning = evaluate_omura_attack(payload, morning_copy(race), "morning")
            final = evaluate_omura_attack(payload, race, "final")
            old = old_prediction(race)
            old_win1 = float((old.get("win") or {}).get("1", 0.0))
            rows.append({
                "date": date,
                "race": race_no,
                "result": "-".join(map(str, order[:3])),
                "actual_head_fly": int(order[0] != 1),
                "actual_complete_fly": int(1 not in order[:3]),
                "old_lane1_win": round(old_win1, 1),
                "old_head_fly_proxy": round(100.0 - old_win1, 1),
                "new_morning_head_fly": morning["headFlyProbability"],
                "new_morning_complete_fly": morning["completeFlyProbability"],
                "new_final_head_fly": final["headFlyProbability"],
                "new_final_complete_fly": final["completeFlyProbability"],
                "morning_primary": morning["primaryAttacker"],
                "final_primary": final["primaryAttacker"],
                "final_linked": final["linkedAttacker"] or "",
                "final_type": final["primaryAttackType"],
                "pair_count": final["pairComparisonCount"],
                "coefficient_status": final["estimateStatus"],
            })

    after = {path.relative_to(args.root).as_posix(): checksum(path) for path in source_paths}
    if before != after:
        raise RuntimeError("historical_json_was_modified")

    csv_path = args.output / "race_comparison.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    summary = {
        "dates": list(DATES),
        "raceCount": len(rows),
        "actualHeadFlyCount": sum(row["actual_head_fly"] for row in rows),
        "actualCompleteFlyCount": sum(row["actual_complete_fly"] for row in rows),
        "brier": {
            "oldHeadFlyProxy": brier(rows, "old_head_fly_proxy", "actual_head_fly"),
            "newMorningHeadFly": brier(rows, "new_morning_head_fly", "actual_head_fly"),
            "newFinalHeadFly": brier(rows, "new_final_head_fly", "actual_head_fly"),
            "newMorningCompleteFly": brier(rows, "new_morning_complete_fly", "actual_complete_fly"),
            "newFinalCompleteFly": brier(rows, "new_final_complete_fly", "actual_complete_fly"),
        },
        "contracts": {
            "allDatesHave12R": all(sum(row["date"] == date for row in rows) == 12 for date in DATES),
            "allPairs15": all(row["pair_count"] == 15 for row in rows),
            "historicalJsonUnchanged": before == after,
            "coefficients": "provisional_unverified",
        },
        "sourceSha256": before,
    }
    (args.output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [
        "# 大村 独立飛び・攻め評価 2026-12-04〜06",
        "",
        f"- 対象: {len(rows)}R（3日×各12R）",
        f"- 実績: 頭飛び {summary['actualHeadFlyCount']}R / 完全飛び {summary['actualCompleteFlyCount']}R",
        "- 旧値: 旧エンジンに独立飛び率がないため `100 - 1号艇の1着率` を比較用代理値とした。",
        "- 係数: 研究候補・未検証。この3日分は事後確認であり、確定係数や検証済み精度としては扱わない。",
        "- 過去JSON: SHA-256比較で不変を確認。",
        "",
        "| 日付 | R | 結果 | 旧頭飛び代理 | 新朝 頭/完全 | 新直前 頭/完全 | 主攻め | 連動 |",
        "|---|---:|---|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            f"| {row['date']} | {row['race']} | {row['result']} | {row['old_head_fly_proxy']:.1f}% | "
            f"{row['new_morning_head_fly']:.1f}/{row['new_morning_complete_fly']:.1f}% | "
            f"{row['new_final_head_fly']:.1f}/{row['new_final_complete_fly']:.1f}% | "
            f"{row['final_primary']}号艇 | {str(row['final_linked']) + '号艇' if row['final_linked'] else '-'} |"
        )
    lines.extend(["", "## Brier score（参考・未検証）", ""])
    for key, value in summary["brier"].items():
        lines.append(f"- {key}: {value:.6f}")
    (args.output / "REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
