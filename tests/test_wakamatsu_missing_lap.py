from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "automation")]
from fetch_original_exhibition import qualify_missing_lap_original
from fetch_live_race import LiveSourceClient
from wakamatsu_live_guard import reduced_live_eligible, reduced_times
from wakamatsu_v2_3_adjustments import _original_ranks
from apply_wakamatsu_v2 import original_scores, merge_live_files, final_inputs_ready
from live_fetch_once import apply_wakamatsu_live_prediction

DATE = "2027-01-01"
JST = ZoneInfo("Asia/Tokyo")
NOW = datetime(2027, 1, 1, 15, 15, tzinfo=JST)


def entries():
    return [{"lane": lane, "lap_time": None, "straight_time": 6 + lane / 100,
             "turn_time": 5.5 + lane / 100, "sum": "-", "sum_lap": "-"}
            for lane in range(1, 7)]


def docs():
    original = qualify_missing_lap_original({"entries": entries(), "_complete": False})
    contents = {
        "direct": {"actual_entry": list(range(1, 7))},
        "exhibition": {"entries": [{"lane": lane, "exhibition_time": 6.7 + lane / 100}
                                   for lane in range(1, 7)]},
        "original_exhibition": original,
    }
    return {name: {"data": data, "complete": True, "status": "complete",
                   "date": DATE, "venue": "wakamatsu", "race_no": 1,
                   "deadline": "15:25", "fetched_at": "2027-01-01T15:10:00+09:00"}
            for name, data in contents.items()}


class WakamatsuMissingLapTest(unittest.IsolatedAsyncioTestCase):
    async def test_hydration_accepts_only_after_retries(self):
        page = Mock()
        page.content = AsyncMock(return_value="html")
        page.locator.return_value.inner_text = AsyncMock(return_value="body")
        page.wait_for_timeout = AsyncMock()
        client = LiveSourceClient(None, {}, Mock(), Mock())
        raw = {"entries": entries(), "_complete": False, "_published": True}
        with patch("fetch_live_race.parse_original_exhibition", return_value=raw) as parser:
            result = await client._read_original_exhibition(page, {"race_no": 1, "venue": "wakamatsu"})
        self.assertEqual(parser.call_count, 3)
        self.assertTrue(result["_complete"])
        self.assertTrue(result["lap_time_missing"])
        self.assertTrue(all(row["lap_time"] is None and "sum" not in row for row in result["entries"]))

    def test_valid_reduced_measured_values(self):
        values = docs()
        self.assertTrue(reduced_live_eligible(values, DATE, "15:25", 1, now=NOW))
        original = values["original_exhibition"]["data"]
        exhibition = values["exhibition"]["data"]
        self.assertAlmostEqual(reduced_times(original, exhibition)[1], 18.23)
        self.assertEqual(_original_ranks(
            {r["lane"]: r for r in original["entries"]},
            {r["lane"]: r for r in exhibition["entries"]},
        ), {lane: lane for lane in range(1, 7)})

    def test_reject_missing_or_late_inputs(self):
        for name, field in (("exhibition", "exhibition_time"), ("original_exhibition", "turn_time"),
                            ("original_exhibition", "straight_time")):
            values = docs()
            values[name]["data"]["entries"][0][field] = None
            self.assertFalse(reduced_live_eligible(values, DATE, "15:25", 1, now=NOW))
        values = docs()
        values["direct"]["fetched_at"] = "2027-01-01T15:25:00+09:00"
        self.assertFalse(reduced_live_eligible(values, DATE, "15:25", 1, now=NOW))
        self.assertFalse(reduced_live_eligible(docs(), DATE, "15:25", 1,
                                               now=NOW.replace(minute=25)))

    def test_normal_path_and_partial_lap_neutrality(self):
        rows = entries()
        for row in rows:
            row["lap_time"] = 36 + row["lane"] / 10
        raw = {"entries": rows, "_complete": True}
        self.assertIs(qualify_missing_lap_original(raw), raw)
        by_lane = {row["lane"]: row for row in rows}
        self.assertEqual(original_scores(by_lane)[1], 1.0)
        self.assertEqual(original_scores(by_lane, reduced=True)[1], 0.666667)
        rows[0]["lap_time"] = None
        self.assertEqual(original_scores(by_lane, reduced=True)[1], 0.666667)

    def test_merge_gate_preserves_closed_race_as_pre(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            race_dir = root / "live" / DATE / "wakamatsu" / "01"
            race_dir.mkdir(parents=True)
            for name, doc in docs().items():
                (race_dir / f"{name}.json").write_text(json.dumps(doc))
            payload = {"races": [{"race": 1, "deadline": "15:25"}]}
            with patch("apply_wakamatsu_v2.raw_live_root", return_value=root / "live"), \
                 patch("apply_wakamatsu_v2.reduced_live_eligible", return_value=False):
                merged = merge_live_files(payload, DATE, root)
            race = merged["races"][0]
            self.assertTrue(race["_wakamatsu_reduced_live_blocked"])
            self.assertFalse(final_inputs_ready(race)[0])
            self.assertNotIn("exhibition", race)

    async def test_original_only_refresh_uses_saved_complete_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            race_dir = Path(tmp)
            for name, doc in docs().items():
                (race_dir / f"{name}.json").write_text(json.dumps(doc))
            process = Mock(returncode=0)
            process.communicate = AsyncMock(return_value=(b"{}", b""))
            with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)) as launch:
                await apply_wakamatsu_live_prediction({"venue":"wakamatsu", "date":DATE, "race_no":1},
                    {"items":{"original_exhibition":{"complete":True,"status":"complete"}}}, Mock(), race_dir)
            self.assertGreaterEqual(launch.await_count, 1)

    def test_merge_valid_reduced_race(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            race_dir = root / "live" / DATE / "wakamatsu" / "01"
            race_dir.mkdir(parents=True)
            for name, doc in docs().items():
                (race_dir / f"{name}.json").write_text(json.dumps(doc))
            payload = {"races": [{"race": 1, "deadline": "15:25"}]}
            with patch("apply_wakamatsu_v2.raw_live_root", return_value=root / "live"), \
                 patch("apply_wakamatsu_v2.reduced_live_eligible", return_value=True):
                race = merge_live_files(payload, DATE, root)["races"][0]
            self.assertTrue(final_inputs_ready(race)[0])
            self.assertTrue(race["original"]["lap_time_missing"])
            self.assertTrue(all(row["lap_time"] is None for row in race["original"]["entries"]))


if __name__ == "__main__":
    unittest.main()
