import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from portal import smf


ROWS = [  # followers / following -> ratio
    {"handle": "low", "name": "", "followers": 100, "following": 200, "sources": ["a", "b"]},   # 0.5
    {"handle": "mid", "name": "", "followers": 300, "following": 200, "sources": ["a"]},        # 1.5
    {"handle": "high", "name": "", "followers": 500, "following": 200, "sources": ["a"]},       # 2.5
    {"handle": "nocount", "name": "", "followers": None, "following": None, "sources": ["a"]},  # ratio unknown
] + [{"handle": f"u{i}", "name": "", "followers": 10, "following": 100, "sources": ["a"]} for i in range(40)]


class FollowSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        xlsx = mock.Mock(master_rows=lambda jobs: ROWS)
        self.patches = [mock.patch.object(smf, "DATA_DIR", Path(self.tmp.name)),
                        mock.patch.object(smf, "_all_jobs", return_value=[{"id": "x"}]),
                        mock.patch.object(smf, "_xlsx_module", return_value=xlsx),
                        mock.patch.object(smf, "_follow", None), mock.patch.object(smf, "_job", None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_defaults_when_nothing_saved(self):
        self.assertEqual(smf.follow_settings(), {"batch": 15, "max_ratio": 2.0, "mode": "ratio", "source": ""})

    def test_ratio_threshold_filters_candidates(self):
        names = lambda r: {c["handle"] for c in smf._follow_candidates(r)}
        self.assertNotIn("high", names(2.0))
        self.assertIn("mid", names(2.0))
        self.assertNotIn("mid", names(1.0))
        self.assertIn("high", names(3.0))

    def test_validation(self):
        for b, r in [(0, 2), (101, 2), (1.5, 2), ("x", 2), (10, 0), (10, 101)]:
            with self.assertRaises(HTTPException):
                smf.validate_follow_settings(b, r)
        self.assertEqual(smf.validate_follow_settings("30", "1.25"), {"batch": 30, "max_ratio": 1.25, "mode": "ratio", "source": ""})
        with self.assertRaises(HTTPException):
            smf.validate_follow_settings(10, 2, "everything")

    def test_start_uses_and_saves_custom_values(self):
        r = smf.start_follow_run(30, 1.0)
        self.assertEqual(smf._follow["batch"], 30)
        self.assertEqual(smf._follow["max_ratio"], 1.0)
        self.assertEqual(r["queued"], 41)                           # 30 + 15 spare, capped by the 41 eligible
        self.assertNotIn("mid", {q["handle"] for q in smf._follow["queue"]})
        self.assertEqual(smf.follow_settings(), {"batch": 30, "max_ratio": 1.0, "mode": "ratio", "source": ""})

    def test_start_without_values_uses_saved(self):
        smf.save_follow_settings(50, 3)
        smf.start_follow_run()
        self.assertEqual((smf._follow["batch"], smf._follow["max_ratio"]), (50, 3.0))
        self.assertIn("high", {q["handle"] for q in smf._follow["queue"]})

    def test_batch_stops_run_at_custom_count(self):
        smf.start_follow_run(2, 2)
        jid = smf._follow["id"]
        req = mock.Mock(headers={"host": "127.0.0.1:8777"})
        for h in [q["handle"] for q in smf._follow["queue"][:2]]:
            res = smf.follow_event(jid, smf.FollowEventIn(type="result", handle=h, outcome="followed"), req, "smf-event")
        self.assertTrue(res["stop"])
        self.assertEqual(smf._follow["status"], "done")

    def test_overview_preview_does_not_save(self):
        d = smf.follow_overview(batch=40, max_ratio=3)
        self.assertEqual((d["batch"], d["max_ratio"]), (40, 3.0))
        self.assertEqual(len(d["next"]), 40)
        self.assertEqual(smf.follow_settings(), {"batch": 15, "max_ratio": 2.0, "mode": "ratio", "source": ""})

    def test_all_mode_takes_every_smf_in_the_excel(self):
        names = {c["handle"] for c in smf._follow_candidates(2.0, "all")}
        self.assertEqual(names, {r["handle"] for r in ROWS})            # high ratio and unknown counts included
        cands = smf._follow_candidates(2.0, "all")
        self.assertIsNone(next(c for c in cands if c["handle"] == "nocount")["ratio"])
        same_sources = [c["handle"] for c in cands if c["sources"] == 1]
        self.assertEqual(same_sources[-1], "nocount")                    # unknown ratio sorts after known ones

    def test_all_mode_run_disables_extension_ratio_check(self):
        smf.start_follow_run(50, 2, "all")
        self.assertEqual(smf._follow["mode"], "all")
        self.assertGreaterEqual(smf._follow["max_ratio"], 1e9)
        self.assertIn("nocount", {q["handle"] for q in smf._follow["queue"]})
        self.assertEqual(smf.follow_settings()["mode"], "all")
        self.assertEqual(smf.follow_overview()["rule"], "every SMF in the master Excel (ratio ignored)")

    def test_all_mode_skips_already_followed(self):
        smf._ledger_save({"high": {"handle": "high", "status": "followed"}})
        self.assertNotIn("high", {c["handle"] for c in smf._follow_candidates(2.0, "all")})


    def _req(self):
        return mock.Mock(headers={"host": "127.0.0.1:8777"})

    def test_following_mode_needs_a_valid_source(self):
        with self.assertRaises(HTTPException):
            smf.start_follow_run(10, 2, "following", "")
        with self.assertRaises(HTTPException):
            smf.start_follow_run(10, 2, "following", "not a handle!")

    def test_following_mode_collects_then_follows(self):
        smf._ledger_save({"done1": {"handle": "done1", "status": "followed"}})
        r = smf.start_follow_run(3, 2, "following", "https://x.com/nbaluong4101992")
        self.assertTrue(r["collect"])
        job = smf._follow
        self.assertEqual(job["queue"], [])
        self.assertEqual(job["collect"]["handle"], "nbaluong4101992")
        self.assertIn("done1", job["collect"]["skip"])
        self.assertGreaterEqual(job["max_ratio"], 1e9)
        handles = [{"handle": h, "name": h.upper()} for h in
                   ["done1", "NbaLuong4101992", "bad handle", "a1", "A1", "a2", "a3", "a4"]]
        res = smf.follow_event(job["id"], smf.FollowEventIn(type="queue", handles=handles, seen=8), self._req(), "smf-event")
        got = [q["handle"] for q in res["queue"]]
        self.assertEqual(got, ["a1", "a2", "a3", "a4"])          # settled, the source itself, invalid and dupes dropped
        self.assertFalse(res["stop"])
        # a second "queue" event cannot replace the list
        smf.follow_event(job["id"], smf.FollowEventIn(type="queue", handles=[{"handle": "zz"}]), self._req(), "smf-event")
        self.assertEqual([q["handle"] for q in smf._follow["queue"]], got)
        for h in got[:3]:
            res = smf.follow_event(job["id"], smf.FollowEventIn(type="result", handle=h, outcome="followed"), self._req(), "smf-event")
        self.assertEqual(smf._follow["status"], "done")
        self.assertEqual(smf.follow_settings()["source"], "nbaluong4101992")

    def test_following_mode_empty_list_finishes(self):
        smf.start_follow_run(3, 2, "following", "someone")
        res = smf.follow_event(smf._follow["id"], smf.FollowEventIn(type="queue", handles=[], seen=0,
                               note="Following list is private"), self._req(), "smf-event")
        self.assertTrue(res["stop"])
        self.assertEqual(smf._follow["note"], "Following list is private")

    def test_following_overview(self):
        d = smf.follow_overview(mode="following", source="@abc")
        self.assertIsNone(d["eligible"])
        self.assertEqual(d["next"], [])
        self.assertIn("@abc", d["rule"])


if __name__ == "__main__":
    unittest.main()
