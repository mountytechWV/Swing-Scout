"""Which trading day should the nightly scan cover, and does it still need to run?

Standard library only, so the GitHub workflow can ask before installing anything:
    python scanner/session.py        prints go=1 or go=0 (for $GITHUB_OUTPUT); the reason goes to the log
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
DATA = Path(__file__).resolve().parent.parent / "data"
READY_AT = dt.time(17, 55)    # scheduled runs: from this time ET, today's close is the one to scan
MANUAL_AT = dt.time(16, 15)   # "Run workflow" by hand: today's close counts from here
# Unplanned full-day closures (a national day of mourning, a storm). Add the date here if one happens; otherwise the
# scan waits for prices that will never come. Example: dt.date(2025, 1, 9)
SPECIAL_CLOSURES = {dt.date(2025, 1, 9)}


def _easter(y: int) -> dt.date:
    a, b, c = y % 19, y // 100, y % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return dt.date(y, month, day + 1)


def _nth(y: int, month: int, weekday: int, n: int) -> dt.date:
    """n-th weekday of a month (Monday = 0); n = -1 is the last one."""
    if n > 0:
        first = dt.date(y, month, 1)
        return first + dt.timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    last = dt.date(y, month + 1, 1) - dt.timedelta(days=1)
    return last - dt.timedelta(days=(last.weekday() - weekday) % 7)


def market_holidays(y: int) -> set[dt.date]:
    """Regular full-day NYSE holidays."""
    days = {_nth(y, 1, 0, 3), _nth(y, 2, 0, 3), _easter(y) - dt.timedelta(days=2),
            _nth(y, 5, 0, -1), _nth(y, 9, 0, 1), _nth(y, 11, 3, 4)}
    for m, d in ((1, 1), (6, 19), (7, 4), (12, 25)):
        day = dt.date(y, m, d)
        if day.weekday() == 5:
            if m == 1:
                continue          # New Year's Day on a Saturday isn't moved to Friday
            day -= dt.timedelta(days=1)
        elif day.weekday() == 6:
            day += dt.timedelta(days=1)
        days.add(day)
    return days


def is_session(day: dt.date) -> bool:
    return day.weekday() < 5 and day not in market_holidays(day.year) and day not in SPECIAL_CLOSURES


def target_session(now: dt.datetime | None = None, ready: dt.time = READY_AT) -> dt.date:
    """The latest trading day whose closing prices should be available at `now`."""
    now = (now or dt.datetime.now(ET)).astimezone(ET)
    day = now.date()
    if now.time() < ready:
        day -= dt.timedelta(days=1)
    while not is_session(day):
        day -= dt.timedelta(days=1)
    return day


def _read(name: str) -> dict:
    try:
        return json.loads((DATA / name).read_text(encoding="utf-8"))
    except Exception:
        return {}


def scan_needed(target: dt.date, latest: dict, pending: dict) -> tuple[bool, str]:
    as_of = latest.get("asOf") or ""
    if latest.get("demo") or as_of < target.isoformat():
        return True, f"{target} hasn't been scanned yet (last scan: {as_of or 'none'})"
    if as_of == target.isoformat() and not latest.get("pricesChecked"):
        return True, f"{target} was scanned without the missing-day check, so it gets redone"
    waiting = sorted(pending.get("days") or {})
    if waiting:
        return True, f"{', '.join(waiting)} still waiting for complete prices"
    return False, f"{target} is already scanned"


if __name__ == "__main__":
    now = dt.datetime.now(ET)
    go, why = scan_needed(target_session(now), _read("latest.json"), _read("pending.json"))
    print(f"{now:%a %Y-%m-%d %H:%M} ET: {why}. {'Scanning.' if go else 'Nothing to do.'}", file=sys.stderr)
    print(f"go={int(go)}")
