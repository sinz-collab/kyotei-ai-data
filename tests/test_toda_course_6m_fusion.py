from __future__ import annotations

import copy
import json
import math
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engines" / "toda_v5"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from toda_course_6m_fusion_v5 import apply_course_6m_win_fusion
from toda_live_review_v5 import apply_live_review
from toda_ticket_engine_v5 import marginal_second, marginal_third


def recent(course, starts, win_rate, as_of="2026-11-01", status="available"):
    return {
        "course": course,
        "starts": starts,
        "win_rate": win_rate,
        "as_of": as_of,
        "period_months": 6,
        "status": status,
    }


class TodaCourse6mFusionTests(unittest.TestCase):
    def setUp(self):
        self.win = {str(lane): value for lane, value in enumerate((40, 20, 15, 10, 8, 7), 1)}
        self.racers = [
            {
                "lane": lane,
                "entry_course": lane,
                "recent_course_6m_by_course": {
                    str(course): recent(course, 12 + lane + course, 0.05 * course + 0.02 * lane)
                    for course in range(1, 7)
                },
            }
            for lane in range(1, 7)
        ]

    def test_exact_formula_is_normalized_to_one_hundred(self):
        actual, audit = apply_course_6m_win_fusion(
            self.win, self.racers, "2026-11-27"
        )
        p = {key: value / 100.0 for key, value in self.win.items()}
        q_raw = {}
        for lane in range(1, 7):
            key = str(lane)
            row = self.racers[lane - 1]["recent_course_6m_by_course"][key]
            c = row["starts"] / (row["starts"] + 8.0)
            q_raw[key] = c * row["win_rate"] + (1.0 - c) * p[key]
        q_total = sum(q_raw.values())
        expected_unrounded = {
            key: 100.0 * (0.70 * p[key] + 0.30 * q_raw[key] / q_total)
            for key in p
        }
        self.assertAlmostEqual(sum(actual.values()), 100.0, places=9)
        for key in actual:
            self.assertLessEqual(abs(actual[key] - expected_unrounded[key]), 0.11)
        self.assertEqual(audit["method"], "course_6m_win_rate_70p_30q")
        self.assertTrue(audit["appliedOnce"])

    def test_missing_invalid_and_future_rows_fall_back_to_p(self):
        racers = copy.deepcopy(self.racers)
        racers[0].pop("recent_course_6m_by_course")
        racers[1]["recent_course_6m_by_course"]["2"]["win_rate"] = math.nan
        racers[2]["recent_course_6m_by_course"]["3"]["as_of"] = "2026-11-28"
        racers[3]["recent_course_6m_by_course"]["4"]["status"] = "unavailable"
        _, audit = apply_course_6m_win_fusion(self.win, racers, "2026-11-27")
        reasons = {key: row["fallbackReason"] for key, row in audit["rows"].items()}
        self.assertEqual(reasons["1"], "missing")
        self.assertEqual(reasons["2"], "invalid_value")
        self.assertEqual(reasons["3"], "future_data")
        self.assertEqual(reasons["4"], "unavailable")
        for key in ("1", "2", "3", "4"):
            self.assertEqual(audit["rows"][key]["qInput"], audit["rows"][key]["p"])

    def test_entry_change_selects_changed_course(self):
        _, audit = apply_course_6m_win_fusion(
            self.win,
            self.racers,
            "2026-11-27",
            course_map={1: 4, 2: 1, 3: 2, 4: 3, 5: 5, 6: 6},
            stage="live",
        )
        self.assertEqual(audit["stage"], "live")
        self.assertEqual(audit["rows"]["1"]["course"], 4)
        self.assertEqual(
            audit["rows"]["1"]["r"],
            self.racers[0]["recent_course_6m_by_course"]["4"]["win_rate"],
        )

    def test_live_reexecution_does_not_accumulate_and_rebuilds_marginals(self):
        venue = json.loads(
            (ROOT / "data" / "venues" / "toda" / "20261006.json").read_text(encoding="utf-8")
        )
        prediction = copy.deepcopy(venue["preds"]["1"])
        live_root = ROOT / "data" / "live" / "2026-10-06" / "toda" / "01"
        documents = {
            key: json.loads((live_root / f"{key}.json").read_text(encoding="utf-8"))
            for key in ("direct", "exhibition", "original_exhibition")
            if (live_root / f"{key}.json").is_file()
        }
        self.assertTrue(apply_live_review(prediction, documents))
        first = copy.deepcopy(prediction)
        self.assertTrue(apply_live_review(prediction, documents))
        for key in ("win", "second", "third", "secondByHead", "thirdByHead", "ai", "aiUpset"):
            self.assertEqual(prediction[key], first[key], key)
        self.assertEqual(
            prediction["second"],
            marginal_second(prediction["win"], prediction["secondByHead"]),
        )
        self.assertEqual(
            prediction["third"],
            marginal_third(prediction["win"], prediction["secondByHead"], prediction["thirdByHead"]),
        )
        for key in ("win", "second", "third"):
            self.assertAlmostEqual(sum(prediction[key].values()), 100.0, places=9)
        self.assertEqual(len(prediction["ai"]), 10)
        self.assertTrue(prediction["liveReviewMeta"]["course6mFusionAppliedOnce"])


if __name__ == "__main__":
    unittest.main()
