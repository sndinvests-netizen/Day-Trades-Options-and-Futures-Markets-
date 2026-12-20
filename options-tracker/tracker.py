#!/usr/bin/env python3
"""Option tracker: log bought and sold puts and calls, sorted into Hop / Skip / Leap.

Categories are set from days to expiration (DTE) on the day the trade is opened:
  Hop   0-90 days
  Skip  91-360 days   (about six months)
  Leap  over 360 days

Live prices come from Yahoo Finance via yfinance (free, may be delayed ~15 min).
For a browser view of any ticker's chain plus these positions, run app.py.

Usage examples:
  python3 tracker.py add SPY --side sell --strike 550 --exp 2026-12-18 --premium 6.40
  python3 tracker.py add AAPL --type call --side buy --strike 250 --exp 2027-12-17 --premium 14.10 --contracts 2
  python3 tracker.py list --live
  python3 tracker.py close 3 --premium 1.05
  python3 tracker.py close 4 --expired
  python3 tracker.py close 5 --assigned --premium 8
  python3 tracker.py roll 6 --premium 0.55 --strike 42 --exp 2026-11-20 --new-premium 0.70
  python3 tracker.py report
"""
import argparse
import json
import os
import shutil
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

from fees import order_fees
from options_data import QuoteError, greeks, option_spot, quote, spot_price, years_to_expiry

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(HERE, "trades.json")
MULTIPLIER = 100
ASSIGNMENT_WARN_PCT = 0.02  # warn when a short option's stock is within 2% of the strike


# ---------- storage ----------

def load(db):
    if not os.path.exists(db):
        return []
    with open(db) as f:
        return json.load(f)


def save(db, trades):
    # Keep the previous version as trades.json.bak, so one bad edit or delete can be undone.
    if os.path.exists(db):
        shutil.copyfile(db, db + ".bak")
    # Write a temp file and swap it in, so a crash mid-write can't leave trades.json truncated.
    tmp = db + ".tmp"
    with open(tmp, "w") as f:
        json.dump(trades, f, indent=2)
    os.replace(tmp, db)


# ---------- math ----------

def parse_date(s):
    return datetime.strptime(s, "%Y-%m-%d").date()


def today_ny():
    """Today's date in New York, like options_data and leaps (date.today() follows the computer's
    own clock, which can be a day off from the New York date the expirations use)."""
    return datetime.now(ZoneInfo("America/New_York")).date()


def dte(exp, on=None):
    return (parse_date(exp) - (on or today_ny())).days


def category(days):
    if days <= 90:
        return "Hop"
    if days <= 360:
        return "Skip"
    return "Leap"


def kind(trade):
    """'put', 'call' or 'stock'. Trades logged before calls were supported are puts.

    Stock legs only come from multi-leg positions saved in the Builder (covered
    call, collar); their contracts count is lots of 100 shares and they have no exp.
    """
    return trade.get("type", "put")


def label(trade):
    if kind(trade) == "stock":
        return f"{trade['contracts'] * MULTIPLIER} sh"
    return f"{trade['strike']:g}{kind(trade)[0].upper()}"


def sign(trade):
    """+1 for a bought option (profits when its price rises), -1 for a sold one."""
    return 1 if trade["side"] == "buy" else -1


def pnl(trade, exit_price, exit_fees=0.0):
    gross = sign(trade) * (exit_price - trade["premium"]) * MULTIPLIER * trade["contracts"]
    return gross - trade["fees"] - exit_fees


def stats(trade):
    """Static numbers that don't need live data. None means unlimited."""
    n, k, p = trade["contracts"], trade["strike"], trade["premium"]
    if kind(trade) == "stock":
        value = p * MULTIPLIER * n
        if trade["side"] == "buy":
            return {"breakeven": p, "max_loss": value, "max_profit": None}
        return {"breakeven": p, "max_profit": value, "max_loss": None}
    call = kind(trade) == "call"
    out = {"breakeven": k + p if call else k - p}
    if trade["side"] == "buy":
        out["max_loss"] = p * MULTIPLIER * n
        out["max_profit"] = None if call else (k - p) * MULTIPLIER * n
    else:
        out["max_profit"] = p * MULTIPLIER * n
        out["max_loss"] = None if call else (k - p) * MULTIPLIER * n
        if not call:
            out["collateral"] = k * MULTIPLIER * n
        days = max(trade["dte_at_open"], 1)
        out["annualized"] = (p / k) * (365 / days)
    return out


def live(trade):
    """Live quote, delta, unrealized P&L and warnings for an open trade."""
    cost = trade["premium"] * MULTIPLIER * trade["contracts"]
    if kind(trade) == "stock":
        s = spot_price(trade["ticker"])
        upnl = pnl(trade, s)
        return {"spot": s, "bid": s, "ask": s, "last": s, "mark": s, "iv": 0.0, "volume": 0, "oi": 0,
                "delta": 1.0, "position_delta": sign(trade) * MULTIPLIER * trade["contracts"],
                "unrealized": upnl, "unrealized_pct": upnl / cost if cost else 0, "warning": None}
    q = quote(trade["ticker"], trade["exp"], trade["strike"], kind(trade))
    # delta at the price the option quotes were made at (as the Chain tab does), not Yahoo's last trade:
    # the IV was solved against it, and on a 0DTE/weekly the gap moves delta a lot
    opt_s = option_spot(trade["ticker"], trade["exp"]) or q["spot"]
    g = greeks(kind(trade), opt_s, trade["strike"], years_to_expiry(trade["exp"]), q["iv"])
    delta = g["delta"] if g else None
    upnl = pnl(trade, q["mark"])
    warning = None
    if trade["side"] == "sell":
        k, s = trade["strike"], q["spot"]
        itm = s > k if kind(trade) == "call" else s < k
        near = s > k * (1 - ASSIGNMENT_WARN_PCT) if kind(trade) == "call" else s < k * (1 + ASSIGNMENT_WARN_PCT)
        if itm:
            warning = "IN THE MONEY: assignment risk"
        elif near:
            warning = "stock within 2% of strike"
    return dict(q, delta=delta,
                position_delta=None if delta is None else delta * sign(trade) * MULTIPLIER * trade["contracts"],
                unrealized=upnl, unrealized_pct=upnl / cost if cost else 0, warning=warning)


# ---------- commands ----------

class TradeError(Exception):
    pass


def add_trade(trades, ticker, type, side, strike, exp, premium, contracts=1, fees=None,
              opened=None, notes=""):
    """Append a new single-option trade and return it. Raises TradeError on bad input."""
    leg = {"type": type, "side": side, "strike": strike, "exp": exp, "premium": premium, "contracts": contracts}
    return add_position(trades, ticker, [leg], fees=fees, opened=opened, notes=notes)[0]


def add_position(trades, ticker, legs, strategy="", fees=None, opened=None, notes=""):
    """Append one position (one or more legs) and return its leg records.

    Multi-leg positions share a "group" id and "strategy" name, and are grouped as
    Hop / Skip / Leap by their nearest option expiration. Fees go on the first leg;
    fees=None fills in the broker's fees for the opening order (see fees.py).
    """
    if not legs:
        raise TradeError("Add at least one leg")
    try:
        opened = parse_date(opened) if opened else today_ny()
    except ValueError:
        raise TradeError("dates must be YYYY-MM-DD")
    for leg in legs:
        if leg.get("type") not in ("put", "call", "stock") or leg.get("side") not in ("buy", "sell"):
            raise TradeError("each leg needs type put/call/stock and side buy/sell")
        if leg["premium"] is None or leg["premium"] < 0 or not leg.get("contracts") or leg["contracts"] < 1:
            raise TradeError("each leg needs a price of 0 or more and at least 1 contract")
        if leg["type"] != "stock":
            if not leg.get("strike") or leg["strike"] <= 0:
                raise TradeError("strike must be above 0")
            try:
                leg["dte"] = dte(leg["exp"], opened)
            except (TypeError, ValueError):
                raise TradeError("dates must be YYYY-MM-DD")
            if leg["dte"] < 0:
                raise TradeError("Expiration is before the open date.")
    if fees is None:
        fees = opening_fees(ticker, legs)
    option_days = [leg["dte"] for leg in legs if leg["type"] != "stock"]
    if not option_days:
        raise TradeError("A position needs at least one option leg")
    cat = category(min(option_days))
    group = None
    if len(legs) > 1:
        group = max([t.get("group") or 0 for t in trades], default=0) + 1
    next_id = max([t["id"] for t in trades], default=0) + 1
    out = []
    for i, leg in enumerate(legs):
        stock = leg["type"] == "stock"
        trade = {
            "id": next_id + i,
            "ticker": ticker.upper().strip(),
            "type": leg["type"],
            "side": leg["side"],
            "strike": 0.0 if stock else leg["strike"],
            "exp": None if stock else leg["exp"],
            "contracts": leg["contracts"],
            "premium": leg["premium"],
            "fees": fees if i == 0 else 0.0,
            "opened": opened.isoformat(),
            "dte_at_open": min(option_days) if stock else leg["dte"],
            "category": cat,
            "status": "open",
            "notes": notes or "",
        }
        if group:
            trade.update(group=group, strategy=strategy or "Multi-leg")
        out.append(trade)
    trades.extend(out)
    return out


def add_shares(trades, ticker, lots, price, fees=0.0, opened=None, notes="", assigned_from=None, credit=0.0):
    """Buy shares as one open lot (lots = blocks of 100 shares) and return it.

    Shares are kept apart from the options (category "Shares"). An assignment creates
    its lot at the strike with `credit` = the put premium per share, so the cost basis
    can be shown with and without that premium (see share_holdings).
    """
    try:
        opened = parse_date(opened) if opened else today_ny()
    except ValueError:
        raise TradeError("dates must be YYYY-MM-DD")
    if not lots or lots < 1:
        raise TradeError("Add at least 1 lot (100 shares)")
    if price is None or price <= 0:
        raise TradeError("Share price must be above 0")
    lot = {
        "id": max([t["id"] for t in trades], default=0) + 1,
        "ticker": ticker.upper().strip(), "type": "stock", "side": "buy", "strike": 0.0, "exp": None,
        "contracts": lots, "premium": price, "fees": fees or 0.0, "opened": opened.isoformat(),
        "dte_at_open": 0, "category": "Shares", "status": "open", "notes": notes or "",
    }
    if assigned_from:
        lot.update(assigned_from=assigned_from, credit=round(credit, 4))
    trades.append(lot)
    return lot


def share_holdings(trades):
    """Open share lots per ticker: shares, average cost, and average cost net of put premium.

    Average cost is the lots' price weighted by shares (what the broker shows). Net average
    cost also subtracts the premium collected on the puts that were assigned into the shares.
    """
    out = {}
    for t in trades:
        if t["status"] != "open" or kind(t) != "stock" or t["side"] != "buy":
            continue
        h = out.setdefault(t["ticker"], {"ticker": t["ticker"], "shares": 0, "cost": 0.0, "credit": 0.0, "fees": 0.0, "ids": []})
        n = t["contracts"] * MULTIPLIER
        h["shares"] += n
        h["cost"] += t["premium"] * n
        h["credit"] += t.get("credit", 0.0) * n
        h["fees"] += t["fees"]
        h["ids"].append(t["id"])
    for h in out.values():
        h["avg_cost"] = h["cost"] / h["shares"]
        h["net_avg_cost"] = (h["cost"] - h["credit"] + h["fees"]) / h["shares"]
    return sorted(out.values(), key=lambda h: h["ticker"])


def delete_position(trades, trade_id):
    """Remove a trade logged by mistake, open or closed, and return what was removed.

    A leg of a multi-leg position takes the whole position with it, so a spread is
    never left half-deleted.
    """
    t = next((t for t in trades if t["id"] == trade_id), None)
    if t is None:
        raise TradeError(f"No trade #{trade_id}")
    # The closed part of a partial close (close 2 of 5): deleting it undoes that close, so its contracts
    # go back on the open leg they were split from, like deleting a roll's new leg. Without this the
    # position silently lost them (5 open -> close 2 -> delete the close -> 3 open).
    if t.get("split_from") and t["status"] in ("closed", "expired"):
        pieces = ([x for x in trades if x.get("group") == t["group"] and x.get("split_from")
                   and x["status"] in ("closed", "expired") and x.get("closed") == t.get("closed")]
                  if t.get("group") else [t])
        for p in pieces:
            parent = next((x for x in trades if x["id"] == p["split_from"] and x["status"] == "open"
                           and x["premium"] == p["premium"]), None)
            if parent:
                parent.update(contracts=parent["contracts"] + p["contracts"], fees=round(parent["fees"] + p["fees"], 2))
                trades.remove(p)
            else:   # the leg it came from is gone or closed since: reopen the piece on its own
                for k in ("exit_premium", "exit_fees", "closed", "realized"):
                    p.pop(k, None)
                p["status"] = "open"
        return pieces
    removed = [x for x in trades if x.get("group") == t["group"]] if t.get("group") else [t]
    # An assigned short put brought in a share lot: take it out too, if it's still whole and untouched.
    for x in list(removed):
        if x["status"] == "assigned" and kind(x) == "put":
            lot = next((s for s in trades if s.get("assigned_from") == x["id"] and s["status"] == "open"
                        and s["contracts"] == x["contracts"]), None)
            if lot:
                removed.append(lot)
    ids = {x["id"] for x in removed}
    trades[:] = [x for x in trades if x["id"] not in ids]
    # Deleting the new leg of a roll undoes the roll: the leg it came from is open again.
    old = next((x for x in trades if x["id"] == t.get("rolled_from")), None)
    if old and old["status"] == "rolled" and old.get("rolled_to") == t["id"]:
        for k in ("exit_premium", "exit_fees", "closed", "realized", "rolled_to"):
            old.pop(k, None)
        if not old.get("rolled_from"):  # it started the chain, so there is no chain left
            old.pop("roll_root", None)
        old["status"] = "open"
        # A partial roll split the contracts off: put them back on the leg they came from.
        parent = next((x for x in trades if x["id"] == old.get("split_from") and x["status"] == "open"
                       and x["premium"] == old["premium"] and x.get("roll_root") == old.get("roll_root")), None)
        if parent:
            parent.update(contracts=parent["contracts"] + old["contracts"], fees=round(parent["fees"] + old["fees"], 2))
            trades.remove(old)
    return removed


def roll_trade(trades, trade_id, exit_premium, strike, exp, premium, contracts=None, new_contracts=None,
               type=None, fees=None, rolled=None):
    """Roll an open single option leg: buy it back (or sell it, if long) at exit_premium and open
    a new leg of the same side at a new strike and/or expiration for `premium`. Returns (old, new).

    contracts = how many to roll (default all; fewer splits the leg). new_contracts defaults
    to the same number. type defaults to the same put/call. fees=None fills in the broker's
    fees for each side; a typed total goes on the buy-back. Both legs carry the same
    "roll_root", so the report counts the whole chain as one position.
    """
    t = next((x for x in trades if x["id"] == trade_id), None)
    if t is None:
        raise TradeError(f"No trade #{trade_id}")
    if t["status"] != "open":
        raise TradeError(f"Trade #{t['id']} is already {t['status']}")
    if kind(t) == "stock" or t.get("group"):
        raise TradeError("Only a single option leg can be rolled (close a multi-leg position instead)")
    n = t["contracts"] if contracts is None else contracts
    if n < 1 or n > t["contracts"]:
        raise TradeError(f"#{t['id']} has {t['contracts']} contract(s) open; can't roll {n}")
    if exit_premium is None or exit_premium < 0:
        raise TradeError("Buy-back price needed (0 or more)")
    if premium is None or premium < 0:
        raise TradeError("Price for the new contract needed (0 or more)")
    new_type = type or kind(t)
    if new_type == kind(t) and strike == t["strike"] and exp == t["exp"]:
        raise TradeError("The new contract has the same strike and expiration")
    rolled = rolled or today_ny().isoformat()
    if n < t["contracts"]:
        t = split_trade(trades, t, n)
    open_fees = None if fees is None else 0.0
    new = add_trade(trades, t["ticker"], new_type, t["side"], strike, exp, premium,
                    new_contracts or n, open_fees, rolled, t.get("notes", ""))
    if fees is None:
        fees = closing_fees(t["ticker"], [(t, n, exit_premium)])
    close_trade(trades, t["id"], exit_premium, fees=fees, closed=rolled)
    root = t.get("roll_root") or t.get("split_from") or t["id"]
    t.update(status="rolled", rolled_to=new["id"], roll_root=root)
    new.update(rolled_from=t["id"], roll_root=root)
    return t, new


def close_position(trades, legs, fees=None, closed=None):
    """Close several legs at once: legs = [{"id": .., "premium": exit price, "contracts": n}].

    "contracts" is optional: leave it out to close the whole leg, give fewer than the
    leg holds to close part of it (buy back some short contracts, sell some long ones),
    or 0 to leave that leg alone. An option leg closed at 0 is recorded as expired.
    Fees go on the first leg that is closed; fees=None fills in the broker's fees.
    """
    todo = []
    for leg in legs or []:
        t = next((t for t in trades if t["id"] == leg.get("id")), None)
        if t is None:
            raise TradeError(f"No trade #{leg.get('id')}")
        if t["status"] != "open":
            raise TradeError(f"Trade #{t['id']} is already {t['status']}")
        n = leg.get("contracts")
        n = t["contracts"] if n is None else n
        if n < 0 or n > t["contracts"]:
            raise TradeError(f"#{t['id']} has {t['contracts']} contract(s) open; can't close {n}")
        if n == 0:
            continue
        price = leg.get("premium")
        if price is None or price < 0:
            raise TradeError(f"Exit price needed for #{t['id']}")
        todo.append((t, n, price))
    if not todo:
        raise TradeError("No legs to close")
    if fees is None:
        fees = closing_fees(todo[0][0]["ticker"], todo)
    out = []
    for i, (t, n, price) in enumerate(todo):
        if n < t["contracts"]:
            t = split_trade(trades, t, n)
        expired = price == 0 and kind(t) != "stock"
        out.append(close_trade(trades, t["id"], None if expired else price, expired=expired,
                               fees=fees if i == 0 else 0.0, closed=closed))
    return out


def add_to_trade(trades, trade_id, contracts, premium, fees=None, added=None):
    """Average into an open long option (e.g. buy more of a LEAPS call on a dip) and return it.

    The leg keeps its id, strike, expiration, open date and Hop/Skip/Leap group. Its contract
    count grows, its premium becomes the weighted average price paid, and the new order's fees
    are added to its fees, so P&L, breakeven, partial closes and the report all use the average.
    Every buy is kept in "adds" ([{date, contracts, premium, fees}], the first one is the opening
    buy) so the history can be shown.
    """
    t = next((x for x in trades if x["id"] == trade_id), None)
    if t is None:
        raise TradeError(f"No trade #{trade_id}")
    if t["status"] != "open":
        raise TradeError(f"Trade #{t['id']} is already {t['status']}")
    if kind(t) == "stock" or t.get("group") or t["side"] != "buy":
        raise TradeError("Only a single long (bought) option can be added to")
    if not contracts or contracts < 1:
        raise TradeError("Add at least 1 contract")
    if premium is None or premium <= 0:
        raise TradeError("Price per share needed (above 0)")
    try:
        added = parse_date(added) if added else today_ny()
    except ValueError:
        raise TradeError("dates must be YYYY-MM-DD")
    if added > parse_date(t["exp"]):
        raise TradeError("That date is after the option expires")
    if fees is None:
        fees = opening_fees(t["ticker"], [{"type": kind(t), "side": "buy", "premium": premium, "contracts": contracts}])
    if not t.get("adds"):
        t["adds"] = [{"date": t["opened"], "contracts": t["contracts"], "premium": t["premium"], "fees": t["fees"]}]
    t["adds"] = t["adds"] + [{"date": added.isoformat(), "contracts": contracts, "premium": premium, "fees": round(fees, 2)}]
    n = t["contracts"] + contracts
    t["premium"] = round((t["premium"] * t["contracts"] + premium * contracts) / n, 4)
    t["contracts"] = n
    t["fees"] = round(t["fees"] + fees, 2)
    return t


def split_trade(trades, t, n):
    """Split n contracts off open trade t into a new trade record and return the new record.

    The new record keeps the entry price, dates and position group, and takes its share
    of the entry fees, so realized and open P&L still add up to the original trade.
    """
    part_fees = round(t["fees"] * n / t["contracts"], 2)
    part = dict(t, id=max(x["id"] for x in trades) + 1, contracts=n, fees=part_fees, split_from=t["id"])
    t.update(contracts=t["contracts"] - n, fees=round(t["fees"] - part_fees, 2))
    trades.append(part)
    return part


def opening_fees(ticker, legs):
    """Broker fees for opening legs: [{type, side, premium, contracts}]."""
    return order_fees(ticker, [{"type": l["type"], "action": l["side"], "price": l["premium"],
                                "contracts": l["contracts"]} for l in legs])[0]


def closing_fees(ticker, todo):
    """Broker fees for closing [(trade, contracts, exit price)]. The closing order is the
    opposite side, and options closed at 0 (expired) have no fees."""
    legs = [{"type": kind(t), "action": "sell" if t["side"] == "buy" else "buy", "price": price, "contracts": n}
            for t, n, price in todo if not (price == 0 and kind(t) != "stock")]
    return order_fees(ticker, legs)[0] if legs else 0.0


def close_trade(trades, trade_id, premium=None, expired=False, assigned=False, fees=None, closed=None):
    """Close, expire or assign an open trade and return it. Raises TradeError on bad input.

    fees=None fills in the broker's fees for a closing order; expiring or being assigned
    has none.
    """
    t = next((t for t in trades if t["id"] == trade_id), None)
    if not t:
        raise TradeError(f"No trade #{trade_id}")
    if t["status"] != "open":
        raise TradeError(f"Trade #{trade_id} is already {t['status']}")
    if expired:
        price, status = 0.0, "expired"
    elif assigned and t["side"] == "sell" and kind(t) == "put" and not t.get("group"):
        # Assigned short put: the option keeps all its premium and the shares arrive at the strike.
        price, status = 0.0, "assigned"
        add_shares(trades, t["ticker"], t["contracts"], t["strike"], 0.0, closed, f"Assigned from #{t['id']}",
                   assigned_from=t["id"], credit=t["premium"])
    elif assigned and t["side"] == "sell" and kind(t) == "call" and not t.get("group") and called_away(trades, t, closed):
        price, status = 0.0, "assigned"
    elif assigned:
        # Exercised at the strike: closed here at its intrinsic value at expiration.
        if premium is None:
            raise TradeError("Assigned needs the option's intrinsic value as the exit price "
                             "(put: strike minus stock price; call: stock price minus strike)")
        price, status = premium, "assigned"
    elif premium is not None:
        price, status = premium, "closed"
    else:
        raise TradeError("Give an exit price, expired, or assigned with intrinsic value")
    if fees is None:
        fees = closing_fees(t["ticker"], [(t, t["contracts"], price)]) if status == "closed" else 0.0
    t.update(status=status, exit_premium=price, exit_fees=fees,
             closed=(closed or today_ny().isoformat()),
             realized=round(pnl(t, price, fees), 2))
    return t


def called_away(trades, call, closed=None):
    """A short call was assigned: sell the same ticker's open share lots at the strike, oldest
    first. Returns False (nothing changed) when the shares aren't all in the tracker."""
    lots = [x for x in trades if x["ticker"] == call["ticker"] and kind(x) == "stock" and x["status"] == "open"
            and x["side"] == "buy" and not x.get("group")]
    if sum(x["contracts"] for x in lots) < call["contracts"]:
        return False
    need = call["contracts"]
    for lot in sorted(lots, key=lambda x: (x["opened"], x["id"])):
        if need <= 0:
            break
        n = min(need, lot["contracts"])
        if n < lot["contracts"]:
            lot = split_trade(trades, lot, n)
        close_trade(trades, lot["id"], call["strike"], fees=0.0, closed=closed)
        need -= n
    return True


def cmd_add(args, trades):
    try:
        trade = add_trade(trades, args.ticker, args.type, args.side, args.strike, args.exp,
                          args.premium, args.contracts, args.fees, args.date, args.notes)
    except TradeError as e:
        sys.exit(str(e))
    verb = "Bought" if args.side == "buy" else "Sold"
    print(f"#{trade['id']} {verb} {args.contracts} {trade['ticker']} {args.exp} {label(trade)} "
          f"@ {args.premium:.2f}  [{trade['category']}, {trade['dte_at_open']} DTE]")


def cmd_delete(args, trades):
    t = next((t for t in trades if t["id"] == args.id), None)
    if t is None:
        sys.exit(f"No trade #{args.id}")
    legs = [x for x in trades if x.get("group") == t["group"]] if t.get("group") else [t]
    for x in legs:
        print(f"  #{x['id']} {x['side']} {x['contracts']} {x['ticker']} {label(x)} {x['exp'] or ''} @ {x['premium']:.2f} ({x['status']})")
    if not args.yes:
        sys.exit(f"Run again with --yes to delete {'these ' + str(len(legs)) + ' legs' if len(legs) > 1 else 'this trade'}.")
    delete_position(trades, args.id)
    print(f"Deleted {len(legs)} leg(s). The previous file is saved as trades.json.bak.")


def cmd_close(args, trades):
    try:
        t = close_trade(trades, args.id, args.premium, args.expired, args.assigned, args.fees, args.date)
    except TradeError as e:
        sys.exit(str(e))
    print(f"#{t['id']} {t['status']}: realized P&L {money(t['realized'], True)}")


def cmd_roll(args, trades):
    try:
        old, new = roll_trade(trades, args.id, args.premium, args.strike, args.exp, args.new_premium,
                              args.contracts, args.new_contracts, args.type, args.fees, args.date)
    except TradeError as e:
        sys.exit(str(e))
    print(f"#{old['id']} rolled: realized {money(old['realized'], True)}")
    print(f"#{new['id']} opened {new['contracts']} {new['ticker']} {new['exp']} {label(new)} @ {new['premium']:.2f}"
          f"  [{new['category']}, {new['dte_at_open']} DTE]")


def money(x, cents=False):
    if x is None:
        return "unlimited"
    s = f"${abs(x):,.2f}" if cents else f"${abs(x):,.0f}"
    return "-" + s if x < 0 else s


def cmd_list(args, trades):
    rows = [t for t in trades
            if (args.status == "all") or (args.status == "open") == (t["status"] == "open")]
    if args.category:
        rows = [t for t in rows if t["category"].lower() == args.category.lower()]
    if args.type:
        rows = [t for t in rows if kind(t) == args.type]
    if not rows:
        print("No trades.")
        return
    for cat in ("Hop", "Skip", "Leap", "Shares"):
        group = [t for t in rows if t["category"] == cat]
        if not group:
            continue
        print(f"\n=== {cat.upper()} ===")
        for t in group:
            print(describe(t, show_live=args.live and t["status"] == "open"))


def describe(t, show_live=False):
    s = stats(t)
    side = "LONG " if t["side"] == "buy" else "SHORT"
    head = (f"#{t['id']:<3} {side} {t['contracts']}x {t['ticker']:<5} {label(t)} {t['exp'] or ''}  "
            f"entry {t['premium']:.2f}  BE {s['breakeven']:.2f}")
    if t.get("group"):
        head += f"  [{t['strategy']}, position {t['group']}]"
    lines = [head]
    if t["status"] != "open":
        lines.append(f"      {t['status']} {t['closed']} @ {t['exit_premium']:.2f}  "
                     f"realized {money(t['realized'], True)}")
        return "\n".join(lines)
    days = dte(t["exp"]) if t["exp"] else None
    info = f"      {'-' if days is None else days} DTE  max profit {money(s['max_profit'])}  max loss {money(s['max_loss'])}"
    if "collateral" in s:
        info += f"  collateral {money(s['collateral'])}"
    if "annualized" in s:
        info += f"  annualized {s['annualized']:.1%}"
    lines.append(info)
    if days is not None and days < 0:
        lines.append("      ! past expiration: close it as expired or assigned")
    elif days is not None and days <= 7:
        lines.append("      ! expires within a week")
    if show_live:
        try:
            q = live(t)
        except QuoteError as e:
            lines.append(f"      (no live quote: {e})")
            return "\n".join(lines)
        lines.append(f"      stock {q['spot']:.2f}  bid/ask {q['bid']:.2f}/{q['ask']:.2f}  "
                     f"mark {q['mark']:.2f}{' (est.: no live bid/ask)' if q.get('est') else ''}  IV {q['iv']:.0%}"
                     + (f"  delta {q['delta']:+.2f} (position {q['position_delta']:+.0f} sh)"
                        if q["delta"] is not None else ""))
        lines.append(f"      unrealized P&L {money(q['unrealized'], True)} ({q['unrealized_pct']:+.0%})")
        if q["warning"]:
            lines.append(f"      ! {q['warning']}")
    return "\n".join(lines)


def positions_of(trades):
    """Group legs into positions: a multi-leg group, or a single trade on its own.

    Contracts split off by a partial close stay with the trade they came from, and every
    leg of a roll chain stays with the leg the chain started from.
    """
    out = {}
    for t in trades:
        key = ("g", t["group"]) if t.get("group") else ("t", t.get("roll_root") or t.get("split_from") or t["id"])
        out.setdefault(key, []).append(t)
    return list(out.values())


def position_kind(legs):
    if legs[0].get("group"):
        return "Multi-leg"
    t = legs[0]
    return f"{'Bought' if t['side'] == 'buy' else 'Sold'} {kind(t)}s"


def report_groups(trades):
    """(name, positions, wins, realized) rows for the report table.

    Counts whole positions: a spread is one win or loss, once all its legs are closed.
    """
    closed = [p for p in positions_of(trades) if all(t["status"] != "open" for t in p)]
    groups = [(c, lambda p, c=c: p[0]["category"] == c) for c in ("Hop", "Skip", "Leap")]
    for name in ("Bought puts", "Sold puts", "Bought calls", "Sold calls", "Multi-leg"):
        groups.append((name, lambda p, name=name: position_kind(p) == name))
    for tk in sorted({p[0]["ticker"] for p in closed}):
        groups.append((tk, lambda p, tk=tk: p[0]["ticker"] == tk))
    groups.append(("TOTAL", lambda p: True))
    out = []
    for name, f in groups:
        g = [sum(t["realized"] for t in p) for p in closed if f(p)]
        if g:
            out.append((name, len(g), sum(1 for r in g if r > 0), sum(g)))
    return out


def open_totals(trades):
    """(cash securing single short puts, paid for open long options)."""
    open_ = [t for t in trades if t["status"] == "open"]
    collateral = sum(stats(t).get("collateral", 0) for t in open_
                     if t["side"] == "sell" and kind(t) == "put" and not t.get("group"))
    long_cost = sum(stats(t)["max_loss"] for t in open_ if t["side"] == "buy" and kind(t) != "stock")
    return collateral, long_cost


# ---------- premium income ----------

PREMIUM_KINDS = ("Cash-secured puts", "Covered calls", "Covered puts", "Short calls",
                 "Credit spreads", "Short straddles & strangles")


def option_credit(legs):
    """Net premium received for the option legs at open (stock legs left out)."""
    return sum(-sign(t) * t["premium"] * MULTIPLIER * t["contracts"] for t in legs if kind(t) != "stock")


def premium_kind(legs):
    """Which premium-selling type a position is, or None if it was opened for a debit."""
    opts = [t for t in legs if kind(t) != "stock"]
    if not opts or option_credit(legs) <= 0:
        return None
    shorts = [t for t in opts if t["side"] == "sell"]
    stock_side = {t["side"] for t in legs if kind(t) == "stock"}
    if "buy" in stock_side and any(kind(t) == "call" for t in shorts):
        return "Covered calls"  # includes collars
    if "sell" in stock_side and any(kind(t) == "put" for t in shorts):
        return "Covered puts"
    if not opts[0].get("group"):  # one option leg, maybe split by partial closes
        return "Cash-secured puts" if kind(opts[0]) == "put" else "Short calls"
    if any(t["side"] == "buy" for t in opts):
        return "Credit spreads"
    return "Short straddles & strangles"


def premium_kept(legs):
    """For a closed position: premium kept on the option legs after buybacks and all fees."""
    opts = [t for t in legs if kind(t) != "stock"]
    gross = sum(sign(t) * (t["exit_premium"] - t["premium"]) * MULTIPLIER * t["contracts"] for t in opts)
    return gross - sum(t["fees"] + t.get("exit_fees", 0.0) for t in opts)


def premium_report(trades):
    """Premium collected and kept from selling options, by type and by month.

    Collected = net credit at open (counted in the month opened). Kept = what was left
    after buying back, assignment and fees, once every leg is closed (counted in the
    month closed). Open positions show their credit as still in play.
    """
    by_kind = {k: {"kind": k, "positions": 0, "open": 0, "collected": 0.0, "open_credit": 0.0,
                   "closed_credit": 0.0, "kept": 0.0, "wins": 0} for k in PREMIUM_KINDS}
    months, open_positions = {}, []
    for legs in positions_of(trades):
        k = premium_kind(legs)
        if not k:
            continue
        row, credit = by_kind[k], option_credit(legs)
        row["positions"] += 1
        row["collected"] += credit
        for t in legs:  # a roll's new credit counts in the month it was opened
            if kind(t) != "stock":
                months.setdefault(t["opened"][:7], {"collected": 0.0, "kept": 0.0})["collected"] += option_credit([t])
        opts = [t for t in legs if kind(t) != "stock"]  # shares held after the call closes don't keep it open
        if any(t["status"] == "open" for t in opts):
            # Credit still in play = credits taken in minus what was paid to close legs already
            # closed (a roll's buy-back, a partial close).
            in_play = credit + sum(sign(t) * t["exit_premium"] * MULTIPLIER * t["contracts"]
                                   for t in opts if t["status"] != "open")
            row["open"] += 1
            row["open_credit"] += in_play
            open_positions.append({"ids": [t["id"] for t in legs], "kind": k, "credit": in_play})
        else:
            kept = premium_kept(legs)
            row["closed_credit"] += credit
            row["kept"] += kept
            row["wins"] += kept > 0
            closed = max(t["closed"] for t in opts)[:7]
            months.setdefault(closed, {"collected": 0.0, "kept": 0.0})["kept"] += kept
    rows = [r for r in by_kind.values() if r["positions"]]
    total = {key: sum(r[key] for r in rows) for key in
             ("positions", "open", "collected", "open_credit", "closed_credit", "kept", "wins")}
    return {"by_kind": rows, "total": total, "open_positions": open_positions,
            "by_month": [dict(month=m, **v) for m, v in sorted(months.items())]}


def cmd_premium(args, trades):
    rep = premium_report(trades)
    if not rep["by_kind"]:
        print("No premium-selling positions yet (sold puts, covered calls, credit spreads...).")
        return
    print(f"{'Type':<28}{'Positions':>10}{'Open':>6}{'Collected':>12}{'Kept':>12}{'Kept %':>8}")
    for r in rep["by_kind"] + [dict(rep["total"], kind="TOTAL")]:
        pct = f"{r['kept'] / r['closed_credit']:.0%}" if r["closed_credit"] else "-"
        print(f"{r['kind']:<28}{r['positions']:>10}{r['open']:>6}{money(r['collected']):>12}"
              f"{money(r['kept'], True):>12}{pct:>8}")
    print(f"\nStill open: {money(rep['total']['open_credit'])} of premium in {rep['total']['open']} position(s)")
    print(f"\n{'Month':<10}{'Collected':>12}{'Kept':>12}")
    for m in rep["by_month"]:
        print(f"{m['month']:<10}{money(m['collected']):>12}{money(m['kept'], True):>12}")


def cmd_report(args, trades):
    closed = [t for t in trades if t["status"] != "open"]
    open_ = [t for t in trades if t["status"] == "open"]
    print(f"Open legs: {len(open_)}   Closed legs: {len(closed)}")
    short_collateral, long_cost = open_totals(trades)
    print(f"Cash securing short puts: {money(short_collateral)}   Paid for open long options: {money(long_cost)}")
    print(f"\n{'Group':<16}{'Positions':>10}{'Wins':>6}{'Win %':>7}{'Realized P&L':>15}")
    for name, n, wins, total in report_groups(trades):
        print(f"{name:<16}{n:>10}{wins:>6}{wins / n:>7.0%}{money(total, True):>15}")


def main(argv=None):
    p = argparse.ArgumentParser(description="Track bought and sold options by Hop / Skip / Leap.")
    p.add_argument("--db", default=DEFAULT_DB, help="trades file (default: trades.json next to this script)")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="log a new trade")
    a.add_argument("ticker")
    a.add_argument("--type", choices=["put", "call"], default="put", help="default put")
    a.add_argument("--side", choices=["buy", "sell"], required=True, help="buy = long, sell = short")
    a.add_argument("--strike", type=float, required=True)
    a.add_argument("--exp", required=True, help="expiration YYYY-MM-DD")
    a.add_argument("--premium", type=float, required=True, help="price per share, e.g. 3.20")
    a.add_argument("--contracts", type=int, default=1)
    a.add_argument("--fees", type=float, default=None, help="total opening fees in dollars (default: Robinhood's fees)")
    a.add_argument("--date", help="open date YYYY-MM-DD (default today)")
    a.add_argument("--notes")

    c = sub.add_parser("close", help="close, expire, or record assignment of a trade")
    c.add_argument("id", type=int)
    c.add_argument("--premium", type=float, help="exit price per share")
    c.add_argument("--expired", action="store_true", help="expired worthless")
    c.add_argument("--assigned", action="store_true",
                   help="exercised/assigned; --premium = intrinsic value at assignment")
    c.add_argument("--fees", type=float, default=None, help="total closing fees in dollars (default: Robinhood's fees)")
    c.add_argument("--date", help="close date YYYY-MM-DD (default today)")

    r = sub.add_parser("roll", help="roll a single option leg to a new strike and/or expiration")
    r.add_argument("id", type=int)
    r.add_argument("--premium", type=float, required=True, help="buy-back (or sell-to-close) price per share")
    r.add_argument("--strike", type=float, required=True, help="new strike")
    r.add_argument("--exp", required=True, help="new expiration YYYY-MM-DD")
    r.add_argument("--new-premium", type=float, required=True, help="price per share of the new contract")
    r.add_argument("--contracts", type=int, help="how many to roll (default all)")
    r.add_argument("--new-contracts", type=int, help="contracts on the new leg (default same)")
    r.add_argument("--type", choices=["put", "call"], help="new type (default same)")
    r.add_argument("--fees", type=float, default=None, help="total fees for both sides (default: Robinhood's fees)")
    r.add_argument("--date", help="roll date YYYY-MM-DD (default today)")

    l = sub.add_parser("list", help="show trades")
    l.add_argument("--status", choices=["open", "closed", "all"], default="open")
    l.add_argument("--category", choices=["hop", "skip", "leap", "shares"])
    l.add_argument("--type", choices=["put", "call"])
    l.add_argument("--live", action="store_true", help="pull live prices, P&L, delta, assignment risk")

    sub.add_parser("report", help="win rate and realized P&L by Hop/Skip/Leap, side, and ticker")
    sub.add_parser("premium", help="premium collected and kept from sold puts, covered calls, credit spreads")

    d = sub.add_parser("delete", help="delete a trade logged by mistake (a multi-leg position goes as a whole)")
    d.add_argument("id", type=int)
    d.add_argument("--yes", action="store_true", help="actually delete (without it, just shows what would go)")

    args = p.parse_args(argv)
    trades = load(args.db)
    {"add": cmd_add, "close": cmd_close, "roll": cmd_roll, "delete": cmd_delete, "list": cmd_list,
     "report": cmd_report, "premium": cmd_premium}[args.cmd](args, trades)
    if args.cmd in ("add", "close", "roll", "delete"):
        save(args.db, trades)


if __name__ == "__main__":
    main()
