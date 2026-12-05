#!/usr/bin/env python3
"""Offline self-test for the option tracker (stdlib only, temp db, no network).

Run:  python3 selftest.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import options_data as od  # noqa: E402
import tracker  # noqa: E402


def approx(a, b, tol):
    return abs(a - b) <= tol


class BlackScholes(unittest.TestCase):
    def test_textbook(self):
        g = od.greeks("call", 100, 100, 1.0, 0.20, 0.04)
        self.assertTrue(approx(od.bs_price("call", 100, 100, 1.0, 0.20, 0.04), 9.925, 0.001))
        self.assertTrue(approx(g["delta"], 0.6179, 0.0001))
        self.assertTrue(approx(g["gamma"], 0.0191, 0.0001))
        self.assertTrue(approx(g["theta"], -0.0161, 0.0001))
        self.assertTrue(approx(g["vega"], 0.3814, 0.0001))

    def test_put_call_parity(self):
        import math
        c = od.bs_price("call", 100, 100, 1.0, 0.20, 0.04)
        p = od.bs_price("put", 100, 100, 1.0, 0.20, 0.04)
        self.assertTrue(approx(c - p, 100 - 100 * math.exp(-0.04), 1e-6))

    def test_edge_cases(self):
        self.assertIsNone(od.greeks("call", 100, 100, 0, 0.2))
        self.assertIsNone(od.greeks("put", 100, 100, 1, 0))
        self.assertIsNone(od.greeks("put", 100, 0, 1, 0.2))


class CliBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.dir.name, "t.json")

    def tearDown(self):
        self.dir.cleanup()

    def cli(self, *args, ok=True):
        r = subprocess.run([sys.executable, os.path.join(HERE, "tracker.py"), "--db", self.db] + list(args),
                           capture_output=True, text=True, timeout=60)
        if ok:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def trades(self):
        with open(self.db) as f:
            return json.load(f)


class Cli(CliBase):
    def add(self, side="sell", typ="put", strike="50", exp="2027-06-18", prem="2", n="1", date="2026-12-01"):
        return self.cli("add", "XYZ", "--type", typ, "--side", side, "--strike", strike, "--exp", exp,
                        "--premium", prem, "--contracts", n, "--fees", "0", "--date", date)

    def test_close_and_pnl(self):
        self.add(prem="2", n="2")
        self.cli("close", "1", "--premium", "0.5", "--fees", "0", "--date", "2026-12-10")
        t = self.trades()[0]
        self.assertEqual(t["status"], "closed")
        self.assertAlmostEqual(t["realized"], (2 - 0.5) * 100 * 2)  # 300
        self.assertEqual(t["category"], "Skip")
        self.assertTrue(os.path.exists(self.db + ".bak"))

    def test_expired_and_assigned(self):
        self.add(prem="1.5")
        self.add(strike="40", prem="1")
        self.cli("close", "1", "--expired")
        self.assertAlmostEqual(self.trades()[0]["realized"], 150)
        self.cli("close", "2", "--assigned")
        t = self.trades()
        self.assertEqual(t[1]["status"], "assigned")
        self.assertAlmostEqual(t[1]["realized"], 100)  # keeps the whole premium
        self.assertTrue(any(x["type"] == "stock" for x in t))  # shares arrived

    def test_buy_option_loss_and_category(self):
        self.add(side="buy", typ="call", strike="60", exp="2026-12-20", prem="3")
        self.cli("close", "1", "--expired")
        t = self.trades()[0]
        self.assertAlmostEqual(t["realized"], -300)
        self.assertEqual(t["category"], "Hop")

    def test_delete(self):
        self.add()
        r = self.cli("delete", "1", ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(self.trades()), 1)
        self.cli("delete", "1", "--yes")
        self.assertEqual(self.trades(), [])

    def test_group_delete_and_premium_report(self):
        trades = []
        tracker.add_position(trades, "XYZ", [
            {"type": "put", "side": "sell", "strike": 50, "exp": "2027-06-18", "premium": 2, "contracts": 1},
            {"type": "put", "side": "buy", "strike": 45, "exp": "2027-06-18", "premium": 0.5, "contracts": 1}],
            "Bull put spread", fees=0, opened="2026-12-01")
        tracker.save(self.db, trades)
        self.cli("delete", "1", "--yes")
        self.assertEqual(self.trades(), [])
        self.cli("report")
        self.cli("premium")

    def test_bad_input(self):
        r = self.cli("add", "XYZ", "--side", "sell", "--strike", "50", "--exp", "garbage", "--premium", "1", ok=False)
        self.assertNotEqual(r.returncode, 0)
        r = self.cli("close", "99", "--expired", ok=False)
        self.assertNotEqual(r.returncode, 0)


class Premium(unittest.TestCase):
    def leg(self, typ, side, strike, prem, n=1):
        return {"type": typ, "side": side, "strike": strike, "exp": "2027-06-18", "premium": prem, "contracts": n}

    def kind_of(self, legs):
        trades = []
        tracker.add_position(trades, "XYZ", legs, "S", fees=0, opened="2026-12-01")
        return tracker.premium_kind(tracker.positions_of(trades)[0]), trades

    def test_kinds(self):
        L = self.leg
        cases = [
            ([L("put", "sell", 50, 2)], "Cash-secured puts"),
            ([L("call", "sell", 60, 1)], "Short calls"),
            ([L("stock", "buy", 0, 50), L("call", "sell", 60, 1)], "Covered calls"),
            ([L("stock", "sell", 0, 50), L("put", "sell", 40, 1)], "Covered puts"),
            ([L("put", "sell", 50, 2), L("put", "buy", 45, 0.5)], "Credit spreads"),
            ([L("put", "sell", 50, 2), L("call", "sell", 60, 1)], "Short straddles & strangles"),
            ([L("put", "buy", 50, 2)], None),
            ([L("put", "sell", 50, 1), L("put", "buy", 45, 2)], None),
        ]
        for legs, want in cases:
            self.assertEqual(self.kind_of(legs)[0], want, want)

    def test_report_numbers(self):
        trades = []
        tracker.add_position(trades, "XYZ", [self.leg("put", "sell", 50, 2, 2)], fees=0, opened="2026-12-01")
        tracker.close_trade(trades, 1, premium=0.5, fees=0, closed="2026-12-15")
        rep = tracker.premium_report(trades)
        self.assertAlmostEqual(rep["total"]["collected"], 400)
        self.assertAlmostEqual(rep["total"]["kept"], 300)
        self.assertEqual(rep["total"]["wins"], 1)


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.db = os.path.join(cls.dir.name, "t.json")
        cls.port = 8797
        cls.proc = subprocess.Popen([sys.executable, os.path.join(HERE, "app.py"), "--db", cls.db,
                                     "--port", str(cls.port), "--no-browser"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=HERE)
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.port}/", timeout=1)
                break
            except Exception:
                time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=10)
        cls.dir.cleanup()

    def req(self, path="/", method="GET", headers=None, body=None):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method,
                                   data=body, headers=headers or {})
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_index(self):
        self.assertEqual(self.req("/")[0], 200)

    def test_foreign_host(self):
        self.assertEqual(self.req("/", headers={"Host": "evil.example.com"})[0], 403)

    def test_foreign_origin(self):
        code, _ = self.req("/api/trades", "POST", {"Origin": "http://evil.example.com",
                                                    "Content-Type": "application/json"}, b"{}")
        self.assertEqual(code, 403)

    def test_bad_input_is_json_error(self):
        h = {"Content-Type": "application/json"}
        for body in (b"{}", b"not json", b"[1]", b'{"ticker":"X","type":"put","side":"sell","strike":"abc"}',
                     b'{"legs":[1]}'):
            for path in ("/api/trades", "/api/positions", "/api/trades/close"):
                code, data = self.req(path, "POST", h, body)
                self.assertIn(code, (400,), (path, body, code, data))
                self.assertIn("error", json.loads(data))

    def test_add_via_api(self):
        body = json.dumps({"ticker": "XYZ", "type": "put", "side": "sell", "strike": 50, "exp": "2027-06-18",
                           "premium": 2, "contracts": 1, "fees": 0}).encode()
        code, data = self.req("/api/trades", "POST", {"Content-Type": "application/json"}, body)
        self.assertEqual(code, 200, data)
        self.assertTrue(os.path.exists(self.db))


if __name__ == "__main__":
    unittest.main(verbosity=1)
