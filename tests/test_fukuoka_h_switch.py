"""Fixed pre-deadline regression fixtures for the Fukuoka H switch."""
import json
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from unittest import TestCase, mock

from automation import run_fukuoka_v1 as run


class FukuokaHSwitchTest(TestCase):
    def fixture(self, n):
        p = Path(__file__).parent / "fixtures" / f"fukuoka_h_20261229_r{n}.json"
        f = json.loads(p.read_text())
        return tuple(f[k] for k in ("payload", "race", "pred", "raw", "docs"))

    def test_known_gate_and_fly_invariance(self):
        payload, race, pred, raw, docs = self.fixture(4)
        now = run.h_cutoff(payload, race) - timedelta(seconds=1)
        before = deepcopy(pred)
        with mock.patch.object(run, "H_EFFECTIVE_DATE", "2026-12-29"):
            out = run.apply_h_switch(payload, race, pred, raw, docs, now=now)
        self.assertEqual(pred, before)
        self.assertTrue(out["hSwitch"]["applied"])
        self.assertEqual([x["combo"] for x in out["tickets"]],
            ["1-3-6","1-4-6","1-2-6","1-6-4","1-3-4","1-6-3","1-2-4","1-2-3","4-1-6","1-6-2"])
        for key in ("SAB", "flyPrediction", "lane1FlyProbability"):
            self.assertEqual(out[key], pred[key])
        self.assertEqual(run.build_fly_prediction(race, pred, "live", docs),
                         run.build_fly_prediction(race, out, "live", docs))

    def test_no_gate_and_post_cutoff_unchanged(self):
        payload, race, pred, raw, docs = self.fixture(1)
        cutoff = run.h_cutoff(payload, race)
        with mock.patch.object(run, "H_EFFECTIVE_DATE", "2026-12-29"):
            self.assertEqual(run.apply_h_switch(payload,race,pred,raw,docs,now=cutoff-timedelta(seconds=1)), pred)
        payload, race, pred, raw, docs = self.fixture(4)
        cutoff = run.h_cutoff(payload,race)
        with mock.patch.object(run, "H_EFFECTIVE_DATE", "2026-12-29"):
            self.assertEqual(run.apply_h_switch(payload,race,pred,raw,docs,now=cutoff), pred)
            bad = deepcopy(docs)
            bad["direct"]["fetched_at"] = cutoff.isoformat()
            self.assertEqual(run.apply_h_switch(payload,race,pred,raw,bad,now=cutoff-timedelta(seconds=1)), pred)
            with mock.patch.object(run,"h_node",return_value=None):
                self.assertEqual(run.apply_h_switch(payload,race,pred,raw,docs,now=cutoff-timedelta(seconds=1)), pred)
        self.assertEqual(run.apply_h_switch(payload,race,pred,raw,docs,now=cutoff-timedelta(seconds=1)), pred)
