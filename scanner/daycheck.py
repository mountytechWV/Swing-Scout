"""Is a trading day's price data complete enough to publish? (Jeff, 2026-12-23)

Rules:
  - A failed day (most stocks have no prices, or old ones) stays blank. A partial day is published with the stocks
    that are complete; the rest are left off, and the day is redone once more prices come in.
  - A missing day is never filled with another day's prices. The scan for it stays blank ("waiting for prices").
  - Waiting days are listed in data/pending.json and checked again on every run until they pass.

Why: on 2026-12-23 Yahoo left out 12/22 for every stock. The scan ran anyway, so "today's change" was a two-day
change and every average, gap and weekly move was off by a day.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from session import is_session

MIN_PCT = 95            # complete: this share of liquid stocks has every day. Under it, the day keeps being checked
FAIL_PCT = 50           # failed: under this share the day stays blank. In between, it's published without the rest
HOLE_DAYS = 10          # one stock missing any of the last 10 trading days is left out
MUST_HAVE = ("SPY", "QQQ")    # used in the calculations for every stock, so they can't miss a single day


def sessions(a: dt.date, b: dt.date) -> list[int]:
    """Ordinals of the trading days from a to b, both included."""
    return [k for k in range(a.toordinal(), b.toordinal() + 1) if is_session(dt.date.fromordinal(k))]


def _real(days: np.ndarray, volume: np.ndarray) -> np.ndarray:
    """Days with real trading. A bar with no volume is a placeholder, so it counts as missing."""
    return days[volume > 0]


def short_days(rows: dict[str, tuple[np.ndarray, np.ndarray]], day: dt.date, min_pct: int = MIN_PCT) -> dict[int, int]:
    """Trading days up to `day` that too many stocks are missing: {day ordinal: percent that have it}.
    `rows` = ticker -> (day ordinals, volumes). Only the days between a stock's first bar and `day` are expected."""
    upto = day.toordinal()
    have, firsts = [], []
    for days, vol in rows.values():
        d = _real(days, vol)
        d = d[d <= upto]
        if len(d):
            have.append(d.astype(int))
            firsts.append(int(d[0]))
    if not have:
        return {}
    firsts = np.sort(np.array(firsts))
    found, n = np.unique(np.concatenate(have), return_counts=True)
    count = dict(zip(found.tolist(), n.tolist()))
    out = {}
    for s in sessions(dt.date.fromordinal(int(firsts[0])), day):
        expected = int(np.searchsorted(firsts, s, side="right"))
        if expected < 3:
            continue
        pct = 100 * count.get(s, 0) / expected
        if pct < min_pct:
            out[s] = int(pct)
    return out


def as_rows(bars: dict[str, pd.DataFrame]) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    out = {}
    for t, df in bars.items():
        if df is not None and len(df):
            days = pd.DatetimeIndex(df.index)
            out[t] = (np.array([x.toordinal() for x in days.date]), df["Volume"].to_numpy(float))
    return out


def is_liquid(df: pd.DataFrame) -> bool:
    """Trades enough that a missing day is a data problem, not a quiet day ($5M+ a day)."""
    return float((df["Close"] * df["Volume"]).tail(20).mean()) >= 5e6


def _names(ordinals) -> str:
    d = [dt.date.fromordinal(k).isoformat() for k in sorted(ordinals)]
    return ", ".join(d[:5]) + (f" and {len(d) - 5} more" if len(d) > 5 else "")


def check(bars: dict[str, pd.DataFrame], day: dt.date) -> tuple[str, dict[str, str], int]:
    """Returns (problem, leave_out, pct).
    problem    "" when the day can be published. Set only for a failed day: most stocks have no usable prices for it
               (or for a day in the history behind it), or SPY / QQQ is missing one.
    leave_out  single stocks with a missing or repeated day, and why. They're left off the lists, not filled in.
    pct        share of liquid stocks with complete prices. Under MIN_PCT = published, but checked again later."""
    bars = {t: df[df.index <= pd.Timestamp(day)] for t, df in bars.items() if df is not None}
    liquid = {t: df for t, df in bars.items() if len(df) and (t in MUST_HAVE or is_liquid(df))}
    rows = as_rows(liquid)
    if not rows:
        return f"No {day} prices came in.", {}, 0
    today = day.toordinal()
    gaps = short_days(rows, day)
    failed = {s: p for s, p in gaps.items() if p < FAIL_PCT}
    if today in failed:
        return f"Only {gaps[today]}% of stocks have {day} prices so far.", {}, gaps[today]
    if failed:
        return f"Prices for {_names(failed)} are missing from the history, so the {day} numbers would be wrong.", {}, 0
    for t in MUST_HAVE:
        if t not in rows:
            return f"{t} has no prices.", {}, 0
        d = set(_real(*rows[t]).tolist())
        miss = [s for s in sessions(dt.date.fromordinal(min(d)), day) if s not in d]
        if miss:
            return f"{t} is missing {_names(miss)}, and every stock is compared with it.", {}, 0

    recent = sessions(day - dt.timedelta(days=HOLE_DAYS * 2 + 5), day)[-HOLE_DAYS:]
    leave, repeats = {}, {s: 0 for s in recent}
    for t, df in liquid.items():
        days, vol = rows[t]
        d = set(_real(days, vol).tolist())
        miss = [s for s in {*recent, *gaps} if s not in d and s > min(d, default=today)]
        if miss:
            leave[t] = f"missing {_names(miss)}"
        a = df[["Open", "High", "Low", "Close", "Volume"]].to_numpy(float)[-HOLE_DAYS - 1:]
        for k in np.where((a[1:] == a[:-1]).all(axis=1))[0]:
            s = int(days[-len(a):][k + 1])
            if s in repeats:
                repeats[s] += 1
                leave[t] = f"{dt.date.fromordinal(s)} repeats the day before"
    copied = [s for s, k in repeats.items() if 100 * k / len(liquid) > 100 - FAIL_PCT]
    if copied:
        return f"The {_names(copied)} prices are a copy of the day before.", {}, 0
    leave = {t: why for t, why in leave.items() if t not in MUST_HAVE}
    return "", leave, int(100 * (len(liquid) - len(leave)) / len(liquid))
