"""Draw GEX levels on the MES and MNQ TradingView charts (weekday mornings, launchd job
com.soundinvestmentsolutions.gexfutures; owner request 2026-11-25).

Futures options aren't on Yahoo, and Yahoo's SPX/NDX index chains give nonsense walls, so the levels come
from the ETFs that track the same index: SPY for MES (S&P 500) and QQQ for MNQ (Nasdaq-100). Each ETF level
(call wall, put wall, gamma flip, zero-gamma) is converted to the futures price with the futures/ETF ratio
at the last regular-session bar both traded (prior close before the open), rounded to the 0.25 tick.
Labels show the source strike, e.g. "Call wall 7366.25 · SPY 730 (GEX)"; a redraw replaces the old GEX lines.

Needs the tracker running (it starts it if not) and Chrome with TradingView logged in.
Usage: python gex_futures.py [--dry-run]
"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import yfinance as yf

HERE = Path(__file__).resolve().parent
URL = "http://127.0.0.1:8765"
PAIRS = [("MES", "MES=F", "MES1!", "SPY"), ("MNQ", "MNQ=F", "MNQ1!", "QQQ")]
LEVELS = [("call", "call_wall", "Call wall"), ("put", "put_wall", "Put wall"),
          ("flip", "gamma_flip", "Gamma flip"), ("zero", "profile_flip", "Zero-gamma")]


def up():
    try:
        urllib.request.urlopen(URL + "/", timeout=3)
        return True
    except Exception:
        return False


def ensure_tracker():
    if up():
        return
    subprocess.Popen(["./run.sh", "--no-browser"], cwd=HERE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    for _ in range(90):
        time.sleep(1)
        if up():
            return
    raise SystemExit("tracker did not start")


def api(path, body=None, timeout=180):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.load(r)
    if isinstance(d, dict) and d.get("error"):
        raise RuntimeError(d["error"])
    return d


def ratio(fut, etf):
    """futures / ETF price at the latest 5-minute regular-session bar both have."""
    f = yf.Ticker(fut).history(period="5d", interval="5m")["Close"]
    e = yf.Ticker(etf).history(period="5d", interval="5m")["Close"]
    common = f.index.intersection(e.index)
    if not len(common):
        raise RuntimeError(f"no overlapping bars for {fut} and {etf}")
    t = common.max()
    return float(f[t]) / float(e[t]), t


def tick(x):
    return round(x * 4) / 4


def main(dry=False):
    ensure_tracker()
    out = []
    for name, yfut, tv, etf in PAIRS:
        try:
            g = api(f"/api/gex?ticker={etf}")
            r, at = ratio(yfut, etf)
            lines = []
            for kind, key, label in LEVELS:
                v = g.get(key)
                if v is None or v <= 0:
                    continue
                p = tick(v * r)
                lines.append({"kind": kind, "price": p, "label": f"{label} {p:.2f} · {etf} {v:g} (GEX)"})
            if not dry:
                api("/api/tv-line", {"symbol": tv, "lines": lines})
            out.append(f"{name} (from {etf}, x{r:.3f}): " + ", ".join(
                f"{l['label'].split(' · ')[0]}" for l in lines))
        except Exception as e:
            out.append(f"{name}: failed ({e})")
    msg = "GEX levels " + ("(dry run) " if dry else "drawn on TradingView: ") + "; ".join(out)
    print(msg)
    return msg


if __name__ == "__main__":
    main("--dry-run" in sys.argv)
