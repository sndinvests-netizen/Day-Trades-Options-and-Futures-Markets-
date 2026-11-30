"""Nowflation: a daily US inflation reading, for the Nowflation tab.

Sources (no API key):
- https://nowflation.com/api/inflation/export/realtime.csv  Nowflation Realtime, daily YoY (date,index_value,yoy,...)
- https://nowflation.com/api/inflation/export/headline.csv  Nowflation CPI Gauge, daily YoY (what CPI would read today)
- https://api.bls.gov/publicAPI/v1/timeseries/data/CUUR0000SA0  official CPI-U (BLS, not seasonally adjusted, the
  headline YoY), last 3 years monthly; YoY worked out here
Nowflation updates each morning before the US open, so the files are fetched at most hourly and the last good
copy is kept in nowflation_cache.json (gitignored). Nowflation's terms: free to use with credit and a link back
to nowflation.com; the raw files may not be resold.
"""
import csv
import io
import json
import os
import threading
import time
import urllib.request

from options_data import QuoteError

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(HERE, "nowflation_cache.json")
REFRESH_SECONDS = 60 * 60
RETRY_SECONDS = 5 * 60
URLS = {
    "realtime": "https://nowflation.com/api/inflation/export/realtime.csv",
    "gauge": "https://nowflation.com/api/inflation/export/headline.csv",
    "cpi": "https://api.bls.gov/publicAPI/v1/timeseries/data/CUUR0000SA0",
}
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) option-tracker"}

_mem = {"at": 0, "data": None, "tried": 0, "error": None}
_lock = threading.Lock()


def _get(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as r:
        return list(csv.DictReader(io.StringIO(r.read().decode("utf-8"))))


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _daily(rows):
    """[[date, yoy %]] from a Nowflation export, skipping rows without a YoY."""
    out = []
    for r in rows:
        y = _f(r.get("yoy"))
        if y is not None and r.get("date"):
            out.append([r["date"], round(y * 100, 3)])
    return out


def _cpi_yoy():
    """Official CPI-U YoY % by month (headline, not seasonally adjusted) from the BLS public API."""
    req = urllib.request.Request(URLS["cpi"], headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.load(r)
    lvl = {}
    for x in d["Results"]["series"][0]["data"]:
        if x["period"].startswith("M") and x["period"] != "M13":
            v = _f(x["value"])
            if v is not None:
                lvl[f"{x['year']}-{x['period'][1:]}"] = v
    out = []
    for m in sorted(lvl):
        y, mo = m.split("-")
        prev = f"{int(y) - 1}-{mo}"
        base = lvl.get(prev)
        if base is None:
            # October 2025 was never published (shutdown); BLS bridges the gap with the geometric mean of
            # the months either side, so do the same.
            py, pm = int(y) - 1, int(mo)
            a = lvl.get(f"{py}-{pm - 1:02d}") if pm > 1 else lvl.get(f"{py - 1}-12")
            b = lvl.get(f"{py}-{pm + 1:02d}") if pm < 12 else lvl.get(f"{py + 1}-01")
            base = (a * b) ** 0.5 if a and b else None
        if base:
            out.append([m + "-01", round((lvl[m] / base - 1) * 100, 1)])
    return out


def _change(series, days):
    """YoY change in points over the last `days` calendar days (nearest earlier reading)."""
    if not series:
        return None
    from datetime import date, timedelta
    last_d, last_v = series[-1]
    cut = (date.fromisoformat(last_d) - timedelta(days=days)).isoformat()
    for d, v in reversed(series):
        if d <= cut:
            return round(last_v - v, 3)
    return None


def _build():
    rt = _daily(_get(URLS["realtime"]))
    ga = _daily(_get(URLS["gauge"]))
    try:
        cpi = _cpi_yoy()
    except Exception:
        cpi = (_mem["data"] or {}).get("cpi", [])
    if not rt or not ga:
        raise QuoteError("Nowflation's data files came back empty")

    def head(s):
        return {"date": s[-1][0], "yoy": s[-1][1], "d1": _change(s, 1), "w1": _change(s, 7),
                "m1": _change(s, 30), "y1": _change(s, 365),
                "hi52": max(v for d, v in s[-365:]), "lo52": min(v for d, v in s[-365:])}

    out = {"realtime": head(rt), "gauge": head(ga), "series": {"realtime": rt, "gauge": ga}, "cpi": cpi,
           "cpi_last": {"month": cpi[-1][0][:7], "yoy": cpi[-1][1]} if cpi else None,
           "fetched": time.strftime("%Y-%m-%d %H:%M"), "source": "nowflation.com"}
    if cpi:
        out["gap"] = round(out["realtime"]["yoy"] - cpi[-1][1], 2)
    return out


def _load_cache():
    try:
        with open(CACHE_FILE) as f:
            d = json.load(f)
        _mem["data"], _mem["at"] = d, d.get("_at", 0)
    except (OSError, ValueError):
        pass


def nowflation():
    with _lock:
        if _mem["data"] is None:
            _load_cache()
        now = time.time()
        stale = now - _mem["at"] > REFRESH_SECONDS
        if stale and now - _mem["tried"] > RETRY_SECONDS:
            _mem["tried"] = now
            try:
                d = _build()
                d["_at"] = now
                _mem.update(data=d, at=now, error=None)
                tmp = CACHE_FILE + ".tmp"
                with open(tmp, "w") as f:
                    json.dump(d, f)
                os.replace(tmp, CACHE_FILE)
            except Exception as e:  # keep serving the last good copy
                _mem["error"] = str(e)
        if _mem["data"] is None:
            raise QuoteError("Couldn't load Nowflation: " + (_mem["error"] or "no data yet"))
        d = dict(_mem["data"])
        d.pop("_at", None)
        if _mem["error"]:
            d["warning"] = "Showing the last saved copy; the latest fetch failed: " + _mem["error"]
        return d


if __name__ == "__main__":
    d = nowflation()
    print(json.dumps({k: d[k] for k in ("realtime", "gauge", "cpi_last", "gap", "fetched")}, indent=1))
