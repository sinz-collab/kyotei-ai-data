from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
AUTOMATION = ROOT / "automation"
if str(AUTOMATION) not in sys.path:
    sys.path.insert(0, str(AUTOMATION))

from wakamatsu_motor_power_v02 import (  # noqa: E402
    MODEL_ENV,
    calculate_motor_power_v02,
    selected_model,
)


def boats() -> list[dict]:
    return [
        {
            "lane": lane,
            "motor2": 50,
            "motor3": 50,
            "recent2": 50,
            "recent3": 50,
            "turn": 5.50 + 0.02 * lane,
            "lap": 36.50 + 0.10 * lane,
        }
        for lane in range(1, 7)
    ]


class WakamatsuMotorPowerV02Tests(unittest.TestCase):
    def test_formula_and_unrounded_rank_boundary(self):
        rows = boats()
        rows[0].update({"motor2": 70, "motor3": 50, "recent2": 60, "recent3": 50})
        audit = [{"lane": 1, "available": True, "level_score": 0.1,
                  "trend_score": 0.3, "run_count": 4}]
        result = calculate_motor_power_v02(rows, audit, live=False)[1]
        # B=50+.15*(60-50)+.10*(55-50)+30*.1=55; D=4*.3*1*1=1.2
        self.assertAlmostEqual(result["baseScore"], 55.0)
        self.assertAlmostEqual(result["meetingTrendAdjustment"], 1.2)
        self.assertAlmostEqual(result["finalScore"], 56.2)
        self.assertEqual(result["grade"], "A-")
        self.assertEqual(result["liveAdjustment"], 0.0)

        boundary = calculate_motor_power_v02(
            boats(),
            [{"lane": 1, "available": True, "level_score": 8.96 / 30,
              "trend_score": None, "run_count": 1}],
            live=False,
        )[1]
        self.assertEqual(boundary["score"], 59.0)
        self.assertAlmostEqual(boundary["finalScore"], 58.96)
        self.assertEqual(boundary["grade"], "A-")

    def test_live_uses_only_turn_and_lap_with_coupling_and_clip(self):
        rows = boats()
        rows[0].update({"turn": 5.0, "lap": 35.0, "straight": 1.0,
                        "exhibition": 1.0, "exhibition_st": -0.5})
        result = calculate_motor_power_v02(rows, [], live=True)[1]
        # Both deltas are positive, so the combined adjustment is multiplied by 1.15
        # and then clipped to the +22 ceiling. Ignored fields cannot alter it.
        self.assertEqual(result["liveAdjustment"], 22.0)
        self.assertNotIn("straight_time", result["components"])
        self.assertNotIn("exhibition_time", result["components"])

    def test_three_valid_rule_and_single_live_component(self):
        rows = boats()
        for row in rows[2:]:
            row["turn"] = None
        result = calculate_motor_power_v02(rows, [], live=True)[1]
        self.assertIsNone(result["components"]["turnDelta"])
        self.assertIsNotNone(result["components"]["lapDelta"])
        self.assertIn("turn_time", result["missing"]["components"])
        self.assertNotEqual(result["liveAdjustment"], 0.0)

    def test_missing_components_are_neutral_and_all_missing_is_unavailable(self):
        partial = [{"lane": 1, "motor2": 60, "motor3": None,
                    "recent2": None, "recent3": None, "turn": None, "lap": None}]
        result = calculate_motor_power_v02(partial, None, live=False)[1]
        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["baseScore"], 51.5)
        self.assertIn("recent_10_motor_rates", result["missing"]["components"])
        missing = calculate_motor_power_v02(
            [{"lane": 1, "motor2": None, "motor3": None, "recent2": None,
              "recent3": None, "turn": None, "lap": None}],
            None,
            live=True,
        )[1]
        self.assertFalse(missing["available"])
        self.assertIsNone(missing["grade"])
        self.assertIsNone(missing["score"])

    def test_repeated_live_calculation_does_not_accumulate(self):
        rows = boats()
        audit = [{"lane": lane, "available": True, "level_score": 0.1,
                  "trend_score": -0.2, "run_count": 3} for lane in range(1, 7)]
        first = calculate_motor_power_v02(rows, audit, live=True)
        second = calculate_motor_power_v02(rows, audit, live=True)
        self.assertEqual(first, second)

    def test_legacy_switch_is_immediate(self):
        with patch.dict(os.environ, {MODEL_ENV: "legacy"}):
            self.assertEqual(selected_model(), "legacy")
        with patch.dict(os.environ, {MODEL_ENV: "v0.2"}):
            self.assertEqual(selected_model(), "v0.2")


if __name__ == "__main__":
    unittest.main()
