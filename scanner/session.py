"""Which trading day should the nightly scan cover, and does it still need to run?

Standard library only, so the GitHub workflow can ask before installing anything:
    python scanner/session.py          prints go=1 or go=0 (for $GITHUB_OUTPUT); the reason goes to the log
    python scanner/session.py --alert  prints alert=1 once for each day that is still blank after the evening tries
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


LOOKBACK = 20                 # trading days checked for a missing scan (the saved prices reach far enough back for these)
ALERT_AT = 22                 # a day still blank from this hour ET (the last evening try) is worth an alert
RECHECKS = 4                  # later runs that ask again for company data that never came, then it's left alone


def missed_days(target: dt.date, saved: list[str]) -> list[str]:
    """Trading days before `target` with no saved scan, oldest first: no run started, or every run crashed.
    Only days after the first saved scan count, so a new install doesn't try to fill in the past."""
    if not saved:
        return []
    have, first = set(saved), min(saved)
    out, day, n = [], target, 0
    while n < LOOKBACK:
        day -= dt.timedelta(days=1)
        if day.isoformat() <= first:
            break
        if is_session(day):
            n += 1
            if day.isoformat() not in have:
                out.append(day.isoformat())
    return out[::-1]


def saved_dates() -> list[str]:
    return [p.stem for p in (DATA / "history").glob("*.json")]


def next_session(day: dt.date) -> dt.date:
    day += dt.timedelta(days=1)
    while not is_session(day):
        day += dt.timedelta(days=1)
    return day


def recheck_due(target: dt.date, recheck: dict) -> bool:
    """Company data is still missing for some of `target`'s stocks, and there are tries left."""
    return bool(recheck.get("day") == target.isoformat() and recheck.get("missing") and recheck.get("tries", 0) < RECHECKS)


def blank_alert(now: dt.datetime, pending: dict) -> list[str]:
    """Days that were tried and are still blank after the last evening try, and haven't been reported yet."""
    now = now.astimezone(ET)
    return [d for d, v in sorted((pending.get("days") or {}).items())
            if v.get("partial") is None and v.get("tries", 0) > 0 and not v.get("alerted")
            and (d < now.date().isoformat() or now.hour >= ALERT_AT)]


def scan_needed(target: dt.date, latest: dict, pending: dict, missed: list[str] = (),
                recheck: dict | None = None) -> tuple[bool, str]:
    as_of = latest.get("asOf") or ""
    if latest.get("demo") or as_of < target.isoformat():
        return True, f"{target} hasn't been scanned yet (last scan: {as_of or 'none'})"
    if as_of == target.isoformat() and not latest.get("pricesChecked"):
        return True, f"{target} was scanned without the missing-day check, so it gets redone"
    waiting = sorted(pending.get("days") or {})
    if waiting:
        return True, f"{', '.join(waiting)} still waiting for complete prices"
    if missed:
        return True, f"{', '.join(missed)} never got a scan, so it gets filled in"
    if recheck_due(target, recheck or {}):
        return True, f"company data is still missing for {len(recheck['missing'])} stocks"
    return False, f"{target} is already scanned"


if __name__ == "__main__":
    now = dt.datetime.now(ET)
    if "--alert" in sys.argv:
        pend = _read("pending.json")
        blank = blank_alert(now, pend)
        for d in blank:
            pend["days"][d]["alerted"] = True      # one alert a day, not one for every overnight run
            print(f"{d} is still blank: {pend['days'][d].get('why')}", file=sys.stderr)
        if blank:
            text = json.dumps(pend, separators=(",", ":"))
            (DATA / "pending.json").write_text(text, encoding="utf-8")
            (DATA / "pending.js").write_text(
                f'window.MT_DATA=window.MT_DATA||{{}};window.MT_DATA["pending"]={text};\n', encoding="utf-8")
        print(f"alert={int(bool(blank))}")
        sys.exit()
    target = target_session(now)
    go, why = scan_needed(target, _read("latest.json"), _read("pending.json"), missed_days(target, saved_dates()),
                          _read("recheck.json"))
    print(f"{now:%a %Y-%m-%d %H:%M} ET: {why}. {'Scanning.' if go else 'Nothing to do.'}", file=sys.stderr)
    print(f"go={int(go)}")
