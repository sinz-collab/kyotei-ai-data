from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "automation"))

from run_wakamatsu_fly_v1_shadow import (  # noqa: E402
    _effective_st,
    _motor_power,
    build_model_input,
    build_shadow_report,
    evaluate_race,
    run_production,
    run_shadow,
)
from apply_wakamatsu_v2 import morning_slit_display  # noqa: E402


def course_stats() -> dict:
    return {
        str(course): {
            "as_of": "2026-12-05",
            "win_rate": 0.55 if course == 1 else 0.12,
            "top3_rate": 0.78 if course == 1 else 0.46,
            "starts": 24,
            "aptitude_score": 0.5,
            "status": "available",
            "kimarite": {"差し": 2, "まくり": 3, "まくり差し": 1},
        }
        for course in range(1, 7)
    }


def prediction(phase: str) -> dict:
    return {
        "phase": phase,
        "lane1FlyProbability": 42.5,
        "lane1FlyProbabilityModel": "legacy",
        "win": {str(lane): 100 / 6 for lane in range(1, 7)},
        "second": {str(lane): 100 / 6 for lane in range(1, 7)},
        "third": {str(lane): 100 / 6 for lane in range(1, 7)},
        "sab": "A",
        "tickets": [{"combo": f"1-2-{lane}"} for lane in range(1, 7)]
        + [{"combo": f"2-1-{lane}"} for lane in range(1, 5)],
        "flyPrediction": {
            "tickets": [{"combo": f"2-1-{lane}"} for lane in range(1, 11)]
        },
        "mainAttackBoat": 2,
        "linkedAttackBoat": 4,
        "comparison15": [f"row-{index}" for index in range(15)],
    }


def race() -> dict:
    racers = []
    for lane in range(1, 7):
        racers.append(
            {
                "lane": lane,
                "player_id": 4000 + lane,
                "nat_win": 6.5 - lane / 10,
                "avg_st": 0.14 + lane / 100,
                "wakamatsuFlyCourseStats": course_stats(),
                "season_groups": [
                    {"day": "初日", "runs": [{"st": 0.11 + lane / 100}, {"st": -0.03}]},
                    {"day": "2日目", "runs": [{"st": 0.01}]},
                ],
            }
        )
    exhibition = [
        {
            "lane": lane,
            "exhibition_course": lane,
            "exhibition_time": 6.75 + lane / 100,
            "start_raw": 0.03 + lane / 100,
        }
        for lane in range(1, 7)
    ]
    original = [
        {
            "lane": lane,
            "lap_time": 36.5 + lane / 10,
            "turn_time": 5.5 + lane / 100,
            "straight_time": 6.0 + lane / 100,
        }
        for lane in range(1, 7)
    ]
    final = prediction("final")
    return {
        "race": 1,
        "deadline": "18:00",
        "eventDay": 2,
        "racers": racers,
        "direct": {"wind_direction": 4, "wind_speed": 4.0},
        "exhibition": {"entries": exhibition},
        "original_exhibition": {"entries": original},
        "predictionPre": prediction("pre"),
        "predictionFinal": final,
        "prediction": deepcopy(final),
        "odds": {"secret": 999},
        "result": {"finish": [6, 5, 4]},
    }


def payload() -> dict:
    return {
        "venueId": "wakamatsu",
        "venue": "若松",
        "date": "2026-12-06",
        "tide": {
            "date": "2026-12-06",
            "events": [
                {"type": "干潮", "time": "09:00", "level": 35},
                {"type": "満潮", "time": "15:00", "level": 145},
                {"type": "干潮", "time": "21:00", "level": 45},
            ],
        },
        "races": [race()],
    }


class WakamatsuFlyV1ShadowTests(unittest.TestCase):
    def test_morning_display_publishes_six_absolute_motor_grades(self):
        source = race()
        engine_boats = []
        for racer in source["racers"]:
            racer.update({
                "motor_2": 40, "motor_3": 55,
                "motor_recent": {"available": True, "top2_rate": 40,
                                 "top3_rate": 55, "avg_exhibition_rank": 3.5,
                                 "finishes": [2, 3, 4]},
            })
            engine_boats.append({
                "lane": racer["lane"], "entry_course": racer["lane"],
                "avg_st": racer["avg_st"], "meeting_runs": [{"st": 0.18}],
            })
        display = morning_slit_display(source, {"boats": engine_boats})
        self.assertEqual(display["scope"], "wakamatsu_display_only")
        self.assertEqual(len(display["boats"]), 6)
        self.assertTrue(all(row["motorPower"]["stage"] == "morning" for row in display["boats"]))

    def test_st_fallback_order_and_missing_zero_semantics(self):
        boat = {
            "平均ST": "-", "展示ST": 0.08,
            "コース別成績JSON": {"5": {"avg_st": 0.19}},
        }
        value, source, imputed, inputs = _effective_st(boat, [0.21, 0.17], 5)
        self.assertAlmostEqual(value, 0.19)
        self.assertEqual(source, "meeting_avg_st")
        self.assertTrue(imputed)
        self.assertEqual(inputs["meetingSamples"], 2)

        value, source, imputed, _ = _effective_st(boat, [], 5)
        self.assertEqual((value, source, imputed), (0.19, "course_6m_avg_st", True))
        boat["コース別成績JSON"] = {}
        boat["直近6か月コース別"] = {"5": {"average_st": 0.18}}
        value, source, _, _ = _effective_st(boat, [], 5)
        self.assertEqual((value, source), (0.18, "course_6m_avg_st"))
        boat["直近6か月コース別"] = {}
        value, source, _, inputs = _effective_st(boat, [], 5)
        self.assertEqual(source, "exhibition_st_estimate")
        self.assertNotEqual(value, boat["展示ST"])
        boat["展示ST"] = 0.0
        value, source, _, inputs = _effective_st(boat, [], 5)
        self.assertEqual(source, "wakamatsu_course_avg_st")
        self.assertIsNone(inputs["exhibitionSt"])

    def test_motor_power_uses_absolute_twelve_grade_scale(self):
        strong = {
            "モーター2連率": 65, "モーター3連率": 80,
            "モーター直近": {"available": True, "top2_rate": 70, "top3_rate": 90,
                              "avg_exhibition_rank": 1.5, "finishes": [1, 1, 2, 1, 2]},
            "展示タイム": 6.72, "オリジナル直線": 5.90,
            "オリジナル回り足": 5.50, "オリジナル一周": 36.40,
        }
        result = _motor_power(strong)
        self.assertIn(result["grade"], {"S+", "S", "S-", "A+", "A", "A-", "B+", "B", "B-", "C+", "C", "C-"})
        self.assertEqual(result["stage"], "live")
        self.assertEqual(_motor_power({})["available"], False)

    def test_maps_saved_live_fields_and_compares_legacy_without_selecting_rc(self):
        source = payload()
        before = deepcopy(source)
        row = evaluate_race(source, source["races"][0])
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["legacyFlyProbabilityPct"], 42.5)
        self.assertEqual(row["selectedFlyProbabilityPct"], 42.5)
        self.assertEqual(row["selectedModel"], "legacy")
        self.assertIsInstance(row["rcHeadFlyProbabilityPct"], float)
        self.assertIsInstance(row["rcCompleteFlyProbabilityPct"], float)
        self.assertLessEqual(row["rcCompleteFlyProbabilityPct"], row["rcHeadFlyProbabilityPct"])
        attack = row["attackMap"]
        self.assertEqual(attack["scope"], "wakamatsu_rc1_internal")
        self.assertEqual(attack["pairComparisonCount"], 15)
        self.assertEqual(len(attack["pairComparisons"]), 15)
        self.assertEqual(len(attack["boats"]), 6)
        self.assertTrue(all(boat["predictedSt"] is not None for boat in attack["boats"]))
        self.assertTrue(all("predictedStSource" in boat for boat in attack["boats"]))
        self.assertTrue(all("predictedStImputed" in boat for boat in attack["boats"]))
        self.assertTrue(all("motorPower" in boat for boat in attack["boats"]))
        self.assertAlmostEqual(
            attack["lane1Defense"] + attack["headFlyProbability"], 100.0, places=6
        )
        self.assertAlmostEqual(
            attack["lane1Survival"] + attack["completeFlyProbability"], 100.0, places=6
        )
        self.assertAlmostEqual(
            row["deltaPctPoints"], row["rcHeadFlyProbabilityPct"] - 42.5, places=6
        )
        self.assertEqual(source, before)

    def test_normal_entry_rc1_result_is_exactly_unchanged(self):
        source = payload()
        row = evaluate_race(source, source["races"][0])
        self.assertEqual(row["rcHeadFlyProbabilityPct"], 14.980763)
        self.assertEqual(row["rcCompleteFlyProbabilityPct"], 8.265474)
        self.assertEqual(
            row["rc"],
            {
                "version": "wakamatsu_fly_v1.0_rc1",
                "status": "ok",
                "head_fly_probability": 0.14980762700378597,
                "complete_fly_probability": 0.08265474317885524,
                "complete_given_head": 0.5517392193707625,
                "boat1_top3_probability": 0.9173452568211448,
                "boat1_second_or_third_probability": 0.06715288382493073,
                "boat1_win_probability": 0.850192372996214,
                "tide_delta": 0.02,
                "wind_delta": -0.0022215642469202365,
                "tide_phase": "下げ潮",
                "tide_stage": "下げ潮中盤",
                "tide_rate_cm_h": -26.179938779914945,
            },
        )

    def test_changed_entry_uses_rc1_and_recalculates_actual_courses(self):
        source = payload()
        entries = source["races"][0]["exhibition"]["entries"]
        order = [1, 6, 2, 3, 4, 5]
        course_by_lane = {lane: course for course, lane in enumerate(order, 1)}
        for entry in entries:
            entry["exhibition_course"] = course_by_lane[entry["lane"]]
        row = evaluate_race(source, source["races"][0])
        self.assertEqual(row["status"], "ok")
        attack = row["attackMap"]
        self.assertEqual(attack["entryOrder"], order)
        self.assertEqual(attack["pairComparisonCount"], 15)
        self.assertEqual([boat["lane"] for boat in attack["boats"]], order)
        self.assertEqual([boat["entryCourse"] for boat in attack["boats"]], list(range(1, 7)))
        self.assertEqual(len([boat["predictedSt"] for boat in attack["boats"]]), 6)
        self.assertLessEqual(row["rcCompleteFlyProbabilityPct"], row["rcHeadFlyProbabilityPct"])

    def test_boat1_outside_course_remains_the_fly_target(self):
        source = payload()
        entries = source["races"][0]["exhibition"]["entries"]
        order = [6, 1, 2, 3, 4, 5]
        course_by_lane = {lane: course for course, lane in enumerate(order, 1)}
        for entry in entries:
            entry["exhibition_course"] = course_by_lane[entry["lane"]]
        row = evaluate_race(source, source["races"][0])
        self.assertEqual(row["status"], "ok")
        attack = row["attackMap"]
        self.assertEqual(attack["boats"][0]["lane"], 6)
        boat1 = next(boat for boat in attack["boats"] if boat["lane"] == 1)
        self.assertEqual(boat1["entryCourse"], 2)
        self.assertAlmostEqual(
            attack["lane1Defense"] + attack["headFlyProbability"], 100.0, places=6
        )

    def test_result_odds_and_protected_outputs_do_not_affect_rc(self):
        source = payload()
        race_value = source["races"][0]
        before = evaluate_race(source, race_value)["rcHeadFlyProbabilityPct"]
        protected = {
            key: deepcopy(race_value["predictionFinal"][key])
            for key in (
                "win",
                "second",
                "third",
                "sab",
                "tickets",
                "flyPrediction",
                "mainAttackBoat",
                "linkedAttackBoat",
                "comparison15",
            )
        }
        race_value["result"] = {"finish": [1, 2, 3], "secret": -1000}
        race_value["odds"] = {"secret": -1000}
        after = evaluate_race(source, race_value)["rcHeadFlyProbabilityPct"]
        self.assertEqual(after, before)
        for key, value in protected.items():
            self.assertEqual(race_value["predictionFinal"][key], value)

    def test_prior_st_uses_previous_days_and_excludes_f(self):
        source = payload()
        _, _, prior_st, order = build_model_input(source, source["races"][0])
        self.assertEqual(prior_st[1], [0.12])
        self.assertEqual(order, [1, 2, 3, 4, 5, 6])

    def test_existing_final_diagnostics_supply_course_snapshot(self):
        source = payload()
        base_audit = {}
        for lane, racer in enumerate(source["races"][0]["racers"], 1):
            racer.pop("wakamatsuFlyCourseStats")
            racer.update(
                {
                    "boaters_kimarite_starts": 20,
                    "boaters_sashi_rate": 5.0,
                    "boaters_makuri_rate": 10.0,
                    "boaters_makuri_sashi_rate": 5.0,
                }
            )
            base_audit[str(lane)] = {
                position: {
                    "player_course": {
                        "available": True,
                        "starts": 20,
                        "observed": observed,
                    }
                }
                for position, observed in (("win", 0.1), ("second", 0.2), ("third", 0.25))
            }
        source["races"][0]["predictionFinal"]["diagnostics"] = {
            "fullReflection": {"baseAudit": base_audit}
        }
        row = evaluate_race(source, source["races"][0])
        self.assertEqual(row["status"], "ok")

    def test_strict_fallbacks_retain_legacy(self):
        cases = []
        morning = payload()
        morning["races"][0]["predictionFinal"]["phase"] = "pre"
        cases.append((morning, "direct_prediction_required"))
        invalid = payload()
        invalid["races"][0]["exhibition"]["entries"][5]["exhibition_course"] = 5
        cases.append((invalid, "exhibition_entry_order_invalid"))
        missing = payload()
        missing["races"][0]["original_exhibition"]["entries"] = []
        cases.append((missing, "original_exhibition_six_lanes_required"))
        no_course_provenance = payload()
        for racer in no_course_provenance["races"][0]["racers"]:
            racer.pop("wakamatsuFlyCourseStats")
        cases.append((no_course_provenance, "course_snapshot_provenance_unknown"))
        old_date = payload()
        old_date["date"] = "2026-12-05"
        old_date["tide"]["date"] = "2026-12-05"
        cases.append((old_date, "date_not_after_training"))

        for source, reason in cases:
            with self.subTest(reason=reason):
                row = evaluate_race(source, source["races"][0])
                self.assertEqual(row["status"], "fallback")
                self.assertEqual(row["reason"], reason)
                self.assertEqual(row["selectedFlyProbabilityPct"], 42.5)
                self.assertEqual(row["selectedModel"], "legacy")

    def test_other_venue_is_rejected(self):
        source = payload()
        source["venueId"] = "fukuoka"
        source["venue"] = "福岡"
        with self.assertRaisesRegex(RuntimeError, "wakamatsu_payload_required"):
            build_shadow_report(source, "2026-12-06")

    def test_run_writes_only_shadow_tree_and_keeps_source_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data_root = root / "data"
            output_root = root / "shadow"
            source_path = data_root / "venues" / "wakamatsu" / "20261206.json"
            source_path.parent.mkdir(parents=True)
            original = json.dumps(payload(), ensure_ascii=False, indent=2) + "\n"
            source_path.write_text(original, encoding="utf-8")
            report = run_shadow("2026-12-06", data_root, output_root)
            self.assertEqual(source_path.read_text(encoding="utf-8"), original)
            self.assertFalse(report["productionWritten"])
            self.assertEqual(report["available"], 1)
            self.assertTrue((output_root / "wakamatsu" / "20261206.json").is_file())

    def test_production_selects_rc_only_for_fly_rate_and_keeps_comparison_log(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data_root = root / "data"
            log_root = root / "logs"
            dated = data_root / "venues" / "wakamatsu" / "20261206.json"
            latest = dated.with_name("latest.json")
            dated.parent.mkdir(parents=True)
            source = payload()
            protected = {
                key: deepcopy(source["races"][0]["predictionFinal"][key])
                for key in ("win", "second", "third", "sab", "tickets", "flyPrediction")
            }
            pre = deepcopy(source["races"][0]["predictionPre"])
            dated.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
            latest.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")

            report = run_production("2026-12-06", data_root, log_root)
            published = json.loads(dated.read_text(encoding="utf-8"))
            final = published["races"][0]["predictionFinal"]
            self.assertEqual(final["lane1FlyProbabilityModel"], "wakamatsu_fly_v1.0_rc1")
            self.assertEqual(final["lane1FlyProbabilityStatus"], "ok")
            self.assertEqual(final["lane1FlyProbabilityComparison"]["legacyFlyProbabilityPct"], 42.5)
            self.assertIsInstance(
                final["lane1FlyProbabilityComparison"]["rcCompleteFlyProbabilityPct"],
                float,
            )
            self.assertEqual(
                final["lane1FlyProbabilityComparison"]["selectedModel"],
                "wakamatsu_fly_v1.0_rc1",
            )
            self.assertEqual(final["wakamatsuAttack"]["pairComparisonCount"], 15)
            self.assertEqual(
                final["wakamatsuAttack"]["headFlyProbability"],
                final["lane1FlyProbabilityComparison"]["rcHeadFlyProbabilityPct"],
            )
            self.assertEqual(published["races"][0]["predictionPre"], pre)
            for key, value in protected.items():
                self.assertEqual(final[key], value)
            self.assertEqual(json.loads(latest.read_text(encoding="utf-8")), published)
            self.assertEqual(report["selectedNewModel"], 1)
            self.assertEqual(report["selectedLegacyFallback"], 0)
            self.assertTrue((log_root / "wakamatsu" / "20261206.json").is_file())

            first_comparison = deepcopy(final["lane1FlyProbabilityComparison"])
            run_production("2026-12-06", data_root, log_root)
            rerun = json.loads(dated.read_text(encoding="utf-8"))["races"][0]["predictionFinal"]
            self.assertEqual(rerun["lane1FlyProbabilityComparison"], first_comparison)

    def test_production_invalid_entry_fallback_keeps_legacy_probability(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data_root = root / "data"
            dated = data_root / "venues" / "wakamatsu" / "20261206.json"
            dated.parent.mkdir(parents=True)
            source = payload()
            source["races"][0]["exhibition"]["entries"][5]["exhibition_course"] = 5
            protected = deepcopy(source["races"][0]["predictionFinal"]["tickets"])
            dated.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
            report = run_production("2026-12-06", data_root, root / "logs")
            final = json.loads(dated.read_text(encoding="utf-8"))["races"][0]["predictionFinal"]
            self.assertEqual(final["lane1FlyProbability"], 42.5)
            self.assertEqual(final["lane1FlyProbabilityModel"], "legacy")
            self.assertEqual(final["lane1FlyProbabilityStatus"], "fallback")
            self.assertEqual(final["tickets"], protected)
            self.assertEqual(report["selectedNewModel"], 0)
            self.assertEqual(report["selectedLegacyFallback"], 1)

    def test_frozen_model_coefficients_match_attachment_hash(self):
        model = ROOT / "engines" / "wakamatsu_fly_v1_0" / "model.json"
        normalized = model.read_text(encoding="utf-8").replace("\r\n", "\n").encode()
        self.assertEqual(
            hashlib.sha256(normalized).hexdigest(),
            "9ff3911111a0ee0482e72f05ef381343053275770bd4a7473ff90b00f4392288",
        )


if __name__ == "__main__":
    unittest.main()
