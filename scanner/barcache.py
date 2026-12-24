"""Saved price history, so each night only the last few days are downloaded.

The history lives in cache/bars.pkl.gz (on the PC, in the Swing Scout folder; on GitHub, in the Actions cache).
If the file is missing or unreadable, the scan simply downloads everything and builds it again.

    cached_fetch(raw_fn, ...)  wraps a download function (Yahoo or Schwab) the scan already uses
    skip_far_symbols(...)      GitHub only: leaves out symbols nowhere near any scan's cutoff on weeknights
    yahoo_wakeup()             today's $10+ stocks with 100k+ shares, so a sleepy stock that wakes up is never skipped
"""
from __future__ import annotations

import datetime as dt
import gzip
import pickle
import sys
import zlib
from pathlib import Path

import numpy as np
import pandas as pd

import daycheck
from session import is_session

CACHE_DIR = Path(__file__).resolve().parent.parent / "cache"
CACHE_FILE = CACHE_DIR / "bars.pkl.gz"
VERSION = 1
COLS = ["Open", "High", "Low", "Close", "Volume"]

OVERLAP_DAYS = 10          # calendar days re-downloaded before the newest saved bar (catches late corrections)
GAP_FULL_DAYS = 45         # saved history older than this: download it all again
FULL_EVERY_DAYS = 28       # every symbol gets a full re-download about once a month, as a safety net ...
FULL_MAX_PER_RUN = 600     # ... spread out, at most this many a night
SPLIT_TOL = 0.02           # closes on the same days differ by 2%+: a split or adjustment, download it all again


def _log(msg: str) -> None:
    print(msg, flush=True)


def _ord(d) -> int:
    return pd.Timestamp(d).date().toordinal()


class BarCache:
    def __init__(self, path: Path = CACHE_FILE):
        self.path = path
        self.bars: dict[str, np.ndarray] = {}   # ticker -> rows of [day ordinal, O, H, L, C, V]
        self.full: dict[str, int] = {}          # ticker -> day ordinal of its last full download
        self.hits: dict[str, str] = {}          # ticker -> last date it appeared in the results
        self.dirty = False
        try:
            with gzip.open(path, "rb") as f:
                d = pickle.load(f)
            if d.get("version") == VERSION:
                self.bars, self.full, self.hits = d["bars"], d["full"], d.get("hits", {})
                _log(f"saved price history: {len(self.bars)} symbols")
        except FileNotFoundError:
            _log("no saved price history yet: downloading everything this run")
        except Exception as e:
            _log(f"saved price history unreadable ({e}); downloading everything this run")

    def get(self, t: str) -> pd.DataFrame | None:
        a = self.bars.get(t)
        if a is None or not len(a):
            return None
        idx = pd.DatetimeIndex([dt.date.fromordinal(int(x)) for x in a[:, 0]]).as_unit("ns")
        return pd.DataFrame(a[:, 1:].astype(float), index=idx, columns=COLS)

    def short_days(self, day: dt.date) -> list[int]:
        """Trading days that most liquid stocks are missing in the saved history (the source left them out)."""
        rows = {}
        for t, a in self.bars.items():
            if len(a) and (t in daycheck.MUST_HAVE or float((a[-20:, 4] * a[-20:, 5]).mean()) >= 5e6):
                rows[t] = (a[:, 0], a[:, 5])
        return sorted(daycheck.short_days(rows, day))

    def forget(self, day: dt.date) -> None:
        """Throw out `day` and anything after it, so a day that failed its check is downloaded again."""
        k = day.toordinal()
        for t, a in self.bars.items():
            if len(a) and a[-1, 0] >= k:
                self.bars[t] = a[a[:, 0] < k]
                self.dirty = True

    def last_day(self, t: str) -> int | None:
        a = self.bars.get(t)
        return int(a[-1, 0]) if a is not None and len(a) else None

    def put(self, t: str, df: pd.DataFrame, full: bool, keep_from: int, upto: int | None) -> None:
        if df is None or not len(df):
            return
        days = np.array([_ord(x) for x in df.index], dtype=float)
        a = np.column_stack([days, df[COLS].to_numpy(float)])
        a = a[(a[:, 0] >= keep_from) & ((a[:, 0] <= upto) if upto else True)]
        if not len(a):
            return
        self.bars[t] = a
        if full:
            self.full[t] = int(a[-1, 0])
        self.dirty = True

    def note_hits(self, tickers, day: str) -> None:
        for t in tickers:
            self.hits[t] = max(day, self.hits.get(t, ""))     # a filled-in older day never replaces a newer one
        cutoff = (dt.date.fromisoformat(max([day, *self.hits.values()])) - dt.timedelta(days=120)).isoformat()
        self.hits = {t: d for t, d in self.hits.items() if d >= cutoff}
        self.dirty = True

    def save(self) -> None:
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with gzip.open(tmp, "wb", compresslevel=3) as f:
            pickle.dump({"version": VERSION, "bars": self.bars, "full": self.full, "hits": self.hits}, f,
                        protocol=pickle.HIGHEST_PROTOCOL)
        tmp.replace(self.path)
        self.dirty = False
        _log(f"saved price history: {len(self.bars)} symbols, {self.path.stat().st_size / 1e6:.0f} MB")


def _same_prices(old: pd.DataFrame, new: pd.DataFrame) -> bool | None:
    """True if the closes agree on the days both have, False if they don't (a split), None if no shared days."""
    both = old.index.intersection(new.index)
    if not len(both):
        return None
    a, b = old.loc[both, "Close"].to_numpy(float), new.loc[both, "Close"].to_numpy(float)
    ok = (a > 0) & (b > 0)
    if not ok.any():
        return None
    return float(np.median(np.abs(b[ok] / a[ok] - 1))) < SPLIT_TOL


def _keep_saved(old: pd.DataFrame | None, new: pd.DataFrame) -> pd.DataFrame:
    """The new download, plus real saved bars for trading days it left out. Each bar stays on its own date: a day
    nobody has stays missing (daycheck then holds the scan back)."""
    if old is None:
        return new
    extra = old[~old.index.isin(new.index) & (old["Volume"] > 0)]
    extra = extra[[is_session(d) for d in extra.index.date]]
    return pd.concat([extra, new]).sort_index() if len(extra) else new


def cached_fetch(raw_fn, cache: BarCache, day: dt.date | None, history_start: str):
    """Wrap a download function `raw_fn(symbols, start) -> {ticker: DataFrame}` so saved bars are reused.
    Bars after `day` are never saved (a half-finished day would otherwise stick). Requests that reach further
    back than the saved history (like the 5-year volume check) go straight to `raw_fn`."""
    keep_from = _ord(history_start) - 30
    upto = day.toordinal() if day else None
    today = (day or dt.date.today()).toordinal()

    def fn(syms, start):
        if _ord(start) < keep_from:
            return raw_fn(syms, start)
        want_from = _ord(start)
        full, incr = [], {}
        big = len(syms) > 200     # only the main download, not the freshness probe, does the monthly refresh
        due = []
        short = cache.short_days(day or dt.date.today()) if cache.bars else []   # days the source left out before
        recent = daycheck.sessions(dt.date.fromordinal(today - 20), dt.date.fromordinal(today))[-daycheck.HOLE_DAYS:]
        redo = {}                 # symbols with a missing day: ask again from before it
        have = []                 # already saved through the target day (e.g. a second scan the same evening)
        for t in syms:
            last = cache.last_day(t)
            if last is not None:
                a = cache.bars[t]
                days = set(a[a[:, 5] > 0, 0].astype(int).tolist())
                miss = [s for s in {*short, *recent} if a[0, 0] < s <= today and s not in days]
                if miss:
                    redo[t] = min(miss)
            if upto is not None and last is not None and last >= upto and t not in redo and today - cache.full.get(t, 0) <= FULL_EVERY_DAYS:
                have.append(t)        # nothing new to download: only finished days are ever saved
                continue
            if last is None or today - last > GAP_FULL_DAYS:
                full.append(t)
            elif big and today - cache.full.get(t, 0) > FULL_EVERY_DAYS:
                due.append(t)
                incr[t] = last
            else:
                incr[t] = last
        due.sort(key=lambda t: cache.full.get(t, 0))
        for t in due[:FULL_MAX_PER_RUN]:
            incr.pop(t)
            full.append(t)

        out: dict[str, pd.DataFrame] = {t: cache.get(t) for t in have}
        if big and have:
            _log(f"  already saved through {dt.date.fromordinal(upto)}: {len(have)} symbols (no download)")
        if incr:
            groups: dict[str, list[str]] = {}
            for t, last in incr.items():
                s = last - OVERLAP_DAYS
                if t in redo and short and redo[t] < s:
                    s = min(redo[t], short[0]) - OVERLAP_DAYS
                s = dt.date.fromordinal(s).isoformat()
                groups.setdefault(s, []).append(t)
            for s, ts in sorted(groups.items()):
                got = raw_fn(ts, max(s, start))
                for t in ts:
                    old, new = cache.get(t), got.get(t)
                    if new is None or not len(new):
                        out[t] = old            # nothing new: the scan leaves it out if it stops too early
                        continue
                    same = _same_prices(old, new)
                    if same is not True:        # split or a gap in the saved history
                        full.append(t)
                        continue
                    merged = _keep_saved(old, new)
                    cache.put(t, merged, full=False, keep_from=keep_from, upto=upto)
                    out[t] = merged
        if full:
            if big:
                _log(f"  full history for {len(full)} symbols, last few days for {len(syms) - len(full)}")
            got = raw_fn(full, history_start)     # a full download always gets the whole history, even for the probe
            for t in full:
                new = got.get(t)
                if new is not None and len(new):
                    old = cache.get(t)
                    if old is not None and _same_prices(old, new) is True:
                        new = _keep_saved(old, new)
                    cache.put(t, new, full=True, keep_from=keep_from, upto=upto)
                    out[t] = new
                elif cache.get(t) is not None:
                    out[t] = cache.get(t)
        res = {}
        for t, df in out.items():
            if df is None or not len(df):
                continue
            df = df[df.index >= pd.Timestamp(dt.date.fromordinal(want_from))]
            if len(df):
                res[t] = df
        return res

    return fn


# ---------------------------------------------------------------- skip list (GitHub / Yahoo only)

FAR_PRICE = 7.0            # closed under $7 on every one of the last 20 days (the lowest scan floor is $10)
THIN_SHARES = 50_000       # never traded 50k shares in a day in the last 20 days (loosest scan: 100k) ...
THIN_DOLLARS = 5e6         # ... and never $5M in a day (the dollar-volume scans need a $10M average)
RECENT_HIT_DAYS = 92       # anything on a list in the last 3 months is always scanned


def _recheck_days(t: str) -> int:
    """Skipped symbols are still re-downloaded every 5-9 days, spread out so it's never all on one night."""
    return 5 + zlib.crc32(t.encode()) % 5


def skip_far_symbols(tickers: list[str], cache: BarCache, day: dt.date, wake: set[str] | None,
                     protect: set[str]) -> tuple[list[str], int]:
    if wake is None:
        _log("skip list off this run: the wake-up check didn't work, so every symbol is downloaded")
        return tickers, 0
    keep, skipped = [], 0
    recent = (day - dt.timedelta(days=RECENT_HIT_DAYS)).isoformat()
    d0 = day.toordinal()
    for t in tickers:
        a = cache.bars.get(t)
        if (t in protect or t in wake or a is None or len(a) < 20 or cache.hits.get(t, "") >= recent
                or d0 - int(a[-1, 0]) >= _recheck_days(t)):
            keep.append(t)
            continue
        c, v = a[-20:, 4], a[-20:, 5]
        if c.max() < FAR_PRICE or (v.max() < THIN_SHARES and (c * v).max() < THIN_DOLLARS):
            skipped += 1
        else:
            keep.append(t)
    _log(f"skip list: {skipped} symbols far from every cutoff left out tonight, {len(keep)} to download "
         f"({len(wake)} active today from the wake-up check)")
    return keep, skipped


def yahoo_wakeup(min_price: float = 10.0, min_shares: int = 100_000) -> set[str] | None:
    """Every US stock trading at $10+ on 100k+ shares today, from Yahoo's screener (about 250 per request).
    Returns None if the screener fails, so the caller downloads everything instead of skipping."""
    try:
        import yfinance as yf
        from yfinance import EquityQuery as Q
        q = Q("and", [Q("eq", ["region", "us"]), Q("gte", ["intradayprice", min_price]),
                      Q("gte", ["dayvolume", min_shares])])
        out: set[str] = set()
        offset, total = 0, None
        while total is None or offset < total:
            r = yf.screen(q, offset=offset, size=250, sortField="ticker", sortAsc=True)
            quotes = r.get("quotes") or []
            total = int(r.get("total") or 0)
            out.update(x["symbol"].replace(".", "-") for x in quotes if x.get("symbol"))
            if not quotes:
                break
            offset += len(quotes)
            if offset > 20000:
                break
        if len(out) < 500 or (total and len(out) < 0.9 * total):
            _log(f"wake-up check looks incomplete ({len(out)} of {total}); not skipping anything")
            return None
        return out
    except Exception as e:
        print(f"wake-up check failed: {e}", file=sys.stderr)
        return None
