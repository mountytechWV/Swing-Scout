<img src="icons/logo-wide.png" width="520" alt="Swing Scout logo">

# Swing Scout

## What it's for

Swing Scout builds a swing trading watchlist every night. It scans every liquid U.S. stock for setups used by well-known traders: Qullamaggie, Mark Minervini, William O'Neil, Oliver Kell, Stockbee (Pradeep Bonde) and Stan Weinstein. It tags each stock with badges for the setups it matches and ranks the results.

The goal is to spend the evening reviewing charts instead of hunting for them. You get a short list of strong stocks that are setting up or breaking out, plus which trader's playbook each one fits.

It's a scanner, not a signal service. Every stock on it still needs your own chart review, entry, stop and position size.

## How it works

After the close, the scanner downloads about 14 months of daily price and volume for roughly 2,300 liquid stocks. Every indicator is calculated from that raw data:

- moving averages, ADR and the 52-week high
- relative strength rank and the RS line vs. the S&P 500
- Weinstein stage
- every chart pattern

Sector, earnings dates, growth numbers and short interest are added on top. Each stock also gets a **setup score** based on RS, how close it is to its buy point, and how tight the price action is.

The cutoffs follow each trader's own rules, written up as sourced specs in the Swing Scout Claude project (Qullamaggie, Kell, Stockbee, Weinstein, Minervini and O'Neil are aligned to theirs). Price floors: $10 minimum for every scan, a trader's own higher minimum where he has one (Minervini $12, O'Neil $15, Kell $20), and no floor above $20. Qullamaggie's scans have no market cap floor ($10M+ a day); Stockbee's have none either (100k+ shares, ETFs included); Minervini's use his own universe (100k+ shares a day, no dollar volume or cap floor); Weinstein's have no cap floor. O'Neil's are $15 Nasdaq / $20 NYSE. Everything else needs $10M+ a day and a $1B market cap.

**Too quiet to trade:** any stock or ETF with a normal ADR (average daily high minus low, as a percent of the close) under 1% over the last 5 days is left out of every scan, the Top Watchlist and Kell-Style Focus. 10-day and 20-day ADR are the backup. Most of these are agreed buyouts, pinned just under the offer price. A quiet stock is kept on a day it moves 3% or more, so a fresh gap out of a sleepy base still shows up. The **Removed: too quiet** line at the bottom of the Watchlist and Scans tabs lists what was cut.

There are two versions:

- **Web version:** runs automatically on GitHub every weeknight using free Yahoo data. You can open it from any device.
- **PC version:** runs on your computer through your Schwab account for more accurate data. Your API keys are kept in Windows Credential Manager and never leave your machine.

## How to use it

1. **Start with the Market tab.** Check whether the market has confirmed an uptrend (a Follow-Through Day) or is under distribution, and which sectors are in Stage 2. The banner at the top also warns you when breakouts are lower odds.
2. **Check the Watchlist tab.** It's the top 25 long setups across all scans, ranked by score.
3. **Dig into the Scans tab.** Use the sidebar to view scans by trader or by list: Relative Strength, Short ideas, Momentum. Each column is one scan. For Kell, the **Kell-Style Focus 12** column is the short list worth actually watching. It's our ranking, not Oliver Kell's watchlist.
4. **Read the badges.** The key across the top lists every badge. Click any badge for what it means and exactly how it's calculated. Outlined badges are still setting up. Filled badges triggered today.
5. **Watch what's new.** A NEW tag marks stocks that just joined a scan, and each column lists what dropped off since the last scan.
6. **Use the Groups tab.** It shows which sectors and industries are leading, and which leaders are in your scans.
7. **Take your list with you.** Each column can copy tickers for TradingView or X, or save as an image to share.

### A typical evening

The PC version scans around 5:15 PM ET on weekdays. The web version tries from about 6 PM ET and keeps trying overnight until that day's close is scanned, because GitHub can start scheduled runs hours late. Check the market, skim the Watchlist and your favorite trader's columns, then open the best names in TradingView. Set alerts at the pivots for the next day.


## Install it like an app

**Web version (phone or computer):**

- **iPhone / iPad:** open the site in Safari, tap the Share button, then **Add to Home Screen**.
- **Android:** open it in Chrome, tap the ⋮ menu, then **Add to Home screen** (or **Install app**).
- **Computer (Chrome or Edge):** click the install icon at the right end of the address bar, or ⋮ menu → **Cast, save and share** → **Install page as app**.

It opens in its own window with the Swing Scout icon and always shows the latest nightly scan.

**PC version:** double-click **Create Desktop Shortcut.bat** once. It puts a "Swing Scout" shortcut with the app icon on your desktop. (Browsers don't allow installing a page opened from a file on your PC, so the shortcut does that job.)

---

# PC version setup (Schwab data)

The rest of this guide covers the PC version. It runs on your Windows PC, gets price and volume from your Schwab account, and opens in your browser from a file on your PC, so there is no website and no server. For the GitHub version, see "Optional: GitHub version" at the end.

## Keeping your keys safe

| What | Where it lives | Who can read it |
|---|---|---|
| Schwab App Key, App Secret, callback URL | Windows Credential Manager, under "MT Setup Scanner" (the original name, kept so your saved keys keep working) | Only your Windows login |
| Schwab login token (refreshes itself, lasts 7 days) | `%LOCALAPPDATA%\MTSetupScanner\schwab_token.json` | Only your Windows login |
| Scan results | `data\` in this folder | Anyone using this folder (no secrets in it) |

- The keys are typed into a hidden prompt during setup. They are never written into this folder, the page, the logs or the code, so you can share or zip this folder safely.
- **Give your Schwab app only the "Market Data Production" API product.** Leave "Accounts and Trading Production" off. Then even a leaked key can read quotes but can't see your account or place trades.
- Never paste your App Key or Secret into a chat, an AI assistant, an email or a file.
- `Remove Keys.bat` deletes the stored keys and login from this PC. You can also revoke the app any time on developer.schwab.com.

## One-time setup

### 1. Create a Schwab developer app
1. Sign in at **developer.schwab.com** with your Schwab login and request access to the **Trader API – Individual**.
2. Under **Dashboard → Apps → Create App**:
   - API Product: **Market Data Production** only
   - Callback URL: `https://127.0.0.1:8182`
3. Wait until the app's status shows **Ready For Use**. Approval can take a few days.
4. Keep that page open. You'll need the **App Key** and **Secret** in step 3.

### 2. Install Python
Install Python 3.10 or newer from python.org. During install, tick **"Add python.exe to PATH"**.

### 3. Run Setup
1. Unzip this folder somewhere permanent, for example `C:\MT_Setup_Scanner`.
2. Double-click **`Setup.bat`**. It will:
   - create a private Python environment inside the folder and install the packages
   - ask for your App Key and Secret (typing is hidden) and store them in Windows Credential Manager
   - open Schwab in your browser so you can log in and approve. Your browser may warn about the certificate on `127.0.0.1`. That page is the scanner on your own PC catching the login, so it's safe to continue.
   - schedule the scan for weekdays at 5:15 PM (change it any time with **Change Scan Time.bat**)
   - offer to run the first scan (about 20-30 minutes)

## Everyday use

| File | What it does |
|---|---|
| `Open Scanner.bat` | Opens the results page |
| `Run Scan Now.bat` | Runs a scan right away. Before 4:15 PM ET it scans the last finished trading day, so unfinished prices are never saved as a full day |
| `Relogin Schwab.bat` | Logs in to Schwab again. **Needed once a week.** Schwab ends API logins after 7 days |
| `Remove Keys.bat` | Deletes your stored keys and login from this PC |

The page shows a yellow banner when the Schwab login has 2 days or less left, and a red banner if the last scan failed. Scan logs are in `logs\scan.log`.

**Scheduling notes:** the task runs when you're logged in to Windows. If the PC is asleep at scan time it will try to wake it. If the PC was off, the scan runs as soon as you log in. You can change the time in Windows Task Scheduler (task name: MT Setup Scanner).

## Days that never got a scan, and late company data
Every run compares the saved scans with the trading calendar for the last 20 trading days. A day with no scan goes on the waiting list and is filled in from that day's prices (at most two a run). If Yahoo refused company data for some stocks, later runs that night ask for just those, up to 4 times, and rebuild the scan when any come in. Each scanning run adds a line to `data/check_log.txt` (newest first): prices, company data, and any blank or partial days. The page doesn't show it. With a `MASSIVE_API_KEY` secret, splits Yahoo missed are corrected on every scan, and from midnight ET on the published prices are compared with it, stocks that differ are downloaded from Yahoo again, and the scan is rebuilt; if many are still off, later runs try again (four tries at most, 90 minutes apart) (`scanner/crosscheck.py`). Massive's prices are never published. On GitHub, the run is marked failed once for each day that is still blank after 10 PM ET.

## Past scans
Past scans stay in the date list for one year, counted back from the newest scan (`history_keep_days` in `scanner/scan.py`). On GitHub each past date is saved once, as `.json`. The PC version also saves a `.js` copy, which the page needs when it's opened from disk.

## Saved price history
Each scan keeps about 14 months of daily prices in a `cache` folder (on GitHub, in the Actions cache), so a normal night only downloads the last couple of weeks for each symbol. A stock whose older prices change (a split) gets its full history again, and every symbol gets a full re-download about once a month, spread across nights. If the saved history is missing, the scan downloads everything and rebuilds it. Run with `--no-cache` to ignore it.

**Missing days:** before a scan is published, the scanner checks that:
- each stock has the day's own prices, not a copy of the day before
- no trading day is missing from the history behind it

**95% or more of actively traded stocks complete:** published. **50% to 94%:** published without the missing stocks, and redone when more prices come in. **Under 50%, or SPY or QQQ missing a day:** the day stays blank. Days that aren't complete go on the waiting list (`data/pending.json`), and every later run checks them again. Old prices are never used to fill a gap. On GitHub that's every 20 minutes on weekday evenings and about hourly overnight; on the PC it's each time the scan runs. A single stock missing one of the last 10 trading days is left off the lists.

Weekends and the regular NYSE holidays are built in, for any year. If the market closes for an unplanned day, add the date to `SPECIAL_CLOSURES` in `scanner/session.py`. Otherwise the scan keeps waiting for prices that won't come.

- **PC:** today's prices come from the Schwab quotes the scan already gets, after checking a sample of 60 against Schwab's daily bars. If they don't match, it falls back to downloading price history for every symbol.
- **GitHub:** symbols nowhere near any scan's cutoff (under $7 every day for 20 days, or never 50k shares and $5M in a day) are skipped on weeknights. They're still re-checked every 5-9 days, and anything Yahoo's screener shows trading at $10+ on 100k+ shares that day, or that was on a list in the last 3 months, is always scanned. If the screener fails, nothing is skipped.

## Where the data comes from
- **Stock list:** Nasdaq Trader's daily symbol files
- **Price and volume bars:** your Schwab account (about 2,000-3,000 liquid stocks; one quote pass first filters out illiquid names, and calls are paced under Schwab's 120 per minute limit)
- **Sector, industry, market cap, EPS and sales growth, earnings dates:** Yahoo Finance (no key). Schwab doesn't provide these. If Yahoo is unavailable, those badges just come up blank and the rest of the scan still works.

## Scans and badges

| Badge | Scan |
|---|---|
| **KQ** | Qullamaggie flag: top 7% momentum (gain from the lowest low over 1/3/6 months), ADR 5%+, 30%+ run in the last 3 months, 5-42 day tight base surfing a rising 10/20/50. Filled = broke out today |
| **MM** | Minervini Trend Template on his universe ($12+, 100k+ shares a day, no cap floor); filled = 200-day rising 5 months |
| **ON** | O'Neil: within 15% of high, RS 80+, quarterly EPS and sales growth 25%+ ($15 Nasdaq / $20 NYSE) |
| **PEG** | Power Earnings Gap (Momentum lists): 10%+ gap on 3x volume, still above the gap-day low (dashed = earnings unconfirmed, GAP = non-earnings gap) |
| **SB4 (SB$) / SBA / SB9 / SBW** | Stockbee: A-quality 4% or $0.90 momentum burst out of an orderly base / anticipation (quiet day in a base) / 9M+ share breakout, 1st or 2nd time / 20% weekly study list |
| **97C** | Top 3% of the universe on day, week and month returns |
| **TML** | Liquid growth: $100M+/day, sales growth 25%+, RS 70+ |
| **52W** | New 52-week high in the last 5 sessions |
| **EP** | Qullamaggie Episodic Pivot: 10%+ gap on 3x volume in the last 5 days, still holding |
| **PS** | Qullamaggie Parabolic Short: 50%+ run, 3+ up days, 20%+ above the 10 EMA (filled = first red day) |
| **VCP** | Minervini Volatility Contraction Pattern: Trend Template first, 2-6 shrinking contractions (last 10% or less), quiet volume, breakout on above-average volume |
| **PP** | Minervini Power Play: 100%+ in under 8 weeks on heavy volume, then a tight 10-30 day flag 20% or less (25% under $20) |
| **CwH** | O'Neil Cup with Handle: RS 80+, near highs, 30%+ advance first, 12-33% cup, 5-40 day handle in the upper half |
| **FB** | O'Neil Flat Base: RS 80+, near highs, 5+ weeks no more than 15% deep |
| **WP / WB / B&B / B&R / EC (EC1 = first) / RE / SNORT / EXT / EXH / X200 / WD / L20** | Oliver Kell Cycle of Price Action phases, on his 10/20 EMA and 50/200-day |
| **S2BO** | Weinstein Stage 2A breakout: closes above a Stage 1 base (flat 150-day that closes whip across, 40-180 days) on his volume rule (2x the prior week, or a 2x breakout week or build-up), above the 150- and 200-day, Mansfield RS positive or improving, in a group with half its stocks in Stage 1-2. GAP = gapped on the breakout. No market cap floor |
| **S4BD** | Weinstein Stage 4 breakdown (short): closes below a Stage 3 top's support, under the 150- and 200-day, Mansfield RS negative or weakening, in a group with under half its stocks in Stage 1-2. Late (4B) declines left out |

| **RSNH** | RS line (price ÷ SPY) at a 52-week high; filled = leading price (price still 3%+ below its high) |
| **Rising RS** | RS rank up 15+ points in 4 weeks to 70+ (the ▲/▼ next to the RS square is the 4-week change) |
| **HOLD** | Strong on down days: gave up 25% or less of SPY's drop on its 0.5%+ down days over the last 25 sessions |

Each scan marks stocks **NEW** since the previous scan and lists what dropped off. Short-side rows show short interest (% of float) and days to cover. The Watchlist and Scans tabs show a caution banner when QQQ is in a correction, a rally attempt, or an uptrend under pressure.

The app has four tabs: Scans (sidebar grouped by trader, plus Short ideas; the default for new users), Watchlist, Groups (Sector → Theme → Industry) and Market (O'Neil Market Pulse with Follow-Through Days and distribution days, plus index and sector ETF stages). Chart patterns are computer approximations; always check the chart.
| **HV1/3/5** | Highest volume in 1, 3 or 5 years |
| **ER-n** | Earnings in n calendar days |
| **1 / 2A / 2B / 2C / 3 / 4** | Weinstein stage vs. the 30-week MA |

Square = RS rank (1-99). Circle = Setup score (1-99: RS, closeness to pivot in ADRs, volatility tightening). Universe: $10+ (trader minimums up to $20), $10M+/day, $1B+ market cap (except Qullamaggie and Stockbee). All thresholds are in the `CFG` block at the top of `scanner\scan.py`.

The `data\` folder ships with made-up demo tickers so the page works before your first scan.

## Optional: GitHub version
The `.github` folder still holds a GitHub Actions workflow that runs the same scanner with free Yahoo data (`--provider yahoo`) and serves the page on GitHub Pages. It never uses your Schwab keys. Ignore it if you're running on your PC only.

Not financial advice.
