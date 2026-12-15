#!/usr/bin/env python3
"""Offline self-test for the option tracker (stdlib only, Python 3.9 compatible).

Run:  python3 selftest.py
Uses a temporary trades file only; never touches trades.json and needs no network.
"""
import contextlib
import http.client
import io
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import options_data as od  # noqa: E402
import tracker  # noqa: E402

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", name, detail)


def near(name, got, want, tol):
    check(name, got is not None and abs(got - want) <= tol, "got %r want %r" % (got, want))


def cli(db, *args):
    """Run tracker.main in-process; return (exit message or None, stdout)."""
    out, err = io.StringIO(), None
    with contextlib.redirect_stdout(out):
        try:
            tracker.main(["--db", db] + [str(a) for a in args])
        except SystemExit as e:
            err = str(e.code)
    return err, out.getvalue()


def test_black_scholes():
    g = od.greeks("call", 100, 100, 1.0, 0.20, r=0.04)
    near("call delta", g["delta"], 0.6179, 5e-4)
    near("gamma", g["gamma"], 0.0191, 5e-4)
    near("theta/day", g["theta"], -0.0161, 5e-4)
    near("vega", g["vega"], 0.3814, 5e-4)
    c = od.bs_price("call", 100, 100, 1.0, 0.20, r=0.04)
    p = od.bs_price("put", 100, 100, 1.0, 0.20, r=0.04)
    near("call price", c, 9.925, 1e-3)
    near("put-call parity", c - p, 100 - 100 * 2.718281828459045 ** -0.04, 1e-9)
    near("put delta", od.greeks("put", 100, 100, 1.0, 0.20, r=0.04)["delta"], 0.6179 - 1, 5e-4)
    check("greeks None on missing IV", od.greeks("call", 100, 100, 1.0, 0) is None)
    check("greeks None on expired", od.greeks("call", 100, 100, 0, 0.2) is None)
    check("greeks None on NaN/negative inputs", od.greeks("call", 100, 100, 1, float("nan")) is None
          and od.greeks("call", float("nan"), 100, 1, .2) is None and od.greeks("call", -5, 100, 1, .2) is None)
    near("bs_price zero spot -> intrinsic", od.bs_price("put", 0, 100, 1, .2), 100.0, 1e-9)
    near("bs_price zero strike -> intrinsic", od.bs_price("call", 100, 0, 1, .2), 100.0, 1e-9)
    near("bs_price at expiry", od.bs_price("put", 90, 100, 0, 0.2), 10.0, 1e-9)


def test_cli():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "t.json")
        o = dict(date="2026-12-01", fees=0)

        def add(*a):
            return cli(db, "add", *a, "--date", o["date"], "--fees", 0)

        add("SPY", "--side", "sell", "--strike", 100, "--exp", "2027-01-15", "--premium", 2.00)      # 1 CSP
        add("TSLA", "--type", "call", "--side", "sell", "--strike", 110, "--exp", "2027-01-15",
            "--premium", 1.00, "--contracts", 2)                                                      # 2 short call
        add("AAPL", "--side", "sell", "--strike", 50, "--exp", "2027-01-15", "--premium", 1.50)      # 3 assigned
        add("QQQ", "--type", "call", "--side", "buy", "--strike", 100, "--exp", "2027-09-17",
            "--premium", 3.00)                                                                        # 4 long call (Skip)
        add("IWM", "--side", "buy", "--strike", 100, "--exp", "2027-01-15", "--premium", 2.00)       # 5 long put
        add("NVDA", "--type", "call", "--side", "buy", "--strike", 100, "--exp", "2028-06-16",
            "--premium", 10.00)                                                                       # 6 Leap
        t = tracker.load(db)
        check("categories", [x["category"] for x in t] == ["Hop", "Hop", "Hop", "Skip", "Hop", "Leap"],
              [x["category"] for x in t])
        check("db written + bak", os.path.exists(db) and os.path.exists(db + ".bak"))
        check("bad expiry rejected", cli(db, "add", "SPY", "--side", "sell", "--strike", 1, "--exp", "2020-01-01",
                                          "--premium", 1, "--date", "2026-12-01")[0] is not None)

        cli(db, "close", 1, "--premium", 0.50, "--fees", 0, "--date", "2026-12-10")
        cli(db, "close", 2, "--expired", "--date", "2027-01-15")
        cli(db, "close", 3, "--assigned", "--date", "2027-01-15")
        cli(db, "close", 4, "--premium", 5.00, "--fees", 0, "--date", "2026-12-20")
        cli(db, "close", 5, "--premium", 0.50, "--fees", 0, "--date", "2026-12-12")
        t = {x["id"]: x for x in tracker.load(db)}
        near("CSP bought back", t[1]["realized"], 150, 1e-9)
        check("expired status", t[2]["status"] == "expired")
        near("expired short call (2 contracts)", t[2]["realized"], 200, 1e-9)
        check("assigned status", t[3]["status"] == "assigned")
        near("assigned put keeps premium", t[3]["realized"], 150, 1e-9)
        shares = [x for x in t.values() if x["type"] == "stock"]
        check("assignment creates share lot", len(shares) == 1 and shares[0]["premium"] == 50, shares)
        near("long call win", t[4]["realized"], 200, 1e-9)
        near("long put loss", t[5]["realized"], -150, 1e-9)
        check("double close refused", cli(db, "close", 1, "--premium", 1)[0] is not None)
        check("close without price refused", cli(db, "close", 6)[0] is not None)
        check("assigned long needs value", cli(db, "close", 6, "--assigned")[0] is not None)

        err, out = cli(db, "report")
        check("report TOTAL row", "TOTAL" in out and "$+550" in out.replace(",", "").replace(" ", "") or
              "550" in out, out)
        rep = tracker.report_groups(tracker.load(db))
        total = [r for r in rep if r[0] == "TOTAL"][0]
        check("report total 5 positions, 4 wins, 550", total[1] == 5 and total[2] == 4 and abs(total[3] - 550) < 1e-9, total)

        prem = tracker.premium_report(tracker.load(db))
        rows = {r["kind"]: r for r in prem["by_kind"]}
        near("CSP collected", rows["Cash-secured puts"]["collected"], 350, 1e-9)
        near("CSP kept", rows["Cash-secured puts"]["kept"], 300, 1e-9)
        near("short call kept", rows["Short calls"]["kept"], 200, 1e-9)
        check("debit trades excluded", sum(r["positions"] for r in prem["by_kind"]) == 3, prem["by_kind"])
        err, out = cli(db, "premium")
        check("premium CLI prints", "Cash-secured puts" in out, out)

        # delete: needs --yes
        before = len(tracker.load(db))
        err, _ = cli(db, "delete", 6)
        check("delete without --yes keeps trade", err is not None and len(tracker.load(db)) == before)
        cli(db, "delete", 6, "--yes")
        check("delete --yes removes", len(tracker.load(db)) == before - 1)
        check("delete unknown id", cli(db, "delete", 99, "--yes")[0] is not None)
        check("bak has previous version", len(json.load(open(db + ".bak"))) == before)
        cli(db, "list", "--status", "all")


def leg(type, side, strike, prem, n=1, exp="2027-06-18"):
    return {"type": type, "side": side, "strike": strike, "exp": exp if type != "stock" else None,
            "premium": prem, "contracts": n}


def test_premium_kinds_and_groups():
    t = []
    cases = [
        ("Covered calls", [leg("stock", "buy", 0, 50), leg("call", "sell", 55, 1.0)]),
        ("Covered puts", [leg("stock", "sell", 0, 50), leg("put", "sell", 45, 1.0)]),
        ("Credit spreads", [leg("put", "sell", 100, 2.0), leg("put", "buy", 95, 1.0)]),
        ("Short straddles & strangles", [leg("put", "sell", 90, 1.0), leg("call", "sell", 110, 1.0)]),
        ("Cash-secured puts", [leg("put", "sell", 100, 2.0)]),
        ("Short calls", [leg("call", "sell", 100, 2.0)]),
        (None, [leg("call", "buy", 100, 3.0), leg("call", "sell", 105, 1.0)]),   # debit spread
        (None, [leg("call", "buy", 100, 3.0)]),
    ]
    for want, legs in cases:
        recs = tracker.add_position(t, "XYZ", [dict(l) for l in legs], fees=0, opened="2026-12-01")
        check("premium_kind %s" % want, tracker.premium_kind(recs) == want, tracker.premium_kind(recs))
    check("groups share id", len({x["group"] for x in t[:2]}) == 1 and t[0]["group"] != t[2]["group"])
    check("stock-only position refused", _raises(lambda: tracker.add_position([], "X", [leg("stock", "buy", 0, 5)], fees=0)))
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "g.json")
        tracker.save(db, t)
        gid = t[2]["group"]
        n_group = len([x for x in t if x.get("group") == gid])
        err, out = cli(db, "delete", t[2]["id"], "--yes")
        left = tracker.load(db)
        check("group deletes as a whole", len(left) == len(t) - n_group and not any(x.get("group") == gid for x in left))


def _raises(fn):
    try:
        fn()
    except tracker.TradeError:
        return True
    except Exception:
        return False
    return False


def req(port, method, path, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data


def test_server():
    port = 8797
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "s.json")
        env = dict(os.environ)
        env["TRACKER_SELFTEST"] = "1"
        p = subprocess.Popen([sys.executable, os.path.join(HERE, "app.py"), "--db", db, "--port", str(port),
                              "--no-browser"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=d)
        try:
            for _ in range(50):
                try:
                    st, _b = req(port, "GET", "/")
                    break
                except OSError:
                    time.sleep(0.2)
            else:
                check("server starts", False)
                return
            check("GET / is 200", st == 200, st)
            st, _b = req(port, "GET", "/", {"Host": "evil.example.com"})
            check("foreign Host is 403", st == 403, st)
            st, _b = req(port, "POST", "/api/trades", {"Origin": "http://evil.example.com",
                                                       "Content-Type": "application/json"}, "{}")
            check("foreign Origin POST is 403", st == 403, st)
            for name, body in (("bad numbers", '{"ticker":"SPY","type":"put","side":"sell","strike":"abc","exp":"2027-01-15","premium":1}'),
                               ("not an object", "[1,2]"), ("bad json", "{nope"), ("empty", "{}")):
                st, b = req(port, "POST", "/api/trades", {"Content-Type": "application/json"}, body)
                try:
                    ok = st in (400, 422) and "error" in json.loads(b)
                except ValueError:
                    ok = False
                check("bad input -> JSON error (%s)" % name, ok, (st, b[:100]))
            st, b = req(port, "GET", "/api/positions")
            check("GET /api/positions JSON", st == 200 and json.loads(b) is not None, (st, b[:100]))
            # a valid add goes through and the file is written in the temp db only
            body = '{"ticker":"SPY","type":"put","side":"sell","strike":100,"exp":"2099-01-15","premium":2,"fees":0}'
            st, b = req(port, "POST", "/api/trades", {"Content-Type": "application/json"}, body)
            check("valid add 200", st == 200, (st, b[:200]))
            check("added to temp db", os.path.exists(db) and len(json.load(open(db))) == 1)
        finally:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()


def main():
    for t in (test_black_scholes, test_cli, test_premium_kinds_and_groups, test_server):
        try:
            t()
        except Exception as e:  # a crashing test counts as a failure
            import traceback
            traceback.print_exc()
            check(t.__name__ + " crashed", False, repr(e))
    print("selftest: %d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
