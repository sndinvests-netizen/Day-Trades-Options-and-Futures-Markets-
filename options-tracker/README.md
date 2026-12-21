# Sound Investment Solutions Option Tracker

Look up **any ticker's option chain**, **build and test strategies** (in the style of OptionStrat), and **track the positions you open**, grouped as Hop, Skip or Leap. Prices come from Yahoo Finance (free, may be delayed about 15 minutes).

| Group | Days to expiration at open |
|---|---|
| **Hop** | 90 or less |
| **Skip** | 91 to 360 (about six months) |
| **Leap** | over 360 |

## Start it

```bash
cd options-tracker
./run.sh
```

The first run installs `yfinance` into `options-tracker/.venv`. It then opens **http://127.0.0.1:8765** in your browser. Press Ctrl+C in the terminal to stop it. It runs only on your computer.

Your trades are saved to `options-tracker/trades.json`, which is kept out of git. This repo is public, so never commit that file.

## Open it on your phone (home Wi-Fi)

Put a random secret in `lan_key.txt` (not in git) and restart: the tracker then also listens on your home network. Open `http://<this Mac's Wi-Fi IP>:8765/?key=<the secret>` once on the phone; it saves a cookie and drops the key from the address. Anyone on the Wi-Fi without the key gets "Locked". Delete `lan_key.txt` and restart to go back to this-computer-only.

## Open it automatically on weekday mornings (macOS)

`launch-morning.sh` starts the tracker if it isn't running and opens it in the browser. A launchd agent in `~/Library/LaunchAgents/com.soundinvestmentsolutions.optiontracker.plist` runs it Monday to Friday at 6:30 AM local time, at the 6:30 AM PT market open. It logs to `~/Library/Logs/option-tracker.log`.

- Turn it off: `launchctl bootout gui/$(id -u)/com.soundinvestmentsolutions.optiontracker`
- Turn it back on: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.soundinvestmentsolutions.optiontracker.plist`
- Run it now: `launchctl kickstart gui/$(id -u)/com.soundinvestmentsolutions.optiontracker`

If the Mac is asleep at 6:30 it runs when the Mac wakes up; if the Mac is shut down it doesn't run. To have the Mac wake itself first: `sudo pmset repeat wakeorpoweron MTWRF 06:25:00`.

## Weekly health check (macOS)

`health-check.sh` runs Sundays at 6:00 PM, ahead of the trading week, from `~/Library/LaunchAgents/com.soundinvestmentsolutions.optiontracker-healthcheck.plist`. It starts the tracker if it's down, checks that `trades.json` reads, and calls the positions, chain, VIX, Fear & Greed, economic calendar, earnings and screener endpoints. It sends a text only when something fails (the number is read from `~/.config/sis/owner_phone`, outside the repo). It logs to `~/Library/Logs/option-tracker-health.log`.

- Run it now: `./health-check.sh`
- Turn it off: `launchctl bootout gui/$(id -u)/com.soundinvestmentsolutions.optiontracker-healthcheck`

## In the browser

**Chain tab.** Type any ticker and pick an expiration.
- Calls and puts appear side by side around the stock price. In-the-money strikes are shaded, with a line at the current price.
- Each strike shows bid/ask, last, volume, open interest, IV and delta. Turn on Gamma / Theta / Vega for more Greeks.
- Summary tiles: price, ATM implied volatility, put/call ratio by volume and by open interest, and max pain.
- **Unusual activity:** contracts trading at least 2× their open interest (500+ contracts), marked ● and listed below the chain, biggest ratio first. Expect more flags on expirations a few days out, where heavy same-week trading is normal.
- Auto-refresh every 1, 2 or 5 minutes. Recent tickers and your watchlist appear as one-click chips.
- Click any call or put to log a trade on it, prefilled at the mid price.

**Gamma exposure (GEX) on the Chain tab.** Below the chain, a GEX panel shows where dealer hedging may pin or push the stock, with call and put walls.
- **What it adds up:** every contract in the nearest expirations (default: all within 45 days, at most 8; switch to nearest only, 7 days or 90 days). Dollar GEX per 1% move = gamma × open interest × 100 × price² × 1%. Gamma is Black-Scholes at each contract's IV (the same cleaned-up IV the chain uses). Calls count positive and puts negative, assuming dealers are long the calls and short the puts customers trade.
- **Tiles:** price; net GEX with its regime (positive: dealer hedging tends to dampen moves; negative: it tends to amplify them); **call wall** (strike with the most call GEX, plus the strike with the most call open interest); **put wall** (most put GEX, plus most put open interest); **gamma flip** (where cumulative net GEX, summed from the lowest strike up, crosses zero, interpolated); and **zero-gamma price** (the price where total GEX would change sign if the stock moved there, the level most GEX sites quote).
- **Draw GEX on TradingView:** one click draws the call wall (red), put wall (green), gamma flip (blue) and zero-gamma price (orange) as labeled lines on the ticker's TradingView chart in Chrome, replacing the GEX lines drawn there before. Right-click a single level in the ladder or open-interest table to draw just that one.
- **MES and MNQ every weekday at 6:10 AM PT:** `gex-futures.sh` (launchd job `com.soundinvestmentsolutions.gexfutures`) runs `gex_futures.py`, which takes SPY's GEX levels for MES and QQQ's for MNQ, converts them with the futures/ETF price ratio at the last bar both traded, rounds to the 0.25 tick, draws them on the `MES1!` and `MNQ1!` TradingView charts (labels show the source strike, e.g. "Call wall 7330.00 · SPY 730 (GEX)") and texts the levels. Log: `~/Library/Logs/gex-futures.log`. `python gex_futures.py --dry-run` prints them without drawing.
- **Chart:** horizontal bars of net GEX by strike within ±5/10/15% of the price (or calls and puts side by side), with the price, walls and flip marked. Hover a bar for its numbers. With many strikes, neighboring strikes are grouped.
- **Data:** Yahoo, about 15 minutes delayed; open interest is as of the prior close. Yahoo blanks open interest overnight and early in the morning, so for those expirations open interest (and any IV Yahoo is missing) comes from [CBOE's delayed quotes](https://www.cboe.com/delayed_quotes/) instead; the panel says which source it used. API: `GET /api/gex?ticker=SPY&days=45&exps=8`.

**Builder tab.** Design a position and see how it pays off before you trade it.
- Pick a ready-made strategy: long call/put, covered call, cash-secured put, the four vertical spreads, straddles and strangles, iron condor, iron butterfly, call butterfly, collar, and calendar or diagonal spreads. Strikes are placed around the stock's expected move.
- Or build your own: add, remove and edit legs (buy/sell, call/put/stock, expiration, strike, quantity, price). On the Chain tab, clicking a contract adds it as a leg: a click on the bid sells, a click anywhere else buys.
- Summary boxes: net debit or credit, max profit and max loss, breakevens, chance of profit, buying power (estimated as max loss), and combined delta, gamma, theta and vega.
- Profit/loss chart at expiration and on any date before it (date slider), with an implied volatility slider (shows the actual IV, from 0% up to 4x the quoted IV like OptionStrat; it scales every leg together, and a double-click returns it to the quoted IV) and a price range slider. Hover over the chart to read exact values.
- **Price slider** under the chart: drag it across to light up any stock price on the chart and in the grid, with the P/L there today (or on the chosen date) and at expiration.
- Profit/loss grid by stock price and date.
- **P/L $ / P/L % switch** at the top of the Builder: shows the summary boxes, chart and grid in dollars or as a percent of max risk (or of the premium when risk is unlimited).
- **Contract value switch** next to it: shows what the position is worth at each price and date (what you would receive, or pay if negative, to close it) instead of profit/loss. A dashed line marks your entry cost or credit; grid colors still show profit (green) or loss (red).
- **Save to My Trades** stores the whole position. Each open position in My Trades has a **Builder** button that opens it back up at its entry prices.

**My Trades tab.** Open positions grouped Hop / Skip / Leap. A multi-leg position is grouped by its nearest expiration and shown as one row with its legs underneath.
- Live quote, unrealized P&L, position delta, days left, breakeven, max profit and max loss for each position.
- Assignment warnings on short options.
- **50% profit target:** a glowing green dot and note appear on a position once it has captured half its max profit. For sold options and credit spreads, that means buying it back costs 50% or less of the premium collected; for bought options and debit spreads, that means it is up 50% or more. Only the option legs count. A summary box counts how many positions are at the target.
- Close a trade as bought/sold to close, expired, or assigned. A multi-leg position closes all at once, with an exit price for each leg.
- **Delete** a trade logged by mistake (open or closed). It asks first, a multi-leg position is deleted as a whole, and the file from just before is kept as `trades.json.bak`.
- **Premium income:** premium collected and kept from cash-secured puts, covered calls, covered puts, short calls, credit spreads (verticals, iron condors, iron butterflies) and short straddles/strangles. Shows each type's collected, kept (after buybacks, assignment and fees), kept %, premium still open, what the open ones would cost to close now, and a month-by-month table. Debit trades are left out; a short call is listed as a short call unless the shares are a stock leg in the same position.
- Results: win rate and realized P&L by group, by bought vs sold puts and calls, multi-leg, and by ticker. A spread counts as one position.

**Screener tab.** Stocks sitting at support, like a TradeformIQ screen.
- **Universe:** about 950 US stocks (NYSE, Nasdaq, NYSE American) at or above the market cap filter, from Yahoo Finance's equity screener, each with its sector. If Yahoo's screener is down it rescans the last good list, or falls back to a built-in list of liquid large caps. 25 big optionable ETFs (SPY, QQQ, IWM, sector SPDRs…) are added when Type is switched to Stocks + ETFs.
- **Support** is the nearest level at or below the last close among: swing lows from the last 12 months of daily lows (a low that is the lowest of the 5 bars on each side; swing lows within 1.5% of each other count as one level, the average of them, and "×2" means two swing lows make it up), the 200-day moving average and the 50-day moving average.
- **At support = Yes** when the close is 0% to 3% above that level (the "Within … % above support" filter) and no close in the last 5 sessions was more than 2% below it, so a level that just broke doesn't count.
- **Filters:** options open interest (default ≥ 100K contracts), market cap (default ≥ $10B), distance from support, Stocks only / Stocks + ETFs, and At support only / All scanned. **Save screen** remembers the filters in this browser, **Clear all** goes back to the defaults, and **Download CSV** saves the rows shown.
- **Columns:** ticker and name, sector, price, day %, market cap, a 1-year trend line of weekly closes (green if up over the year, red if down), At support, support level and type, % above support, % off the 52-week high, % vs the 200-day average, and total option open interest. Click a column to sort; click a ticker to open its chain.
- **Open interest** is the total across every listed expiration, calls plus puts. It takes one request per expiration, so it's looked up only for stocks at support (about 3 lookups at a time) and only once a day, since the exchanges update it overnight. Rows fill in while it runs; with All scanned, stocks not at support show – and stay in the list whatever the open interest filter.
- A scan takes about 45 seconds; open interest for a fresh day's stocks at support takes several more minutes. Scans run in the background and are reused until the next session close, or for an hour while the market is open; **Refresh** rescans now. The last scan is kept in `screener_cache.json` (not in git). Heavy use can make Yahoo rate limit the tracker for a few minutes; the screener then keeps showing the last scan.

**Red folder calendar (left panel).** This week's high-impact USD events from [ForexFactory](https://www.forexfactory.com/calendar): CPI, PPI, PCE, JOLTS, jobs reports, FOMC and Fed Chair, President speeches, GDP, retail sales and so on, plus US bank holidays.
- Times are in your computer's time zone (hover a row for Eastern time). Each event shows forecast and previous, a tag (CPI, Jobs, Fed…), and a countdown. Released events dim, and events within the hour glow red.
- A "Next red folder" box counts down to the next high-impact release. **+ Orange** adds medium-impact events, such as jobless claims and Fed member speeches.
- **Alert:** a pop-up and chime 5, 15, 30 or 60 minutes before each red-folder event and again at release time (default 15 min; set it to off to silence). These alerts also show as Mac notifications if you turned those on for VIX alerts.
- ForexFactory's feed covers only the current Sunday–Saturday week and has no actual figures; check ForexFactory for the number once it's out. The tracker fetches the feed at most every 15 minutes and keeps the last copy in `econ_cache.json` (not in git). Hide/Show the panel from its header.

**Fear & Greed dial (left panel, under the calendar).** [CNN's Fear & Greed Index](https://www.cnn.com/markets/fear-and-greed), 0 to 100, drawn as a half-circle dial colored by CNN's bands: 0–24 Extreme Fear (red), 25–44 Fear, 45–55 Neutral (gray), 56–75 Greed, 76–100 Extreme Greed (green).
- Shows today's score and rating, with the previous close, 1 week, 1 month and 1 year ago and how far today has moved from each. The needle points at today's score, the current band is lit, a small triangle on the dial marks the previous close, and ▲/▼ shows the move since then.
- **The seven indicators** (click to open): market momentum, stock price strength and breadth, put/call options, market volatility, safe-haven demand and junk bond demand, each with its own rating and position on the fear-to-greed scale.
- The tracker fetches it at most every 10 minutes and keeps the last copy in `fng_cache.json` (not in git). Hide/Show it from its header.

**LEAPS tab.** Ranks a watchlist for buying long-dated calls (LEAPS) as a stock replacement. It's a scanner, not advice.
- **Watchlist:** type tickers and press **Save & scan**. They're saved to `leaps_watch.json` (not in git). Until you save one, it uses your Earnings watchlist.
- **Whole market:** switch to **Whole market** to look beyond your list. It takes the Screener's scan of ~1,000 US stocks, keeps those over $10B that close above the 200-day SMA, with the 50-day above the 200-day and a 1-year return ahead of SPY's, ranks them by trend and strength, and runs the full LEAPS check on the top 50 (about 3–4 minutes in the background; **Scan market** reruns it). ★ marks names already on your watchlist and **+ Watch** adds one. Kept in `leaps_market_cache.json` (not in git).
- **The stock (40 points):** trend 15 (above the 200- and 50-day SMAs, 50 above 200), strength vs SPY over 6 and 12 months 15, and Rule of 40 10 (revenue growth % + free-cash-flow margin %).
- **The contract (60 points):** every call 365+ days out with delta 0.70–0.85 is a candidate. The best one is the liquid one (open interest ≥ 100, spread ≤ 5%) with the highest contract score. The biggest part of that score is **time value per year**: (time value + the dividends a call holder gives up) ÷ years, as a % of the stock price, which is what holding the call costs you vs owning the shares. Quotes priced below what the call can be worth (stale or placeholder quotes) are skipped. Scored on time value/yr 25, breakeven per year 10, IV vs 1-year realized vol 10 (Yahoo has no free IV history for a true IV rank), spread 10 and open interest 5. A ticker with no liquid LEAPS loses 15 points and shows a **thin** tag.
- Earnings within 14 days are flagged. Hover a score for its breakdown, click ▸ for up to 4 alternate contracts, and **Builder** loads the call into the Builder. **Download CSV** saves the table.
- The scan takes about 2 seconds per ticker in the background and is reused for 4 hours (**Refresh** rescans). The last watchlist scan is kept in `leaps_cache.json` (not in git).

**Smart Money tab.** What Congress, company insiders and big option traders are buying. A screen of public filings, not advice. Click a ticker for its option chain; right-click it for its fundamentals.

- **Congress:** House trade reports (PTRs) from the last 60 days, read from the House Clerk's filing PDFs (`smartmoney.py`; parsed filings are cached in `smartmoney_ptr/`). Stocks and stock options only. Amounts are the reported ranges, and **Days late** is the gap between the trade and the filing (members get up to 45 days). **Clusters** are stocks two or more members bought within 30 days. House only: the Senate's disclosure site blocks automated access.
- **Insiders:** open-market buys from the last 6 months for the tickers in `smart_watch.json` (not in git), from SEC EDGAR Form 4 (open-market purchases, code P). The SEC asks automated tools to name a contact, so put an email in `sec_contact.txt` (not in git); without it the tab falls back to Yahoo, which misses some filings.
- **Options flow:** the latest open scans from the unusual-activity scanner (`~/.claude/scripts/uoa_scan.py`).
- **Text me when:** the checkboxes are saved in `smart_alerts.json`. `python smartmoney.py alert` texts each new matching item once (`smart_alerted.json` remembers what was sent); run it each morning.

**Seasonality tab.** How a ticker has done in each calendar month, year by year. History, not a forecast.
- Type any ticker or click a chip (SPY, QQQ, IWM, DIA, NQ and ES futures, VIX, your recent tickers). Choose 5, 10, 15 or 20 years, or Max.
- **Tiles:** this month and next month (average change, how many years it finished up, best and worst), the month so far this year, the strongest and weakest months, and the average full year.
- **Average month chart:** one bar per month with the share of years it finished up; the current month is outlined.
- **Month by month table:** each year's monthly percent change, shaded green or red by size, with the year's total and rows for the average, median and percent of years up.
- **How it's calculated:** the change from the prior month's last close to the month's last close, from Yahoo daily prices, the same way TradingView's Seasonals view works. Dividends are not added back, and the unfinished current month is left out of the averages.

**Chart Analyzer tab.** Reads a ticker's market structure, looks for the patterns in [CHART_PATTERNS.md](../CHART_PATTERNS.md) and maps the potential paths. A mechanical read of past price action, not a forecast or advice.
- Type any ticker or click a chip, and pick the 15-minute, 1-hour, daily or weekly chart.
- **Tiles:** the lean on that timeframe and why, the swing structure with the last break, the swing high and low that would change the picture, and the nearest support and resistance.
- **Chart:** the last 150 candles with each swing marked HH, HL, LH or LL, breaks of structure (BOS) and changes of character (CHoCH), support and resistance with two or more touches, and any detected pattern drawn in purple. Stochastic RSI (14, 14, 3, 3) is plotted underneath with its 20 and 80 lines; a %K cross up out of oversold or down out of overbought adds one point to the lean.
- **Patterns found:** double and triple tops and bottoms, head and shoulders, triangles, wedges, channels, rectangles, flags and gaps, each with its trigger, measured target and the level that proves it wrong. A pattern is "forming" until a close through its trigger. Rounded bases, cup and handle and V reversals are not detected.
- **Potential paths:** bull, base and bear paths on the daily chart with rough odds, triggers and targets, the expected range, the next earnings date and a chart. This part runs the `stock-direction-map` script from `~/.claude/skills/` and is skipped where that isn't installed.

**Fundamentals tab.** Type a company's ticker to see its fundamentals without leaving the tracker.
- **Tiles:** price and where it sits in its 52-week range, market value (and value including debt), P/E and forward P/E, dividend yield, the average analyst target, and the next earnings date.
- **Things to notice:** plain observations about numbers that stand out, such as negative free cash flow, heavy debt, a dividend taking most of earnings, or a high share of the float sold short. Not a rating.
- **Panels:** valuation multiples, analyst rating and targets, margins and growth, debt and cash flow, four years of revenue and net income as bars, the dividend, and who holds the stock.
- Buttons open the same ticker in the Chart Analyzer, the option chain or Seasonality, and a link goes to its intrinsic value page on Alpha Spread.
- Data is Yahoo's. A fund ticker gets pointed to the ETF Profile tab.

**ETF Profile tab.** What a fund is, what it costs, what it holds and how it has done.
- Type an ETF ticker or click a chip. A stock ticker gets a plain "not an ETF" message.
- **Tiles:** price and last reported NAV, fund size and average volume, expense ratio (and what it costs per $10,000), yield, where the price sits in its 52-week range, and 3-year beta.
- **Leveraged and inverse funds** (TSLL, SOXL, TQQQ, SQQQ and the like) get a warning box explaining the daily reset.
- **Top holdings, sectors and asset mix** as bars, and price returns from 1 week to 5 years. Click a holding to open it in the Chart Analyzer.
- Data is Yahoo's; holdings and sector weights are as last reported by the fund.

**Nowflation tab.** A daily read on US inflation from [Nowflation](https://nowflation.com/), ahead of the monthly CPI report.
- **Tiles:** Nowflation Realtime (its daily year-over-year inflation rate) with the day and week change; the CPI Gauge (what CPI would read with today's inputs); the latest official CPI; how far Realtime runs above or below that print; and Realtime's 52-week range.
- **Chart:** Realtime and the CPI Gauge daily, with official CPI as monthly dots, over 6 months, 1 year, 3 years or everything back to 2018. Hover for the day's readings.
- **Data:** Nowflation's free CSV exports (`/api/inflation/export/realtime.csv` and `headline.csv`), updated each morning before the open, plus CPI-U from the BLS public API (the last 3 years; October 2025 was never published, so it's bridged with the geometric mean of September and November, as the BLS does). Fetched at most hourly and kept in `nowflation_cache.json`. Nowflation's terms allow use with credit and a link back, which the tab shows. API: `GET /api/nowflation`.

## Command line

The same trades file also works from the terminal (use `.venv/bin/python` or any Python with yfinance):

```bash
# Sell (short) a put: price is per share, as on your broker screen
python3 tracker.py add SPY --side sell --strike 550 --exp 2026-12-18 --premium 6.40 --fees 1.30

# Buy 2 LEAP calls (--type defaults to put)
python3 tracker.py add AAPL --type call --side buy --strike 250 --exp 2027-12-17 --premium 14.10 --contracts 2

# Open trades with live price, P&L, delta and assignment warnings
python3 tracker.py list --live
python3 tracker.py list --live --category leap --type put
python3 tracker.py list --status closed

# Close a trade
python3 tracker.py close 3 --premium 1.05          # bought/sold back at 1.05
python3 tracker.py close 4 --expired               # expired worthless
python3 tracker.py close 5 --assigned --premium 8  # assigned; 8 = intrinsic value

# Win rate and realized P&L
python3 tracker.py report

# Premium collected and kept from selling options, by type and month
python3 tracker.py premium

# Delete a trade logged by mistake (shows what would go; add --yes to delete)
python3 tracker.py delete 7
python3 tracker.py delete 7 --yes
```

## Notes

- **Greeks** are calculated with Black-Scholes from Yahoo's implied volatility, a 4% rate and no dividends. Yahoo's IV is sometimes missing or near zero (deep in the money, or outside market hours); those strikes show "–".
- **Builder projections** before expiration use Black-Scholes with each leg's IV, with option values never below their exercise value (US options are American). Chance of profit assumes the stock moves randomly with the near-term at-the-money IV. These are estimates, not your broker's numbers, and buying power for naked options is set by your broker.
- **Sold calls** show unlimited max loss and no collateral, because the tracker doesn't know whether you own the shares.
- **Max pain** is the strike where option holders' total payout at expiration would be smallest, based on open interest.
- **Switching to a broker feed later** (Schwab, Tastytrade, Tradier): replace `expirations`, `spot_price` and `chain_rows` in `options_data.py`. Everything else builds on them.

## Self-test

`python3 selftest.py` (run it with `.venv/bin/python` so yfinance is found) checks the Black-Scholes math, the trade log, premium income, the backup file and the web server's Host/Origin checks. It works offline and uses a temporary trades file, never your `trades.json`.
