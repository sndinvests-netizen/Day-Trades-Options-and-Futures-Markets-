"""Market snapshot: where the major indices and the 2- and 10-year Treasury yields are trending, on the day,
the week and the month, for the Snapshot tab (owner request 2026-12-09).

Sources (no API key):
- Yahoo (yfinance): ^GSPC, ^NDX, ^DJI, ^RUT daily bars (about 15 minutes delayed in session) and ^TNX
  (10-year yield, in percent) and DX-Y.NYB (ICE US Dollar Index).
- 2-year yield: FRED DGS2 (Treasury constant maturity, daily, posted the next business day) for history, with
  Yahoo's 2YY=F (CME 2-Year Yield futures) as today's live reading when it is newer than FRED's last day.

Trend on each timeframe uses that timeframe's own bars (daily, weekly, monthly closes): Up when the close is
above its 10-bar EMA and the 10 is above the 20, Down when both are reversed, otherwise Mixed. Change is the
current bar against the previous bar's close (the day, the week so far, the month so far).
"""
import csv
import io
import threading
import time
import urllib.request

from options_data import QuoteError, _yf

INDICES = [("^GSPC", "S&P 500"), ("^NDX", "Nasdaq 100"), ("^DJI", "Dow Jones"), ("^RUT", "Russell 2000")]
FRED_2Y = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS2&cosd={start}"
# FRED stalls requests whose User-Agent looks like a browser or a custom client; a plain curl one is served.
HEADERS = {"User-Agent": "curl/8.7.1", "Accept": "*/*"}
REFRESH_SECONDS = 5 * 60

_mem = {"at": 0, "data": None}
_lock = threading.Lock()


def _ema(vals, n):
    if len(vals) < n:
        return None
    k, e = 2 / (n + 1), sum(vals[:n]) / n
    for v in vals[n:]:
        e = v * k + e * (1 - k)
    return e


def _trend(closes):
    if len(closes) < 21:
        return {"trend": None}
    e10, e20 = _ema(closes, 10), _ema(closes, 20)
    c = closes[-1]
    t = "Up" if c > e10 > e20 else "Down" if c < e10 < e20 else "Mixed"
    return {"trend": t, "ema10": round(e10, 3), "ema20": round(e20, 3)}


def _bars(series, kind):
    """Last close of each day / ISO week / month from [[date, close]] (date 'YYYY-MM-DD')."""
    if kind == "day":
        return series
    from datetime import date
    out = {}
    for d, v in series:
        y, m, dd = map(int, d.split("-"))
        key = date(y, m, dd).isocalendar()[:2] if kind == "week" else (y, m)
        out[key] = [d, v]
    return [out[k] for k in sorted(out)]


def _frames(series, yields=False):
    res = {}
    for kind in ("day", "week", "month"):
        b = _bars(series, kind)
        closes = [v for d, v in b]
        f = _trend(closes)
        if len(closes) >= 2:
            prev, cur = closes[-2], closes[-1]
            f["chg"] = round((cur - prev) * 100, 1) if yields else round((cur / prev - 1) * 100, 2)
            f["since"] = b[-2][0]
        res[kind] = f
    return res


def _row(sym, name, series, yields=False):
    if len(series) < 30:
        raise QuoteError(f"{name}: not enough price history")
    last_d, last = series[-1]
    yr = [v for d, v in series[-252:]]
    return {"sym": sym, "name": name, "last": round(last, 3 if yields else 2), "date": last_d,
            "frames": _frames(series, yields), "spark": [round(v, 3) for d, v in series[-65:]],
            "hi52": round(max(yr), 3), "lo52": round(min(yr), 3), "yield": yields}


def _yahoo(symbols):
    yf = _yf()
    out = {}
    for s in symbols:
        h = yf.Ticker(s).history(period="5y", interval="1d", auto_adjust=False)
        out[s] = [[i.strftime("%Y-%m-%d"), float(c)] for i, c in h["Close"].dropna().items() if c > 0]
    return out


def _fred_2y():
    from datetime import date
    req = urllib.request.Request(FRED_2Y.format(start=date(date.today().year - 5, 1, 1).isoformat()), headers=HEADERS)
    with urllib.request.urlopen(req, timeout=15) as r:
        rows = list(csv.reader(io.StringIO(r.read().decode("utf-8"))))
    out = []
    for row in rows[1:]:
        try:
            out.append([row[0], float(row[1])])
        except (ValueError, IndexError):
            pass  # holidays come through as "."
    return out[-1300:]


def _build():
    data = _yahoo([s for s, n in INDICES] + ["^TNX", "2YY=F", "DX-Y.NYB"])
    rows = [_row(s, n, data[s]) for s, n in INDICES]
    ten = _row("^TNX", "10-year Treasury", data["^TNX"], yields=True)
    two_src = "FRED DGS2"
    try:
        two = _fred_2y()
    except Exception:
        two = []
    live = data.get("2YY=F") or []
    if live and (not two or live[-1][0] > two[-1][0]):
        two.append(live[-1]); two_src = "FRED DGS2 + CME 2-Year Yield futures (today)"
    if not two:
        raise QuoteError("2-year yield: no data from FRED or Yahoo")
    two_row = _row("US2Y", "2-year Treasury", two, yields=True)
    two_row["source"] = two_src
    ten["source"] = "Yahoo ^TNX"
    # 2s10s spread on days both have a reading
    tm = dict(data["^TNX"])
    spread = [[d, round(tm[d] - v, 3)] for d, v in two if d in tm]
    sp = _row("2s10s", "10Y minus 2Y spread", spread, yields=True) if len(spread) >= 30 else None

    def tally(kind):
        ts = [r["frames"][kind].get("trend") for r in rows]
        return {t: ts.count(t) for t in ("Up", "Down", "Mixed")}

    dxy = _row("DXY", "US Dollar Index (DXY)", data["DX-Y.NYB"])
    return {"indices": rows, "yields": [two_row, ten], "spread": sp, "dollar": dxy,
            "tally": {k: tally(k) for k in ("day", "week", "month")},
            "fetched": time.strftime("%Y-%m-%d %H:%M")}


def snapshot(force=False):
    with _lock:
        if force or not _mem["data"] or time.time() - _mem["at"] > REFRESH_SECONDS:
            _mem["data"], _mem["at"] = _build(), time.time()
        return _mem["data"]
