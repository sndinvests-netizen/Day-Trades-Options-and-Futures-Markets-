"""Yahoo Finance option data and Black-Scholes Greeks, shared by tracker.py and app.py.

Data comes from the free yfinance library and may be delayed about 15 minutes.
To switch to a broker feed later (Schwab, Tastytrade, Tradier), replace
expirations(), spot_price() and chain_rows(); everything else builds on them.
"""
import math
import time
from datetime import datetime
from zoneinfo import ZoneInfo

RISK_FREE_RATE = 0.04
ET = ZoneInfo("America/New_York")
CACHE_SECONDS = 30            # don't ask Yahoo for the same thing more than twice a minute
NEWS_CACHE_SECONDS = 300      # headlines are re-fetched at most every 5 minutes per ticker
NEWS_PER_TICKER = 10
UNUSUAL_MIN_VOLUME = 500      # unusual = at least this many contracts traded ...
UNUSUAL_VOL_OI = 2            # ... and at least this multiple of open interest
IV_FLOOR = 0.03               # Yahoo IV below this is a placeholder, not a real number
IV_CEILING = 3.0              # ... and above this (300%) it is junk from a stale or one-sided quote
NEAR_MONEY = 0.20             # only borrow IV from out-of-the-money strikes within 20% of the stock price
FALLBACK_IV = 0.5             # last resort when nothing better is available


class QuoteError(Exception):
    pass


def _yf():
    try:
        import yfinance as yf
    except ImportError:
        raise QuoteError("yfinance not installed: run  pip3 install -r requirements.txt")
    return yf


_cache = {}


def _cached(key, fn, ttl=CACHE_SECONDS):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    value = fn()
    _cache[key] = (time.time(), value)
    return value


def _num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if math.isnan(x) else x


# ---------- math ----------

def years_to_expiry(exp, now=None):
    """Time from now to 4pm ET on the expiration date, in years (at least one hour)."""
    now = now or datetime.now(ET)
    close = datetime.strptime(exp, "%Y-%m-%d").replace(hour=16, tzinfo=ET)
    return max((close - now).total_seconds(), 3600) / (365 * 86400)


def norm_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def norm_pdf(x):
    return math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


def _finite_pos(x):
    return isinstance(x, (int, float)) and math.isfinite(x) and x > 0


def greeks(kind, spot, strike, t, iv, r=RISK_FREE_RATE):
    """Black-Scholes Greeks per share of one long contract.

    theta is per calendar day, vega per 1 point of IV. Returns None when Yahoo's IV
    is missing or junk (it reports ~0 for some deep in-the-money and weekend quotes).
    """
    if not all(map(_finite_pos, (spot, strike, t))) or not _finite_pos(iv) or iv < 0.01:
        return None
    st = iv * math.sqrt(t)
    d1 = (math.log(spot / strike) + (r + iv * iv / 2) * t) / st
    d2 = d1 - st
    pdf = norm_pdf(d1)
    disc = strike * math.exp(-r * t)
    decay = -spot * pdf * iv / (2 * math.sqrt(t))
    if kind == "call":
        delta, theta = norm_cdf(d1), decay - r * disc * norm_cdf(d2)
    else:
        delta, theta = norm_cdf(d1) - 1, decay + r * disc * norm_cdf(-d2)
    return {"delta": delta, "gamma": pdf / (spot * st),
            "theta": theta / 365, "vega": spot * pdf * math.sqrt(t) / 100}


def bs_price(kind, spot, strike, t, iv, r=RISK_FREE_RATE):
    """Black-Scholes value per share of one contract."""
    if not (_finite_pos(t) and _finite_pos(iv) and _finite_pos(spot) and _finite_pos(strike)):
        # expired, no usable IV, or a zero/negative/NaN price: fall back to intrinsic value
        return max(0.0, spot - strike) if kind == "call" else max(0.0, strike - spot)
    st = iv * math.sqrt(t)
    d1 = (math.log(spot / strike) + (r + iv * iv / 2) * t) / st
    d2 = d1 - st
    disc = strike * math.exp(-r * t)
    if kind == "call":
        return spot * norm_cdf(d1) - disc * norm_cdf(d2)
    return disc * norm_cdf(-d2) - spot * norm_cdf(-d1)


AM_STEPS = 150   # binomial steps for American puts: within a few cents of a 1,000-step tree on a 1-2 year LEAPS


def am_put(spot, strike, t, iv, r=RISK_FREE_RATE, steps=AM_STEPS, with_delta=False):
    """American (early-exercise) put value per share, from a Cox-Ross-Rubinstein binomial tree.
    Listed US equity puts can be exercised early, so a deep in-the-money put trades near intrinsic and
    its delta is near -1; Black-Scholes (European) understates both. with_delta=True returns (value, delta)."""
    import numpy as np
    if t <= 0 or not iv or iv <= 0:
        v = max(0.0, strike - spot)
        return (v, -1.0 if spot < strike else 0.0) if with_delta else v
    dt = t / steps
    u = math.exp(iv * math.sqrt(dt))
    d = 1 / u
    p = (math.exp(r * dt) - d) / (u - d)
    disc = math.exp(-r * dt)
    j = np.arange(steps + 1)
    s = spot * u ** (steps - 2 * j)              # prices at expiry, high to low
    v = np.maximum(strike - s, 0.0)
    delta = None
    for n in range(steps - 1, -1, -1):
        s = s[:-1] * d                           # one step earlier: s_n[j] = spot * u^(n-2j)
        v = np.maximum(disc * (p * v[:-1] + (1 - p) * v[1:]), strike - s)
        if n == 1:
            delta = (v[0] - v[1]) / (s[0] - s[1])
    val = float(v[0])
    return (val, float(delta)) if with_delta else val


def am_put_iv(spot, strike, t, price, r=RISK_FREE_RATE):
    """The IV at which the American put tree gives this price, or None when the price is at or under
    intrinsic (nothing to solve from) or needs an IV outside 1%-500%."""
    if not spot or not strike or t <= 0 or price <= 0:
        return None
    lo, hi = 0.01, 5.0
    if not am_put(spot, strike, t, lo, r) < price < am_put(spot, strike, t, hi, r):
        return None
    for _ in range(30):
        mid = (lo + hi) / 2
        if am_put(spot, strike, t, mid, r) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def implied_vol(kind, spot, strike, t, price, r=RISK_FREE_RATE):
    """The IV at which Black-Scholes gives this price, or None when the price has (almost)
    no time value to solve from (at or below intrinsic) or needs an IV outside 1%-500%."""
    if not spot or not strike or t <= 0 or price <= 0:
        return None
    lo, hi = 0.01, 5.0
    if not bs_price(kind, spot, strike, t, lo, r) < price < bs_price(kind, spot, strike, t, hi, r):
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs_price(kind, spot, strike, t, mid, r) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def max_pain(calls, puts):
    """Strike where option holders' total payout at expiration is smallest."""
    strikes = sorted({r["strike"] for r in calls + puts})
    if not strikes:
        return None

    def payout(price):
        return (sum(r["oi"] * max(0.0, price - r["strike"]) for r in calls)
                + sum(r["oi"] * max(0.0, r["strike"] - price) for r in puts))
    return min(strikes, key=payout)


# ---------- Yahoo ----------

# Cash-settled index options are listed on Yahoo under the index symbol: VIX -> ^VIX
YAHOO_INDEXES = {"VIX", "SPX", "XSP", "NDX", "RUT"}


def yahoo_symbol(ticker):
    """Yahoo spells class shares with a dash (BRK.B -> BRK-B) and indexes with a caret (VIX -> ^VIX)."""
    ticker = ticker.upper().strip().replace(".", "-")
    return "^" + ticker if ticker in YAHOO_INDEXES else ticker


def expirations(ticker):
    yf = _yf()
    ticker = yahoo_symbol(ticker)

    def fetch():
        try:
            got = list(yf.Ticker(ticker).options)
        except Exception as e:
            got, err = [], QuoteError(f"{ticker}: {e}")
        else:
            err = None
        if not got:   # Yahoo errored or (often when rate limiting) sent an empty list: ask Tradier
            alt = _tradier(lambda t: t.expirations(_tsym(ticker)))
            if alt:
                return alt
            if err:
                raise err
        return got
    exps = _cached(("exps", ticker), fetch)
    if not exps:
        raise QuoteError(f"No options listed for {ticker}")
    return exps


def spot_price(ticker):
    yf = _yf()
    ticker = yahoo_symbol(ticker)

    def fetch():
        try:
            return float(yf.Ticker(ticker).fast_info["last_price"])
        except Exception as e:
            alt = _tradier(lambda t: t.spot(_tsym(ticker)))
            if alt:
                return alt
            raise QuoteError(f"{ticker}: no stock price ({e})")
    return _cached(("spot", ticker), fetch)


def _vol_quote(sym, name):
    """A Cboe volatility index from Yahoo (^VIX, ^VXN): level, previous close and change."""
    yf = _yf()

    def fetch():
        t = yf.Ticker("^" + sym)
        try:
            fi = t.fast_info
            return float(fi["last_price"]), float(fi["previous_close"]), None
        except Exception as e:
            err = e
        # Yahoo sometimes has no intraday feed for an index (^VXN some days): fast_info then has no
        # previous close. Fall back to the last two daily closes and mark the quote stale.
        try:
            h = t.history(period="10d", interval="1d")
            rows = [(d, float(c)) for d, c in zip(h.index, h["Close"]) if c == c and c > 0]
        except Exception:
            rows = []
        if len(rows) < 2:
            raise QuoteError(f"{name}: no quote ({err})")
        return rows[-1][1], rows[-2][1], rows[-1][0].strftime("%Y-%m-%d")
    level, prev, stale = _cached((sym.lower(),), fetch)
    out = {"level": level, "prev_close": prev, "change": level - prev,
           "as_of": stale or datetime.now(ET).isoformat(timespec="seconds")}
    if stale:
        out["stale"] = True   # last close only: Yahoo has no live quote right now
    return out


def _vol_history(sym, name):
    """One year of daily closes for a volatility index (panel chart and where today ranks in the year)."""
    yf = _yf()

    def fetch():
        try:
            h = yf.Ticker("^" + sym).history(period="1y", interval="1d")
        except Exception as e:
            raise QuoteError(f"{name}: no history ({e})")
        rows = [(d.strftime("%Y-%m-%d"), round(float(c), 2)) for d, c in zip(h.index, h["Close"]) if c == c and c > 0]
        if len(rows) < 20:
            raise QuoteError(f"{name}: not enough history")
        return {"dates": [d for d, _ in rows], "closes": [c for _, c in rows]}
    return _cached((sym.lower() + "hist",), fetch, ttl=15 * 60)


def vix():
    """The CBOE Volatility Index (^VIX)."""
    return _vol_quote("VIX", "VIX")


def vix_history():
    return _vol_history("VIX", "VIX")


def vxn():
    """The Cboe Nasdaq-100 Volatility Index (^VXN)."""
    return _vol_quote("VXN", "VXN")


def vxn_history():
    return _vol_history("VXN", "VXN")


def historical_vol(ticker):
    """Annualized 30-trading-day close-to-close volatility, or None."""
    yf = _yf()
    ticker = yahoo_symbol(ticker)

    def fetch():
        try:
            closes = [c for c in yf.Ticker(ticker).history(period="3mo")["Close"].tolist() if c > 0][-31:]
        except Exception:
            return None
        rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
        if len(rets) < 10:
            return None
        mean = sum(rets) / len(rets)
        return math.sqrt(sum((x - mean) ** 2 for x in rets) / (len(rets) - 1) * 252)
    return _cached(("hv", ticker), fetch)


def _price_ok(r):
    """A two-sided quote with a sane spread: its mid is a real price."""
    mid = (r["bid"] + r["ask"]) / 2
    return r["quoted"] and r["bid"] > 0 and r["ask"] - r["bid"] <= max(0.15, 0.6 * mid)


_OPT_SPOT = {}   # (ticker, exp) -> the stock price that expiration's option quotes imply


def parity_spot(out, spot, t, r=RISK_FREE_RATE):
    """The stock price the option quotes were made at, from put-call parity (C - P + K e^-rT)
    on the five strikes nearest the money that have real quotes on both sides.

    Yahoo's option quotes lag its stock price: on 2026-10-07 QQQ showed 757.01 while its 0DTE
    calls and puts were priced off about 756.07. Solving IV against the wrong price made calls
    look like 12% IV and puts at the same strike 30%. Falls back to `spot` when there aren't
    enough quotes, or the answer is more than 3% away (dividends, junk quotes).
    """
    if not spot:
        return spot
    puts = {p["strike"]: p for p in out.get("put", []) if _price_ok(p)}
    pairs = sorted(((c["strike"], c, puts[c["strike"]]) for c in out.get("call", [])
                    if _price_ok(c) and c["strike"] in puts), key=lambda x: abs(x[0] - spot))[:5]
    if len(pairs) < 3:
        return spot
    est = sorted((c["bid"] + c["ask"]) / 2 - (p["bid"] + p["ask"]) / 2 + k * math.exp(-r * t)
                 for k, c, p in pairs)[len(pairs) // 2]
    return est if abs(est / spot - 1) <= 0.03 else spot


def option_spot(ticker, exp):
    """Stock price implied by this expiration's option quotes (see parity_spot)."""
    ticker = yahoo_symbol(ticker)
    chain_rows(ticker, exp)
    return _OPT_SPOT.get((ticker, exp)) or spot_price(ticker)


def _fill_missing(ticker, exp, out):
    """Yahoo often sends 0 bid / 0 ask (and placeholder IVs) for contracts with no live quote:
    before the delayed feed catches up after the open, on thinly traded strikes, and for most
    strikes in the farther expirations. Rather than pass off the last trade, which can be days
    old, or a no-bid mid, price those contracts with Black-Scholes and flag them (est=True).

    IV is only trusted from out-of-the-money contracts near the money with a real two-sided
    quote and a believable IV. In the far expirations the few quoted contracts are often penny
    puts with no bid or stale deep in-the-money ones, whose Yahoo IV runs from 0 to 250%+;
    borrowing those inflated long-dated put premiums several times over. Otherwise IV comes from the nearest
    trusted strike in the same expiration, then the stock's 30-day historical volatility,
    then FALLBACK_IV.
    """
    t = years_to_expiry(exp)
    spot = _OPT_SPOT[(ticker, exp)] = parity_spot(out, spot_price(ticker), t)

    # Yahoo's own IV badly understates short-dated options (a 0DTE TSLA put at $0.14 came
    # back as 15% IV when its price implies 44%), so anything priced off it, like Builder P/L,
    # chance of profit and Greeks, came out wrong. Where there is a real two-sided quote,
    # take IV from the mid instead, with the same expiry time used everywhere else.
    for kind, rows in out.items():
        for r in rows:
            if _price_ok(r):
                iv = implied_vol(kind, spot, r["strike"], t, (r["bid"] + r["ask"]) / 2)
                if iv:
                    r["iv"] = iv

    def iv_ok(kind, r):
        otm = r["strike"] >= spot if kind == "call" else r["strike"] <= spot
        return (_price_ok(r) and IV_FLOOR <= r["iv"] <= IV_CEILING
                and spot and otm and abs(r["strike"] / spot - 1) <= NEAR_MONEY)

    good = sorted((r["strike"], r["iv"]) for kind, rows in out.items() for r in rows if iv_ok(kind, r))
    hv = None
    for kind, rows in out.items():
        for r in rows:
            r["est"] = r["iv_est"] = False
            if not iv_ok(kind, r):
                if good:
                    r["iv"] = min(good, key=lambda g: abs(g[0] - r["strike"]))[1]
                else:
                    if hv is None:
                        hv = historical_vol(ticker) or FALLBACK_IV
                    r["iv"] = hv
                r["iv_est"] = True
            if not _price_ok(r):
                r["mark"] = bs_price(kind, spot, r["strike"], t, r["iv"])
                r["est"] = True


def _tsym(ticker):
    return ticker.replace("-", "/")   # Tradier writes class shares as BRK/B


def _tradier(fn):
    """Tradier as the backup when Yahoo fails: fn(tradier module) -> value, or None when there's no
    Tradier key, the symbol is an index (^VIX) or Tradier fails too."""
    try:
        import tradier
        if not tradier.enabled():
            return None
        return fn(tradier) or None
    except Exception:
        return None


def _tradier_chain(t, ticker, exp):
    """One expiration from Tradier in chain_rows' format (IV from Tradier's greeks, refreshed about hourly)."""
    if ticker.startswith("^") or "=" in ticker:
        return None
    out = {"call": [], "put": []}
    for o in t.chain(_tsym(ticker), exp):
        kind = o.get("option_type")
        if kind not in out:
            continue
        bid, ask, last = _num(o.get("bid")), _num(o.get("ask")), _num(o.get("last"))
        lt = o.get("trade_date")
        out[kind].append({"strike": _num(o.get("strike")), "bid": bid, "ask": ask, "last": last,
                          "last_trade": datetime.fromtimestamp(lt / 1000, ET).isoformat() if lt else None,
                          "quoted": ask > 0, "mark": (bid + ask) / 2 if ask > 0 else last,
                          "volume": int(_num(o.get("volume"))), "oi": int(_num(o.get("open_interest"))),
                          "iv": _num((o.get("greeks") or {}).get("mid_iv"))})
    for rows in out.values():
        rows.sort(key=lambda r: r["strike"])
    return out if out["call"] or out["put"] else None


def chain_rows(ticker, exp):
    """{'call': [...], 'put': [...]}: strike, bid, ask, last, last_trade, mark, volume, oi, iv,
    quoted (has a live ask), est (mark is a Black-Scholes estimate), iv_est (IV is borrowed)."""
    yf = _yf()
    ticker = yahoo_symbol(ticker)

    def fetch():
        if exp not in expirations(ticker):
            raise QuoteError(f"{ticker} has no {exp} expiration listed")
        try:
            ch = yf.Ticker(ticker).option_chain(exp)
        except Exception as e:
            out = _tradier(lambda t: _tradier_chain(t, ticker, exp))
            if not out:
                raise QuoteError(f"{ticker}: {e}")
            _fill_missing(ticker, exp, out)
            return out
        out = {}
        for kind, df in (("call", ch.calls), ("put", ch.puts)):
            rows = []
            for r in df.to_dict("records"):
                bid, ask, last = _num(r.get("bid")), _num(r.get("ask")), _num(r.get("lastPrice"))
                lt = r.get("lastTradeDate")
                rows.append({"strike": _num(r.get("strike")), "bid": bid, "ask": ask, "last": last,
                             "last_trade": lt.isoformat() if hasattr(lt, "isoformat") and lt == lt else None,
                             "quoted": ask > 0, "mark": (bid + ask) / 2 if ask > 0 else last,
                             "volume": int(_num(r.get("volume"))), "oi": int(_num(r.get("openInterest"))),
                             "iv": _num(r.get("impliedVolatility"))})
            out[kind] = rows
        _fill_missing(ticker, exp, out)
        return out
    return _cached(("chain", ticker, exp), fetch)


def quote(ticker, exp, strike, kind="put"):
    """One contract: dict(spot, bid, ask, last, mark, volume, oi, iv)."""
    rows = chain_rows(ticker, exp)[kind]
    row = next((r for r in rows if abs(r["strike"] - strike) < 1e-6), None)
    if row is None:
        row = _unlisted(ticker, exp, strike, kind, rows)
    return dict(row, spot=spot_price(ticker))


def _unlisted(ticker, exp, strike, kind, rows):
    """A strike the broker trades but Yahoo leaves out of its chain (often the half-dollar
    strikes, e.g. AAL 11.5P between 11 and 12). Price it with Black-Scholes at the IV
    interpolated between the listed strikes on either side, flagged est and unlisted."""
    below = max((r for r in rows if r["strike"] < strike), key=lambda r: r["strike"], default=None)
    above = min((r for r in rows if r["strike"] > strike), key=lambda r: r["strike"], default=None)
    if not below or not above:
        raise QuoteError(f"{ticker} {exp} {strike:g}{kind[0].upper()} not found in chain")
    w = (strike - below["strike"]) / (above["strike"] - below["strike"])
    iv = below["iv"] + w * (above["iv"] - below["iv"])
    spot = option_spot(ticker, exp)
    return {"strike": strike, "bid": 0.0, "ask": 0.0, "last": 0.0, "last_trade": None, "quoted": False,
            "mark": bs_price(kind, spot, strike, years_to_expiry(exp), iv), "volume": 0, "oi": 0,
            "iv": iv, "est": True, "iv_est": True, "unlisted": True}


def news(tickers):
    """Recent Yahoo Finance headlines for these tickers, newest first, one entry per story:
    title, publisher, link, time (unix seconds), tickers (which of yours it mentions)."""
    yf = _yf()
    wanted = [yahoo_symbol(t) for t in tickers if t.strip()]
    stories = {}
    for t in dict.fromkeys(wanted):
        def fetch(t=t):
            try:
                # yfinance memoizes Search responses for the life of the process, so without this
                # the feed keeps showing the first headlines it fetched; our own cache sets the pace
                yf.data.YfData().cache_get.cache_clear()
                return yf.Search(t, news_count=NEWS_PER_TICKER, max_results=1).news or []
            except Exception:
                return []
        for n in _cached(("news", t), fetch, NEWS_CACHE_SECONDS):
            related = n.get("relatedTickers") or []
            if related and t not in related:
                continue
            key = n.get("uuid") or n.get("link")
            s = stories.setdefault(key, {"title": n.get("title", ""), "publisher": n.get("publisher", ""),
                                         "link": n.get("link", ""), "time": n.get("providerPublishTime", 0),
                                         "tickers": []})
            if t not in s["tickers"]:
                s["tickers"].append(t)
    return sorted((s for s in stories.values() if s["title"] and s["link"].startswith("http")),
                  key=lambda s: s["time"], reverse=True)


def chain(ticker, exp=None):
    """Full chain for one expiration with Greeks, flags and summary numbers."""
    ticker = yahoo_symbol(ticker)
    exps = expirations(ticker)
    exp = exp if exp in exps else exps[0]
    spot = spot_price(ticker)
    rows = chain_rows(ticker, exp)
    opt_spot = option_spot(ticker, exp)   # Greeks use the price the quotes were made at
    t = years_to_expiry(exp)
    sides = {}
    for kind in ("call", "put"):
        sides[kind] = [dict(r, **(greeks(kind, opt_spot, r["strike"], t, r["iv"]) or {}),
                            itm=(r["strike"] < spot) if kind == "call" else (r["strike"] > spot),
                            unusual=r["volume"] >= UNUSUAL_MIN_VOLUME and r["volume"] >= UNUSUAL_VOL_OI * r["oi"])
                       for r in rows[kind]]
    calls, puts = sides["call"], sides["put"]
    call_vol, put_vol = sum(r["volume"] for r in calls), sum(r["volume"] for r in puts)
    call_oi, put_oi = sum(r["oi"] for r in calls), sum(r["oi"] for r in puts)
    near = [r for r in calls + puts if r["iv"] >= 0.01]
    atm_iv = None
    if near:
        atm_strike = min((r["strike"] for r in near), key=lambda k: abs(k - opt_spot))
        ivs = [r["iv"] for r in near if r["strike"] == atm_strike]
        atm_iv = sum(ivs) / len(ivs)
    unusual = sorted(({"kind": k, **r} for k in ("call", "put") for r in sides[k] if r["unusual"]),
                     key=lambda r: r["volume"] / max(r["oi"], 1), reverse=True)[:10]
    return {
        "ticker": ticker, "spot": spot, "opt_spot": opt_spot, "expirations": exps, "exp": exp,
        "dte": (datetime.strptime(exp, "%Y-%m-%d").date() - datetime.now(ET).date()).days,
        "calls": calls, "puts": puts,
        "summary": {"call_volume": call_vol, "put_volume": put_vol,
                    "call_oi": call_oi, "put_oi": put_oi,
                    "pc_volume": put_vol / call_vol if call_vol else None,
                    "pc_oi": put_oi / call_oi if call_oi else None,
                    "max_pain": max_pain(calls, puts), "atm_iv": atm_iv},
        "unusual": unusual,
        "as_of": datetime.now(ET).isoformat(timespec="seconds"),
    }


# ---------- gamma exposure ----------

GEX_DAYS = 45        # use every expiration within this many days ...
GEX_MAX_EXPS = 8     # ... but no more than this many
GEX_RANGE = 0.25     # per-strike rows returned within this fraction of the stock price
GEX_NEAR = 0.10      # Yahoo's open interest is judged on strikes within 10% of the price ...
GEX_MIN_OI_SHARE = 0.3   # ... and counts as missing when fewer than this share of them have any
CBOE_URL = "https://cdn-api.cboe.com/api/global/delayed_quotes/options/{}.json"   # cdn.cboe.com now 307-redirects here
CBOE_CACHE_SECONDS = 300


def cboe_chain(ticker):
    """Open interest and IV for every listed contract from CBOE's free delayed-quote feed, as
    {(exp, kind, strike): (oi, iv)}; {} if CBOE has nothing. Yahoo blanks open interest (and
    bid/ask/IV) overnight and early in the morning, while CBOE keeps the prior close's numbers,
    so gex() falls back to this for any expiration where Yahoo's open interest is missing."""
    import json
    import re
    import urllib.request
    sym = ticker.lstrip("^").replace("-", ".")
    sym = "_" + sym if ticker.startswith("^") else sym

    def fetch():
        req = urllib.request.Request(CBOE_URL.format(sym), headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=25) as f:
                opts = json.load(f)["data"]["options"]
        except Exception:
            return {}
        out = {}
        for o in opts:
            m = re.search(r"(\d{2})(\d{2})(\d{2})([CP])(\d{8})$", o.get("option", ""))
            if not m:
                continue
            exp = f"20{m[1]}-{m[2]}-{m[3]}"
            key = (exp, "call" if m[4] == "C" else "put", int(m[5]) / 1000)
            oi, iv = _num(o.get("open_interest")), _num(o.get("iv"))
            prev = out.get(key)   # SPX lists AM and PM (SPXW) contracts on the same day and strike
            out[key] = (oi + (prev[0] if prev else 0), iv or (prev[1] if prev else 0))
        return out
    return _cached(("cboe", sym), fetch, CBOE_CACHE_SECONDS)


def gamma_flip(strikes, net, spot):
    """Strike where cumulative net GEX (summed from the lowest strike up) crosses zero,
    interpolated between the two strikes on either side. With several crossings, the one
    nearest the stock price. None when it never crosses."""
    flips, cum = [], 0.0
    for i, (k, g) in enumerate(zip(strikes, net)):
        prev = cum
        cum += g
        if i and (prev < 0 <= cum or prev > 0 >= cum) and cum != prev:
            k0 = strikes[i - 1]
            flips.append(k0 + (k - k0) * (-prev / (cum - prev)))
    return min(flips, key=lambda f: abs(f - spot)) if flips else None


def gex_profile(book, spot, span=0.15, steps=60):
    """Total net GEX if the stock moved to each of steps+1 prices across spot +/- span, holding
    open interest, IV and time fixed, and the price nearest spot where it changes sign (the
    'zero gamma' level most GEX sites quote), interpolated. Returns ([[price, gex], ...], flip)."""
    import numpy as np
    if not book:
        return [], None
    sign, k, t, iv, oi = (np.array(c, dtype=float) for c in zip(*book))
    prices = np.linspace(spot * (1 - span), spot * (1 + span), steps + 1)
    S = prices[:, None]
    st = iv * np.sqrt(t)
    d1 = (np.log(S / k) + (RISK_FREE_RATE + iv * iv / 2) * t) / st
    gamma = np.exp(-d1 * d1 / 2) / np.sqrt(2 * np.pi) / (S * st)
    tot = (sign * gamma * oi).sum(axis=1) * 100 * prices ** 2 * 0.01
    flips = [prices[i] + (prices[i + 1] - prices[i]) * (-tot[i] / (tot[i + 1] - tot[i]))
             for i in range(steps) if (tot[i] < 0 <= tot[i + 1]) or (tot[i] > 0 >= tot[i + 1])]
    flip = float(min(flips, key=lambda f: abs(f - spot))) if flips else None
    return [[float(p), float(g)] for p, g in zip(prices, tot)], flip


def gex(ticker, days=GEX_DAYS, max_exps=GEX_MAX_EXPS):
    """Dealer gamma exposure by strike across the nearest expirations.

    Dollar GEX per 1% move = gamma x open interest x 100 x spot^2 x 0.01, with calls positive and
    puts negative (assumes dealers are long the calls and short the puts customers trade). Gamma is
    Black-Scholes at each contract's IV after chain_rows' clean-up (quote-implied, borrowed from a
    nearby strike, or historical volatility). Open interest is as of the prior close. Where Yahoo's
    open interest is blank (overnight), it and any borrowed IV come from CBOE's delayed feed.
    """
    ticker = yahoo_symbol(ticker)
    days, max_exps = max(1, int(days)), max(1, min(int(max_exps), 30))

    def build():
        now = datetime.now(ET)
        live = [e for e in expirations(ticker)
                if datetime.strptime(e, "%Y-%m-%d").replace(hour=16, tzinfo=ET) > now]
        if not live:
            raise QuoteError(f"No open expirations for {ticker}")
        today = now.date()
        dte = lambda e: (datetime.strptime(e, "%Y-%m-%d").date() - today).days
        used = [e for e in live if dte(e) <= days][:max_exps] or live[:1]
        spot = spot_price(ticker)
        by = {}   # strike -> [call_gex, put_gex, call_oi, put_oi]
        book = []  # (sign, strike, t, iv, oi) for every contract counted, for the GEX profile
        per_exp = []
        for exp in used:
            rows = chain_rows(ticker, exp)
            s0, t = option_spot(ticker, exp), years_to_expiry(exp, now)
            near = [r for k in ("call", "put") for r in rows[k] if abs(r["strike"] / spot - 1) <= GEX_NEAR]
            source, cboe = "Yahoo", None
            if near and sum(r["oi"] > 0 for r in near) < GEX_MIN_OI_SHARE * len(near):
                cboe = cboe_chain(ticker)
                if any(k[0] == exp for k in cboe):
                    source = "CBOE"
                else:
                    source, cboe = "Yahoo (open interest missing)", None
            eg = 0.0
            for kind, sign, col in (("call", 1, 0), ("put", -1, 1)):
                for r in rows[kind]:
                    oi, iv = r["oi"], r["iv"]
                    if cboe is not None:
                        c_oi, c_iv = cboe.get((exp, kind, r["strike"]), (0, 0))
                        oi = int(c_oi)
                        if r["iv_est"] and IV_FLOOR <= c_iv <= IV_CEILING:
                            iv = c_iv
                    if oi <= 0:
                        continue
                    g = greeks(kind, s0, r["strike"], t, iv)
                    if not g:
                        continue
                    v = sign * g["gamma"] * oi * 100 * spot * spot * 0.01
                    book.append((sign, r["strike"], t, iv, oi))
                    b = by.setdefault(r["strike"], [0.0, 0.0, 0, 0])
                    b[col] += v
                    b[col + 2] += oi
                    eg += v
            per_exp.append({"exp": exp, "dte": dte(exp), "net_gex": eg, "oi_source": source})
        if not by:
            raise QuoteError(f"{ticker}: no open interest in the nearest expirations")
        strikes = sorted(by)
        net = [by[k][0] + by[k][1] for k in strikes]
        call_wall = max(strikes, key=lambda k: by[k][0])
        put_wall = min(strikes, key=lambda k: by[k][1])
        rows = [{"strike": k, "call_gex": by[k][0], "put_gex": by[k][1], "net_gex": n,
                 "call_oi": by[k][2], "put_oi": by[k][3]}
                for k, n in zip(strikes, net) if abs(k / spot - 1) <= GEX_RANGE]
        total = sum(net)
        profile, profile_flip = gex_profile(book, spot)
        return {
            "ticker": ticker, "spot": spot, "net_gex": total,
            "call_gex": sum(by[k][0] for k in strikes), "put_gex": sum(by[k][1] for k in strikes),
            "regime": "positive" if total >= 0 else "negative",
            "call_wall": call_wall, "call_wall_gex": by[call_wall][0],
            "put_wall": put_wall, "put_wall_gex": by[put_wall][1],
            "call_oi_wall": max(strikes, key=lambda k: by[k][2]),
            "put_oi_wall": max(strikes, key=lambda k: by[k][3]),
            "gamma_flip": gamma_flip(strikes, net, spot),
            "profile": profile, "profile_flip": profile_flip,
            "oi_sources": sorted({e["oi_source"] for e in per_exp}),
            "expirations": per_exp, "days": days, "max_exps": max_exps,
            "strikes": rows,
            "as_of": now.isoformat(timespec="seconds"),
        }
    return _cached(("gex", ticker, days, max_exps), build)
