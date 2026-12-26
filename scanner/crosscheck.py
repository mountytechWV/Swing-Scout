"""Second look at Yahoo's prices, using Massive's whole-market daily call (free plan, 5 calls a minute).

Massive's prices are only compared, never published. What it's used for:
  1. Splits and stock dividends Yahoo never applied (CBSH, 2026-12-01: 5%). Every scan: prices from before the split
     are brought in line, going by Massive's split list and the real closing price of the day before it.
  2. Opens, highs, lows, closes and volume. Yahoo's evening numbers can be off (TVTX, 2026-12-23) and are usually right
     by the next day. From midnight ET on (Jeff, 2026-12-26: later than the evening, ideally done by 5 AM), a run
     compares the published day, downloads the stocks that differ from Yahoo again, and rebuilds the scan. If many are
     still off, Yahoo hasn't caught up yet, so later runs try again. If Yahoo stays off for a stock, it keeps only the
     badges that hold up on both sets of prices.

Without MASSIVE_API_KEY (the PC version) all of this is skipped. The key is sent in a header, never in an address,
so it can't end up in a log.

    python scanner/crosscheck.py     prints go=1 when the newest published day can be compared (standard library only)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "crosscheck.json"       # {"day", "tries", "done", ...} for the newest compared day
CLOSES = ROOT / "cache" / "split_closes.json"   # real closing prices before each split; they never change
HOST = "https://api.massive.com"
GAP_SEC = 13            # 5 calls a minute
TRIES = 4               # comparisons for one day at most, counting ones that crashed
SPACING_MIN = 90        # minutes between tries, so two runs close together don't use them up
SETTLED = 20            # this many stocks or fewer still off = Yahoo has caught up
MIN_ROWS = 5000         # fewer stocks than this isn't the whole market
SPLIT_DAYS_PER_RUN = 20 # days of real closes fetched per run (about 4 minutes); the rest wait for the next run
# Worth downloading again / still wrong after that (open, high, low, close as a share of the price; volume as a share)
LOOK = {"Open": 0.001, "High": 0.002, "Low": 0.002, "Close": 0.001, "Volume": 0.03}
BAD = {"Open": 0.003, "High": 0.005, "Low": 0.005, "Close": 0.002, "Volume": 0.10}
FIELD = {"Open": "o", "High": "h", "Low": "l", "Close": "c", "Volume": "v"}
_last_call = 0.0


class Unavailable(RuntimeError):
    pass


def key() -> str:
    return os.environ.get("MASSIVE_API_KEY", "").strip()


def call(path: str) -> dict:
    """One Massive request, spaced out for the free plan. Raises Unavailable with a short reason."""
    global _last_call
    if path.startswith(HOST):
        path = path[len(HOST):]
    for attempt in range(3):
        time.sleep(max(0.0, _last_call + GAP_SEC - time.monotonic()))
        _last_call = time.monotonic()
        req = urllib.request.Request(HOST + path, headers={"Authorization": f"Bearer {key()}", "User-Agent": "swing-scout"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:      # Leverage Scout may be using the same key
                time.sleep(30 * (attempt + 1))
                continue
            raise Unavailable("not ready yet, or not in the plan" if e.code == 403 else f"error {e.code}") from None
        except Exception as e:
            if attempt == 2:
                raise Unavailable(type(e).__name__) from None
    raise Unavailable("no answer")


def market_day(day: str, adjusted: bool = True) -> dict[str, dict]:
    """Every US stock's bar for one day: {ticker: {o, h, l, c, v}}."""
    j = call(f"/v2/aggs/grouped/locale/us/market/stocks/{day}?adjusted={'true' if adjusted else 'false'}")
    return {x["T"].replace(".", "-"): x for x in j.get("results") or [] if x.get("T") and x.get("c")}


# ---------------------------------------------------------------- when to compare

def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(**kw) -> None:
    STATE.write_text(json.dumps(kw, separators=(",", ":")), encoding="utf-8")


def due(target: dt.date, latest: dict, now: dt.datetime | None = None) -> bool:
    """The newest published scan should be compared with Massive now: it's past midnight ET after that day, Yahoo hadn't
    caught up at the last try, there are tries left, and the last one wasn't just now."""
    from session import ET
    now = (now or dt.datetime.now(ET)).astimezone(ET)
    if not key() or latest.get("demo") or latest.get("asOf") != target.isoformat() or now.date() <= target:
        return False
    st = _read(STATE)
    if st.get("day") != target.isoformat():
        return True
    if st.get("done") or st.get("tries", 0) >= TRIES:
        return False
    last = st.get("lastTry")
    return not last or now - dt.datetime.fromisoformat(last) >= dt.timedelta(minutes=SPACING_MIN)


def begin(target: dt.date) -> None:
    """Count a try before it starts, so a comparison that crashes can't repeat all night."""
    st = _read(STATE)
    if st.get("day") != target.isoformat():
        st = {"day": target.isoformat(), "tries": 0, "history": []}
    st.update(done=False, tries=st.get("tries", 0) + 1,
              lastTry=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
    save_state(**st)


def finish(target: dt.date, fixed: int, still_off) -> bool:
    """Save what a comparison found. True when the published scan needs rebuilding: always the first time, later only
    when the new download changed something, or an earlier rebuild never finished."""
    from session import ET
    st = _read(STATE)
    st["history"] = [*(st.get("history") or []),
                     {"at": f"{dt.datetime.now(ET):%m-%d %H:%M} ET", "fixed": fixed, "stillOff": len(still_off)}]
    st.update(fixed=fixed, stillOff=sorted(still_off), published=bool(st.get("published")) and not fixed)
    save_state(**st)
    if not st["published"]:
        return True
    close(target)
    return False


def close(target: dt.date) -> None:
    """The published scan now has what this comparison found. Done for good if Yahoo has caught up."""
    st = _read(STATE)
    if st.get("day") != target.isoformat():
        return
    n, left = len(st.get("stillOff") or []), TRIES - st.get("tries", 0)
    st.update(published=True, done=n <= SETTLED)
    save_state(**st)
    print(f"second source: {n} stocks still off. " + ("Yahoo has caught up, so that's it for this day." if st["done"] else
          f"Yahoo hasn't caught up yet; {left} more tries." if left > 0 else "No tries left for this day."), flush=True)


# ---------------------------------------------------------------- prices of the scanned day

def _off(bar, m: dict, limits: dict) -> list[str]:
    out = []
    for name, lim in limits.items():
        a, b = float(bar[name]), float(m.get(FIELD[name]) or 0)
        if b <= 0:
            continue
        base = b if name == "Volume" else float(m["c"])
        if abs(a - b) / base > lim and (name == "Volume" or abs(a - b) > 0.0101):
            out.append(name)
    return out


def differs(bars: dict, market: dict, day: dt.date, limits: dict) -> dict[str, list[str]]:
    """{ticker: [what's off]} for stocks big enough to matter ($9+, 50k+ shares) on `day`."""
    out = {}
    for t, df in bars.items():
        m = market.get(t)
        if m is None or df is None or not len(df) or df.index[-1].date() != day:
            continue
        if m["c"] < 9 or (m.get("v") or 0) < 50_000:
            continue
        off = _off(df.iloc[-1], m, limits)
        if off:
            out[t] = off
    return out


def refresh_day(bars: dict, market: dict, day: dt.date, raw_fn, cache=None, keep_from: int = 0) -> tuple[int, dict]:
    """Download the stocks that differ again and put the new bars in `bars` (and the saved history).
    Returns (how many are fixed, {ticker: Massive's bar} for the ones Yahoo still has wrong)."""
    import barcache
    look = differs(bars, market, day, LOOK)
    print(f"second source: {len(look)} stocks differ from Massive on {day}", flush=True)
    if look:
        got = raw_fn(sorted(look), (day - dt.timedelta(days=15)).isoformat())
        for t in look:
            new = got.get(t)
            if new is None or not len(new):
                continue
            new = new[[d <= day for d in new.index.date]]
            if not len(new) or new.index[-1].date() != day or barcache._same_prices(bars[t], new) is not True:
                continue
            bars[t] = barcache._keep_saved(bars[t], new)
            old = cache.get(t) if cache is not None else None
            if old is not None:
                cache.put(t, barcache._keep_saved(old, new), full=False, keep_from=keep_from, upto=day.toordinal())
    bad = differs(bars, market, day, BAD)
    still = differs({t: bars[t] for t in look}, market, day, LOOK)
    print(f"  downloaded again: {len(look) - len(still)} now agree, {len(bad)} still off by enough to matter"
          + (f" ({'; '.join(t + ' ' + '/'.join(w).lower() for t, w in sorted(bad.items())[:60])})" if bad else ""), flush=True)
    return len(look) - len(still), {t: market[t] for t in bad}


def with_market_bar(df, m: dict):
    """A copy of a stock's history with the last day taken from Massive. Only used to test badges."""
    df = df.copy()
    for name, k in FIELD.items():
        if m.get(k):
            df.loc[df.index[-1], name] = float(m[k])
    return df


def keep_shared_badges(cands: list[dict], second: list[dict], suspects) -> list[str]:
    """For stocks Yahoo still has wrong: drop badges that don't hold up on both sets of prices."""
    other = {s["ticker"]: s["badges"] for s in second}
    dropped = []
    for s in cands:
        if s["ticker"] in suspects:
            for code in [c for c in s["badges"] if c not in other.get(s["ticker"], {})]:
                s["badges"].pop(code)
                dropped.append(f"{s['ticker']} {code}")
    return dropped


# ---------------------------------------------------------------- splits and stock dividends

def split_list(start: str, end: str) -> list[dict]:
    path, out = f"/v3/reference/splits?execution_date.gte={start}&execution_date.lte={end}&limit=1000&order=desc&sort=execution_date", []
    for _ in range(12):
        j = call(path)
        out += j.get("results") or []
        path = j.get("next_url")
        if not path:
            return out
    raise Unavailable("the split list never ended")


def fix_splits(bars: dict, day: dt.date) -> dict[str, str]:
    """Bring prices from before a split or stock dividend in line when Yahoo didn't. Changes `bars` in place; the saved
    history keeps Yahoo's own numbers, so nothing is corrected twice and it stops by itself once Yahoo catches up."""
    have = {t: df for t, df in bars.items() if df is not None and len(df) > 1 and float(df["Close"].iloc[-1]) >= 5}
    first = min((df.index[0].date() for df in have.values()), default=day)
    by: dict[str, list] = {}
    for x in split_list(first.isoformat(), day.isoformat()):
        t = str(x.get("ticker", "")).replace(".", "-")
        if t in have and x.get("split_from") and x.get("split_to"):
            by.setdefault(t, []).append((x["execution_date"], float(x["split_to"]) / float(x["split_from"])))
    known, need = _read(CLOSES), {}
    todo = {}
    for t, sp in by.items():
        for ex, r in sp:
            before = have[t].index[have[t].index < ex]
            if len(before):
                d = before[-1].date().isoformat()
                todo.setdefault(t, []).append((ex, r, d))
                if f"{t} {d}" not in known:
                    need.setdefault(d, []).append(t)
    days = sorted(need, reverse=True)
    for d in days[:SPLIT_DAYS_PER_RUN]:
        try:
            raw = market_day(d, adjusted=False)
        except Unavailable as e:
            print(f"  real closes for {d}: {e}", flush=True)
            continue
        if len(raw) < MIN_ROWS:
            continue
        for t in need[d]:
            known[f"{t} {d}"] = raw[t]["c"] if t in raw else 0
    CLOSES.parent.mkdir(exist_ok=True)
    CLOSES.write_text(json.dumps(known), encoding="utf-8")
    fixed, unsure = {}, []
    for t, sp in todo.items():
        after = 1.0                       # all splits from this one to today, newest first
        for ex, r, d in sorted(sp, reverse=True):
            after *= r
            real = known.get(f"{t} {d}")
            if not real:
                if real is None:
                    break                 # not fetched yet; older ones build on it, so they wait too
                continue
            df = bars[t]
            old = df.index < ex
            f = real / after / float(df.loc[old, "Close"].iloc[-1])
            if abs(f - 1) < 0.006:
                continue                  # Yahoo already has it
            never = abs(f * r - 1) < 0.02 and abs(r - 1) > 0.015
            if not never and abs(f - 1) < 0.03:
                continue                  # a thin stock's last trade differs a little between sources; not a split
            if never or abs(f - 1) < 0.10:      # never applied, or applied with a different ratio (ATRO)
                df = df.copy()
                df[["Open", "High", "Low", "Close", "Volume"]] = df[["Open", "High", "Low", "Close", "Volume"]].astype(float)
                df.loc[old, ["Open", "High", "Low", "Close"]] *= f
                df.loc[old, "Volume"] /= f
                bars[t] = df
                fixed[t] = f"{ex} x{f:.4f}"
            else:
                unsure.append(f"{t} {ex} x{f:.4f}")
                break
    print(f"splits: {sum(map(len, by.values()))} in the last {(day - first).days} days for {len(by)} stocks; "
          f"{len(fixed)} not right on Yahoo, corrected" + (f" ({'; '.join(f'{t} {w}' for t, w in sorted(fixed.items()))})" if fixed else "")
          + (f"; left alone, unclear: {'; '.join(unsure)}" if unsure else "")
          + (f"; {len(days) - SPLIT_DAYS_PER_RUN} more days to look up on the next run" if len(days) > SPLIT_DAYS_PER_RUN else ""), flush=True)
    return fixed


if __name__ == "__main__":
    from session import target_session
    day = target_session()
    go, why = False, "nothing to compare"
    if due(day, _read(ROOT / "data" / "latest.json")):
        try:
            n = len(market_day(day.isoformat()))
            go = n >= MIN_ROWS
            why = f"Massive has {n} stocks for {day}"
        except Unavailable as e:
            why = f"Massive doesn't have {day}: {e}"
    print(f"second source: {why}. {'Comparing.' if go else 'Nothing to do.'}", file=sys.stderr)
    print(f"go={int(go)}")
