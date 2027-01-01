from __future__ import annotations

import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"automation"),str(ROOT/"scripts")]
from fetch_original_exhibition import qualify_karatsu_original
from apply_karatsu_v1 import site_prediction
from run_karatsu_v1_live import run

DATE="2027-01-01"
DEADLINE="12:48"

def fixture():
    racers=[dict(lane=i,player_id=4000+i,name=str(i),nat_win=7-i*.35,nat_3=65-i*2,local_win=6,local_3=60,avg_st=.15,motor_2=35,motor_3=50,boat_2=35,boat_3=50,**{"class":"A2"}) for i in range(1,7)]
    race=dict(race=9,deadline=DEADLINE,racers=racers)
    payload=dict(venueId="karatsu",date=DATE,eventDay=4,races=[race],preds={})
    race["prediction"]=site_prediction(payload,race)
    payload["preds"]["9"]=deepcopy(race["prediction"])
    ident=[dict(lane=i,player_id=4000+i) for i in range(1,7)]
    raw=dict(entries=[dict(**x,lap_time=None,turn_time=5.4+i*.04,straight_time=7.5+i*.03) for i,x in enumerate(ident)],_complete=False,_published=True)
    qualified=qualify_karatsu_original(raw)
    data={
      "direct":dict(racers=ident,actual_entry=list(range(1,7)),stabilizer=True,wind_speed=7,wave_height=7),
      "exhibition":dict(entries=[dict(**x,exhibition_time=6.7+i*.03,start_time=.1+i*.01,exhibition_course=i+1) for i,x in enumerate(ident)]),
      "original_exhibition":{k:v for k,v in qualified.items() if not k.startswith("_")},
    }
    docs={name:dict(date=DATE,venue="karatsu",race_no=9,deadline=DEADLINE,fetched_at=DATE+"T12:42:03+09:00",status="complete",complete=True,data=v) for name,v in data.items()}
    return payload,docs

class KaratsuMissingLapTests(unittest.TestCase):
    def execute(self,payload,docs):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); dated=root/"venues/karatsu/20270101.json"; dated.parent.mkdir(parents=True)
            dated.write_text(json.dumps(payload)); dated.with_name("latest.json").write_text(json.dumps(payload))
            live=root/"live";live.mkdir()
            for n,d in docs.items():(live/(n+".json")).write_text(json.dumps(d))
            report=run(DATE,9,root,live)
            return report,json.loads(dated.read_text())

    def test_reduced_real_fields(self):
        payload,docs=fixture()
        report,out=self.execute(payload,docs)
        self.assertEqual(report["status"],"complete")
        race=out["races"][0]; p=race["predictionFinal"]
        self.assertEqual(p["predictionStage"]["label"],"本予想")
        self.assertTrue(p["liveInput"]["lapTimeMissing"])
        self.assertEqual(len(p["normalTickets"]),10)
        self.assertEqual(len(p["flyPrediction"]["tickets"]),10)
        self.assertTrue(all(x["lap_time"] is None for x in race["live"]["original"]["entries"]))
        self.assertIn("lap_missing:three_measured_metric_rank_substitute",p["diagnostics"]["engineDiagnostics"])

    def test_reject_late_capture(self):
        payload,docs=fixture();docs["original_exhibition"]["fetched_at"]=DATE+"T12:48:00+09:00"
        report,out=self.execute(payload,docs)
        self.assertEqual(report["status"],"skipped")
        self.assertEqual(out,payload)

    def test_reject_other_missing(self):
        payload,docs=fixture()
        docs["original_exhibition"]["data"]["entries"][0]["straight_time"]=None
        report,out=self.execute(payload,docs)
        self.assertEqual(report["status"],"skipped")
        self.assertEqual(out,payload)

    def test_full_snapshot_preserved(self):
        payload,docs=fixture()
        o=docs["original_exhibition"]["data"]
        o.pop("lap_time_missing")
        for i,row in enumerate(o["entries"]):row["lap_time"]=37+i*.1
        report,out=self.execute(payload,docs)
        self.assertEqual(report["status"],"complete")
        self.assertNotIn("lapTimeMissing",out["races"][0]["predictionFinal"]["liveInput"])

if __name__=="__main__":unittest.main()
