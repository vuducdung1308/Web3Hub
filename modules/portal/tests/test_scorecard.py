"""Scorecard tests (SPEC §11). Run from modules/portal:

    .venv/bin/python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from portal.scorecard import (  # noqa: E402
    ScorecardConfig, ScorecardService, equity_curve, group_by, pair_trades, summarize, wilson,
)
from portal.store import Store  # noqa: E402

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)
NOFEE = ScorecardConfig(fee_pct=0.0)
FEE = ScorecardConfig(fee_pct=0.1)


class Events:
    """Builds signal_event rows the way the poller writes them."""

    def __init__(self):
        self.rows = []
        self.t = T0

    def _add(self, **kw):
        self.t += timedelta(hours=1)
        row = {"id": len(self.rows) + 1, "ts": self.t.isoformat(), "source": "portal",
               "direction": "LONG", "adx": 27.0, "rsi": 58.0, **kw}
        self.rows.append(row)
        return row

    def entry(self, symbol="BTCUSDT", entry=100.0, sl=95.0, tp1=106.0, tp2=112.0, setup="long_breakout", **kw):
        return self._add(symbol=symbol, kind="entry", setup=setup, price=entry, entry=entry,
                         stop_loss=sl, take_profit_1=tp1, take_profit_2=tp2, **kw)

    def exit(self, setup, price, symbol="BTCUSDT", entry=100.0, sl=95.0, **kw):
        return self._add(symbol=symbol, kind="exit", setup=setup, price=price, entry=entry,
                         stop_loss=sl, take_profit_1=106.0, take_profit_2=112.0, **kw)


def one(ev: Events, cfg=NOFEE):
    trades, orphans = pair_trades(ev.rows, cfg)
    return trades, orphans


class PairingTests(unittest.TestCase):
    def test_entry_then_sl(self):
        e = Events(); e.entry(); e.exit("sl_hit", 95.0)
        (t,), orphans = one(e)
        self.assertEqual((t.status, t.exit_reason, t.outcome), ("closed", "sl_hit", "loss"))
        self.assertAlmostEqual(t.r_net, -1.0)
        self.assertEqual(orphans, [])

    def test_sl_with_fee(self):
        e = Events(); e.entry(); e.exit("sl_hit", 95.0)
        (t,), _ = one(e, FEE)
        # fee_r = 0.001 * (100 + 95) / 5 = 0.039
        self.assertAlmostEqual(t.r_net, -1.039, places=6)

    def test_tp1_then_tp2(self):
        e = Events(); e.entry(); e.exit("tp1_hit", 106.0); e.exit("tp2_hit", 112.0, sl=100.0)
        (t,), _ = one(e)
        # 0.5 * 6/5 + 0.5 * 12/5 = 0.6 + 1.2
        self.assertAlmostEqual(t.r_gross, 1.8)
        self.assertTrue(t.tp1_hit)
        self.assertEqual(len(t.exit_ids), 2)

    def test_tp1_then_breakeven_matches_spec_example(self):
        e = Events(); e.entry(); e.exit("tp1_hit", 106.0); e.exit("sl_hit", 100.0, sl=100.0)
        (t,), _ = one(e, FEE)
        self.assertEqual(t.exit_reason, "breakeven")
        self.assertAlmostEqual(t.r_gross, 0.6)
        self.assertAlmostEqual(t.r_net, 0.6 - 0.001 * (100 + 53 + 50) / 5, places=6)
        self.assertEqual(t.outcome, "win")

    def test_reversal_below_entry_is_loss(self):
        e = Events(); e.entry(); e.exit("technical_reversal", 98.0)
        (t,), _ = one(e)
        self.assertAlmostEqual(t.r_net, -0.4)
        self.assertEqual(t.outcome, "loss")

    def test_flat_band(self):
        e = Events(); e.entry(); e.exit("technical_reversal", 100.1)
        (t,), _ = one(e)
        self.assertEqual(t.outcome, "flat")

    def test_exit_with_other_entry_price_is_orphan(self):
        e = Events(); e.entry(); e.exit("sl_hit", 90.0, entry=101.0)
        (t,), orphans = one(e)
        self.assertEqual(t.status, "open")
        self.assertEqual(len(orphans), 1)

    def test_exit_without_entry_is_orphan(self):
        e = Events(); e.exit("sl_hit", 95.0)
        trades, orphans = one(e)
        self.assertEqual((trades, len(orphans)), ([], 1))

    def test_two_entries_without_exit(self):
        e = Events(); e.entry(); e.entry(entry=110.0, sl=104.0); e.exit("tp2_hit", 120.0, entry=110.0, sl=104.0)
        first, second = one(e)[0]
        self.assertEqual(first.status, "unresolved")
        self.assertEqual(second.status, "closed")

    def test_bot_style_rows_are_invalid(self):
        e = Events()
        e._add(symbol="AAVEUSDT", kind="entry", setup="long_breakout", price=125.0, source="bot")
        e._add(symbol="AAVEUSDT", kind="exit", setup="sl_hit", price=120.0, source="bot")
        (t,), orphans = one(e)
        self.assertEqual(t.status, "invalid")
        self.assertEqual(len(orphans), 1)

    def test_stop_above_entry_is_invalid(self):
        e = Events(); e.entry(sl=101.0)
        (t,), _ = one(e)
        self.assertEqual(t.status, "invalid")

    def test_open_trade_not_summarized(self):
        e = Events(); e.entry(); e.exit("sl_hit", 95.0); e.entry(symbol="ETHUSDT")
        trades, _ = one(e)
        self.assertEqual([t.status for t in trades], ["closed", "open"])
        self.assertEqual(summarize(trades, NOFEE)["n"], 1)

    def test_symbols_and_sources_paired_independently(self):
        e = Events()
        e.entry(symbol="BTCUSDT"); e.entry(symbol="ETHUSDT", entry=50.0, sl=48.0)
        e.exit("tp2_hit", 112.0, symbol="BTCUSDT"); e.exit("sl_hit", 48.0, symbol="ETHUSDT", entry=50.0, sl=48.0)
        trades, orphans = one(e)
        self.assertEqual([t.status for t in trades], ["closed", "closed"])
        self.assertEqual(orphans, [])

    def test_level_price_basis(self):
        e = Events(); e.entry(); e.exit("sl_hit", 93.0)  # gapped through the stop
        recorded = one(e)[0][0].r_net
        level = pair_trades(e.rows, ScorecardConfig(fee_pct=0.0, price_basis="level"))[0][0].r_net
        self.assertAlmostEqual(recorded, -1.4)
        self.assertAlmostEqual(level, -1.0)

    def test_short_sign(self):
        e = Events()
        e.entry(direction="SHORT", entry=100.0, sl=105.0, tp1=94.0)
        e.exit("sl_hit", 105.0, entry=100.0, sl=105.0)
        (t,), _ = one(e)
        self.assertAlmostEqual(t.r_net, -1.0)


class StatsTests(unittest.TestCase):
    def test_summarize_empty(self):
        s = summarize([], NOFEE)
        self.assertEqual(s["n"], 0)
        self.assertIsNone(s["win_rate"]); self.assertIsNone(s["avg_r"]); self.assertIsNone(s["profit_factor"])
        self.assertFalse(s["enough"])

    def test_wilson_bounds(self):
        self.assertIsNone(wilson(0, 0))
        for k, n in ((0, 5), (5, 5), (3, 7)):
            lo, hi = wilson(k, n)
            self.assertTrue(0 <= lo <= k / n <= hi <= 1)

    def _seq(self, rs):
        e = Events()
        for r in rs:  # risk 5 -> exit at 100 + 5r
            e.entry(); e.exit("technical_reversal", 100.0 + 5 * r)
        return one(e)[0]

    def test_drawdown_and_streak(self):
        s = summarize(self._seq([1, -1, -1, 2, -3]), NOFEE)
        self.assertAlmostEqual(s["max_dd_r"], 3.0)
        self.assertEqual(s["max_loss_streak"], 2)
        self.assertAlmostEqual(s["sum_r"], -2.0)
        self.assertAlmostEqual(s["profit_factor"], 3 / 5, places=3)
        self.assertEqual((s["wins"], s["losses"]), (2, 3))

    def test_equity_curve(self):
        eq = equity_curve(self._seq([1, -1, 2]))
        self.assertEqual([p["cum_r"] for p in eq], [1.0, 0.0, 2.0])

    def test_group_by_hides_small(self):
        trades = self._seq([1, -1])
        self.assertEqual(group_by(trades, "setup", NOFEE), [])
        g = group_by(trades, "adx", NOFEE, include_small=True)
        self.assertEqual((g[0]["label"], g[0]["n"]), ("25–35", 2))


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "t.db")
        self.svc = ScorecardService(self.store, lambda s: 103.0, NOFEE)

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def _insert(self, rows):
        for r in rows:
            r = {k: v for k, v in r.items() if k != "id"}
            self.store.insert_signal_event(**r)

    def test_cache_and_report(self):
        e = Events(); e.entry(); e.exit("sl_hit", 95.0); e.entry(symbol="ETHUSDT")
        self._insert(e.rows)
        now = T0 + timedelta(days=2)
        r = self.svc.report(days=7, groups=["setup", "rsi"], include_small=True, now=now)
        self.assertEqual(r["summary"]["n"], 1)
        self.assertEqual(r["open"][0]["symbol"], "ETHUSDT")
        self.assertAlmostEqual(r["open"][0]["r_open"], 0.6)  # (103-100)/5
        self.assertEqual(r["prev_summary"]["n"], 0)
        self.assertEqual(r["groups"]["setup"][0]["label"], "long_breakout")
        self.svc.report(days=7, now=now)
        self.assertEqual(self.svc.computes, 1)

        self._insert([Events().exit("tp2_hit", 112.0, symbol="ETHUSDT")])
        r = self.svc.report(days=0, now=now)
        self.assertEqual(self.svc.computes, 2)
        self.assertEqual(r["summary"]["n"], 2)
        self.assertEqual(r["open"], [])

    def test_window_uses_close_time(self):
        e = Events(); e.entry(); e.exit("sl_hit", 95.0)
        self._insert(e.rows)
        later = T0 + timedelta(days=40)
        self.assertEqual(self.svc.report(days=30, now=later)["summary"]["n"], 0)
        self.assertEqual(self.svc.report(days=0, now=later)["summary"]["n"], 1)

    def test_trade_list_open_first(self):
        e = Events(); e.entry(); e.exit("sl_hit", 95.0); e.entry(symbol="ETHUSDT")
        self._insert(e.rows)
        rows = self.svc.trade_list(days=0, now=T0 + timedelta(days=1))
        self.assertEqual([r["status"] for r in rows], ["open", "closed"])


if __name__ == "__main__":
    unittest.main()
