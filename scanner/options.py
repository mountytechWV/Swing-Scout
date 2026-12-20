"""Which stocks have listed options. Saved in data/options.json so the answer carries from night to night.

Each ticker is stored as {"opt": true | false | null, "checked": "YYYY-MM-DD"}; null means unknown.

When lookups happen (Jeff, 2026-12-19):
  - Unknown tickers (never checked, or every lookup failed) are tried every nightly run.
  - Known answers (has options / no options) are rechecked once a month: on the scan of the first trading
    Friday of the month, so the recheck runs Friday night into the weekend.
  - A failed lookup never replaces a known answer.

Source: Yahoo (yfinance Ticker.options, which handles the cookie + crumb). Any expiration date = has options,
an empty list = no options. Tickers Yahoo fails on get one try on Massive when MASSIVE_API_KEY is set
(options contracts reference, filtered by underlying ticker); the free tier allows about 5 calls a minute,
so Massive only covers a small number of misses per run. The key is shared with Leverage Scout, so the first
"too many requests" answer stops Massive for the rest of the run instead of retrying.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
FILE = DATA / "options.json"

CFG = {
    "yahoo_workers": 4,          # parallel Yahoo lookups
    "time_budget_min": 35,       # stop looking things up after this long; the rest stay as they are until next run
    "massive_per_min": 5,        # Massive free tier
    "massive_max": 40,           # at most this many Massive lookups per run (about 8 minutes)
    "recheck_min_age": 20,       # on the monthly Friday, skip answers checked in the last 20 days (reruns of the same night)
}


def load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save(opts: dict) -> None:
    FILE.write_text(json.dumps(dict(sorted(opts.items())), separators=(",", ":")), encoding="utf-8")


def is_monthly_friday(as_of: dt.date) -> bool:
    """True when the scan day is the first trading Friday of its month."""
    from session import is_session
    if as_of.weekday() != 4 or not is_session(as_of):
        return False
    d = as_of - dt.timedelta(days=7)
    while d.month == as_of.month:
        if is_session(d):
            return False
        d -= dt.timedelta(days=7)
    return True


def todo_list(opts: dict, tickers: list[str], as_of: dt.date) -> tuple[list[str], bool]:
    """Unknown tickers every night; on the monthly Friday, known ones too (oldest first)."""
    unknown = [t for t in tickers if (opts.get(t) or {}).get("opt") is None]
    monthly = is_monthly_friday(as_of)
    known = []
    if monthly:
        def age(t):
            c = (opts.get(t) or {}).get("checked")
            return 10_000 if not c else (as_of - dt.date.fromisoformat(c)).days
        known = sorted((t for t in tickers if (opts.get(t) or {}).get("opt") is not None
                        and age(t) >= CFG["recheck_min_age"]), key=age, reverse=True)
    return unknown + known, monthly


def yahoo_one(t: str):
    """True / False, or None when the lookup failed."""
    import yfinance as yf
    for attempt in range(2):
        try:
            exps = yf.Ticker(t.replace(".", "-")).options
            return bool(exps)
        except Exception as e:
            msg = str(e).lower()
            if "no options" in msg or "not found" in msg:
                return False
            time.sleep(2 + 3 * attempt)
    return None


def massive_one(t: str, key: str):
    import requests
    for host in ("https://api.massive.com", "https://api.polygon.io"):
        try:
            r = requests.get(f"{host}/v3/reference/options/contracts",
                             params={"underlying_ticker": t, "limit": 1, "apiKey": key}, timeout=20)
            if r.status_code in (401, 403):
                return "denied"
            if r.status_code == 429:      # the key is busy (e.g. Leverage Scout's nightly run): give way
                return "busy"
            if r.status_code == 200:
                return bool((r.json() or {}).get("results"))
        except Exception:
            pass
    return None


def update(opts: dict, tickers: list[str], as_of: dt.date, yahoo=yahoo_one, massive=massive_one,
           cfg=CFG, now=time.monotonic, sleep=time.sleep) -> dict:
    """Look up what's due, write answers into opts, and return a small summary for the log and status."""
    todo, monthly = todo_list(opts, tickers, as_of)
    today = as_of.isoformat()
    for t in tickers:                      # every universe ticker has an entry, unknown until checked
        opts.setdefault(t, {"opt": None, "checked": None})
    t0, done, failed = now(), 0, []
    deadline = t0 + cfg["time_budget_min"] * 60

    def run(t):
        return t, ("skip" if now() > deadline else yahoo(t))

    skipped = 0
    with ThreadPoolExecutor(cfg["yahoo_workers"]) as ex:
        for t, ans in ex.map(run, todo):
            if ans == "skip":
                skipped += 1
                continue
            if ans is None:
                failed.append(t)
                continue
            opts[t] = {"opt": ans, "checked": today}
            done += 1

    key = os.environ.get("MASSIVE_API_KEY", "").strip()
    via_massive = 0
    if key and failed and massive:
        gap = 60.0 / cfg["massive_per_min"]
        for i, t in enumerate(failed[: cfg["massive_max"]]):
            if now() > deadline + 10 * 60:
                break
            if i:
                sleep(gap)
            ans = massive(t, key)
            if ans == "denied":
                print("  Massive refused the options lookup (plan or key); skipping it this run", flush=True)
                break
            if ans == "busy":
                print("  Massive key is busy (rate limit, maybe Leverage Scout); stopping Massive for this run", flush=True)
                break
            if ans is not None:
                opts[t] = {"opt": ans, "checked": today}
                via_massive += 1
    unknown = sum(1 for t in tickers if opts[t]["opt"] is None)
    out = {"checked": done + via_massive, "due": len(todo), "massive": via_massive, "unknown": unknown,
           "monthly": monthly, "outOfTime": skipped}
    print(f"  options: {out['checked']} of {len(todo)} due looked up"
          f"{' (monthly recheck)' if monthly else ''}{f', {via_massive} via Massive' if via_massive else ''}; "
          f"{unknown} of {len(tickers)} still unknown"
          f"{f'; ran out of time with {skipped} left for the next run' if skipped else ''}", flush=True)
    return out


def tag(stocks: list[dict], opts: dict) -> None:
    for s in stocks:
        s["opt"] = (opts.get(s["ticker"]) or {}).get("opt")
