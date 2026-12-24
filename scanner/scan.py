#!/usr/bin/env python3
"""
Swing Scout (formerly MT Setup Scanner)
================
Nightly scan of liquid US stocks. Each scan becomes a column
on the page, and every stock is tagged with every other scan it passes.

Scans (columns + badges)
  Each trader's scans follow his own spec (specs/*.md in the Swing Scout Claude project):
  Qullamaggie, Kell, Stockbee, Weinstein, Minervini and O'Neil were aligned on 2026-12-15.

  KQ   Qullamaggie flag: top-7% momentum, 5%+ ADR, 30%+ run, tight base surfing a rising 10/20/50
  MM   Minervini Trend Template (1-5 months of a rising 200-day); his universe is 100k+ shares, no cap floor
  VCP  Minervini VCP: 2-6 shrinking contractions, last 10% or less, quiet volume, breakout on above-average volume
  PP   Minervini Power Play: 100%+ in under 8 weeks, then a 10-30 day flag no deeper than 20% (25% under $20)
  ON   O'Neil (CAN SLIM style): near highs, RS 80+, EPS growth 25%+, sales growth 25%+
  CWH  O'Neil Cup with Handle (RS 80+, within 15% of the high); FB  O'Neil Flat Base (same gates)
  PEG  Power Earnings Gap: 10%+ gap on 3x volume that is still holding (Momentum lists; not an O'Neil rule)
  SB4  Stockbee momentum burst: A-quality 4% or $0.90 breakout out of an orderly base
  SBA  Stockbee anticipation: quiet day inside an orderly base in a momentum stock
  SBW  Stockbee 20% weekly study list: up 20%+ (or $20+) over 5 days
  SB9  Stockbee 9M breakout: a 4% / $ breakout on 9M+ shares, 1st or 2nd time
  97C  97 Club: top 3% of the universe on day, week and month returns
  TML  Liquid growth: $100M+/day traded, sales growth 25%+, RS 70+
  52W  New 52-week high within the last 5 sessions
  HV   Highest volume in 1, 3 or 5 years (HV1 / HV3 / HV5)
  W2B  Weinstein Stage 2 breakout out of a Stage 1 base, above the 30-week MA (spec: specs/weinstein.md, v1 draft)
  W4B  Weinstein Stage 4 breakdown out of a Stage 3 top, below the 30-week MA (short); also his failing rally
       short (type "rally", label S4FR): a rally back to the 50- or 200-day after the break that fails

Extra tags: Weinstein stage (1, 2A, 2B, 2C, 3, 4), ER-n (earnings in n days),
sector ETF with its daily change, RS rank (square) and Setup score (circle).

Data: Nasdaq Trader symbol lists + Yahoo Finance via yfinance. No API keys.

Usage:
  python scanner/scan.py               full scan
  python scanner/scan.py --limit 300   quick test on the first 300 symbols
  python scanner/scan.py --demo        write synthetic demo data (no network)
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import logging
import os
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from zoneinfo import ZoneInfo
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

# --------------------------------------------------------------------------
# Settings. Tweak these to loosen or tighten the scans.
# --------------------------------------------------------------------------
CFG = {
    # Universe. These "core" floors apply to every scan EXCEPT the traders whose specs give their own
    # (Qullamaggie, Stockbee; see specs/*.md in the Swing Scout project). Kell adds stricter floors on top.
    # PRICE FLOORS (Jeff, 2026-12-15): $10 minimum for every scan; a trader's own higher minimum is kept,
    # but no floor goes above $20 (pullbacks push good leaders under $50).
    "min_price": 10.0,
    # ---- Too quiet to trade: every scan, ETFs included (Jeff, 2026-12-17). Mostly agreed buyouts, pinned at the offer ----
    "quiet_adr": 1.0,             # JEFF: normal ADR (average daily high - low, as % of the close) under 1% is left out
    "quiet_days": 5,              # JEFF: measured over the last 5 days...
    "quiet_backup": (10, 20),     # ...with 10 and 20 days as a backup
    "quiet_wake": 0.03,           # OURS: kept on a day it moves 3%+ (ADR doesn't count gaps); backup skipped for 5 days after one
    "min_dollar_vol": 10e6,       # 20-day average dollar volume
    "min_mcap": 1e9,              # market cap floor (applied after the profile lookup)
    "min_bars": 130,
    "min_bars_loose": 91,         # Qullamaggie / Stockbee rows: enough for TI65 + its 25-day youth check
    "history_days": 480,          # ~330 bars: Minervini's 5-month Trend Template needs 200 + 105
    "per_scan_max": 60,           # max stocks per column
    "history_keep_days": 366,     # past scans kept in data/history: one year, counted back from the newest

    # ---- Qullamaggie (spec: qullamaggie.md). Uses his own 10 EMA (Jeff, 2026-12-14). ----
    # Universe: no market cap floor, $10M/day (his rules); $10 price floor is JEFF OVERRIDE (2026-12-15)
    "qm_min_price": 10.0, "qm_min_dollar_vol": 10e6,
    # KQ breakout
    "kq_min_adr": 5.0,            # JEFF OVERRIDE (QADR 5%+); KK tells small accounts 5-6%
    "kq_min_mom_pct": 93,         # SOURCED (2020 Swing Trading School rank 93; Jeff picked 93)
    "kq_mom_windows": (22, 67, 126),  # SOURCED: gain from the lowest low of the last 22 / 67 / 126 days
    "kq_min_move": 0.30, "kq_move_lookback": 63,   # SOURCED 30%+ in the past 1-3 months (window anchored to today)
    "kq_base_min": 5,             # APPROX: he says 2 weeks-2 months, but trades short flags on hot names
    "kq_short_flag": 10,          # bases shorter than this get a "short flag" tag
    "kq_base_max": 42,            # SOURCED: 2 months
    "kq_max_depth": 0.25, "kq_max_retrace": 0.5,  # APPROX: "maybe it retraces a third of its move"
    "kq_max_from_pivot": 0.10, "kq_pivot_adr": 1.5,  # setup = within 1.5 ADR (and 10%) below the base high
    "kq_surf_adr": 0.5,           # APPROX: a bar in the last 5 came within half an ADR of a rising MA
    "kq_slope_adr": 0.5,          # APPROX: 20 EMA rose 0.5+ ADR over the last 10 days ("45 degrees"; 1.0 dropped clean flags in testing)
    "kq_tight_adr": 2.0, "kq_tight_atr": 1.0,  # APPROX: last 5 bars span <= 2 ADR and ATR5/ATR20 <= 1
    "kq_er_days": 3,              # SOURCED: never buy within 3 days of earnings

    # ---- Minervini (spec: specs/minervini.md v1.0). His own 50/150/200-day SMAs (Jeff, 2026-12-15). ----
    # Universe: $12+ (his floor), 100k+ shares a day, no $ volume or market cap floor (Jeff, 2026-12-15)
    "mv_min_shares": 100_000,     # SOURCED he trades 50k-300k share names; 100k chosen by Jeff
    "mm_above_low": 0.25,         # SOURCED 2017 book (2013 said 30%)
    "mm_from_high": 0.25, "mm_min_rs": 70, "mm_rs_tag": 90,
    "mm_bo_vol": 1.0,             # SOURCED breakout volume above the 50-day average...
    "mm_bo_strong": 1.5,          # ...tagged "strong" at 1.5x+ ("some use" +50%)
    "mm_max_ext": 0.05,           # SOURCED usually no more than 5% past the pivot
    "bo_keep_days": 3,            # OURS keep a breakout listed 3 more sessions while it holds the pivot

    # ---- O'Neil (spec: specs/oneil.md v1.0). His 10-week line = 50-day SMA (Jeff, 2026-12-15). ----
    # Universe: $15 Nasdaq / $20 NYSE, $10M/day and $1B cap kept (Jeff, 2026-12-15)
    "on_from_high": 0.15, "on_min_rs": 80, "on_eps_growth": 0.25, "on_sales_growth": 0.25,
    "on_rs_tag": 87,              # SOURCED the average big winner had RS 87
    "on_low_base": 5.0,           # EPS growth over 500% = tiny year-ago profit ("low base" tag)
    "on_market_off": ("Correction", "Rally attempt", "Correction likely"),   # SOURCED don't buy breakouts in a correction: CWH/FB flagged in these QQQ states
    "on_nyse_price": 20,          # SOURCED $15 Nasdaq / $20 NYSE

    # TML (liquid growth)
    "tml_dollar_vol": 100e6, "tml_sales_growth": 0.25, "tml_min_rs": 70,

    # ---- Stan Weinstein (spec: specs/weinstein.md v1.0). His own simple 50/150/200-day averages (Jeff, 2026-12-15).
    # Universe: $10+, $10M+/day, no market cap floor, ADR shown but not filtered (Jeff, 2026-12-15).
    # Darvas (DB) was retired 2026-12-15.
    "w_base_windows": (40, 60, 90, 120, 180),  # APPROX he gives no minimum; the longest window that passes is used
    "w_base_max_depth": 0.35,     # OURS (his own 8-to-12 example is 33% deep)
    "w_ma_flat": 0.06,            # APPROX 30-week MA moved less than 6% across the base
    "w_near_ma": 0.10,            # APPROX most closes in the base within 10% of the MA...
    "w_near_ma_share": 0.6,
    "w_min_crosses": 2,           # APPROX ...and closes cross the 150-day at least twice ("whip back and forth")
    "w_recent": 5,                # OURS breakout/breakdown within the last 5 sessions
    "w_setup_gap": 0.03,          # OURS outlined: within 3% of the breakout/breakdown level
    "w_failed_days": 10,          # OURS a setup that closed over an earlier base top in the last 10 days is tagged (2026-12-19 backtest)
    "w_repeat_days": 40,          # OURS a breakout/breakdown within 40 days of an earlier one is labeled a repeat (2026-12-19 backtest)
    "w_group_min": 3,             # OURS a group needs 3+ stocks with a stage to be judged (else its sector is used)
    "w_group_healthy": 50,
    # Failing rally short (spec §3.5, APPROX): broke support within 60 days, then a rally back to the 50- or 200-day fails
    "w_fr_lookback": 60,          # APPROX the support break happened in the last 60 days
    "w_fr_near": 0.01,            # APPROX the rally's high came within 1% of the average (from below)
    "w_fr_days": 3,               # APPROX the failure (close back below, lower half of the range) in the last 3 days
    "w_fr_stretch": 0.05,         # OURS a real rally: some close in the 20 days before it was 5%+ below the average
    "w_fr_under": 20,             # OURS no close above that average in the 20 days before (not chopping around it)
    "w_fr_fresh": 10,             # OURS first test of the average in 10 days (one signal per rally)        # OURS group health = % of its stocks in Stage 1 or 2. Longs need 50+, shorts under 50

    # PEG
    "peg_lookback": 15, "peg_min_gap": 0.10, "peg_vol_mult": 3.0, "peg_min_close_pos": 0.5,

    # ---- Stockbee (spec: specs/stockbee.md). His own universe: no cap / $ volume / ADR floor, ETFs included. ----
    "sb4_min_gain": 0.04, "sb4_min_vol": 100_000,   # SOURCED c/c1 >= 1.04, v > v1, v > 100k
    "sb_dollar_bo": 0.90,         # SOURCED $ breakout: close - open >= $0.90 on 100k+ shares
    "sb_close_pos_max": 0.20,     # APPROX "close near high": in the top 20% of the day's range
    "sb_prior_max": 0.02,         # SOURCED day before: negative or under 2%
    "sb_base_min": 5, "sb_base_max": 40, "sb_base_max_depth": 0.20,  # SOURCED 5-40 day orderly base; APPROX 20% deep
    "sb_leg_bars": 20,            # APPROX "linear first leg": no 4% breakdowns in the 20 bars before the base
    "sb_ti_min": 1.05,            # SOURCED TI65 = avg7 / avg65 >= 1.05
    "sb_max_breakout_n": 3,       # SOURCED 1st to 3rd breakout (separate bursts, 3+ days apart) since the trend started
    "sb_late_gain": 0.10,         # SOURCED up 10%+ is hard to enter (flag only)
    "sb_er_skip_days": 1, "sb_er_flag_days": 7,  # skip earnings tomorrow; flag within ~5 trading days (7 calendar)
    "sb_min_vol3": 100_000,       # SOURCED minv3.1: 100k+ shares on each of the last 3 days (not today)
    "sbw_min_gain": 0.20, "sbw_min_price": 10, "sbw_dollar": 20,   # SOURCED c/c5 >= 1.2, c >= 5; or c - c5 >= $20
    "sb9_min_vol": 9_000_000, "sb9_strong_vol": 49_000_000,       # SOURCED 9M+, even better 49M+
    "sb9_lookback": 63, "sb9_max_prior": 1,   # APPROX "first or second time"
    "sb_min_price": 10.0,         # JEFF OVERRIDE (2026-12-15): $10 floor on every Stockbee scan (he has none)
    "sba_max_chg": 0.01,          # SOURCED Anticipation: quiet day, -1% to +1%
    # Stockbee shorts (SBS, specs/stockbee.md §3H, §3F, §3D): his bearish scans, with his long setup rules mirrored
    "sbs_min_vol": 1_000_000,     # SOURCED for shorts: breakdown-day volume above ~1M (T9 37:15)
    "sbs_ti_max": 0.95,           # SOURCED bearish TI65 <= 0.95; he also says TI 1.05 stocks breaking from the top make good shorts
    "sbs_gap_vol": 5_000_000, "sbs_gap_strong": 9_000_000,   # SOURCED gap down on 5M+ (9M+) volume after a long rally
    "sbs_dollar_min_drop": 0.02,  # OURS: a $ breakdown must also be down 2%+ (90c is noise on a $300+ stock)
    "sbs_gap_vol_mult": 2.0,      # OURS: the gap-down volume is at least 2x the 50-day average (a real event)
    "sbs_ant_near": 0.03,         # OURS: bearish anticipation sits within 3% above the base low
    "sbs_rally_mdt": 1.19,        # APPROX "months to years of rally": yesterday's close 19%+ over the 126-day average (his MDT)

    # ---- Oliver Kell (spec: oliver-kell.md). His own MAs: 10/20 EMA, 50/200 SMA (Jeff, 2026-12-14). ----
    # Volume = relative to the prior 20 days.
    "kell_min_price": 20,         # buy setups / warnings: SOURCED "very rarely under $20" ("ideally" $50); Jeff caps floors at $20
    "kell_min_dvol": 50e6,        # ours: $50M+ average daily dollar volume
    "kell_min_avg_shares": 1e6,   # SOURCED (book): usually 1M+ shares a day
    "kell_min_rs": 85,            # ours: buy setups only (not Bull Snort)
    "kell_snort_min_price": 20,   # SOURCED: his Bull Snort scan uses price > $20...
    "kell_snort_min_shares": 5e5, # ...and average volume > 500k shares, no RS or trend filter
    "kell_rv_min": 2.0,           # SOURCED Bull Snort minimum RV (also the Exhaustion Extension volume)
    "kell_wp_rv": 1.5,            # ours: Wedge Pop volume. Kell gives no number; backtest 2026-12-18 beat 2.0
    "kell_wb_rv": 1.5,            # ours: weekly-base breakout volume, same backtest (kell backtest results.md)
    "kell_rv_strong": 3.0,        # SOURCED "3x preferred"
    "kell_re_stretch_adr": 2.5,   # ours: close at the low was 2.5+ ADRs below the 10 EMA
    "kell_re_support_adr": 1.0,   # low within 1 ADR of the 200-day, 10/20-week EMA or a prior weekly pivot low
    "kell_re_rv": 1.5,            # heavy volume on the low bar or the reversal bar
    "kell_wp_below_bars": 6,      # ours: at least 6 of the prior 10 closes were below the 20 EMA
    "kell_wp_ema_gap_adr": 0.5,   # 10 and 20 EMA within half an ADR of each other (flattening, converging)
    "kell_ec_max_bars_since_wp": 25,  # EMA Crossback = first pullback within 25 bars of a Wedge Pop
    "kell_ec_max_drop_adr": 1.5,  # ours: orderly pullback (5-day drop no more than 1.5 ADRs)
    "kell_bb_base_bars": 25,      # ours: longest daily base (longer = weekly base)
    "kell_bb_min_bars": 5,        # SOURCED "typically five to eight days into the 10 day"
    "kell_bb_max_depth": 0.15,    # ours
    "kell_bb_rv": 1.5,            # ours
    "kell_bb_ema_support_adr": 0.5,   # base low held within half an ADR of the 20 EMA
    "kell_wb_min_bars": 25,       # SOURCED weekly base: 5+ weeks
    "kell_wb_max_bars": 130,      # ours: look back about 6 months for the base high
    "kell_wb_max_depth": 0.35,    # ours
    "kell_ext_adr": 3.0,          # ours: Extended = close 3+ ADRs above the 10 EMA
    "kell_exh_adr": 4.5,          # ours: Exhaustion Extension = 4.5+ ADRs, after a big run, on volume or a gap
    "kell_extreme_200": 1.40,     # SOURCED: ~140% above the 200-day is a level to be aware of
    "kell_wd_ext_lookback": 20,   # Wedge Drop needs an extension in the last 20 bars, else it's a "20 EMA loss"
    # Kell short setups (KSHORT): his down cycle (Wedge Drop > EMA Crossback > Base n' Break) mirrored from the
    # long rules in oliver-kell.md §3.4-3.5. The spec names the down cycle but gives no math: APPROXIMATIONS.
    "kell_wd_days": 3,            # a Wedge Drop stays listed 3 sessions while still below the 20 EMA
    "kell_ecd_max_bars_since_wd": 25,  # downside EMA Crossback = first rally into the EMAs within 25 bars of a Wedge Drop
    "kell_ecd_max_rise_adr": 1.5, # orderly rally: 5-day gain no more than 1.5 ADRs
    "kell_ecd_fresh": 7,          # OURS: no touch of the 10/20 EMA in the 7 bars before the rally (one signal per rally)
    "kell_bbd_rv": 1.5,           # downside Base n' Break volume (mirror of kell_bb_rv)
    "kell_focus_n": 12,           # Kell Focus list size
    "kell_focus_er_days": 5,      # earnings this close pushes a stock down the Focus list
    "kell_focus_min_score": 60,   # Kell Focus: setup score must be 60+ too
    "kell_mkt_add": 0.02, "kell_mkt_euphoria": 0.04, "kell_mkt_chop50": 0.06,  # SOURCED QQQ vs 10-day / 50-day
    # Minimum price per trader's lists (core scans). Sources: O'Neil buys $15+ Nasdaq / $20+ NYSE stocks;
    # Minervini never buys under $12. Kell, Qullamaggie and Stockbee have their own floors above / below.
    # O'Neil's $20 floor for NYSE stocks is applied in cap_per_scan (on_nyse_price).
    "min_price_by_scan": {"MM": 12, "VCP": 12, "PP": 12, "ON": 15, "CWH": 15, "FB": 15, "PEG": 15},

    # Qullamaggie: Episodic Pivot + Parabolic Short
    "ep_lookback": 5, "ep_min_gap": 0.10,
    "ep_vol_mult": 3.0,           # APPROX proxy for "a day's volume in the first 15-20 minutes" (Stockbee's 3x/50-day form)
    "ep_neglect_3m": 0.30, "ep_neglect_6m": 0.50,  # flag only: best if it hasn't rallied in the past 3-6 months
    "ep_repeat_bars": 126,        # flag a second EP within 6 months (higher failure rate)
    "ep_growth_tag": 0.50,        # tag "growth" when EPS or sales growth >= 50%
    "ep_max_stop_adr": 1.5,       # SOURCED stop <= 1-1.5 ADR; flag when the gap-day low is further away
    "ps_min_run": 0.50,           # SOURCED large caps: 50%+ in days or weeks (off the 20-day low)
    "ps_small_run": 3.00,         # SOURCED small caps: 300%+
    "ps_small_cap": 2e9,          # ours: under $2B market cap counts as a small cap
    "ps_min_ext": 0.20,           # APPROX: peak 20%+ above the 10 EMA
    "ps_min_up_days": 3,          # SOURCED 3+ consecutive higher closes
    "qm_mkt_fast": 10, "qm_mkt_slow": 20, "qm_mkt_slope": 5,  # SOURCED Nasdaq 10 vs 20-day, with slope

    # Minervini: VCP + Power Play
    "vcp_min_bars": 15,           # SOURCED 3 weeks
    "vcp_max_bars": 225,          # APPROX 45 weeks (his cups run 3-45 weeks; was 65 DAYS by mistake)
    "vcp_min_depth": 0.10,        # SOURCED most bases are 10%+ deep
    "vcp_first_max": 0.40,        # SOURCED most 10-35%, some to 40%
    "vcp_last_max": 0.10,         # APPROX last contraction 10% or less
    "vcp_quiet": 0.5,             # APPROX "one or two extremely quiet days": a day at half the 50-day volume or less
    "vcp_many": 4,                # OURS tag a VCP with 4+ contractions; they did worse in three backtests (2026-12-19)
    "vcp_mkt_mult": 3.0,          # SOURCED flag a base deeper than 2.5-3x the market's decline
    "pp_min_move": 1.0, "pp_move_bars": 40,   # SOURCED 100%+ in under 8 weeks
    "pp_min_flag": 10,            # SOURCED flags as short as 10-12 days; shorter ones show as "forming"
    "pp_max_flag": 30,            # SOURCED 3-6 weeks
    "pp_max_depth": 0.20, "pp_max_depth_low": 0.25, "pp_low_price": 20,   # SOURCED 20%; 25% for lower-priced stocks
    "pp_tight": 0.10,             # SOURCED flag 10% or less, or a VCP inside it
    "pp_run_vol": 1.5,            # APPROX "huge" volume on the run: 1.5x the 50 days before it
    "pp_late": 0.50,              # APPROX flag "late" if up 50%+ in the 126 bars before the run

    # O'Neil: Cup with Handle, Flat Base, Follow-Through Day
    "cwh_min_depth": 0.12,
    "cwh_max_depth": 0.33,        # SOURCED 12-33%...
    "cwh_deep_max": 0.50,         # ...up to 2.5x the market's decline, never over 50%
    "cwh_prior_adv": 0.30,        # SOURCED 30%+ uptrend first
    "cwh_handle_max": 0.15, "cwh_handle_loose": 0.12,   # SOURCED 8-12%; 12-15% tagged "loose"
    "cwh_handle_max_bars": 40,    # APPROX his Apple 2004 handle took 35 bars
    "cwh_right_min": 0.85,        # APPROX handle high 85-105% of the left lip
    "fb_min_bars": 25, "fb_max_range": 0.15, "fb_prior_adv": 0.20,
    "oneil_bo_vol": 1.4,          # breakout volume 40%+ above the 50-day average
    "oneil_big_vol": 3.0,         # tag 3x+ (his leaders often do 200%+)
    "oneil_ext": 0.05,            # SOURCED 5-10% past the buy point is late: tag "extended" past 5%...
    "oneil_max_ext": 0.10,        # ...and stop listing a held breakout past 10%
    "ftd_correction": 0.08,       # index must fall 8%+ for a rally attempt to count
    "ftd_min_gain": 0.0125,       # follow-through day: up 1.25%+ on higher volume, day 4 or later (IBD; Jeff 2026-12-15)
    "ftd_strong": 0.017,          # SOURCED O'Neil's 2005 number, tagged "strong"
    "ftd_minervini": 0.01,        # SOURCED Minervini tests 1% best (shown beside it)
    "dist_min_drop": 0.002,       # distribution day: down 0.2%+ on higher volume
    "dist_expire_gain": 0.06,     # SOURCED (IBD) a distribution day drops off once the index trades 6% above its close
    "dist_pressure": 5, "dist_correction": 6,   # SOURCED 5-6 in 4-5 weeks

    # Relative strength
    "rsup_min_gain": 15,          # Rising RS: RS rank up 15+ points in 4 weeks...
    "rsup_min_rs": 70,            # ...and now at least 70
    "rsnh_lead_gap": 0.03,        # RS line at a new high while price is 3%+ below its own high = "leading"
    "dds_market_drop": 0.005,     # a market down day = SPY down 0.5%+
    "dds_min_days": 3,            # need at least 3 market down days in the last 25 sessions
    "dds_max_capture": 25,        # stock captured 25% or less of SPY's drop on those days (negative = it rose)

    # Others
    "c97_pct": 97,                # top 3% on BOTH 1-week and 1-month return
    "profile_budget": 800,        # max extra company profiles fetched per run (fills the group data over a few nights)
    "profile_max_age_days": 45,   # refresh cached sector/industry/shares after this many days
    "leader_min_rs": 80,          # Groups tab: stocks listed as leaders need RS 80+ and Stage 2
    "group_min_size": 2,          # industries need at least this many liquid stocks to be ranked
    "w52_days": 5,
    "er_max_days": 14,

    # Freshness gate: don't scan until the data provider has today's bar
    "fresh_min_pct": 95,          # share of probe stocks that must have today's bar
    "fresh_retry_min": 20,        # minutes between checks while waiting
}

# Liquid names checked before the full download to see whether today's bars are in yet
FRESH_PROBE = ("SPY QQQ IWM DIA AAPL MSFT NVDA AMZN META GOOGL TSLA AVGO JPM XOM LLY UNH V MA HD COST "
               "PANW MU AMD NFLX CRM ORCL ADBE QCOM TXN INTC BAC WFC CVX KO PEP WMT DIS NKE PLTR SHOP").split()

SCANS = [
    ("RSNH", "RS Line New High"), ("RSUP", "Rising RS"), ("DDS", "Strong on Down Days"),
    ("EP", "Episodic Pivot"), ("PSHORT", "Parabolic Short"),
    ("VCP", "VCP"), ("PP", "Power Play"),
    ("CWH", "Cup with Handle"), ("FB", "Flat Base"),
    ("KFOCUS", "Kell Focus 12"), ("KELL", "Kell Buy Setups"), ("KRE", "Kell Reversal Extension"), ("KWARN", "Kell Warnings"), ("KSHORT", "Kell Short Setups"), ("SBS", "SB Breakdowns"),
    ("SNORT", "Bull Snort"),
    ("KQ", "Qullamaggie"), ("MM", "Minervini Trend Template"), ("ON", "O'Neil"),
    ("W2B", "Stage 2 Breakout"), ("W4B", "Stage 4 Breakdown"), ("PEG", "Power Earnings Gap"), ("SB4", "SB Momentum Burst"),
    ("SBA", "SB Anticipation"), ("SBW", "SB 20% Weekly (study)"), ("SB9", "SB 9M Breakouts"), ("97C", "97 Club"),
    ("TML", "Liquid Growth"), ("52W", "52-Week Highs"), ("HV", "Highest Volume"),
]

SECTOR_ETF = {
    "Technology": "XLK", "Healthcare": "XLV", "Financial Services": "XLF",
    "Consumer Cyclical": "XLY", "Consumer Defensive": "XLP", "Industrials": "XLI",
    "Energy": "XLE", "Utilities": "XLU", "Real Estate": "XLRE",
    "Basic Materials": "XLB", "Communication Services": "XLC",
}

INDEX_ETF = {"S&P 500": "SPY", "Nasdaq 100": "QQQ", "Russell 2000": "IWM", "Dow 30": "DIA"}
ALL_ETFS = list(SECTOR_ETF.values()) + list(INDEX_ETF.values())

BAD_NAME = re.compile(
    r"warrant|\bright(s)?\b|\bunits?\b|preferred|\bnotes?\b|debenture|\d+(\.\d+)?\s*%", re.I)


# --------------------------------------------------------------------------
# Data access (Yahoo / Nasdaq). Swap these out to change data providers.
# --------------------------------------------------------------------------
EXCHANGES: dict[str, str] = {}   # ticker -> TradingView exchange prefix, filled by load_universe
ETF_SET: set[str] = set()        # tickers that are ETFs (Stockbee scans only; see specs/stockbee.md)
SHORT_CODES = {"PSHORT", "W4B", "KSHORT", "SBS"}     # short setups: tables keep (and sort) the weakest first
QM_CODES = {"KQ", "EP", "PSHORT"}            # Qullamaggie: no market cap floor
SB_CODES = {"SB4", "SBA", "SBW", "SB9", "SBS"}      # Stockbee: no market cap floor, ETFs allowed
MV_CODES = {"MM", "VCP", "PP"}                # Minervini: no market cap floor (Jeff, 2026-12-15)
ON_CODES = {"ON", "CWH", "FB"}                # O'Neil
NO_MCAP_CODES = QM_CODES | SB_CODES | MV_CODES | {"W2B", "W4B"}   # Weinstein: no cap floor (Jeff, 2026-12-15)
TV_EXCH = {"N": "NYSE", "A": "AMEX", "P": "AMEX", "Z": "CBOE", "V": "NYSE"}


def load_universe() -> dict[str, str]:
    import requests

    sources = [
        ("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt", "Symbol"),
        ("https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt", "ACT Symbol"),
    ]
    names: dict[str, str] = {}
    for url, col in sources:
        txt = requests.get(url, timeout=30, headers={"User-Agent": "mt-setup-scanner"}).text
        df = pd.read_csv(io.StringIO(txt), sep="|", dtype=str)
        df = df[df[col].notna() & ~df[col].str.startswith("File Creation")]
        if "Test Issue" in df:
            df = df[df["Test Issue"] == "N"]
        etf = dict(zip(df[col], df["ETF"] == "Y")) if "ETF" in df else {}
        exch = dict(zip(df[col], df["Exchange"])) if "Exchange" in df else {}
        for sym, name in zip(df[col], df["Security Name"].fillna("")):
            if any(ch in sym for ch in "$^~ =") or (BAD_NAME.search(name) and not etf.get(sym)):
                continue
            key = sym.replace(".", "-")
            if etf.get(sym):
                ETF_SET.add(key)
            names[key] = name.split(" - ")[0].strip()
            EXCHANGES[key] = "NASDAQ" if col == "Symbol" else TV_EXCH.get(exch.get(sym, ""), "NYSE")
    return names


def download_bars(tickers: list[str], start: str, chunk: int = 200) -> dict[str, pd.DataFrame]:
    import yfinance as yf

    out: dict[str, pd.DataFrame] = {}
    for k in range(0, len(tickers), chunk):
        batch = tickers[k : k + chunk]
        df = None
        for attempt in range(3):
            try:
                df = yf.download(batch, start=start, interval="1d", auto_adjust=False,  # split-adjusted only, like Schwab and most charts
                                 actions=False, group_by="ticker", threads=True, progress=False)
                break
            except Exception as e:
                print(f"  batch {k}: attempt {attempt + 1} failed: {e}", file=sys.stderr)
                time.sleep(5 * (attempt + 1))
        if df is None or df.empty:
            continue
        for t in batch:
            try:
                sub = df[t] if isinstance(df.columns, pd.MultiIndex) else df
            except KeyError:
                continue
            sub = sub[["Open", "High", "Low", "Close", "Volume"]].dropna()
            sub = sub[(sub["High"] > 0) & (sub["Low"] > 0)]
            if len(sub):
                out[t] = sub
        if len(tickers) > chunk:
            print(f"  downloaded {min(k + chunk, len(tickers))}/{len(tickers)}")
        time.sleep(1)
    return out


def _reset_yahoo_token() -> None:
    """When Yahoo answers "Too Many Requests", yfinance keeps that text as its access token and every later
    lookup fails with "Invalid Crumb". Forget it so the next call asks for a new one."""
    try:
        from yfinance.data import YfData
        y = YfData()
        y._crumb = y._cookie = None
        y._session.cookies.clear()
    except Exception as e:
        print(f"  couldn't reset the Yahoo token: {e}", file=sys.stderr)


# How long to keep asking Yahoo for company data. Pauses get longer while it stays blocked and start over (at the
# second step) once a try gets something. All pauses in a run share one budget, so the scan always finishes.
INFO_PAUSES = [60, 180, 300, 300, 300, 420]   # seconds
INFO_BUDGET = 2400            # 40 minutes of pauses at most, for the whole run
INFO_EMPTY_TRIES = 3          # when 10% or fewer are left: quit after this many tries in a row that get nothing
INFO_ABORT = 15               # this many refusals in a row = blocked, so stop asking for the rest of the list
NOT_ASKED = "not asked"
_info_paused = 0              # seconds of the budget used so far


def has_info(i: dict | None) -> bool:
    return bool(i and (i.get("marketCap") or i.get("sector")))


def _why_failed(text: str) -> str:
    """Group a Yahoo error: 'blocked' (worth a pause and another try), 'no data' (Yahoo has nothing), or 'error'."""
    low = text.lower()
    if re.search(r"too many requests|rate.?limit|unauthorized|invalid crumb|\b(401|403|429|999)\b", low):
        return "blocked"
    if re.search(r"\b404\b|not found|no fundamentals", low):
        return "no data"
    return "error"


class _YahooNotes(logging.Filter):
    """yfinance often logs a refusal and hands back an empty answer instead of raising. While a lookup is running on
    this thread, collect those messages so the reason is known (and the log isn't flooded with one line per stock)."""
    local = threading.local()

    def filter(self, record):
        notes = getattr(self.local, "notes", None)
        if notes is None:
            return True
        notes.append(record.getMessage())
        return False


def fetch_info(tickers: list[str], background: bool = False, report: dict | None = None) -> dict[str, dict]:
    """Company lookups. Stocks Yahoo refused are asked for again after a pause, down to the last one, until:
      - every stock has an answer (Yahoo having no data for a stock counts as an answer),
      - Yahoo is answering but turned the same leftover stocks down twice in a row,
      - 10% or fewer are left and 3 tries in a row got nothing, or
      - the run's 40 minutes of pauses are used up.
    `background` lookups (profiles for stocks not on tonight's lists) only wait when more than 10% failed."""
    global _info_paused
    few = max(10, 0.10 * len(tickers))
    out, why, _ = _fetch_info_once(tickers)
    _log_info_why("first try", why)
    step = empty = refused = tries = 0
    while True:
        todo = [t for t in tickers if why.get(t, ("",))[0] in ("blocked", "error")]
        none = [t for t in tickers if why.get(t, ("",))[0] == "no data"]
        if len(none) > few:                  # far too many "no data" answers to be true: treat it as a problem
            todo += none
        blocked = any(why[t][0] == "blocked" for t in todo)
        if not todo:
            quit_why = "done"
        elif background and len(todo) <= few:
            quit_why = "left for the next scan"
        elif refused >= 2:
            quit_why = "Yahoo is answering but keeps refusing these"
        elif empty >= INFO_EMPTY_TRIES and (len(todo) <= few or not blocked):
            quit_why = f"{empty} tries in a row got nothing"
        elif _info_paused + INFO_PAUSES[min(step, len(INFO_PAUSES) - 1)] > INFO_BUDGET:
            quit_why = f"the {INFO_BUDGET // 60} minutes allowed for waiting are used up"
        else:
            quit_why = ""
        if quit_why:
            break
        pause = INFO_PAUSES[min(step, len(INFO_PAUSES) - 1)]
        tries += 1
        print(f"  {len(todo)} of {len(tickers)} still missing; retry {tries} in {pause}s", flush=True)
        time.sleep(pause)
        _info_paused += pause
        _reset_yahoo_token()
        # Knock first: a stock that worked earlier (or the first 3 missing) shows whether Yahoo is letting us in
        good = next((t for t in tickers if t not in why), None)
        knock = [good] if good else todo[:3]
        _, kwhy, _ = _fetch_info_once(knock, workers=1)
        if all(kwhy.get(t, ("",))[0] in ("blocked", "error") for t in knock):
            print("  still blocked", flush=True)
            empty, step = empty + 1, step + 1
            continue
        got, gwhy, aborted = _fetch_info_once(todo, workers=4)
        gained = sum(t not in gwhy or (gwhy[t][0] == "no data" and why[t][0] != "no data") for t in todo)
        for t in todo:
            if has_info(got.get(t)) or not has_info(out.get(t)):
                out[t] = got.get(t) or out.get(t) or {}
            if t in gwhy:
                why[t] = gwhy[t]
            else:
                why.pop(t, None)
        _log_info_why(f"retry {tries}, got {gained}", gwhy)
        if gained:
            empty, refused, step = 0, 0, 1
        else:
            empty, step, refused = empty + 1, step + 1, (refused if aborted else refused + 1)
    left = {k: [t for t in tickers if why.get(t, ("",))[0] == k] for k in ("blocked", "error", "no data")}
    print(f"  company data for {sum(has_info(out.get(t)) for t in tickers)} of {len(tickers)} after "
          f"{tries} retr{'y' if tries == 1 else 'ies'}" + ("" if quit_why == "done" else f"; stopped: {quit_why}"), flush=True)
    for k, ts in left.items():
        if ts:
            print(f"    {k}: {len(ts)} ({' '.join(ts[:40])}{' ...' if len(ts) > 40 else ''})", flush=True)
    if report is not None:
        report.update({"tries": tries, "stopped": quit_why, "blocked": len(left["blocked"]),
                       "error": len(left["error"]), "noData": len(left["no data"]),
                       "missing": (left["blocked"] + left["error"])[:200], "_left": left["blocked"] + left["error"]})
    return out


def _log_info_why(label: str, why: dict[str, tuple[str, str]]) -> None:
    """One line per reason, with a sample of what Yahoo said."""
    for kind in ("blocked", "error", "no data"):
        hits = [m for k, m in why.values() if k == kind]
        if hits:
            said = [m for m in hits if m != NOT_ASKED]
            skipped = len(hits) - len(said)
            print(f"  {label}: {len(hits)} {kind}" + (f", {skipped} of them not asked once Yahoo was refusing" if skipped else "")
                  + (f". Yahoo mostly said: {Counter(said).most_common(1)[0][0]}" if said else ""), flush=True)


def _fetch_info_once(tickers: list[str], workers: int = 8) -> tuple[dict[str, dict], dict[str, tuple[str, str]], bool]:
    """Profile + fundamentals + next earnings date, one lookup per ticker. Returns (answers, why, aborted): `why`
    has (kind, message) for each ticker without a full answer; `aborted` = Yahoo blocked us partway through."""
    import yfinance as yf

    ylog = logging.getLogger("yfinance")
    if not any(isinstance(f, _YahooNotes) for f in ylog.filters):
        ylog.addFilter(_YahooNotes())
    why: dict[str, tuple[str, str]] = {}
    row, lock = [0], threading.Lock()

    def one(t):
        if row[0] >= INFO_ABORT:
            why[t] = ("blocked", NOT_ASKED)
            return t, {}
        got, kind, text = {}, "", ""
        for attempt in range(2):
            _YahooNotes.local.notes = notes = []
            try:
                i = yf.Ticker(t).info or {}
                ts = [i.get("earningsTimestampStart"), i.get("earningsTimestamp")]
                got = {
                    "marketCap": i.get("marketCap"), "sector": i.get("sector"),
                    "industry": i.get("industry"), "name": i.get("shortName"),
                    "epsGrowth": i.get("earningsQuarterlyGrowth"),
                    "salesGrowth": i.get("revenueGrowth"), "roe": i.get("returnOnEquity"),
                    "earningsTs": [x for x in ts if x],
                    "shares": i.get("sharesOutstanding"),
                    "shortFloat": i.get("shortPercentOfFloat"), "shortRatio": i.get("shortRatio"),
                    "floatShares": i.get("floatShares"),
                    "ipoTs": (i.get("firstTradeDateMilliseconds") or 0) / 1000 or i.get("firstTradeDateEpochUtc"),
                }
                kind, text = "", ""
            except Exception as e:
                kind, text = _why_failed(f"{type(e).__name__} {e}"), f"{type(e).__name__}: {e}"
            finally:
                _YahooNotes.local.notes = None
            if not kind and not got.get("sector"):     # no company profile: did Yahoo refuse, or have nothing?
                bad = [n for n in notes if _why_failed(n) == "blocked"]
                if bad:
                    kind, text = "blocked", bad[-1]
                elif not has_info(got):
                    kind, text = "no data", (notes[-1] if notes else "empty answer")
            if kind != "error":
                break
            time.sleep(2)
        with lock:
            row[0] = row[0] + 1 if kind == "blocked" else 0
        if kind:
            why[t] = (kind, " ".join(text.split())[:160])
        return t, got

    with ThreadPoolExecutor(workers) as ex:
        out = dict(ex.map(one, tickers))
    return out, why, row[0] >= INFO_ABORT


# --------------------------------------------------------------------------
# Schwab provider (runs on your PC; keys come from Windows Credential Manager)
# --------------------------------------------------------------------------
class RateLimiter:
    def __init__(self, per_min: float):
        import threading
        self.interval, self.lock, self.next = 60.0 / per_min, threading.Lock(), time.monotonic()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.interval
        time.sleep(max(0.0, t - now))


class SchwabLoginExpired(RuntimeError):
    pass


def _schwab_syms(t: str) -> list[str]:
    return list(dict.fromkeys([t.replace("-", "."), t.replace("-", "/")]))


def schwab_prefilter(client, tickers: list[str], cfg=CFG, limiter=None, quotes_out: dict | None = None) -> list[str]:
    """One quote call per 200 symbols to drop illiquid names before pulling bars. With `quotes_out`, also keeps
    each kept symbol's quote (today's open/high/low/close/volume and the previous close)."""
    from schwab.client import Client

    limiter = limiter or RateLimiter(110)
    fields = [Client.Quote.Fields.QUOTE, Client.Quote.Fields.FUNDAMENTAL]
    keep = []
    for k in range(0, len(tickers), 200):
        batch = tickers[k : k + 200]
        sym_map = {t.replace("-", "."): t for t in batch}
        limiter.wait()
        r = client.get_quotes(list(sym_map), fields=fields)
        if r.status_code == 401:
            raise SchwabLoginExpired("Schwab login expired")
        if r.status_code != 200:
            keep.extend(batch)                      # can't prefilter this batch; keep it
            continue
        data = r.json()
        for s, t in sym_map.items():
            q = data.get(s) or {}
            quote, fund = q.get("quote") or {}, q.get("fundamental") or {}
            px = quote.get("lastPrice") or quote.get("closePrice") or 0
            vol = fund.get("avg10DaysVolume") or quote.get("totalVolume") or 0
            # Loosest floor of any scan: $10 (a little under, for intraday moves) and 100k shares a day
            if px >= cfg["min_price"] * 0.9 and vol >= cfg["sb4_min_vol"] * 0.7:
                keep.append(t)
                if quotes_out is not None:
                    reg = q.get("regular") or {}
                    ms = reg.get("regularMarketTradeTime") or quote.get("tradeTime")
                    quotes_out[t] = {
                        "day": (dt.datetime.fromtimestamp(ms / 1000, ZoneInfo("America/New_York")).date() if ms else None),
                        "o": quote.get("openPrice"), "h": quote.get("highPrice"), "l": quote.get("lowPrice"),
                        "c": reg.get("regularMarketLastPrice") or quote.get("lastPrice"),
                        "v": quote.get("totalVolume"), "prev": quote.get("closePrice")}
    return keep


def schwab_quote_bars(client, quotes: dict, cache, day: dt.date, tickers: list[str], limiter) -> tuple[dict, list[str]]:
    """PC: build `day`'s bar from the quotes the prefilter already got, for symbols whose saved history ends on
    the session before. That skips one price-history call per symbol (Schwab allows about 120 a minute).
    First checks the quote bars against real daily bars on a sample; if they don't match, uses none of them."""
    import barcache
    from session import is_session
    prev = day - dt.timedelta(days=1)
    while not is_session(prev):
        prev -= dt.timedelta(days=1)
    today = day.toordinal()
    due = sorted((t for t in tickers if today - cache.full.get(t, 0) > barcache.FULL_EVERY_DAYS),
                 key=lambda t: cache.full.get(t, 0))[: barcache.FULL_MAX_PER_RUN]
    due = set(due)
    import daycheck
    need = {*cache.short_days(prev), *daycheck.sessions(day - dt.timedelta(days=20), prev)[-daycheck.HOLE_DAYS + 1:]}
    ok = {}
    for t in tickers:
        q = quotes.get(t)
        a = cache.bars.get(t)
        if a is not None and len(a):      # a missing day in the saved history: get the real daily bars again
            days = set(a[a[:, 5] > 0, 0].astype(int).tolist())
            if any(a[0, 0] < s and s not in days for s in need):
                continue
        if (t in due or not q or q["day"] != day or a is None or int(a[-1, 0]) != prev.toordinal()
                or not all(q[k] and q[k] > 0 for k in ("o", "h", "l", "c", "prev")) or q["v"] is None):
            continue
        if abs(q["prev"] / float(a[-1, 4]) - 1) > 0.01:   # previous close doesn't match: split or adjustment
            continue
        ok[t] = q
    if len(ok) < 50:
        return {}, tickers
    import random
    sample = [t for t in FRESH_PROBE if t in ok] + random.Random(day.toordinal()).sample(sorted(ok), min(60, len(ok)))
    sample = list(dict.fromkeys(sample))
    real = schwab_bars(client, sample, (day - dt.timedelta(days=10)).isoformat(), limiter=limiter)
    good = n = 0
    bad = []
    for t in sample:
        df = real.get(t)
        if df is None or pd.Timestamp(day) not in df.index:
            continue
        r, q = df.loc[pd.Timestamp(day)], ok[t]
        n += 1
        if (abs(q["c"] / r["Close"] - 1) < 0.001 and abs(q["h"] / r["High"] - 1) < 0.002
                and abs(q["l"] / r["Low"] - 1) < 0.002 and abs(q["o"] / r["Open"] - 1) < 0.002
                and abs(q["v"] / max(r["Volume"], 1) - 1) < 0.05):
            good += 1
        elif len(bad) < 5:
            bad.append(f"{t} quote c{q['c']} h{q['h']} l{q['l']} v{q['v']:.0f} vs bar c{r['Close']} h{r['High']} l{r['Low']} v{r['Volume']:.0f}")
    print(f"quote check: {good} of {n} sample quotes match the daily bars", flush=True)
    if n < 20 or good < 0.9 * n:
        print("  quotes don't match closely enough; downloading price history for every symbol instead", flush=True)
        for b in bad:
            print("  " + b, flush=True)
        return {}, tickers
    out = {}
    for t, q in ok.items():
        old = cache.get(t)
        if t in real and pd.Timestamp(day) in real[t].index:
            new = real[t]
        else:
            new = pd.DataFrame([[q["o"], q["h"], q["l"], q["c"], float(q["v"])]], columns=barcache.COLS,
                               index=pd.DatetimeIndex([pd.Timestamp(day)]))
        merged = pd.concat([old[old.index < new.index[0]], new])
        cache.put(t, merged, full=False, keep_from=-1, upto=today)
        out[t] = merged
    print(f"today's bar from quotes for {len(out)} symbols; price history for {len(tickers) - len(out)}", flush=True)
    return out, [t for t in tickers if t not in out]


def schwab_bars(client, tickers: list[str], start: str, per_min: int = 110, workers: int = 4,
                limiter=None) -> dict[str, pd.DataFrame]:
    limiter = limiter or RateLimiter(per_min)
    start_dt = dt.datetime.fromisoformat(start)

    def to_frame(candles):
        df = pd.DataFrame(candles)
        idx = (pd.to_datetime(df["datetime"], unit="ms", utc=True)
               .dt.tz_convert("America/New_York").dt.normalize().dt.tz_localize(None))
        out = pd.DataFrame({"Open": df["open"].values, "High": df["high"].values, "Low": df["low"].values,
                            "Close": df["close"].values, "Volume": df["volume"].values}, index=idx.values)
        out = out[~out.index.duplicated(keep="last")].sort_index()
        return out[(out["High"] > 0) & (out["Low"] > 0)]

    def one(t):
        for sym in _schwab_syms(t):
            for attempt in range(3):
                limiter.wait()
                try:
                    r = client.get_price_history_every_day(sym, start_datetime=start_dt,
                                                           need_extended_hours_data=False)
                except Exception:
                    time.sleep(2)
                    continue
                if r.status_code == 401:
                    raise SchwabLoginExpired("Schwab login expired")
                if r.status_code == 429:
                    time.sleep(10)
                    continue
                if r.status_code != 200:
                    break
                candles = r.json().get("candles") or []
                if candles:
                    return t, to_frame(candles)
                break
        return t, None

    out = {}
    with ThreadPoolExecutor(workers) as ex:
        for i, (t, df) in enumerate(ex.map(one, tickers), 1):
            if df is not None and len(df):
                out[t] = df
            if i % 250 == 0 or i == len(tickers):
                print(f"  schwab bars {i}/{len(tickers)}", flush=True)
    return out


def eps_growth_per_share(ed) -> dict | None:
    """O'Neil's C: latest quarter's earnings per share vs. the same quarter a year earlier, from Yahoo's earnings
    dates table (column "Reported EPS"). None when there's no usable pair. growth is None when the year-ago quarter
    wasn't a profit, since a percent change can't be measured then."""
    if ed is None or len(ed) == 0 or "Reported EPS" not in ed.columns:
        return None
    rep = ed["Reported EPS"].dropna()
    if not len(rep):
        return None
    rep = rep.sort_index(ascending=False)
    d0, q0 = rep.index[0], float(rep.iloc[0])
    for d, q in rep.iloc[1:].items():
        if 300 <= (d0 - d).days <= 430:                 # the same fiscal quarter, one year back
            q = float(q)
            g = (q0 - q) / q if q > 0 else None
            return {"growth": g, "eps": round(q0, 2), "epsYearAgo": round(q, 2), "date": str(pd.Timestamp(d0).date())}
    return None


def fetch_eps_per_share(tickers: list[str], info: dict[str, dict]) -> None:
    """Per-share EPS growth for O'Neil candidates only (ON, CWH, FB). Stored as info[t]["epsPS"]; a stock Yahoo
    has no table for keeps no key, and O'Neil falls back to Yahoo's net income growth for it."""
    import yfinance as yf

    def one(t):
        for attempt in range(2):
            try:
                return t, eps_growth_per_share(yf.Ticker(t).get_earnings_dates(limit=12))
            except Exception:
                time.sleep(2)
        return t, None

    got = 0
    with ThreadPoolExecutor(6) as ex:
        for t, r in ex.map(one, tickers):
            if r is not None:
                info.setdefault(t, {})["epsPS"] = r
                got += 1
    print(f"  per-share EPS for {got} of {len(tickers)} O'Neil candidates", flush=True)


def verify_earnings(stocks: list[dict]) -> None:
    """Mark PEG / EP gaps as earnings (True), non-earnings (False) or unknown (None)."""
    import yfinance as yf

    def check(s):
        try:
            ed = yf.Ticker(s["ticker"]).get_earnings_dates(limit=16)
            if ed is None or ed.empty:
                return
            days = [pd.Timestamp(x).date() for x in ed.index]
            for code in ("PEG", "EP"):
                b = s["badges"].get(code)
                if b:
                    gap_day = pd.Timestamp(b["date"]).date()
                    b["earnings"] = any(0 <= (gap_day - d).days <= 4 for d in days)
        except Exception:
            pass

    with ThreadPoolExecutor(6) as ex:
        list(ex.map(check, [s for s in stocks if "PEG" in s["badges"] or "EP" in s["badges"]]))


def extend_hv(stocks: list[dict], start5y: str, bars_fn=None) -> None:
    """HV1 stocks: check whether today's volume is also a 3- or 5-year high."""
    todo = [s for s in stocks if "HV" in s["badges"]]
    if not todo:
        return
    bars = (bars_fn or download_bars)([s["ticker"] for s in todo], start5y)
    for s in todo:
        df = bars.get(s["ticker"])
        if df is None or len(df) < 300:
            continue
        v = df["Volume"].to_numpy(float)
        yrs = 1
        for y in (3, 5):
            if len(v) >= 252 * y * 0.95 and v[-1] >= v[-252 * y:].max():
                yrs = y
        s["badges"]["HV"]["years"] = yrs


# --------------------------------------------------------------------------
# Indicators
# --------------------------------------------------------------------------
def ema(x, n):
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def sma(x, n):
    return pd.Series(x).rolling(n).mean().to_numpy()


def atr(h, l, c, n):
    prev = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - l, np.maximum(abs(h - prev), abs(l - prev)))
    return float(tr[-n:].mean())


def ret(c, k):
    k = min(k, len(c) - 1)
    return float(c[-1] / c[-1 - k] - 1)


def pct_rank(values: pd.Series) -> pd.Series:
    return (values.rank(pct=True) * 98 + 1).round().clip(1, 99)


def weinstein_stage(c) -> dict | None:
    """Weinstein stage vs. the 30-week (150-day) MA, with sub-letters:
    1A basing below the MA, 1B basing above it (getting ready); 2A early, 2B mature,
    2C extended advance; 3A topping above the MA, 3B topping below it; 4A early, 4B late decline."""
    s = sma(c, 150)
    if len(c) < 175 or np.isnan(s[-21]):
        return None
    slope = s[-1] / s[-21] - 1
    ext = c[-1] / s[-1] - 1
    above, rising = c[-1] > s[-1], slope > 0
    older = s[-61] if not np.isnan(s[-61]) else s[-21]
    if above and rising:
        below = np.where(c < s)[0]
        age = int(len(c) - 1 - below[-1]) if len(below) else len(c)
        st = "2C" if ext >= 0.50 else ("2A" if age <= 60 and ext < 0.30 else "2B")
    elif not above and not rising:
        up = np.where(c > s)[0]
        age = int(len(c) - 1 - up[-1]) if len(up) else len(c)
        st = "4A" if age <= 60 else "4B"
    elif above:                      # above a flat/falling MA
        st = "1B" if s[-1] < older else "3A"
        age = None
    else:                            # below a still-rising MA
        st = "3B" if s[-1] >= older else "1A"
        age = None
    return {"stage": st, "ext": round(ext * 100, 1), "age": age}


# --------------------------------------------------------------------------
# Setup detectors (unchanged from v1)
# --------------------------------------------------------------------------
def detect_kq(o, h, l, c, v, adr, cfg=CFG):
    """Qullamaggie breakout flag (spec: qullamaggie.md §3a). The caller applies the momentum-rank gate.
    His own MAs (Jeff, 2026-12-14): 10 EMA, 20 EMA and the 50-day."""
    n = len(c)
    a = adr / 100
    if adr < cfg["kq_min_adr"] or n < cfg["kq_base_max"] + cfg["kq_move_lookback"] + 2:
        return None
    # Base: from the highest high of the last 2 months (before today) up to now
    w0 = n - 1 - cfg["kq_base_max"]
    ph = w0 + int(np.argmax(h[w0:n - 1]))
    base_len = (n - 1) - ph
    if base_len < cfg["kq_base_min"]:
        return None
    pivot = float(h[ph])
    # Prior move: 30%+ from a low that sits inside the last ~3 months (anchored to today, not to the pivot)
    m0 = max(0, n - 1 - cfg["kq_move_lookback"])
    if ph <= m0:
        return None
    lo_i = m0 + int(np.argmin(l[m0:ph + 1]))
    pre_low = float(l[lo_i])
    move = pivot / pre_low - 1
    if move < cfg["kq_min_move"]:
        return None
    base_low = float(l[ph + 1:].min())
    depth = 1 - base_low / pivot
    retrace = (pivot - base_low) / (pivot - pre_low)
    if depth > cfg["kq_max_depth"] or retrace > cfg["kq_max_retrace"]:
        return None
    # Surfing: a rising 10 / 20 / 50 that price holds and has come within half an ADR of in the last 5 bars
    e10, e20, m50 = ema(c, 10), ema(c, 20), sma(c, 50)
    surf = []
    for name, m in (("10", e10), ("20", e20), ("50", m50)):
        if np.isfinite(m[-6]) and m[-1] > m[-6] and c[-1] >= m[-1] \
                and l[-5:].min() <= m[-1] * (1 + cfg["kq_surf_adr"] * a):
            surf.append(name)
    if not surf:
        return None
    # Steep: the 20 EMA rose at least 1 ADR over the last 10 days
    slope = e20[-1] / e20[-11] - 1
    if slope < cfg["kq_slope_adr"] * a:
        return None
    # Tightness, measured on the last 5 bars of the base (today is left out on a breakout day)
    breakout = c[-1] > pivot
    end = n - 1 if breakout else n
    rng5 = (h[end - 5:end].max() - l[end - 5:end].min()) / c[end - 1]
    contr = atr(h[:end], l[:end], c[:end], 5) / max(atr(h[:end], l[:end], c[:end], 20), 1e-9)
    if rng5 > cfg["kq_tight_adr"] * a or contr > cfg["kq_tight_atr"]:
        return None
    dist = c[-1] / pivot - 1
    if breakout:
        state = "breakout"
    elif dist >= -min(cfg["kq_max_from_pivot"], cfg["kq_pivot_adr"] * a):
        state = "setup"
    else:
        return None
    half = ph + 1 + max(1, (n - ph - 1) // 2)
    higher_lows = bool(l[half:].min() >= l[ph + 1 : half].min()) if half < n else None
    day = c[-1] / c[-2] - 1
    return {"state": state, "pivot": round(pivot, 2), "priorMove": round(move * 100, 1),
            "baseBars": int(base_len), "baseDepth": round(depth * 100, 1), "retrace": int(round(retrace * 100)),
            "distPct": round(dist * 100, 2), "higherLows": higher_lows, "surf": surf,
            "shortFlag": bool(base_len < cfg["kq_short_flag"]),
            "range5Adr": round(float(rng5 / a), 1), "atrRatio": round(float(contr), 2),
            "slopeAdr": round(float(slope / a), 1),
            "chaseDay": bool(breakout and day > a), "dayChg": round(day * 100, 1),
            "volRatio": round(float(v[-1] / v[-51:-1].mean()), 2)}


def detect_peg(o, h, l, c, v, cfg=CFG):
    n = len(c)
    for i in range(n - 1, max(51, n - 1 - cfg["peg_lookback"]), -1):
        gap = o[i] / c[i - 1] - 1
        if gap < cfg["peg_min_gap"]:
            continue
        avg = v[i - 50 : i].mean()
        if avg <= 0 or v[i] < cfg["peg_vol_mult"] * avg:
            continue
        rng = h[i] - l[i]
        if rng <= 0 or (c[i] - l[i]) / rng < cfg["peg_min_close_pos"]:
            continue
        if c[-1] < l[i]:
            return None
        return {"state": "breakout" if i == n - 1 else "holding", "idx": int(i),
                "gapPct": round(gap * 100, 1), "volRatio": round(float(v[i] / avg), 1),
                "gapLow": round(float(l[i]), 2), "gapHigh": round(float(h[i]), 2),
                "daysAgo": int(n - 1 - i), "distPct": round((c[-1] / h[i] - 1) * 100, 2),
                "earnings": None}
    return None


def _kell_wp_at(i, h, l, c, v, e10, e20, s200, a, cfg=CFG, allow_below200=False) -> dict | None:
    """Kell Wedge Pop rules evaluated at bar i, so past pops can be found too (for the EMA Crossback)."""
    if i < 30 or a <= 0:
        return None
    bv = v[i - 20:i].mean()
    rv = float(v[i] / bv) if bv > 0 else 0.0
    rng = h[i] - l[i]
    cpos = (c[i] - l[i]) / rng if rng > 0 else 0.5
    below = int((c[i - 10:i] < e20[i - 10:i]).sum())
    if not (c[i] > e10[i] and c[i] > e20[i] and below >= cfg["kell_wp_below_bars"]
            and rv >= cfg["kell_wp_rv"] and cpos >= 0.5 and c[i] > h[i - 5:i].max()):
        return None
    tight = (h[i - 5:i].max() - l[i - 5:i].min()) < (h[i - 15:i - 5].max() - l[i - 15:i - 5].min())
    higher_low = l[i - 5:i].min() > l[i - 10:i - 5].min()
    converged = abs(e10[i - 1] - e20[i - 1]) / c[i] <= cfg["kell_wp_ema_gap_adr"] * a
    above200 = bool(np.isfinite(s200[i]) and c[i] > s200[i])
    if not (tight and higher_low and converged and (above200 or allow_below200)):
        return None
    return {"rv": round(rv, 1), "barsBelow": below, "trigger": round(float(h[i - 5:i].max()), 2),
            "above200": above200}


def _kell_wd_at(i, c, e10, e20, a, cfg=CFG):
    """First close below the 10 and 20 EMA at bar i after a run above the 20 EMA. True = Wedge Drop (extended
    within the prior 20 bars), False = plain 20 EMA loss, None = neither."""
    L = cfg["kell_wd_ext_lookback"]
    if i < L + 11 or a <= 0:
        return None
    if not (c[i] < e10[i] and c[i] < e20[i] and c[i - 1] >= e20[i - 1]
            and int((c[i - 10:i] > e20[i - 10:i]).sum()) >= 8 and e20[i] > e20[i - 10]):
        return None
    return bool(float(np.max((c[i - L:i] / e10[i - L:i] - 1) / a)) >= cfg["kell_ext_adr"])


def weekly_info(df: pd.DataFrame) -> dict | None:
    """Weekly bars for Kell's higher-timeframe checks: 10/20-week EMA, prior weekly pivot lows, last week's low."""
    try:
        w = df.resample("W-FRI").agg({"High": "max", "Low": "min", "Close": "last"}).dropna()
    except Exception:
        return None
    if len(w) < 25:
        return None
    wc, wl = w["Close"].to_numpy(float), w["Low"].to_numpy(float)
    w10, w20 = ema(wc, 10), ema(wc, 20)
    levels = [("10-week EMA", float(w10[-1])), ("20-week EMA", float(w20[-1]))]
    for j in range(max(2, len(wl) - 52), len(wl) - 3):
        if wl[j] < min(wl[j - 2], wl[j - 1], wl[j + 1], wl[j + 2]):
            levels.append(("weekly pivot low", float(wl[j])))
    return {"ok20": bool(wc[-1] >= w20[-1]), "levels": levels, "prevLow": float(wl[-2]),
            "ext10w": float(wc[-1] / w10[-1] - 1)}


def detect_kell(o, h, l, c, v, adr, cfg=CFG, wk=None, qqq_below200=False, buy_ok=True, snort_ok=True) -> dict:
    """Oliver Kell's Cycle of Price Action on the daily chart (spec: oliver-kell.md), with his own
    10/20 EMA and 50/200-day SMA (Jeff, 2026-12-14). Relative volume = vs. the prior 20 sessions.
    Buy phases (one per stock): Wedge Pop > Weekly Base > Base n' Break > Break & Recapture > EMA Crossback."""
    n = len(c)
    out = {}
    if n < 70 or adr <= 0:
        return out
    e10, e20, s50, s200 = ema(c, 10), ema(c, 20), sma(c, 50), sma(c, 200)
    base_vol = v[-21:-1].mean()
    rv = float(v[-1] / base_vol) if base_vol > 0 else 0.0
    rng = h[-1] - l[-1]
    cpos = (c[-1] - l[-1]) / rng if rng > 0 else 0.5
    a = adr / 100
    g = c[-1] / c[-2] - 1
    ext10 = c[-1] / e10[-1] - 1
    ext_adr = ext10 / a
    rv_r = round(rv, 1)

    # Bull Snort (SOURCED): an up day on 2x+ relative volume; 3x+ = strong. A discovery scan, not a buy signal.
    if snort_ok and g > 0 and rv >= cfg["kell_rv_min"]:
        out["SNORT"] = {"state": "breakout" if rv >= cfg["kell_rv_strong"] else "hit",
                        "rv": rv_r, "chg": round(g * 100, 1), "closePos": int(round(cpos * 100))}
    if not buy_ok:
        return out

    above200 = bool(np.isfinite(s200[-1]) and c[-1] > s200[-1])
    wk_ok = wk is None or wk["ok20"]
    ctx_ok = above200 and wk_ok

    # Reversal Extension: stretched 2.5+ ADRs below the 10 EMA into higher-timeframe support, heavy volume,
    # then a reversal bar that's still below the 20 EMA
    lo_i = n - 3 + int(np.argmin(l[-3:]))
    stretch = (1 - c[lo_i] / e10[lo_i]) / a
    supports = ([("200-day", float(s200[lo_i]))] if np.isfinite(s200[lo_i]) else []) + (wk["levels"] if wk else [])
    near = [nm for nm, x in supports if x > 0 and abs(l[lo_i] - x) <= cfg["kell_re_support_adr"] * a * x]
    lo_bv = v[lo_i - 20:lo_i].mean()
    rv_low = float(v[lo_i] / lo_bv) if lo_bv > 0 else 0.0
    if (stretch >= cfg["kell_re_stretch_adr"] and near and max(rv, rv_low) >= cfg["kell_re_rv"]
            and e20[-1] < e20[-6] and c[-1] > h[-2] and g > 0 and cpos >= 0.6 and c[-1] < e20[-1]):
        out["KRE"] = {"state": "hit", "stretchAdr": round(float(stretch), 1), "low": round(float(l[lo_i]), 2),
                      "rv": round(max(rv, rv_low), 1), "support": near[0]}

    # Wedge Pop (best entry): first cross back over the 10/20 EMA out of a tight, higher-low wedge
    wp = _kell_wp_at(n - 1, h, l, c, v, e10, e20, s200, a, cfg, allow_below200=qqq_below200)
    if wp and (wk_ok or qqq_below200):
        out["KELL"] = {"state": "breakout", "phase": "WP", **wp}
    uptrend = e10[-1] > e20[-1] > s50[-1] and s50[-1] > s50[-11]

    # Weekly base breakout: base of 5+ weeks that contracts, then a close over the base high on 2x+ volume
    if "KELL" not in out and ctx_ok:
        start = max(1, n - 1 - cfg["kell_wb_max_bars"])
        bh_i = start + int(np.argmax(h[start:n - 1]))
        blen = n - 1 - bh_i
        if blen >= cfg["kell_wb_min_bars"]:
            bh = float(h[bh_i])
            depth = 1 - float(l[bh_i:n - 1].min()) / bh
            half = blen // 2
            early = (h[bh_i:bh_i + half].max() - l[bh_i:bh_i + half].min()) / bh
            recent = (h[-11:-1].max() - l[-11:-1].min()) / bh
            if depth <= cfg["kell_wb_max_depth"] and recent < early * 0.8:
                info = {"phase": "WB", "baseHigh": round(bh, 2), "baseDepth": round(depth * 100, 1),
                        "baseDays": int(blen), "baseWeeks": round(blen / 5, 1), "trigger": round(bh, 2)}
                if c[-1] > bh and rv >= cfg["kell_wb_rv"]:
                    out["KELL"] = {"state": "breakout", **info, "rv": rv_r}
                elif bh * 0.97 <= c[-1] <= bh:
                    out["KELL"] = {"state": "setup", **info, "distPct": round((c[-1] / bh - 1) * 100, 2)}

    # Base n' Break: a 5-25 day base that holds the 20 EMA and tightens, then breaks out
    if "KELL" not in out and uptrend and ctx_ok:
        w = cfg["kell_bb_base_bars"]
        bh_i = n - 1 - w + int(np.argmax(h[-w - 1:-1]))
        bh = float(h[bh_i])
        blen = n - 1 - bh_i
        lo_k = bh_i + int(np.argmin(l[bh_i:n - 1]))
        depth = 1 - float(l[lo_k]) / bh
        half = max(blen // 2, 3)
        recent_rng = (h[-6:-1].max() - l[-6:-1].min()) / bh
        early_rng = (h[bh_i:bh_i + half].max() - l[bh_i:bh_i + half].min()) / bh
        tightening = bool(recent_rng < early_rng * 0.8)
        support = bool(l[lo_k] >= e20[lo_k] * (1 - cfg["kell_bb_ema_support_adr"] * a))
        if blen >= cfg["kell_bb_min_bars"] and depth <= cfg["kell_bb_max_depth"] and tightening and support:
            info = {"phase": "BB", "baseHigh": round(bh, 2), "baseDepth": round(depth * 100, 1),
                    "baseDays": int(blen), "trigger": round(bh, 2)}
            if c[-1] > bh and rv >= cfg["kell_bb_rv"]:
                out["KELL"] = {"state": "breakout", **info, "rv": rv_r}
            elif bh * 0.97 <= c[-1] <= bh:
                out["KELL"] = {"state": "setup", **info, "distPct": round((c[-1] / bh - 1) * 100, 2)}

    # Break & Recapture: in a trend, undercut yesterday's (or last week's) low into the 10/20 EMA, then close back over it
    if "KELL" not in out and uptrend and ctx_ok and e20[-1] > e20[-6]:
        under_d = l[-1] < l[-2]
        under_w = bool(wk and l[-1] < wk["prevLow"])
        at_ema = l[-1] <= e10[-1] * 1.005 or l[-1] <= e20[-1] * 1.005
        in_trend = int(np.argmax(h[-20:])) >= 10          # still making highs, not stuck in a base
        if (under_d or under_w) and at_ema and c[-1] > l[-2] and c[-1] > e10[-1] and in_trend:
            out["KELL"] = {"state": "setup", "phase": "BR", "undercut": "week" if under_w else "day",
                           "ema": "10" if l[-1] <= e10[-1] * 1.005 and l[-1] > e20[-1] * 1.005 else "20",
                           "trigger": round(float(h[-1]), 2), "rv": rv_r}

    # EMA Crossback: orderly, light-volume pullback into the 10/20 EMA. "First" = first retest after a Wedge Pop.
    if "KELL" not in out and uptrend and ctx_ok and e20[-1] > e20[-6] and c[-1] > s50[-1]:
        touch = lambda k: l[k] <= e10[k] * 1.005 or l[k] <= e20[k] * 1.005
        touched = any(touch(k) for k in range(n - 3, n))
        prior_run = float(np.max(c[-20:-3] / e10[-20:-3] - 1)) >= 2 * a
        light = v[-3:].mean() < base_vol
        orderly = (c[-1] / c[-6] - 1) >= -cfg["kell_ec_max_drop_adr"] * a
        if touched and c[-1] >= e20[-1] and prior_run and light and orderly:
            wp_i = next((i for i in range(n - 2, n - 2 - cfg["kell_ec_max_bars_since_wp"], -1)
                         if _kell_wp_at(i, h, l, c, v, e10, e20, s200, a, cfg, allow_below200=True)), None)
            first = bool(wp_i is not None and (c[wp_i:] >= e20[wp_i:]).all()
                         and not any(touch(k) for k in range(wp_i + 1, n - 3)))
            out["KELL"] = {"state": "setup", "phase": "EC", "first": first,
                           "wpDaysAgo": int(n - 1 - wp_i) if wp_i is not None else None,
                           "ema10": round(float(e10[-1]), 2), "ema20": round(float(e20[-1]), 2),
                           "trigger": round(float(e10[-1]), 2), "pullbackVol": round(float(v[-3:].mean() / base_vol), 2)}

    # Warnings: Exhaustion Extension > 140% over the 200-day > Extended > Wedge Drop / 20 EMA loss
    run = c[-1] / c[-21] - 1
    gap = o[-1] / c[-2] - 1
    s200pct = float(c[-1] / s200[-1] - 1) if np.isfinite(s200[-1]) else None
    extra = {"s200Pct": round(s200pct * 100) if s200pct is not None else None,
             "ext10w": round(wk["ext10w"] * 100, 1) if wk else None}
    if e20[-1] > e20[-6] and ext_adr >= cfg["kell_exh_adr"] and run >= 0.25 and (rv >= cfg["kell_rv_min"] or gap >= a):
        out["KWARN"] = {"state": "hit", "phase": "EXH", "extAdr": round(float(ext_adr), 1), "run": round(run * 100, 1),
                        "rv": rv_r, **extra}
    elif s200pct is not None and s200pct >= cfg["kell_extreme_200"]:
        out["KWARN"] = {"state": "hit", "phase": "X200", "extAdr": round(float(ext_adr), 1), **extra}
    elif e20[-1] > e20[-6] and ext_adr >= cfg["kell_ext_adr"]:
        out["KWARN"] = {"state": "hit", "phase": "EXT", "extAdr": round(float(ext_adr), 1), "ext10": round(ext10 * 100, 1),
                        **extra}
    elif _kell_wd_at(n - 1, c, e10, e20, a, cfg) is False:
        out["KWARN"] = {"state": "hit", "phase": "L20", "rv": rv_r}

    # ---- Kell short setups (KSHORT): his down cycle Wedge Drop > EMA Crossback > Base n' Break, mirrored from
    # the long rules (oliver-kell.md §3). Same $20 / $50M / 1M-share list as his buy setups; no RS gate. ----
    rv_at = lambda i: round(float(v[i] / v[i - 20:i].mean()), 1) if v[i - 20:i].mean() > 0 else None
    for k in range(cfg["kell_wd_days"]):                 # Wedge Drop: listed 3 sessions while under the 20 EMA
        i = n - 1 - k
        if _kell_wd_at(i, c, e10, e20, a, cfg) is True and (c[i:] < e20[i:]).all():
            out["KSHORT"] = {"state": "breakout" if k == 0 else "hit", "phase": "WD", "daysAgo": k, "rv": rv_at(i),
                             "dropHigh": round(float(h[i]), 2), "trigger": round(float(l[i]), 2),
                             "ema20": round(float(e20[-1]), 2)}
            break
    downtrend = e10[-1] < e20[-1] < s50[-1] and s50[-1] < s50[-11]

    # Downside Base n' Break: a 5-25 day base under the 20 EMA (resistance) that tightens, then breaks its low
    if "KSHORT" not in out and downtrend:
        w = cfg["kell_bb_base_bars"]
        bl_i = n - 1 - w + int(np.argmin(l[-w - 1:-1]))
        bl = float(l[bl_i])
        blen = n - 1 - bl_i
        hi_k = bl_i + int(np.argmax(h[bl_i:n - 1]))
        height = float(h[hi_k]) / bl - 1
        half = max(blen // 2, 3)
        recent_rng = (h[-6:-1].max() - l[-6:-1].min()) / bl
        early_rng = (h[bl_i:bl_i + half].max() - l[bl_i:bl_i + half].min()) / bl
        tightening = bool(recent_rng < early_rng * 0.8)
        capped = bool(h[hi_k] <= e20[hi_k] * (1 + cfg["kell_bb_ema_support_adr"] * a))
        if blen >= cfg["kell_bb_min_bars"] and height <= cfg["kell_bb_max_depth"] and tightening and capped:
            info = {"phase": "BBD", "baseLow": round(bl, 2), "baseHigh": round(float(h[hi_k]), 2),
                    "baseHeight": round(height * 100, 1), "baseDays": int(blen), "trigger": round(bl, 2)}
            if c[-1] < bl and rv >= cfg["kell_bbd_rv"]:
                out["KSHORT"] = {"state": "breakout", **info, "rv": rv_r}
            elif bl <= c[-1] <= bl * 1.03:
                out["KSHORT"] = {"state": "setup", **info, "distPct": round((c[-1] / bl - 1) * 100, 2)}

    # Downside EMA Crossback: orderly, light-volume rally up into the falling 10/20 EMA. "First" = first test after
    # a Wedge Drop.
    if "KSHORT" not in out and downtrend and e20[-1] < e20[-6] and c[-1] < s50[-1]:
        touch = lambda k: h[k] >= e10[k] * 0.995 or h[k] >= e20[k] * 0.995
        touched = any(touch(k) for k in range(n - 3, n))
        prior_drop = float(np.max(1 - c[-20:-3] / e10[-20:-3])) >= 2 * a
        light = v[-3:].mean() < base_vol
        orderly = (c[-1] / c[-6] - 1) <= cfg["kell_ecd_max_rise_adr"] * a
        fresh = not any(touch(k) for k in range(n - 3 - cfg["kell_ecd_fresh"], n - 3))   # a new rally, not hugging the EMAs
        if touched and fresh and c[-1] <= e20[-1] and prior_drop and light and orderly:
            wd_i = next((i for i in range(n - 2, n - 2 - cfg["kell_ecd_max_bars_since_wd"], -1)
                         if _kell_wd_at(i, c, e10, e20, a, cfg) is True), None)
            first = bool(wd_i is not None and (c[wd_i:] <= e20[wd_i:]).all()
                         and not any(touch(k) for k in range(wd_i + 1, n - 3)))
            out["KSHORT"] = {"state": "setup", "phase": "ECD", "first": first,
                             "wdDaysAgo": int(n - 1 - wd_i) if wd_i is not None else None,
                             "ema10": round(float(e10[-1]), 2), "ema20": round(float(e20[-1]), 2),
                             "trigger": round(float(l[-1]), 2), "pullbackVol": round(float(v[-3:].mean() / base_vol), 2)}
    return out


def _rv50(v, i=-1):
    n = len(v)
    i = i % n
    avg = v[max(0, i - 50):i].mean()
    return float(v[i] / avg) if avg > 0 else 0.0


def detect_ep(o, h, l, c, v, adr, cfg=CFG):
    """Qullamaggie Episodic Pivot (spec §3b): 10%+ gap on 3x+ volume in the last few days, still above the gap-day low.
    Neglect, repeat-EP and stop-width are flags, not filters."""
    n = len(c)
    a = adr / 100
    for i in range(n - 1, max(51, n - 1 - cfg["ep_lookback"]), -1):
        gap = o[i] / c[i - 1] - 1
        if gap < cfg["ep_min_gap"]:
            continue
        rv = _rv50(v, i)
        if rv < cfg["ep_vol_mult"]:
            continue
        if c[-1] < l[i]:
            return None
        p3 = c[i - 1] / c[max(0, i - 64)] - 1
        p6 = c[i - 1] / c[max(0, i - 127)] - 1
        repeat = any(o[k] / c[k - 1] - 1 >= cfg["ep_min_gap"] and _rv50(v, k) >= cfg["ep_vol_mult"]
                     for k in range(max(51, i - cfg["ep_repeat_bars"]), i))
        stop = (c[-1] - l[i]) / c[-1]
        return {"state": "breakout" if i == n - 1 else "holding", "idx": int(i), "gapPct": round(gap * 100, 1),
                "rv": round(rv, 1), "gapLow": round(float(l[i]), 2), "gapHigh": round(float(h[i]), 2),
                "daysAgo": int(n - 1 - i), "priorMove": round(p3 * 100, 1), "prior6m": round(p6 * 100, 1),
                "neglected": bool(p3 < cfg["ep_neglect_3m"] and p6 < cfg["ep_neglect_6m"]),
                "repeat": bool(repeat), "stopPct": round(stop * 100, 1),
                "stopAdr": round(stop / a, 1) if a > 0 else None,
                "wideStop": bool(a > 0 and stop > cfg["ep_max_stop_adr"] * a), "earnings": None}
    return None


def detect_pshort(o, h, l, c, v, adr, cfg=CFG):
    """Qullamaggie Parabolic Short (spec §3c): big run in days/weeks, 3+ straight higher closes, far above the 10 EMA.
    'setup' = still running (watch); 'breakout' (filled) = first red day after the run (the crack).
    The small-cap 300% tier is applied once market cap is known (apply_info)."""
    n = len(c)
    if n < 30 or adr <= 0:
        return None
    k, ups = n - 2, 0
    while k > 0 and c[k] > c[k - 1]:
        ups += 1
        k -= 1
    peak, run_low = float(h[-3:].max()), float(l[-20:].min())
    run = peak / run_low - 1
    e10 = ema(c, 10)
    ext = peak / e10[-1] - 1
    if run < cfg["ps_min_run"] or ext < cfg["ps_min_ext"]:
        return None
    if c[-1] > c[-2] and ups + 1 >= cfg["ps_min_up_days"]:
        state, days = "setup", ups + 1
    elif c[-1] < c[-2] and c[-1] < o[-1] and ups >= cfg["ps_min_up_days"]:
        state, days = "breakout", ups
    else:
        return None
    return {"state": state, "run": round(run * 100, 1), "upDays": int(min(days, 30)), "ext10": round(float(ext) * 100, 1),
            "extAdr": round(float(ext) / (adr / 100), 1), "peak": round(peak, 2)}


# --------------------------------------------------------------------------
# Stockbee (spec: specs/stockbee.md)
# --------------------------------------------------------------------------
def ti65(c):
    """Stockbee Trend Intensity: 7-day average close / 65-day average close."""
    return sma(c, 7) / sma(c, 65)


def _sb_raw(o, c, v, k, cfg=CFG):
    """His raw breakout scans on bar k: (4% breakout, $ breakout)."""
    four = c[k] / c[k - 1] >= 1 + cfg["sb4_min_gain"] and v[k] > v[k - 1] and v[k] > cfg["sb4_min_vol"]
    dollar = c[k] - o[k] >= cfg["sb_dollar_bo"] and v[k] > cfg["sb4_min_vol"]
    return bool(four), bool(dollar)


def _sb_breakdown(c, v, k, cfg=CFG):
    return c[k] / c[k - 1] <= 1 - cfg["sb4_min_gain"] and v[k] > v[k - 1]


def _sb_base(h, l, c, v, end, cfg=CFG):
    """Base before bar `end` (exclusive): from the highest high of the last 40 bars. Returns
    (base start, length, depth, 4% breakdowns in the base, 4% breakdowns in the 20-bar leg before it)."""
    w0 = max(1, end - cfg["sb_base_max"])
    bh_i = w0 + int(np.argmax(h[w0:end]))
    blen = end - bh_i
    hi = float(h[bh_i])
    depth = (hi - float(l[bh_i:end].min())) / hi
    bd = sum(1 for k in range(max(bh_i, 1), end) if _sb_breakdown(c, v, k, cfg))
    leg = sum(1 for k in range(max(1, bh_i - cfg["sb_leg_bars"]), bh_i) if _sb_breakdown(c, v, k, cfg))
    return bh_i, blen, depth, bd, leg


def _sb_prior_breakouts(o, c, v, ti, end, cfg=CFG, today_hit=False) -> int | None:
    """Which breakout of the trend this is: separate bursts (4% or $) since TI65 last crossed above 1.05,
    up to bar `end`. A hit starts a new burst only after 3+ days without one (his Jan 2014 definition,
    specs/stockbee-verification.md). Returns the burst number today's breakout belongs to (or, with
    today_hit=False, the number the next breakout would get). None = no cross in our data (trend too old)."""
    thr = cfg["sb_ti_min"]
    # Today is bar `end` for a breakout (today_hit) and bar end - 1 for Anticipation. Search for the TI65 cross
    # through today, so a breakout that itself pushes TI65 over 1.05 starts a new trend (1st breakout).
    today = end if today_hit else end - 1
    cross = next((k for k in range(today, 65, -1) if ti[k] >= thr and ti[k - 1] < thr), None)
    if cross is None:
        return None
    # Count hits before today only: an Anticipation quiet day can't be a breakout, even when a high-priced
    # stock closes $0.90+ over its open on it.
    hits = [k for k in range(cross, today) if any(_sb_raw(o, c, v, k, cfg))]
    bursts, last = 0, None
    for k in hits:
        if last is None or k - last > 3:
            bursts += 1
        last = k
    if today_hit:
        return bursts if (last is not None and end - last <= 3) else bursts + 1
    return bursts + 1


def _sb_orderly(h, l, c, v, end, cfg=CFG):
    bh_i, blen, depth, bd, leg = _sb_base(h, l, c, v, end, cfg)
    ok = cfg["sb_base_min"] <= blen <= cfg["sb_base_max"] and depth <= cfg["sb_base_max_depth"] and bd == 0 and leg == 0
    return ok, bh_i, blen, depth


def detect_sb_burst(o, h, l, c, v, ti, cfg=CFG):
    """Stockbee momentum burst (4% breakout, or $ breakout for higher-priced stocks), A-quality setups only:
    closes near the high, not the 3rd up day in a row, quiet day before, orderly 5-40 day base with no 4%
    breakdowns, TI65 >= 1.05, and the 1st to 3rd breakout of the trend."""
    n = len(c)
    if n < cfg["min_bars_loose"]:
        return None
    four, dollar = _sb_raw(o, c, v, n - 1, cfg)
    if not (four or dollar):
        return None
    rng = h[-1] - l[-1]
    if rng <= 0 or (h[-1] - c[-1]) / rng > cfg["sb_close_pos_max"]:
        return None
    if c[-2] > c[-3] and c[-3] > c[-4]:                       # today would be the 3rd up day in a row
        return None
    if not (c[-2] < c[-3] or abs(c[-2] / c[-3] - 1) < cfg["sb_prior_max"]):
        return None
    if not ti[-1] >= cfg["sb_ti_min"]:
        return None
    ok, bh_i, blen, depth = _sb_orderly(h, l, c, v, n - 1, cfg)
    if not ok:
        return None
    nth = _sb_prior_breakouts(o, c, v, ti, n - 1, cfg, today_hit=True)
    if nth is None or nth > cfg["sb_max_breakout_n"]:
        return None
    g = c[-1] / c[-2] - 1
    return {"state": "breakout", "type": "4%" if four else "$", "chg": round(g * 100, 1),
            "co": round(float(c[-1] - o[-1]), 2), "volVsPrior": round(float(v[-1] / v[-2]), 2) if v[-2] > 0 else None,
            "closePos": int(round(100 * (c[-1] - l[-1]) / rng)), "baseDays": int(blen),
            "baseDepth": round(depth * 100, 1), "nth": int(nth), "ti": round(float(ti[-1]), 2),
            "late": bool(g > cfg["sb_late_gain"]), "dryUp": bool(v[bh_i:n - 1].mean() < v[-51:-1].mean())}


def detect_sba(o, h, l, c, v, ti, cfg=CFG):
    """Stockbee Anticipation: a momentum stock having a quiet day (-1% to +1%) on below-average volume
    inside an orderly base, set up for a breakout. Built for next-morning entries."""
    n = len(c)
    if n < cfg["min_bars_loose"] or ti[-1] < cfg["sb_ti_min"]:
        return None
    chg = c[-1] / c[-2] - 1
    if abs(chg) >= cfg["sba_max_chg"] or v[-4:-1].min() < cfg["sb_min_vol3"]:
        return None
    if v[-1] >= v[-51:-1].mean():
        return None
    ok, bh_i, blen, depth = _sb_orderly(h, l, c, v, n, cfg)
    if not ok:
        return None
    nth = _sb_prior_breakouts(o, c, v, ti, n, cfg)
    if nth is None or nth > cfg["sb_max_breakout_n"]:
        return None
    pivot = float(h[bh_i:n].max())
    return {"state": "setup", "chg": round(chg * 100, 2), "baseDays": int(blen), "baseDepth": round(depth * 100, 1),
            "pivot": round(pivot, 2), "distPct": round((c[-1] / pivot - 1) * 100, 2), "nth": int(nth),
            "ti": round(float(ti[-1]), 2)}


def detect_sbw(c, v, cfg=CFG):
    """Stockbee 20% weekly study list: up 20%+ in 5 days ($10+), or up $20+ in 5 days; 100k+ shares each of the last 3 days."""
    if len(c) < 7 or v[-4:-1].min() <= cfg["sb_min_vol3"]:
        return None
    pct, dol = c[-1] / c[-6] - 1, c[-1] - c[-6]
    if pct >= cfg["sbw_min_gain"] - 1e-9 and c[-1] >= cfg["sbw_min_price"]:   # tolerance: exactly +20.00% counts
        typ = "20%"
    elif dol >= cfg["sbw_dollar"]:
        typ = "$20"
    else:
        return None
    return {"state": "hit", "type": typ, "weekChg": round(pct * 100, 1), "weekDollar": round(float(dol), 2)}


def detect_sb9(o, h, l, c, v, cfg=CFG):
    """Stockbee 9M breakout: a 4% or $ breakout on 9M+ shares, the 1st or 2nd such day in 3 months,
    in a stock that doesn't normally trade 9M a day. 49M+ = filled."""
    n = len(c)
    if n < 66 or v[-1] < cfg["sb9_min_vol"] or not any(_sb_raw(o, c, v, n - 1, cfg)):
        return None
    prior = sum(1 for k in range(n - 1 - cfg["sb9_lookback"], n - 1)
                if v[k] >= cfg["sb9_min_vol"] and any(_sb_raw(o, c, v, k, cfg)))
    if prior > cfg["sb9_max_prior"] or v[-51:-1].mean() >= cfg["sb9_min_vol"]:
        return None
    return {"state": "breakout" if v[-1] >= cfg["sb9_strong_vol"] else "hit", "volM": round(v[-1] / 1e6, 1),
            "chg": round((c[-1] / c[-2] - 1) * 100, 1), "co": round(float(c[-1] - o[-1]), 2), "nth": int(prior + 1)}


def _sb_up4(c, v, k, cfg=CFG):
    return c[k] / c[k - 1] >= 1 + cfg["sb4_min_gain"] and v[k] > v[k - 1]


def _sb_base_dn(h, l, c, v, end, cfg=CFG):
    """Mirror of _sb_base for shorts: the consolidation before bar `end` measured from the lowest low of the last
    40 bars. Returns (base start, length, height, 4% breakouts in the base, 4% breakouts in the leg before it)."""
    w0 = max(1, end - cfg["sb_base_max"])
    bl_i = w0 + int(np.argmin(l[w0:end]))
    blen = end - bl_i
    lo = float(l[bl_i])
    height = (float(h[bl_i:end].max()) - lo) / lo
    bo = sum(1 for k in range(max(bl_i, 1), end) if _sb_up4(c, v, k, cfg))
    leg = sum(1 for k in range(max(1, bl_i - cfg["sb_leg_bars"]), bl_i) if _sb_up4(c, v, k, cfg))
    return bl_i, blen, height, bo, leg


def _sbs_base(h, l, c, v, end, ti_now, cfg=CFG):
    """Orderly base for a short. Weak stock (TI65 <= 0.95): a sideways base off the lows with no 4% breakouts.
    Momentum stock breaking from the top (TI65 >= 1.05): his long base rules (orderly top, no 4% breakdowns)."""
    if ti_now <= cfg["sbs_ti_max"]:
        i0, blen, size, bad, leg = _sb_base_dn(h, l, c, v, end, cfg)
        trend = "down"
    elif ti_now >= cfg["sb_ti_min"]:
        i0, blen, size, bad, leg = _sb_base(h, l, c, v, end, cfg)
        trend = "top"
    else:
        return None
    if cfg["sb_base_min"] <= blen <= cfg["sb_base_max"] and size <= cfg["sb_base_max_depth"] and bad == 0 and leg == 0:
        return {"trend": trend, "i0": i0, "baseDays": int(blen), "baseSize": round(size * 100, 1),
                "baseLow": round(float(l[i0:end].min()), 2), "baseHigh": round(float(h[i0:end].max()), 2)}
    return None


def detect_sbs(o, h, l, c, v, ti, cfg=CFG):
    """Stockbee shorts (specs/stockbee.md §3H, §3F, §3D). One badge, by type:
    4% / $ breakdown (his bearish scans, with his long A-quality rules mirrored, 1M+ shares for shorts),
    9M gap down after a long rally, and bearish anticipation (a quiet day before a breakdown)."""
    n = len(c)
    if n < max(cfg["min_bars_loose"], 130) or not np.isfinite(ti[-1]):
        return None
    rng = h[-1] - l[-1]
    g = c[-1] / c[-2] - 1
    # ---- gap down on 5M+ (9M+) volume after months of rally: "often signals end" (B12) ----
    s126 = sma(c, 126)
    if (v[-1] >= cfg["sbs_gap_vol"] and o[-1] < l[-2] and c[-1] < c[-2] and np.isfinite(s126[-2])
            and c[-2] >= cfg["sbs_rally_mdt"] * s126[-2] and v[-1] >= cfg["sbs_gap_vol_mult"] * v[-51:-1].mean()):
        return {"state": "breakout" if v[-1] >= cfg["sbs_gap_strong"] else "hit", "type": "9M",
                "volM": round(v[-1] / 1e6, 1), "gapPct": round((o[-1] / c[-2] - 1) * 100, 1), "chg": round(g * 100, 1),
                "rallyPct": round((c[-2] / s126[-2] - 1) * 100), "co": round(float(c[-1] - o[-1]), 2)}
    # ---- 4% / $ breakdown ----
    four = c[-1] / c[-2] <= 1 - cfg["sb4_min_gain"] and v[-1] > v[-2]
    dollar = o[-1] - c[-1] >= cfg["sb_dollar_bo"] and g <= -cfg["sbs_dollar_min_drop"]
    if (four or dollar) and v[-1] >= cfg["sbs_min_vol"]:
        if rng <= 0 or (c[-1] - l[-1]) / rng > cfg["sb_close_pos_max"]:      # close near the low
            return None
        if c[-2] < c[-3] and c[-3] < c[-4]:                                  # would be the 3rd down day in a row
            return None
        if not (c[-2] > c[-3] or abs(c[-2] / c[-3] - 1) < cfg["sb_prior_max"]):   # day before: up or quiet
            return None
        base = _sbs_base(h, l, c, v, n - 1, float(ti[-2]), cfg)
        if not base:
            return None
        return {"state": "breakout", "type": "4%" if four else "$", "trend": base["trend"], "chg": round(g * 100, 1),
                "co": round(float(c[-1] - o[-1]), 2), "closePos": int(round(100 * (c[-1] - l[-1]) / rng)),
                "baseDays": base["baseDays"], "baseSize": base["baseSize"], "ti": round(float(ti[-1]), 2),
                "volM": round(v[-1] / 1e6, 1), "stop": round(float(h[-1]), 2)}
    # ---- bearish anticipation: quiet day in a weak stock's orderly base (T5) ----
    if (ti[-1] <= cfg["sbs_ti_max"] and abs(g) < cfg["sba_max_chg"] and v[-4:-1].min() >= cfg["sb_min_vol3"]
            and v[-1] < v[-51:-1].mean()):
        base = _sbs_base(h, l, c, v, n, float(ti[-1]), cfg)
        if base and base["trend"] == "down" and c[-1] <= base["baseLow"] * (1 + cfg["sbs_ant_near"]):
            return {"state": "setup", "type": "ANT", "trend": "down", "chg": round(g * 100, 2),
                    "baseDays": base["baseDays"], "baseSize": base["baseSize"], "pivot": base["baseLow"],
                    "distPct": round((c[-1] / base["baseLow"] - 1) * 100, 2), "ti": round(float(ti[-1]), 2)}
    return None


def _swing_highs(h, start, end, k=3):
    """Swing highs, with highs within k bars of each other merged (flat tops count once)."""
    raw = [i for i in range(start, end) if h[i] >= h[max(0, i - k):i + k + 1].max()]
    out = []
    for i in raw:
        if out and i - out[-1] <= k:
            if h[i] > h[out[-1]]:
                out[-1] = i
        else:
            out.append(i)
    return out


def _zigzag(h, l, start, end, thr):
    """Alternating swing highs ('H') and lows ('L') that move at least `thr` (fraction) from each other."""
    piv, trend, hi_i, lo_i = [], "up", start, start
    for i in range(start + 1, end):
        if trend == "up":
            if h[i] > h[hi_i]:
                hi_i = i
            elif l[i] < h[hi_i] * (1 - thr):
                piv.append(("H", hi_i))
                trend, lo_i = "down", i
        else:
            if l[i] < l[lo_i]:
                lo_i = i
            elif h[i] > l[lo_i] * (1 + thr):
                piv.append(("L", lo_i))
                trend, hi_i = "up", i
    piv.append(("L", lo_i) if trend == "down" else ("H", hi_i))
    return piv


def _contractions(h, l, start, end, thr):
    """Minervini's contractions (specs/minervini.md 3.2): zigzag pullbacks of 1 ADR / 2.5%+, then start at the
    deepest one and keep taking the deepest one left after it. Small wiggles between the big pullbacks are skipped,
    the way he reads a base by eye. Returns (depths, legs) in time order."""
    if end - start < 3:
        return [], []
    piv = _zigzag(h, l, start, end, thr)
    legs = [(piv[k][1], piv[k + 1][1]) for k in range(len(piv) - 1) if piv[k][0] == "H" and piv[k + 1][0] == "L"]
    if not legs:
        return [], []
    ds = [1 - float(l[b]) / float(h[a]) for a, b in legs]
    seq, i = [], int(np.argmax(ds))
    while True:
        seq.append(i)
        if i + 1 >= len(ds):
            break
        i = max(range(i + 1, len(ds)), key=lambda k: ds[k])
    return [ds[k] for k in seq], [legs[k] for k in seq]


def _shrinking(ds):
    return len(ds) >= 2 and all(b < a for a, b in zip(ds, ds[1:]))


def _mkt_decline(spy, a, b):
    """The market's (SPY) largest peak-to-low decline between bars a and b."""
    if spy is None:
        return None
    s = spy[a:b]
    s = s[np.isfinite(s)]
    if len(s) < 2:
        return None
    return float(np.max(1 - s / np.maximum.accumulate(s)))


def detect_vcp(o, h, l, c, v, adr, cfg=CFG, spy=None):
    """Minervini VCP (specs/minervini.md 3.2). Caller requires the Trend Template. Tries every valid base high
    (a swing high not exceeded later in the base), longest base first, and keeps the first that passes:
    2-6 contractions, each smaller, first 10-40% and at least twice the last, last 10% or less,
    volume below average on the last contraction with at least one very quiet day."""
    n = len(c)
    if n < 160:
        return None
    lo_start = max(1, n - 1 - cfg["vcp_max_bars"])
    last_hi = n - 1 - cfg["vcp_min_bars"]
    if last_hi <= lo_start:
        return None
    thr = max(0.025, adr / 100)
    vavg = float(v[-51:-1].mean())
    if vavg <= 0:
        return None
    for bh in _swing_highs(h, lo_start, last_hi + 1):
        if h[bh] < h[bh:n - 1].max():
            continue
        ds, legs = _contractions(h, l, bh, n - 1, thr)
        if not (2 <= len(ds) <= 6 and _shrinking(ds)):
            continue
        depth = 1 - float(l[bh:n - 1].min()) / float(h[bh])
        if not (cfg["vcp_min_depth"] <= ds[0] <= cfg["vcp_first_max"] and depth <= cfg["vcp_first_max"]
                and ds[-1] <= cfg["vcp_last_max"] and ds[0] >= 2 * ds[-1]):
            continue
        last_h = legs[-1][0]
        pivot = float(h[last_h:n - 1].max())
        seg = v[last_h:n - 1]
        if not len(seg):
            continue
        dry = bool(seg.mean() < vavg and seg.min() <= cfg["vcp_quiet"] * vavg)
        if not dry:
            continue
        rv, dist = _rv50(v), c[-1] / pivot - 1
        if c[-1] > pivot:
            if rv < cfg["mm_bo_vol"]:
                return None
            state = "breakout"
        elif pivot * 0.95 <= c[-1] <= pivot:
            state = "setup"
        else:
            return None
        supply = int((c[bh:n - 1] > pivot).sum())
        mkt = _mkt_decline(spy, bh, n)
        out = {"state": state, "pivot": round(pivot, 2), "contractions": [round(d * 100, 1) for d in ds],
               "dryUp": True, "rv": round(rv, 1), "baseBars": int(n - 1 - bh),
               "distPct": round(dist * 100, 2), "supplyDays": supply,
               "supply": "clear" if supply <= 2 else "some" if supply <= 6 else "heavy",
               "manyContractions": bool(len(ds) >= cfg["vcp_many"])}
        if mkt is not None:
            out["mktDecline"] = round(mkt * 100, 1)
            out["deepVsMkt"] = bool(mkt > 0 and ds[0] > cfg["vcp_mkt_mult"] * mkt)
        if state == "breakout":
            out["strong"] = bool(rv >= cfg["mm_bo_strong"])
            out["extended"] = bool(dist > cfg["mm_max_ext"])
        return out
    return None


def detect_pp(o, h, l, c, v, adr, cfg=CFG):
    """Minervini Power Play (specs/minervini.md 3.4): 100%+ in under 8 weeks on heavy volume, then a flag of
    10-30 days no deeper than 20% (25% under $20) that is either 10% or less deep or contracts like a VCP.
    Flags of 3-9 days show as "forming" (setup only)."""
    n = len(c)
    if n < cfg["pp_move_bars"] + cfg["pp_max_flag"] + 5:
        return None
    w0 = n - 1 - cfg["pp_max_flag"]
    ph = w0 + int(np.argmax(h[w0:n - 1]))
    flag = n - 1 - ph
    if flag < 3:
        return None
    pivot = float(h[ph])
    i0 = max(0, ph - cfg["pp_move_bars"])
    lo_i = i0 + int(np.argmin(l[i0:ph + 1]))
    pre_low = float(l[lo_i])
    move = pivot / pre_low - 1
    if move < cfg["pp_min_move"]:
        return None
    depth = 1 - float(l[ph + 1:].min()) / pivot
    if depth > (cfg["pp_max_depth_low"] if c[-1] < cfg["pp_low_price"] else cfg["pp_max_depth"]):
        return None
    base_v = v[max(0, lo_i - 50):lo_i]
    run_vol = float(v[lo_i:ph + 1].mean() / base_v.mean()) if len(base_v) >= 20 and base_v.mean() > 0 else None
    if run_vol is not None and run_vol < cfg["pp_run_vol"]:
        return None
    tight = depth <= cfg["pp_tight"]
    if not tight:
        ds, _ = _contractions(h, l, ph, n - 1, max(0.025, adr / 100))
        tight = _shrinking(ds) and ds[-1] <= cfg["pp_tight"]
    if not tight:
        return None
    forming = flag < cfg["pp_min_flag"]
    rv, dist = _rv50(v), c[-1] / pivot - 1
    if c[-1] > pivot:
        if forming or rv < cfg["mm_bo_vol"]:
            return None
        state = "breakout"
    elif c[-1] >= pivot * 0.90:
        state = "setup"
    else:
        return None
    prior = l[max(0, lo_i - 126):lo_i]
    out = {"state": state, "pivot": round(pivot, 2), "move": round(move * 100, 1), "flagBars": int(flag),
           "depth": round(depth * 100, 1), "distPct": round(dist * 100, 2), "forming": bool(forming),
           "runVol": round(run_vol, 1) if run_vol is not None else None, "rv": round(rv, 1),
           "late": bool(len(prior) >= 60 and pre_low / float(prior.min()) - 1 > cfg["pp_late"])}
    if state == "breakout":
        out["strong"] = bool(rv >= cfg["mm_bo_strong"])
        out["extended"] = bool(dist > cfg["mm_max_ext"])
    return out


def _oneil_state(c, v, pivot, cfg):
    """O'Neil breakout / setup state. A close over the pivot on light volume is still shown, tagged "low volume"."""
    rv, dist = _rv50(v), c[-1] / pivot - 1
    if c[-1] > pivot:
        return {"state": "breakout", "rv": round(rv, 1), "distPct": round(dist * 100, 2),
                "lowVol": bool(rv < cfg["oneil_bo_vol"]), "bigVol": bool(rv >= cfg["oneil_big_vol"]),
                "extended": bool(dist > cfg["oneil_ext"])}
    if pivot * 0.95 <= c[-1] <= pivot:
        return {"state": "setup", "rv": round(rv, 1), "distPct": round(dist * 100, 2)}
    return None


def detect_cwh(o, h, l, c, v, cfg=CFG, spy=None):
    """O'Neil Cup with Handle (specs/oneil.md 3.1): 30%+ advance first; the earliest left lip that fits (the whole
    base); a rounded 12-33% cup (deeper allowed up to 2.5x the market's decline, max 50%, tagged "deep");
    a 5-40 day handle no deeper than 15% whose midpoint sits in the upper half of the cup, above the 10-week line;
    at least 7 weeks from the left lip."""
    n = len(c)
    if n < 120:
        return None
    s50 = sma(c, 50)
    if not c[-1] > s50[-1]:
        return None
    best = None
    for iL in range(max(20, n - 250), n - 35):
        L = float(h[iL])
        if L < h[max(0, iL - 5):iL + 6].max():
            continue
        seg = l[iL + 1:n - 5]
        if len(seg) < 20:
            continue
        ib = iL + 1 + int(np.argmin(seg))
        if ib - iL < 10 or h[iL + 1:ib].max() > L:
            continue
        bottom = float(l[ib])
        depth = 1 - bottom / L
        mkt = _mkt_decline(spy, iL, ib + 1)
        max_depth = max(cfg["cwh_max_depth"], min(cfg["cwh_deep_max"], 2.5 * (mkt or 0)))
        if not (cfg["cwh_min_depth"] <= depth <= max_depth):
            continue
        iR = ib + int(np.argmax(h[ib:n - 1]))
        R = float(h[iR])
        if not (L * cfg["cwh_right_min"] <= R <= L * 1.05) or iR - ib < 10:
            continue
        handle = n - 1 - iR
        if not 5 <= handle <= cfg["cwh_handle_max_bars"]:
            continue
        hlow = float(l[iR + 1:].min())
        hdepth = 1 - hlow / R
        if hdepth > cfg["cwh_handle_max"] or (R + hlow) / 2 < (L + bottom) / 2:
            continue
        pre = float(l[max(0, iL - 130):iL + 1].min())
        if L / pre - 1 < cfg["cwh_prior_adv"]:
            continue
        half = iR + 1 + handle // 2
        wedge = bool(handle >= 10 and l[half:n - 1].min() > l[iR + 1:half].min()) if n - 1 > half else False
        best = {"pivot": R, "depth": depth, "lipBars": n - 1 - iL, "cupBars": iR - iL, "handleBars": handle,
                "handleDepth": hdepth, "wedge": wedge, "mkt": mkt,
                "handleDry": bool(v[iR + 1:n - 1].mean() < v[iL:iR].mean()) if n - 1 > iR + 1 else None}
        break
    if not best:
        return None
    pivot = best["pivot"]
    st = _oneil_state(c, v, pivot, cfg)
    if not st:
        return None
    return {**st, "pivot": round(pivot, 2), "cupDepth": round(best["depth"] * 100, 1),
            "cupWeeks": round(best["cupBars"] / 5), "baseWeeks": round(best["lipBars"] / 5),
            "handleDays": int(best["handleBars"]), "handleDepth": round(best["handleDepth"] * 100, 1),
            "handleDry": best["handleDry"], "deep": bool(best["depth"] > cfg["cwh_max_depth"]),
            "loose": bool(best["handleDepth"] > cfg["cwh_handle_loose"]), "wedge": best["wedge"],
            "mktDecline": round(best["mkt"] * 100, 1) if best["mkt"] is not None else None}


def detect_fb(o, h, l, c, v, cfg=CFG):
    """O'Neil Flat Base (specs/oneil.md 3.2): 5+ weeks sideways, no more than 15% down from the base high,
    after a 20%+ advance, above the 50-day."""
    n = len(c)
    if n < 100:
        return None
    hi, lo, length = h[n - 2], l[n - 2], 0
    for k in range(n - 2, max(0, n - 2 - 100), -1):
        hi, lo = max(hi, h[k]), min(lo, l[k])
        if 1 - lo / hi > cfg["fb_max_range"]:
            break
        length += 1
    if length < cfg["fb_min_bars"]:
        return None
    start = n - 1 - length
    adv = c[start] / float(c[max(0, start - 65):start + 1].min()) - 1
    s50 = sma(c, 50)
    if adv < cfg["fb_prior_adv"] or c[-1] < s50[-1]:
        return None
    base_hi = float(h[start:n - 1].max())
    base_lo = float(l[start:n - 1].min())
    st = _oneil_state(c, v, base_hi, cfg)
    if not st:
        return None
    return {**st, "pivot": round(base_hi, 2), "weeks": round(length / 5, 1),
            "range": round((1 - base_lo / base_hi) * 100, 1), "priorAdv": round(adv * 100, 1)}


def held_breakout(fn, o, h, l, c, v, cfg=CFG, max_ext=0.05, ext_tag=0.05, vol_need=None, **kw):
    """The day after a breakout, the breakout bar joins the base and the pivot moves, so the stock used to vanish.
    Look back up to bo_keep_days sessions for a breakout and keep listing it while every close since stayed
    above that pivot and today is no more than max_ext past it. vol_need: upgrade a low-volume breakout if
    a later day within 5% of the pivot had that much volume."""
    n = len(c)
    for k in range(1, cfg["bo_keep_days"] + 1):
        if n - k < 100:
            break
        res = fn(o[:n - k], h[:n - k], l[:n - k], c[:n - k], v[:n - k], cfg=cfg, **kw)
        if not res or res["state"] != "breakout":
            continue
        p = res["pivot"]
        if c[n - k:].min() <= p or c[-1] > p * (1 + max_ext):
            return None
        res["daysAgo"] = k
        res["distPct"] = round((c[-1] / p - 1) * 100, 2)
        res["extended"] = bool(c[-1] / p - 1 > ext_tag)
        if vol_need and res.get("lowVol"):
            for j in range(n - k, n):
                if _rv50(v[:j + 1]) >= vol_need and p < c[j] <= p * 1.05:
                    res["lowVol"] = False
                    break
        return res
    return None


def _pulse_walk(c, h, l, v, gain, cfg=CFG):
    """O'Neil market direction state machine, walked over the whole history so dates don't move:
    uptrend -> correction (8%+ off the high) -> rally attempt (first up day; an undercut restarts it)
    -> follow-through (day 4+, up `gain`+ on higher volume) -> confirmed uptrend."""
    n = len(c)
    st, peak_i = "up", int(np.argmax(h[:20]))
    low_i = d1 = ftd = None
    for k in range(20, n):
        if st in ("up", "confirmed"):
            if h[k] > h[peak_i]:
                peak_i = k
            if l[k] <= h[peak_i] * (1 - cfg["ftd_correction"]):
                st, low_i, d1 = "corr", k, None
        elif l[k] < l[low_i]:
            st, low_i, d1 = "corr", k, None
        if st in ("corr", "rally"):
            if d1 is None:
                rng = h[k] - l[k]
                if (k > low_i and c[k] > c[k - 1]) or (k == low_i and rng > 0 and (c[k] - l[k]) / rng >= 0.5):
                    st, d1 = "rally", k
            elif k >= d1 + 3 and c[k] / c[k - 1] - 1 >= gain and v[k] > v[k - 1]:
                st, ftd = "confirmed", k
                peak_i = low_i + int(np.argmax(h[low_i:k + 1]))
    return {"st": st, "peak_i": peak_i, "low_i": low_i, "d1": d1, "ftd": ftd}


def market_pulse(name: str, sym: str, df: pd.DataFrame, cfg=CFG) -> dict | None:
    """O'Neil market direction (specs/oneil.md section 4): rally attempt, Follow-Through Day, distribution and
    stalling days (ETF volume as proxy). The distribution count restarts at the follow-through and a day drops
    off after 25 sessions or once the index trades 6% above its close."""
    if df is None or len(df) < 80:
        return None
    c, h, l, v = (df[k].to_numpy(float) for k in ("Close", "High", "Low", "Volume"))
    dates = [str(pd.Timestamp(x).date()) for x in df.index]
    n = len(c)
    w = _pulse_walk(c, h, l, v, cfg["ftd_min_gain"], cfg)
    start = max(n - 25, (w["ftd"] + 1) if w["st"] == "confirmed" else 0)
    dist = stall = 0
    for k in range(start, n):
        if k + 1 < n and h[k + 1:].max() >= c[k] * (1 + cfg["dist_expire_gain"]):
            continue
        g, rng = c[k] / c[k - 1] - 1, h[k] - l[k]
        if g <= -cfg["dist_min_drop"] and v[k] > v[k - 1]:
            dist += 1
        elif (0 <= g <= 0.004 and v[k] > v[k - 1] and c[k] >= 0.97 * h[max(0, k - 24):k + 1].max()
              and rng > 0 and (c[k] - l[k]) / rng < 0.5):
            stall += 1
    pk = w["peak_i"]
    if w["st"] in ("corr", "rally"):
        decline = 1 - l[w["low_i"]] / h[pk]
    else:
        decline = 1 - l[pk:].min() / h[pk]
    out = {"name": name, "sym": sym, "distDays": int(dist), "stallDays": int(stall), "decline": round(decline * 100, 1),
           "lowDate": dates[w["low_i"]] if w["low_i"] is not None else None, "ftdDate": None, "rallyDay": None}
    if w["st"] == "corr":
        out["status"] = "Correction"
    elif w["st"] == "rally":
        out["status"], out["rallyDay"] = "Rally attempt", int(n - w["d1"])
    else:
        out["status"] = "Uptrend"
        if w["ftd"] is not None:
            f = w["ftd"]
            out["status"], out["ftdDate"] = "Confirmed uptrend", dates[f]
            out["ftdGain"] = round((c[f] / c[f - 1] - 1) * 100, 2)
            out["ftdDay"] = int(f - w["d1"] + 1)
            out["ftdStrong"] = bool(c[f] / c[f - 1] - 1 >= cfg["ftd_strong"])
        total = dist + stall
        if total >= cfg["dist_correction"]:
            out["status"] = "Correction likely"
        elif total >= cfg["dist_pressure"]:
            out["status"] = "Uptrend under pressure"
    if w["st"] in ("corr", "rally"):      # Minervini's 1% follow-through, shown beside O'Neil's
        m = _pulse_walk(c, h, l, v, cfg["ftd_minervini"], cfg)
        if m["st"] == "confirmed" and m["ftd"] is not None and m["ftd"] > w["low_i"]:
            out["mvFtdDate"] = dates[m["ftd"]]
            out["mvFtdGain"] = round((c[m["ftd"]] / c[m["ftd"] - 1] - 1) * 100, 2)
    return out


# --------------------------------------------------------------------------
# Technical pass (price/volume only)
# --------------------------------------------------------------------------
def _raw_rs(c, k=0):
    c = c[: len(c) - k] if k else c
    return 0.4 * ret(c, 63) + 0.2 * ret(c, 126) + 0.2 * ret(c, 189) + 0.2 * ret(c, 252)


def _mansfield(c, spy):
    """Mansfield relative strength (Weinstein): RS line vs its own 52-week average, in %. >0 = outperforming."""
    if spy is None:
        return None, None
    rl = c / spy
    def at(k):
        w = rl[len(rl) - 252 - k:len(rl) - k] if k else rl[-252:]
        w = w[np.isfinite(w)]
        x = rl[-1 - k]
        return (float(x / w.mean() - 1) * 100) if len(w) > 120 and np.isfinite(x) else None
    return at(0), at(20)


def _w_volume(v, i):
    """Weinstein's breakout volume tests on bar i (BOOK ch. 4). Any one passes. Returns the name of the test or None."""
    if i < 60:
        return None
    pw = v[i - 5:i].mean()
    if pw > 0 and v[i] > 2 * pw:
        return "2x prior week"
    base20 = v[i - 24:i - 4].mean()
    if base20 > 0 and v[i - 4:i + 1].sum() >= 2 * 5 * base20:
        return "breakout week 2x"
    prior40 = v[i - 59:i - 19].mean()
    if prior40 > 0 and v[i - 19:i + 1].mean() >= 2 * prior40 and v[i - 4:i + 1].sum() > v[i - 9:i - 4].sum():
        return "3-4 week build-up 2x"
    return None


def detect_weinstein(o, h, l, c, v, spy, cfg=CFG):
    """Stan Weinstein (specs/weinstein.md): Stage 2A breakout (W2B, long) and Stage 4 breakdown (W4B, short).
    Group health is applied later, in weinstein_groups(), once industries are known."""
    n = len(c)
    if n < 230:
        return {}
    s150, s200 = sma(c, 150), sma(c, 200)
    if not (np.isfinite(s150[-6]) and np.isfinite(s200[-1])):
        return {}
    out = {}
    mrs, mrs20 = _mansfield(c, spy)
    # His RS rule: never buy if RS is negative AND in poor shape; never short good RS (BOOK ch. 4, 7)
    rs_long = mrs is None or mrs > 0 or (mrs20 is not None and mrs > mrs20)
    rs_short = mrs is None or mrs < 0 or (mrs20 is not None and mrs < mrs20)
    mrs_r = None if mrs is None else round(mrs, 1)

    def base_at(i):
        """Longest sideways base (Stage 1 or 3) in the bars before i: flat 30-week MA that closes whip across."""
        best = None
        for B in cfg["w_base_windows"]:
            if i - B < 0:
                break
            mb = s150[i - B:i]
            if not np.all(np.isfinite(mb)):
                continue
            hb, lb, cb = h[i - B:i], l[i - B:i], c[i - B:i]
            depth = 1 - lb.min() / hb.max()
            side = np.sign(cb - mb)
            side = side[side != 0]
            crosses = int(np.sum(side[1:] != side[:-1])) if len(side) > 1 else 0
            if (depth <= cfg["w_base_max_depth"] and abs(mb[-1] / mb[0] - 1) <= cfg["w_ma_flat"]
                    and float(np.mean(np.abs(cb / mb - 1) <= cfg["w_near_ma"])) >= cfg["w_near_ma_share"]
                    and crosses >= cfg["w_min_crosses"]):
                best = (float(hb.max()), float(lb.min()), round(float(depth) * 100, 1), B)
        return best

    def gap_info(i):
        """Gap at or after the breakout bar i: a full gap (open above the prior high). Unfilled while no later low reaches it."""
        for j in range(i, n):
            if o[j] > h[j - 1]:
                return True, bool(l[j:].min() > h[j - 1])
        return False, False

    def prior_signal(i, long):
        """Days back to an earlier breakout (close over its base top on his volume rule) or breakdown (close under its
        base support) in the w_repeat_days before bar i. The base window can slide past an old breakout, so the same
        move can show up again as a 'new' breakout from a higher base. None = this is the first."""
        for j in range(i - 1, max(0, i - cfg["w_repeat_days"]) - 1, -1):
            bj = base_at(j)
            if bj and ((long and c[j] > bj[0] and _w_volume(v, j)) or (not long and c[j] < bj[1])):
                return i - j
        return None

    ma_up = s150[-1] >= s150[-6] * 0.998          # no longer declining (rounding noise allowed)
    ma_rising = s150[-1] > s150[-6] * 1.002
    vol50 = lambda i: round(float(v[i] / v[i - 50:i].mean()), 1) if v[i - 50:i].mean() > 0 else None

    # ---- Stage 2A breakout (long) ----
    for k in range(1, cfg["w_recent"] + 1):
        i = n - k
        bo = base_at(i)
        if not bo or not c[i] > bo[0]:
            continue
        test = _w_volume(v, i)
        if test and c[-1] > s150[-1] and c[-1] > s200[-1] and ma_up and c[-1] >= bo[0] * (1 - cfg["w_setup_gap"]) and rs_long:
            gap, unfilled = gap_info(i)
            prev = prior_signal(i, True)
            out["W2B"] = {"repeat": prev is not None, "prevDaysAgo": prev,
                          "state": "breakout" if k == 1 else "hit", "pivot": round(bo[0], 2), "baseLow": round(bo[1], 2),
                          "baseDepth": bo[2], "baseDays": bo[3], "volTest": test, "vol": vol50(i), "daysAgo": k - 1,
                          "mrs": mrs_r, "gap": gap, "gapUnfilled": unfilled}
        break                    # a breakout without volume is one he avoids: not listed
    if "W2B" not in out:
        bo = base_at(n - 1)      # base through yesterday, so today's high can't move the pivot
        if (bo and bo[0] * (1 - cfg["w_setup_gap"]) <= c[-1] <= bo[0] and c[-1] > s150[-1] and ma_up and rs_long):
            out["W2B"] = {"state": "setup", "pivot": round(bo[0], 2), "baseLow": round(bo[1], 2), "baseDepth": bo[2],
                          "baseDays": bo[3], "distPct": round((c[-1] / bo[0] - 1) * 100, 2), "mrs": mrs_r}
            # Already closed over an earlier base top (most often without his volume), and the pivot has since moved
            # up to the new high. Tagged so it doesn't read as a fresh base.
            for j in range(n - 2, max(0, n - 1 - cfg["w_failed_days"]) - 1, -1):
                bj = base_at(j)
                if bj and c[j] > bj[0]:
                    out["W2B"].update({"failedBo": int(n - 1 - j), "failedPivot": round(bj[0], 2),
                                       "failedVol": bool(_w_volume(v, j))})
                    break

    # ---- Stage 4 breakdown (short). Volume is nice to have, not needed. 4B (late) declines are left out. ----
    st = (weinstein_stage(c) or {}).get("stage")
    if st != "4B":
        for k in range(1, cfg["w_recent"] + 1):
            i = n - k
            bo = base_at(i)
            if not bo or not c[i] < bo[1]:
                continue
            if c[-1] < s150[-1] and c[-1] < s200[-1] and c[-1] <= bo[1] * (1 + cfg["w_setup_gap"]) and rs_short:
                prev = prior_signal(i, False)
                out["W4B"] = {"repeat": prev is not None, "prevDaysAgo": prev,
                              "state": "breakout" if k == 1 else "hit", "support": round(bo[1], 2), "baseTop": round(bo[0], 2),
                              "baseDepth": bo[2], "baseDays": bo[3], "vol": vol50(i), "daysAgo": k - 1, "mrs": mrs_r,
                              "maRising": bool(ma_rising)}
            break
        if "W4B" not in out:
            bo = base_at(n - 1)
            if bo and bo[1] <= c[-1] <= bo[1] * (1 + cfg["w_setup_gap"]) and c[-1] < s150[-1] and rs_short:
                out["W4B"] = {"state": "setup", "support": round(bo[1], 2), "baseTop": round(bo[0], 2), "baseDepth": bo[2],
                              "baseDays": bo[3], "distPct": round((c[-1] / bo[1] - 1) * 100, 2), "mrs": mrs_r,
                              "maRising": bool(ma_rising)}

    # ---- Failing rally (short, spec §3.5): after a recent support break, a rally back up to the 50- or 200-day
    # fails. His stop is close: a close back above that average. ----
    if "W4B" not in out and c[-1] < s200[-1] and rs_short:
        s50 = sma(c, 50)
        fail = None
        for k in range(1, cfg["w_fr_days"] + 1):          # most recent failure first
            f = n - k
            rng = h[f] - l[f]
            if rng <= 0 or (c[f] - l[f]) / rng >= 0.5:      # must close in the lower half of the day
                continue
            for name, ma in (("50-day", s50), ("200-day", s200)):
                if not (np.isfinite(ma[f]) and np.isfinite(ma[f - 25]) and h[f] >= ma[f] * (1 - cfg["w_fr_near"])
                        and c[f] < ma[f] and c[-1] < ma[-1] and c[-1] <= c[f] * 1.02):
                    continue
                U, F = cfg["w_fr_under"], cfg["w_fr_fresh"]
                if (ma[f] < ma[f - 5]                                        # a falling average ("declining 50-day")
                        and (c[f - U:f] / ma[f - U:f]).min() <= 1 - cfg["w_fr_stretch"]   # rallied up from well below
                        and not (c[f - U:f] > ma[f - U:f]).any()                 # stayed under it the whole time
                        and not (h[f - F:f] >= ma[f - F:f] * (1 - cfg["w_fr_near"])).any()):   # first test in 10 days
                    fail = (f, name, ma)
                    break
            if fail:
                break
        if fail:
            f, name, ma = fail
            brk = None
            for i in range(n - cfg["w_fr_lookback"], n - cfg["w_fr_days"]):   # first support break in the window, before the rally
                bo = base_at(i)
                if bo and c[i] < bo[1] and (i < 1 or c[i - 1] >= bo[1]):
                    brk = (i, bo)
                    break
            if brk:
                i, bo = brk
                out["W4B"] = {"state": "breakout" if f == n - 1 else "hit", "type": "rally", "ma": name,
                              "maLevel": round(float(ma[-1]), 2), "maFalling": bool(ma[-1] < ma[-6]),
                              "rallyHigh": round(float(h[f]), 2), "daysAgo": int(n - 1 - f),
                              "support": round(bo[1], 2), "baseTop": round(bo[0], 2), "baseDays": bo[3],
                              "baseDepth": bo[2], "brokeDaysAgo": int(n - 1 - i), "mrs": mrs_r}
    # His stage for the badge itself (specs/weinstein.md rows 30-31). The bases above need a flat 30-week MA, so a
    # setup is still Stage 1 (1B) until it closes above the base top, a breakout from it is 2A, and a close under a
    # Stage 3 top's support (and the 200-day) is 4A. The stock-wide stage (weinstein_stage) is left as it is.
    if "W2B" in out:
        out["W2B"]["stage"] = "1B" if out["W2B"]["state"] == "setup" else "2A"
    if "W4B" in out:
        x = out["W4B"]
        if x.get("type") == "rally":      # a failing rally after a support break is a Stage 4 short; 4B only if already late
            x["stage"] = "4B" if st == "4B" else "4A"
        elif x["state"] == "setup":
            x["stage"] = "3A" if c[-1] > s150[-1] else "3B"
        else:
            x["stage"] = "4A"
    return out


def weinstein_groups(stocks: list[dict], uni: list[dict], profiles: dict, cfg=CFG) -> list[dict]:
    """Weinstein's group rule: don't buy a stock in a weak group, don't short one in a strong group.
    Group health = % of the group's stocks (core universe) in Stage 1 or 2. Industry, or its sector if too few."""
    from collections import defaultdict
    ind, sec = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for u in uni:
        p = profiles.get(u["ticker"]) or {}
        st = u.get("stage") or ""
        if not st:
            continue
        ok = st[0] in "12"
        for key, d in ((p.get("industry"), ind), (p.get("sector"), sec)):
            if key:
                d[key][0] += ok
                d[key][1] += 1
    for s in stocks:
        b = s["badges"]
        if "W2B" not in b and "W4B" not in b:
            continue
        g = ind.get(s.get("industry")) if s.get("industry") else None
        name = s.get("industry")
        if not g or g[1] < cfg["w_group_min"]:
            g, name = (sec.get(s.get("sector")) if s.get("sector") else None), s.get("sector")
        if not g or g[1] < cfg["w_group_min"]:
            continue                       # group unknown: keep it, the badge shows no group reading
        pct = round(100 * g[0] / g[1])
        for code in ("W2B", "W4B"):
            if code in b:
                b[code]["group"], b[code]["groupPct"] = name, pct
        if "W2B" in b and pct < cfg["w_group_healthy"]:
            b.pop("W2B")
        if "W4B" in b and pct >= cfg["w_group_healthy"]:
            b.pop("W4B")
    return [s for s in stocks if s["badges"]]


def normal_adr(h, l, c, n: int) -> float:
    """Normal ADR %: the average daily range (high - low) over n days, as a percent of the last close."""
    return float((h[-n:] - l[-n:]).mean() / c[-1]) * 100


def quiet_adr(h, l, c, cfg=CFG) -> dict | None:
    """Too quiet to trade (agreed buyouts sit just under the offer; some ETFs barely move). Returns the ADR that
    failed and its window, or None. Gaps don't show up in ADR, so a sleepy stock that jumps today is kept."""
    move = np.abs(c[-cfg["quiet_days"]:] / c[-cfg["quiet_days"] - 1:-1] - 1)
    if move[-1] >= cfg["quiet_wake"]:
        return None
    windows = [cfg["quiet_days"]] + (list(cfg["quiet_backup"]) if move.max() < cfg["quiet_wake"] else [])
    for n in windows:
        a = normal_adr(h, l, c, n)
        if a < cfg["quiet_adr"]:
            return {"adr": round(a, 2), "days": n}
    return None


def technical_pass(bars: dict[str, pd.DataFrame], names: dict[str, str], cfg=CFG, bench: pd.DataFrame | None = None,
                   qqq: pd.DataFrame | None = None):
    """bench = SPY bars, used for the RS line and down-day strength; qqq = QQQ bars (Kell's weak-index exception).

    Each stock is checked only against the traders whose universe it fits:
      core  = $10+, $10M+/day, 130+ bars, not an ETF (every scan without its own floors; $1B cap later)
      qm    = Qullamaggie: $10+, $10M+/day, not an ETF, no market cap floor
      sb    = Stockbee: $10+, 100k+ shares today or on each of the last 3 days, ETFs included
      mv    = Minervini: $10+ ($12 applied later), 100k+ shares a day (20-day average), 130+ bars, not an ETF,
              no dollar volume or market cap floor
    """
    bclose = bench["Close"] if bench is not None and len(bench) else None
    qqq_below200 = False
    if qqq is not None and len(qqq) >= 200:
        qc = qqq["Close"].to_numpy(float)
        qqq_below200 = bool(qc[-1] < sma(qc, 200)[-1])
    rows = []
    for t, df in bars.items():
        if len(df) < cfg["min_bars_loose"]:
            continue
        o, h, l, c, v = (df[k].to_numpy(float) for k in ("Open", "High", "Low", "Close", "Volume"))
        if not c[-1] > 0:
            continue
        dv20 = float((c[-20:] * v[-20:]).mean())
        is_etf = t in ETF_SET
        core = (not is_etf and len(df) >= cfg["min_bars"] and c[-1] >= cfg["min_price"]
                and dv20 >= cfg["min_dollar_vol"])
        qm = not is_etf and c[-1] >= cfg["qm_min_price"] and dv20 >= cfg["qm_min_dollar_vol"]
        sb = c[-1] >= cfg["sb_min_price"] and (v[-1] > cfg["sb4_min_vol"] or v[-4:-1].min() >= cfg["sb_min_vol3"])
        mv = (not is_etf and len(df) >= cfg["min_bars"] and c[-1] >= cfg["min_price"]
              and float(v[-20:].mean()) >= cfg["mv_min_shares"])
        if not (core or qm or sb or mv):
            continue
        rows.append({
            "ticker": t, "name": names.get(t, ""), "o": o, "h": h, "l": l, "c": c, "v": v,
            "date": df.index[-1], "dates": df.index, "dv20": dv20, "core": core, "qm": qm, "sb": sb, "mv": mv, "etf": is_etf,
            "avgShares": float(v[-20:].mean()), "wk": None,
            "adr": float((h[-20:] / l[-20:]).mean() - 1) * 100,
            "r1d": ret(c, 1), "r1w": ret(c, 5), "r1": ret(c, 21), "r3": ret(c, 63), "r6": ret(c, 126),
            "rsRaw": _raw_rs(c), "raw5": _raw_rs(c, 5), "raw20": _raw_rs(c, 20),
            "atrRatio": atr(h, l, c, 5) / max(atr(h, l, c, 20), 1e-9),
            "spy": bclose.reindex(df.index).ffill().to_numpy(float) if bclose is not None else None,
        })
    if not rows:
        return [], 0, None, []
    df = pd.DataFrame(rows)
    core = df[df["core"]]
    if core.empty:
        return [], 0, None, []
    # Ranks are taken within the core universe (so the other traders' lists don't change); stocks outside it
    # are placed on the core distribution.
    for col, raw in (("rs", "rsRaw"), ("rs5", "raw5"), ("rs20", "raw20")):
        dist = np.sort(core[raw].to_numpy(float))
        df[col] = np.clip(np.round(np.searchsorted(dist, df[raw].to_numpy(float)) / len(dist) * 98 + 1), 1, 99)
        df.loc[df["core"], col] = pct_rank(core[raw])
    for col, raw in (("p1d", "r1d"), ("p1w", "r1w"), ("p1m", "r1")):
        df[col] = 0.0
        df.loc[df["core"], col] = pct_rank(core[raw])
    # Qullamaggie momentum rank: gain from the lowest low over 22 / 67 / 126 days, ranked only among stocks that
    # pass his liquidity filter and the 5% ADR cutoff (qullamaggie.md §2)
    df["qmMom"] = 0.0
    pool = df["qm"] & (df["adr"] >= cfg["kq_min_adr"])
    if pool.any():
        ranks = []
        for nwin in cfg["kq_mom_windows"]:
            g = df.loc[pool].apply(lambda r: float(r["c"][-1] / r["l"][-nwin:].min() - 1), axis=1)
            ranks.append(pct_rank(g))
        df.loc[pool, "qmMom"] = pd.concat(ranks, axis=1).max(axis=1)
    as_of = str(pd.Timestamp(df["date"].max()).date())
    uni = [{"ticker": r["ticker"], "close": float(r["c"][-1]), "r1d": r["r1d"], "r1w": r["r1w"], "r1": r["r1"],
            "rs": int(r["rs"]), "rsRaw": r["rsRaw"], "stage": (weinstein_stage(r["c"]) or {}).get("stage", "")}
           for r in df[df["core"]].to_dict("records")]
    n_core = int(df["core"].sum())

    out = []
    for r in df.to_dict("records"):
        o, h, l, c, v = r["o"], r["h"], r["l"], r["c"], r["v"]
        rs = r["rs"]
        s50, s150, s200 = sma(c, 50), sma(c, 150), sma(c, 200)
        hi52, lo52 = float(h[-252:].max()), float(l[-252:].min())
        b: dict[str, dict] = {}
        rs_line, dds, rs_line_vs_high = None, None, None
        on_cand = tml_cand = False

        # ---- Qullamaggie (his universe) ----
        if r["qm"]:
            if r["qmMom"] >= cfg["kq_min_mom_pct"]:
                kq = detect_kq(o, h, l, c, v, r["adr"], cfg)
                if kq:
                    kq["momRank"] = int(r["qmMom"])
                    b["KQ"] = kq
            ps = detect_pshort(o, h, l, c, v, r["adr"], cfg)
            if ps:
                b["PSHORT"] = ps
            ep = detect_ep(o, h, l, c, v, r["adr"], cfg)
            if ep:
                ep["date"] = str(pd.Timestamp(r["dates"][ep.pop("idx")]).date())
                b["EP"] = ep

        # ---- Stockbee (his universe, ETFs included) ----
        if r["sb"]:
            ti = ti65(c)
            for code, res in (("SB4", detect_sb_burst(o, h, l, c, v, ti, cfg)), ("SBA", detect_sba(o, h, l, c, v, ti, cfg)),
                              ("SBW", detect_sbw(c, v, cfg)), ("SB9", detect_sb9(o, h, l, c, v, cfg)),
                              ("SBS", detect_sbs(o, h, l, c, v, ti, cfg))):
                if res:
                    b[code] = res

        g1 = c[-1] / c[-2] - 1
        gw = c[-1] / c[-6] - 1
        spy = r["spy"]
        rl10 = None
        if spy is not None and np.isfinite(spy[-1]) and spy[-1] > 0 and len(c) >= 80:
            rl10 = sma(c / spy, 10)

        # ---- Minervini (his universe: 100k+ shares, no cap floor; specs/minervini.md) ----
        if r["mv"]:
            mm = None
            if len(c) >= 222 and not np.isnan(s200[-22]):
                if (c[-1] > s150[-1] and c[-1] > s200[-1] and s150[-1] > s200[-1]
                        and s200[-1] > s200[-22] and s50[-1] > s150[-1] and c[-1] > s50[-1]
                        and c[-1] >= lo52 * (1 + cfg["mm_above_low"])
                        and c[-1] >= hi52 * (1 - cfg["mm_from_high"]) and rs >= cfg["mm_min_rs"]):
                    months = 1          # 200-day rising for 1-5 months, checked at each 21-bar step
                    for j in range(2, 6):
                        if len(c) >= 200 + 21 * j and s200[-1 - 21 * (j - 1)] > s200[-1 - 21 * j]:
                            months = j
                        else:
                            break
                    mm = {"state": "breakout" if months >= 5 else "hit", "months": months,
                          "fromHigh": round((c[-1] / hi52 - 1) * 100, 1),
                          "aboveLow": round((c[-1] / lo52 - 1) * 100, 1), "rs90": bool(rs >= cfg["mm_rs_tag"])}
                    if rl10 is not None and np.isfinite(rl10[-66]):
                        mm["rs6w"] = bool(rl10[-1] > rl10[-31])
                        mm["rs13w"] = bool(rl10[-1] > rl10[-66])
                    b["MM"] = mm
            if mm:      # VCP needs the full Trend Template
                vcp = (detect_vcp(o, h, l, c, v, r["adr"], cfg, spy=spy)
                       or held_breakout(detect_vcp, o, h, l, c, v, cfg, max_ext=cfg["mm_max_ext"],
                                        ext_tag=cfg["mm_max_ext"], adr=r["adr"], spy=spy))
                if vcp:
                    b["VCP"] = vcp
            pp = (detect_pp(o, h, l, c, v, r["adr"], cfg)
                  or held_breakout(detect_pp, o, h, l, c, v, cfg, max_ext=cfg["mm_max_ext"],
                                   ext_tag=cfg["mm_max_ext"], adr=r["adr"]))
            if pp:
                b["PP"] = pp

        if r["core"]:

            # ---- Oliver Kell: buy setups / warnings $20+, $50M+/day, 1M+ shares; Bull Snort $20+, 500k+ shares ----
            buy_ok = (c[-1] >= cfg["kell_min_price"] and r["dv20"] >= cfg["kell_min_dvol"]
                      and r["avgShares"] >= cfg["kell_min_avg_shares"])
            snort_ok = c[-1] >= cfg["kell_snort_min_price"] and r["avgShares"] >= cfg["kell_snort_min_shares"]
            if buy_ok or snort_ok:
                wk = weekly_info(pd.DataFrame({"High": h, "Low": l, "Close": c}, index=r["dates"])) if buy_ok else None
                kb = detect_kell(o, h, l, c, v, r["adr"], cfg, wk=wk, qqq_below200=qqq_below200,
                                 buy_ok=buy_ok, snort_ok=snort_ok)
                if rs < cfg["kell_min_rs"]:
                    kb.pop("KELL", None)          # buy setups: leaders only (ours). Bull Snort has no RS gate.
                b.update(kb)

            # ---- O'Neil bases (specs/oneil.md): RS 80+ and within 15% of the 52-week high ----
            if rs >= cfg["on_min_rs"] and c[-1] >= hi52 * (1 - cfg["on_from_high"]):
                for code, fn, kw in (("CWH", detect_cwh, {"spy": spy}), ("FB", detect_fb, {})):
                    res = fn(o, h, l, c, v, cfg, **kw) or held_breakout(
                        fn, o, h, l, c, v, cfg, max_ext=cfg["oneil_max_ext"], ext_tag=cfg["oneil_ext"],
                        vol_need=cfg["oneil_bo_vol"], **kw)
                    if res:
                        b[code] = res
            # ---- Weinstein ----
            b.update(detect_weinstein(o, h, l, c, v, r["spy"], cfg))
            peg = detect_peg(o, h, l, c, v, cfg)
            if peg:
                peg["date"] = str(pd.Timestamp(r["dates"][peg.pop("idx")]).date())
                b["PEG"] = peg

            # ---- 97 Club, 52-week highs, highest volume ----
            if min(r["p1w"], r["p1m"]) >= cfg["c97_pct"]:
                b["97C"] = {"state": "hit", "p1d": int(r["p1d"]), "p1w": int(r["p1w"]), "p1m": int(r["p1m"])}
            hi_idx = int(np.argmax(h[-252:]))
            days_since_high = min(252, len(h)) - 1 - hi_idx
            if days_since_high < cfg["w52_days"]:
                b["52W"] = {"state": "hit", "daysAgo": int(days_since_high), "high": round(hi52, 2)}
            if v[-1] >= v[-252:].max():
                b["HV"] = {"state": "hit", "years": 1, "volM": round(v[-1] / 1e6, 1)}

            # ---- Relative strength ----
            rs_d20 = int(rs - r["rs20"])
            if rs >= cfg["rsup_min_rs"] and rs_d20 >= cfg["rsup_min_gain"]:
                b["RSUP"] = {"state": "hit", "from": int(r["rs20"]), "gain": rs_d20}
            if spy is not None and np.isfinite(spy[-1]) and spy[-1] > 0:
                rl = c / spy
                win = rl[-252:]
                win = win[np.isfinite(win)]
                if len(win) > 60:
                    rl_hi = float(win.max())
                    if rl[-1] >= rl_hi * 0.999:
                        price_gap = 1 - c[-1] / hi52
                        lead = bool(price_gap >= cfg["rsnh_lead_gap"])
                        b["RSNH"] = {"state": "breakout" if lead else "hit", "lead": lead,
                                     "priceFromHigh": round(-price_gap * 100, 1)}
                    tail = rl[-60:]
                    rs_line = [round(float(x / tail[0] * 100), 2) if np.isfinite(x) else None for x in tail]
                    rs_line_vs_high = round((rl[-1] / rl_hi - 1) * 100, 1)
                sr = c[-25:] / c[-26:-1] - 1
                mr = spy[-25:] / spy[-26:-1] - 1
                mask = mr <= -cfg["dds_market_drop"]
                nd = int(mask.sum())
                if nd >= 1:
                    cap = float(sr[mask].sum() / mr[mask].sum() * 100)
                    dds = {"days": nd, "upDays": int((sr[mask] > 0).sum()), "capture": round(cap),
                           "stockSum": round(float(sr[mask].sum()) * 100, 1), "spySum": round(float(mr[mask].sum()) * 100, 1)}
                    if nd >= cfg["dds_min_days"] and cap <= cfg["dds_max_capture"] and c[-1] > s50[-1] and rs >= cfg["rsup_min_rs"]:
                        b["DDS"] = {"state": "hit", **dds}

            on_cand = (c[-1] >= hi52 * (1 - cfg["on_from_high"]) and rs >= cfg["on_min_rs"]
                       and c[-1] > s50[-1])
            tml_cand = r["dv20"] >= cfg["tml_dollar_vol"] and rs >= cfg["tml_min_rs"] and c[-1] > s50[-1]
        if not b and not on_cand and not tml_cand:
            continue

        pivot = (b.get("KQ", {}).get("pivot") or b.get("VCP", {}).get("pivot") or b.get("CWH", {}).get("pivot")
                 or b.get("FB", {}).get("pivot") or b.get("PP", {}).get("pivot") or b.get("W2B", {}).get("pivot")
                 or b.get("PEG", {}).get("gapHigh") or float(h[-21:-1].max()))
        adr_px = c[-1] * r["adr"] / 100
        dist_adr = (c[-1] - pivot) / adr_px if adr_px > 0 else 9
        prox = 100 * min(max(1 - abs(dist_adr) / 3, 0), 1)
        tight = 100 * min(max(1.25 - r["atrRatio"], 0), 1)
        score = int(round(min(max(0.45 * rs + 0.35 * prox + 0.20 * tight, 1), 99)))

        out.append({
            "ticker": r["ticker"], "name": r["name"],
            "close": round(float(c[-1]), 2), "chg": round(g1 * 100, 2),
            "weekChg": round(gw * 100, 1), "dollarVol": round(r["dv20"] / 1e6, 1), "co": round(float(c[-1] - o[-1]), 2),
            "etf": bool(r["etf"]), "universe": [k for k in ("core", "qm", "sb", "mv") if r[k]],
            "adr": round(r["adr"], 2), "rs": int(rs), "score": score,
            "pivot": round(float(pivot), 2), "pivotDistAdr": round(float(dist_adr), 2),
            "tightness": int(round(tight)),
            "ret1m": round(r["r1"] * 100, 1), "ret3m": round(r["r3"] * 100, 1),
            "stage": weinstein_stage(c),
            "rs5": int(r["rs5"]), "rs20": int(r["rs20"]), "rsLine": rs_line, "downDays": dds,
            "rsLineVsHigh": rs_line_vs_high if rs_line else None,
            "fromHigh": round((c[-1] / hi52 - 1) * 100, 1),
            "rvol": round(float(v[-1] / v[-51:-1].mean()), 2) if v[-51:-1].mean() > 0 else None,
            "ext10": round((c[-1] / ema(c, 10)[-1] - 1) * 100, 1),
            "ext20": round((c[-1] / ema(c, 20)[-1] - 1) * 100, 1),
            "ext50": round((c[-1] / s50[-1] - 1) * 100, 1) if np.isfinite(s50[-1]) else None,
            "ext200": round((c[-1] / s200[-1] - 1) * 100, 1) if np.isfinite(s200[-1]) else None,
            "gapPct": round((o[-1] / c[-2] - 1) * 100, 1) if c[-2] > 0 else None,
            "floatM": None, "ipoDays": None, "epsG": None, "salesG": None, "opt": None,
            "_firstBar": str(pd.Timestamp(r["dates"][0]).date()),
            "shortFloat": None, "shortRatio": None, "newIn": [], "isNew": False,
            "sector": None, "industry": None, "sectorEtf": None, "marketCap": None, "erDays": None,
            "badges": b, "_on": on_cand, "_tml": tml_cand, "_quiet": quiet_adr(h, l, c, cfg),
            "_rsDown": bool(rl10 is not None and np.isfinite(rl10[-66]) and rl10[-1] < rl10[-66]),
            "spark": [round(float(x), 2) for x in c[-60:]],
        })
    return out, n_core, as_of, uni


def apply_info(cands: list[dict], info: dict[str, dict], as_of: str, etf_chg: dict, cfg=CFG,
               profiles: dict | None = None):
    asof_d = dt.date.fromisoformat(as_of)
    profiles = profiles or {}
    keep = []
    for s in cands:
        i = dict(profiles.get(s["ticker"]) or {})
        i.update({k: v for k, v in (info.get(s["ticker"]) or {}).items() if v is not None})
        mc = i.get("marketCap") or (i["shares"] * s["close"] if i.get("shares") else None)
        if mc and mc < cfg["min_mcap"]:
            # Under $1B: only the traders with no market cap floor keep their badges (Qullamaggie, Stockbee,
            # Minervini, Weinstein)
            for code in [c for c in s["badges"] if c not in NO_MCAP_CODES]:
                s["badges"].pop(code)
            s["_on"] = s["_tml"] = False
        s["marketCap"] = round(mc / 1e9, 2) if mc else None
        ps = s["badges"].get("PSHORT")
        if ps:                        # Qullamaggie: 50%+ run for larger caps, 300%+ for small caps
            small = bool(mc and mc < cfg["ps_small_cap"])
            ps["cap"] = "small" if small else ("large" if mc else "unknown")
            if small and ps["run"] < cfg["ps_small_run"] * 100:
                s["badges"].pop("PSHORT")
        s["sector"], s["industry"] = i.get("sector"), i.get("industry")
        if i.get("name") and not s["name"]:
            s["name"] = i["name"]
        etf = SECTOR_ETF.get(s["sector"] or "")
        if etf:
            s["sectorEtf"] = {"sym": etf, "chg": etf_chg.get(etf)}
        for ts in i.get("earningsTs") or []:
            d = (dt.datetime.fromtimestamp(ts, dt.timezone.utc).date() - asof_d).days
            if 0 <= d <= cfg["er_max_days"]:
                s["erDays"] = d
                break
        if i.get("shortFloat") is not None:
            s["shortFloat"] = round(i["shortFloat"] * 100, 1)
        if i.get("shortRatio") is not None:
            s["shortRatio"] = round(i["shortRatio"], 1)
        # Yahoo's float is in home-market shares for many foreign stocks (ARGX, RELX): more than the whole company, so blank
        total = i.get("shares") or (mc / s["close"] if mc and s["close"] else None)
        if i.get("floatShares") and not (total and i["floatShares"] > max(total, (mc or 0) / s["close"]) * 1.02):
            s["floatM"] = round(i["floatShares"] / 1e6, 1)
        # Days since the first trade: Yahoo's first-trade date, else the first saved bar when history starts
        # well after the download window (a recent listing)
        first = None
        if i.get("ipoTs"):
            # Epoch arithmetic, not fromtimestamp: Windows refuses dates before 1970 (old listings have
            # negative timestamps), which stopped the PC scan on 2026-12-19
            try:
                ts = float(i["ipoTs"])
                ts = ts / 1000 if abs(ts) > 1e11 else ts       # milliseconds, just in case
                first = (dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=ts)).date()
            except (TypeError, ValueError, OverflowError):
                first = None
        elif s.get("_firstBar"):
            fb = dt.date.fromisoformat(s["_firstBar"])
            if (asof_d - fb).days < cfg["history_days"] - 30:
                first = fb
        if first:
            s["ipoDays"] = max((asof_d - first).days, 0)
        eps, sales = i.get("epsGrowth"), i.get("salesGrowth")
        roe = i.get("roe")
        # O'Neil's earnings test is per share (his C). Yahoo's earningsQuarterlyGrowth is net income, so use the
        # per-share figure when fetch_eps_per_share found one; otherwise fall back and say so on the card.
        ps_eps = i.get("epsPS")
        on_eps = ps_eps["growth"] if ps_eps else eps
        on_basis = "per share" if ps_eps else "net income"
        if on_eps is not None:        # latest quarter vs a year ago, for the EPS growth filter
            s["epsG"] = round(on_eps * 100)
        if sales is not None:
            s["salesG"] = round(sales * 100)
        if s["_on"] and on_eps is not None and sales is not None \
                and on_eps >= cfg["on_eps_growth"] and sales >= cfg["on_sales_growth"]:
            s["badges"]["ON"] = {"state": "hit", "epsGrowth": round(on_eps * 100), "salesGrowth": round(sales * 100),
                                 "epsBasis": on_basis,
                                 "roe": round(roe * 100) if roe is not None else None,
                                 "rs87": bool(s["rs"] >= cfg["on_rs_tag"]), "lowBase": bool(on_eps > cfg["on_low_base"]),
                                 "rsLineDown": s.get("_rsDown", False)}
        # O'Neil: a base counts as CAN SLIM when earnings and sales growth also pass (a tag that sorts first, not a filter)
        canslim = bool(on_eps is not None and sales is not None and on_eps >= cfg["on_eps_growth"]
                       and sales >= cfg["on_sales_growth"])
        for code in ("CWH", "FB"):
            if code in s["badges"]:
                s["badges"][code]["canslim"] = canslim
                s["badges"][code]["epsGrowth"] = round(on_eps * 100) if on_eps is not None else None
                s["badges"][code]["epsBasis"] = on_basis
                s["badges"][code]["salesGrowth"] = round(sales * 100) if sales is not None else None
        if s["_tml"] and sales is not None and sales >= cfg["tml_sales_growth"]:
            s["badges"]["TML"] = {"state": "hit", "salesGrowth": round(sales * 100), "dollarVol": s["dollarVol"]}
        er = s["erDays"]
        for code in ("VCP", "PP"):   # Minervini: earnings soon = smaller size or wait (flag only)
            if code in s["badges"]:
                s["badges"][code]["erSoon"] = bool(er is not None and er <= cfg["sb_er_flag_days"])
        # Qullamaggie: never buy a breakout within 3 days of earnings
        if "KQ" in s["badges"] and er is not None and er <= cfg["kq_er_days"]:
            s["badges"].pop("KQ")
        # Stockbee: skip if earnings is tomorrow; flag within about 5 trading days
        for code in ("SB4", "SBA", "SBS"):
            if code in s["badges"] and er is not None and not (code == "SBS" and s["badges"]["SBS"]["type"] == "9M"):
                if er <= cfg["sb_er_skip_days"]:
                    s["badges"].pop(code)
                elif er <= cfg["sb_er_flag_days"]:
                    s["badges"][code]["erSoon"] = True
        ep = s["badges"].get("EP")
        if ep:                        # Qullamaggie wants big EPS / sales growth on earnings EPs (shown, not a filter)
            ep["epsGrowth"] = round(eps * 100) if eps is not None else None
            ep["salesGrowth"] = round(sales * 100) if sales is not None else None
            ep["growth"] = bool((eps or 0) >= cfg["ep_growth_tag"] or (sales or 0) >= cfg["ep_growth_tag"])
        if s["badges"]:
            keep.append(s)
    return keep


def kell_focus(stocks: list[dict], groups: dict, cfg=CFG) -> None:
    """Pick the best Kell buy setups (max 12): RS, industry group strength, tightness and
    closeness to the trigger. Earnings within a few days pushes a stock down the list."""
    ind_score = {ind["name"]: ind["score"] for sec in (groups or {}).get("sectors", [])
                 for th in sec["themes"] for ind in th["industries"]}
    ranked = []
    for s in stocks:
        k = s["badges"].get("KELL")
        if not k or s["score"] < cfg["kell_focus_min_score"]:
            continue
        grp = ind_score.get(s.get("industry"), 50.0)
        adr_px = s["close"] * s["adr"] / 100
        trig = k.get("trigger") or s["close"]
        d = abs(s["close"] - trig) / adr_px if adr_px > 0 else 3
        prox = 100 * max(0.0, 1 - d / 3)
        tight = s.get("tightness", 50)
        if k["phase"] in ("BB", "WB"):
            lim = cfg["kell_bb_max_depth"] if k["phase"] == "BB" else cfg["kell_wb_max_depth"]
            tight = max(tight, 100 * (1 - k["baseDepth"] / (lim * 100)))
        fs = 0.30 * s["rs"] + 0.20 * grp + 0.15 * tight + 0.15 * prox + 0.20 * s["score"]
        er = s.get("erDays")
        er_soon = er is not None and er <= cfg["kell_focus_er_days"]
        if er_soon:
            fs -= 30
        ranked.append((fs, s, grp, prox, er_soon))
    ranked.sort(key=lambda x: -x[0])
    for i, (fs, s, grp, prox, er_soon) in enumerate(ranked[: cfg["kell_focus_n"]]):
        k = s["badges"]["KELL"]
        s["badges"]["KFOCUS"] = {"state": k["state"], "phase": k["phase"], "rank": i + 1,
                                 "focus": int(round(fs)), "group": int(round(grp)),
                                 "prox": int(round(prox)), "trigger": k.get("trigger"), "erSoon": er_soon}


def cap_per_scan(stocks: list[dict], cfg=CFG, removed: list | None = None) -> list[dict]:
    """Price floors, the too-quiet rule, then the top per_scan_max of each scan. `removed` (if given) is filled with
    the too-quiet stocks that would have made a list, so the page can show what was left out."""
    for s in stocks:
        for code, floor in cfg["min_price_by_scan"].items():
            if code in ON_CODES and EXCHANGES.get(s["ticker"], "NASDAQ") != "NASDAQ":
                floor = max(floor, cfg["on_nyse_price"])     # O'Neil: $20+ for NYSE stocks
            if s["close"] < floor:
                s["badges"].pop(code, None)
    stocks = [s for s in stocks if s["badges"]]
    sort_key = {   # Stockbee sorts his breakout lists by close minus open (biggest first), the study list by gain
        "SB4": lambda s: (-s["co"], -s["score"]), "SB9": lambda s: (-s["co"], -s["score"]),
        "SBW": lambda s: (-s["badges"]["SBW"]["weekChg"], -s["score"]),
        "SBS": lambda s: (s["co"], s["score"]),   # his breakdowns: biggest drop from the open first
        # O'Neil: CAN SLIM bases first, then RS
        "CWH": lambda s: (not s["badges"]["CWH"].get("canslim"), -s["rs"], -s["score"]),
        "FB": lambda s: (not s["badges"]["FB"].get("canslim"), -s["rs"], -s["score"]),
    }
    for code in SHORT_CODES:      # short lists keep the weakest stocks (lowest Setup score, then RS)
        sort_key.setdefault(code, lambda s: (s["score"], s["rs"]))

    def pick(pool):
        chosen = set()
        for code, _ in SCANS:
            members = sorted((s for s in pool if code in s["badges"]),
                             key=sort_key.get(code, lambda s: (-s["score"], -s["rs"])))
            chosen.update(s["ticker"] for s in members[: cfg["per_scan_max"]])
        return [s for s in pool if s["ticker"] in chosen]

    if removed is not None:
        removed += [{"t": s["ticker"], "name": s["name"], "adr": s["_quiet"]["adr"], "days": s["_quiet"]["days"],
                     "score": s["score"], "codes": list(s["badges"]),
                     **({"exch": EXCHANGES[s["ticker"]]} if s["ticker"] in EXCHANGES else {})}
                    for s in sorted(pick(stocks), key=lambda s: (-s["score"], -s["rs"])) if s.get("_quiet")]
    out = pick([s for s in stocks if not s.get("_quiet")])
    for s in out:
        s.pop("_quiet", None)
        s.pop("_on", None)
        s.pop("_tml", None)
        s.pop("_rsDown", None)
        s.pop("_firstBar", None)
    return sorted(out, key=lambda s: (-s["score"], -s["rs"]))


# --------------------------------------------------------------------------
# Company profile cache (sector / industry / shares) for the whole universe
# --------------------------------------------------------------------------
# Growth, earnings dates and short interest are only a backup for nights when Yahoo blocks the lookups
PROFILE_KEYS = ("sector", "industry", "name", "shares", "epsGrowth", "salesGrowth", "roe", "earningsTs",
                "floatShares", "ipoTs", "shortFloat", "shortRatio")


def load_profiles() -> dict:
    try:
        return json.loads((DATA / "profiles.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_profiles(profiles: dict) -> None:
    (DATA / "profiles.json").write_text(json.dumps(profiles, separators=(",", ":")), encoding="utf-8")


def merge_profiles(profiles: dict, info: dict, today: str) -> None:
    for t, i in info.items():
        if i and (i.get("sector") or i.get("industry")):
            profiles[t] = {k: i.get(k) for k in PROFILE_KEYS} | {"updated": today}


def refresh_profiles(profiles: dict, tickers: list[str], fetch, cfg=CFG) -> int:
    """Fetch profiles for liquid stocks we don't know yet (or that are stale), up to a nightly budget."""
    today = dt.date.today()
    def age(t):
        u = (profiles.get(t) or {}).get("updated")
        return 10_000 if not u else (today - dt.date.fromisoformat(u)).days
    todo = sorted((t for t in tickers if age(t) > cfg["profile_max_age_days"]), key=age, reverse=True)
    todo = todo[: cfg["profile_budget"]]
    if todo:
        merge_profiles(profiles, fetch(todo), today.isoformat())
    return len(todo)


# --------------------------------------------------------------------------
# Groups: Sector -> Theme -> Industry, scored on 1-week and 1-month strength
# --------------------------------------------------------------------------
THEME_RULES = {
    "Technology": [("Semiconductors", ["semiconductor"]), ("Software", ["software"]),
                   ("IT Services", ["information technology"]), ("Solar", ["solar"]),
                   ("Hardware & Electronics", [""])],
    "Healthcare": [("Biotechnology", ["biotech"]), ("Pharmaceuticals", ["drug manufacturers", "pharmaceutical"]),
                   ("Healthcare - Services & Devices", [""])],
    "Consumer Cyclical": [("Autos", ["auto"]), ("Travel & Hospitality", ["travel", "lodging", "resorts", "gambling"]),
                          ("Housing", ["residential construction"]), ("Consumer Discretionary", [""])],
    "Communication Services": [("Telecom", ["telecom"]), ("Internet & Media", [""])],
    "Financial Services": [("Banks", ["bank"]), ("Insurance", ["insurance"]),
                           ("Credit & Lending", ["credit", "mortgage"]), ("Capital Markets", [""])],
    "Industrials": [("Aerospace & Defense", ["aerospace"]),
                    ("Transportation", ["airline", "trucking", "railroad", "marine", "freight", "airport"]),
                    ("Machinery & Equipment", ["machinery", "electrical equipment", "tools", "metal fabrication"]),
                    ("Construction & Engineering", ["construction", "building", "infrastructure"]),
                    ("Business Services", [""])],
    "Energy": [("Coal & Uranium", ["coal", "uranium"]), ("Oil & Gas", [""])],
    "Basic Materials": [("Metals & Mining", ["gold", "silver", "copper", "metals", "steel", "aluminum", "mining"]),
                        ("Chemicals", ["chemical", "agricultural"]),
                        ("Paper & Packaging", ["paper", "lumber", "packaging"]), ("Building Materials", [""])],
    "Consumer Defensive": [("Food & Beverage", ["food", "beverage", "confection", "farm"]),
                           ("Household & Personal", ["household"]), ("Tobacco", ["tobacco"]),
                           ("Education", ["education"]), ("Retail - Defensive", [""])],
    "Real Estate": [("REITs", ["reit"]), ("Real Estate Services", [""])],
    "Utilities": [("Utilities", [""])],
}


def theme_for(sector: str, industry: str) -> str:
    ind = (industry or "").lower()
    for theme, keys in THEME_RULES.get(sector, []):
        if any(k in ind for k in keys):
            return theme
    return sector or "Other"


def compute_groups(uni: list[dict], profiles: dict, scan_tickers: set, cfg=CFG) -> dict:
    rows = []
    for u in uni:
        p = profiles.get(u["ticker"]) or {}
        if p.get("sector") and p.get("industry"):
            rows.append(u | {"sector": p["sector"], "industry": p["industry"],
                             "theme": theme_for(p["sector"], p["industry"])})
    coverage = round(100 * len(rows) / max(len(uni), 1))
    if not rows:
        return {"coverage": coverage, "sectors": []}
    df = pd.DataFrame(rows)

    def level(keys):
        g = df.groupby(keys).agg(wkRet=("r1w", "mean"), mthRet=("r1", "mean"), n=("ticker", "size")).reset_index()
        g = g[g["n"] >= (cfg["group_min_size"] if "industry" in keys else 1)].copy()
        g["wk"] = pct_rank(g["wkRet"]).astype(int)
        g["mth"] = pct_rank(g["mthRet"]).astype(int)
        g["score"] = (0.5 * g["wk"] + 0.5 * g["mth"]).round(1)
        return g

    sec, th, ind = level(["sector"]), level(["sector", "theme"]), level(["sector", "theme", "industry"])
    out = []
    for _, sr in sec.sort_values("score", ascending=False).iterrows():
        themes = []
        for _, tr in th[th.sector == sr.sector].sort_values("score", ascending=False).iterrows():
            inds = []
            for _, ir in ind[(ind.sector == sr.sector) & (ind.theme == tr.theme)].sort_values("score", ascending=False).iterrows():
                m = df[(df.industry == ir.industry) & (df.rs >= cfg["leader_min_rs"]) & df.stage.str.startswith("2")]
                leaders = [{"t": r.ticker, "chg": round(r.r1d * 100, 1), "rs": int(r.rs), "scan": r.ticker in scan_tickers}
                           for r in m.sort_values("rs", ascending=False).head(15).itertuples()]
                inds.append({"name": ir.industry, "score": float(ir.score), "wk": int(ir.wk), "mth": int(ir.mth),
                             "n": int(ir.n), "leaders": leaders})
            if inds:
                themes.append({"name": tr.theme, "score": float(tr.score), "wk": int(tr.wk), "mth": int(tr.mth),
                               "industries": inds})
        if themes:
            out.append({"name": sr.sector, "score": float(sr.score), "wk": int(sr.wk), "mth": int(sr.mth),
                        "themes": themes})
    return {"coverage": coverage, "sectors": out}


def market_table(etf_bars: dict[str, pd.DataFrame]) -> list[dict]:
    return [r for r in (market_pulse(nm, sym, etf_bars.get(sym)) for nm, sym in
                        (("Nasdaq 100", "QQQ"), ("S&P 500", "SPY"), ("Russell 2000", "IWM"))) if r]


def qm_market(df: pd.DataFrame | None, cfg=CFG) -> dict | None:
    """Qullamaggie's breakout-market filter on the Nasdaq (QQQ): 10-day vs 20-day, and whether each is rising.
    GREEN both rising and 10 > 20; LIGHT 10 > 20 with one rising; YELLOW 10 > 20, neither rising; RED 10 < 20."""
    if df is None or len(df) < 30:
        return None
    c = df["Close"].to_numpy(float)
    f, sl, k = sma(c, cfg["qm_mkt_fast"]), sma(c, cfg["qm_mkt_slow"]), cfg["qm_mkt_slope"]
    up_f, up_s, above = bool(f[-1] > f[-1 - k]), bool(sl[-1] > sl[-1 - k]), bool(f[-1] > sl[-1])
    state = ("GREEN" if up_f and up_s else "LIGHT" if up_f or up_s else "YELLOW") if above else "RED"
    return {"sym": "QQQ", "state": state, "fastRising": up_f, "slowRising": up_s, "fastAbove": above,
            "sma10": round(float(f[-1]), 2), "sma20": round(float(sl[-1]), 2)}


def kell_market(df: pd.DataFrame | None, cfg=CFG) -> dict | None:
    """Kell's QQQ checks: below the 20 EMA = caution; 2-3% over the 10-day = don't add; 4%+ = euphoria;
    6%+ over the 50-day = chop likely."""
    if df is None or len(df) < 60:
        return None
    c = df["Close"].to_numpy(float)
    e10, e20, s50 = ema(c, 10), ema(c, 20), sma(c, 50)
    x10, x50 = float(c[-1] / e10[-1] - 1), float(c[-1] / s50[-1] - 1)
    if c[-1] < e20[-1]:
        state, note = "CAUTION", "QQQ below its 20 EMA: raise cash, be more selective"
    elif x10 >= cfg["kell_mkt_euphoria"]:
        state, note = "EUPHORIA", "QQQ 4%+ above its 10-day: often a short-term top"
    elif x10 >= cfg["kell_mkt_add"]:
        state, note = "STRETCHED", "QQQ 2%+ above its 10-day: don't add much new exposure"
    else:
        state, note = "OK", "QQQ above its 20 EMA and not stretched"
    return {"sym": "QQQ", "state": state, "note": note, "ext10": round(x10 * 100, 1), "ext50": round(x50 * 100, 1),
            "chop": bool(x50 >= cfg["kell_mkt_chop50"]), "below20": bool(c[-1] < e20[-1])}


def apply_market_flags(stocks: list[dict], etf_bars: dict, cfg=CFG) -> None:
    """Qullamaggie: flag KQ breakouts 'market off' when his Nasdaq filter is YELLOW or RED (EP / PSHORT unaffected).
    O'Neil: flag CWH/FB breakouts 'market off' while the QQQ pulse says correction (correction, rally attempt with no
    follow-through yet, or correction likely on his 6 distribution days).
    Kell shorts: tag whether QQQ is below its 20 EMA (his caution state), the market he'd lean short in."""
    km = kell_market(etf_bars.get("QQQ"), cfg)
    if km:
        for s in stocks:
            if "KSHORT" in s["badges"]:
                s["badges"]["KSHORT"]["marketOk"] = km["below20"]
    # O'Neil: don't buy breakouts while the market is in a correction (specs/oneil.md rows 44, 52). Flag CWH/FB
    # breakouts, keep listing them (most good bases form then). Nasdaq 100 (QQQ) pulse.
    pq = market_pulse("Nasdaq 100", "QQQ", etf_bars.get("QQQ"), cfg) if etf_bars.get("QQQ") is not None else None
    if pq and pq.get("status") in cfg["on_market_off"]:
        for s in stocks:
            for code in ("CWH", "FB"):
                x = s["badges"].get(code)
                if x and x.get("state") == "breakout":
                    x["marketOff"], x["marketStatus"] = True, pq["status"]
    qm = qm_market(etf_bars.get("QQQ"), cfg)
    if not qm:
        return
    for s in stocks:
        if "KQ" in s["badges"]:
            s["badges"]["KQ"]["marketOff"] = qm["state"] in ("YELLOW", "RED")


def etf_table(etf_bars: dict[str, pd.DataFrame], uni: list[dict]) -> dict:
    """Stage + RS (vs. the stock universe) for index and sector ETFs."""
    dist = np.sort(np.array([u["rsRaw"] for u in uni])) if uni else np.array([0.0])

    def row(name, sym):
        df = etf_bars.get(sym)
        if df is None or len(df) < 30:
            return None
        c = df["Close"].to_numpy(float)
        raw = 0.4 * ret(c, 63) + 0.2 * ret(c, 126) + 0.2 * ret(c, 189) + 0.2 * ret(c, 252)
        rs = int(round(min(max(np.searchsorted(dist, raw) / len(dist) * 98 + 1, 1), 99)))
        return {"name": name, "sym": sym, "stage": (weinstein_stage(c) or {}).get("stage"), "rs": rs,
                "chg": round(ret(c, 1) * 100, 2), "wk": round(ret(c, 5) * 100, 1), "mth": round(ret(c, 21) * 100, 1)}

    order = {"2": 0, "1": 1, "3": 2, "4": 3}
    sectors = [r for r in (row(n, s) for n, s in SECTOR_ETF.items()) if r]
    sectors.sort(key=lambda r: (order.get((r["stage"] or "9")[0], 9), -r["rs"]))
    return {"indexes": [r for r in (row(n, s) for n, s in INDEX_ETF.items()) if r], "sectors": sectors,
            "pulse": market_table(etf_bars), "qmMarket": qm_market(etf_bars.get("QQQ")),
            "kellMarket": kell_market(etf_bars.get("QQQ"))}


def etf_changes(bars: dict[str, pd.DataFrame]) -> dict[str, float]:
    out = {}
    for sym in ALL_ETFS:
        df = bars.get(sym)
        if df is not None and len(df) > 1:
            c = df["Close"].to_numpy(float)
            out[sym] = round((c[-1] / c[-2] - 1) * 100, 2)
    return out


def mark_changes(stocks: list[dict], as_of: str) -> dict:
    """Compare with the most recent earlier scan: tag what's new and list what dropped off each scan."""
    hist = DATA / "history"
    prev_files = sorted(p for p in hist.glob("*.json") if p.stem < as_of) if hist.exists() else []
    if not prev_files:
        return {"prevDate": None, "dropped": {}}
    try:
        prev = json.loads(prev_files[-1].read_text(encoding="utf-8"))
    except Exception:
        return {"prevDate": None, "dropped": {}}
    prev_map, prev_all = {}, set()
    for ps in prev.get("stocks", []):
        prev_all.add(ps["ticker"])
        for code in ps.get("badges", {}):
            prev_map.setdefault(code, set()).add(ps["ticker"])
    cur_map = {}
    for s in stocks:
        s["isNew"] = s["ticker"] not in prev_all
        s["newIn"] = [c for c in s["badges"] if s["ticker"] not in prev_map.get(c, set())]
        for code in s["badges"]:
            cur_map.setdefault(code, set()).add(s["ticker"])
    dropped = {code: sorted(tk - cur_map.get(code, set()))[:40] for code, tk in prev_map.items()}
    return {"prevDate": prev_files[-1].stem, "dropped": {k: v for k, v in dropped.items() if v}}


def scan_dates() -> list[str]:
    """Published scan dates, newest first."""
    return sorted((p.stem for p in (DATA / "history").glob("*.json")), reverse=True)


def _load(name: str) -> dict:
    try:
        return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def hold_day(day: str, why: str) -> None:
    """Leave `day` blank and put it on the waiting list. An older scan of it that never had the missing-day check
    is taken down, and the page goes back to the last good scan."""
    days = _load("pending").get("days") or {}
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    old = days.get(day) or {}
    days[day] = {"why": why, "since": old.get("since") or now, "lastTry": now, "tries": old.get("tries", 0) + 1}
    if old.get("alerted"):
        days[day]["alerted"] = True
    save_data("pending", {"days": days})
    print(f"{day} stays blank (check {days[day]['tries']}): {why}", flush=True)
    if (DATA / "history" / f"{day}.json").exists() and not _load(f"history/{day}").get("pricesChecked"):
        for ext in ("json", "js"):
            (DATA / "history" / f"{day}.{ext}").unlink(missing_ok=True)
        left = scan_dates()
        save_data("index", {"dates": left})
        if left and _load("latest").get("asOf") == day:
            save_data("latest", _load(f"history/{left[0]}"))
        print(f"  took down the earlier {day} scan: it was made without the missing-day check", flush=True)


def list_missed(target: dt.date) -> None:
    """Put trading days that never got a scan (no run started, or every run crashed) on the waiting list."""
    from session import missed_days
    days = _load("pending").get("days") or {}
    new = [d for d in missed_days(target, scan_dates()) if d not in days]
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    for d in new:
        days[d] = {"why": "No scan was saved for that day, so it gets filled in from that day's prices.",
                   "since": now, "lastTry": now, "tries": 0}
    if new:
        save_data("pending", {"days": days})
        print(f"no saved scan for {', '.join(new)}: on the list to be filled in", flush=True)


def settle_day(day: str, pct: int, missing: int) -> None:
    """After publishing `day`: off the waiting list if it's complete, or kept on it as partial if stocks are missing."""
    import daycheck
    days = _load("pending").get("days") or {}
    if pct < daycheck.MIN_PCT:
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        old = days.get(day) or {}
        days[day] = {"why": f"{missing} stocks don't have complete prices yet.", "partial": pct, "missing": missing,
                     "since": old.get("since") or now, "lastTry": now, "tries": old.get("tries", 0) + 1}
        save_data("pending", {"days": days})
        print(f"{day} is published at {pct}% complete; {missing} stocks left off until their prices come in", flush=True)
        return
    if days.pop(day, None) is not None or not (DATA / "pending.json").exists():
        save_data("pending", {"days": days})


def remark_next(day: str) -> None:
    """After filling in an older day, redo the next scan's NEW tags and "dropped" lists against it."""
    later = sorted(d for d in scan_dates() if d > day)
    if not later:
        return
    d = _load(f"history/{later[0]}")
    d.update(mark_changes(d["stocks"], later[0]))
    save_data(f"history/{later[0]}", d)
    if _load("latest").get("asOf") == later[0]:
        save_data("latest", d)


def write_output(stocks, universe_n, scanned_n, as_of, etf_chg, demo=False, cfg=CFG,
                 groups=None, etfs=None, removed=None, checked=False) -> Path:
    for s in stocks:
        if s["ticker"] in EXCHANGES:
            s["exch"] = EXCHANGES[s["ticker"]]
    changes = mark_changes(stocks, as_of)
    counts = {code: sum(code in s["badges"] for s in stocks) for code, _ in SCANS}
    payload = {
        "version": 2,
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "asOf": as_of, "demo": demo, "pricesChecked": checked, "universe": universe_n, "scanned": scanned_n,
        "count": len(stocks), "sectorEtfs": etf_chg, "prevDate": changes["prevDate"], "dropped": changes["dropped"],
        "groups": groups or {"coverage": 0, "sectors": []}, "etfs": etfs or {"indexes": [], "sectors": []},
        "tooQuiet": removed or [],
        "filledIn": as_of < (_load("latest").get("asOf") or "") and not demo,   # made later: company data is from "generated"
        "scans": [{"code": c, "name": n, "count": counts[c]} for c, n in SCANS],
        "config": cfg, "stocks": stocks,
    }
    hist = DATA / "history"
    hist.mkdir(parents=True, exist_ok=True)
    newest = _load("latest")
    if demo or newest.get("demo") or as_of >= (newest.get("asOf") or ""):    # a filled-in older day never becomes "latest"
        save_data("latest", payload)
    save_data(f"history/{as_of}", payload)
    dates = scan_dates()
    cutoff = (dt.date.fromisoformat(dates[0][:10]) - dt.timedelta(days=cfg["history_keep_days"])).isoformat()
    for old in [d for d in dates if d < cutoff]:
        for ext in ("json", "js"):
            (hist / f"{old}.{ext}").unlink(missing_ok=True)
    save_data("index", {"dates": [d for d in dates if d >= cutoff]})
    return DATA / "latest.json"


def save_data(name: str, obj) -> None:
    """Write data/<name>.json (for a web server) and data/<name>.js (so index.html
    also works when opened straight from disk, with no server at all).
    On GitHub, past dates are saved as .json only: the website never reads their .js copies."""
    text = json.dumps(obj, separators=(",", ":"))
    path = DATA / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if name.startswith("history/") and os.environ.get("GITHUB_ACTIONS"):
        path.with_suffix(".js").unlink(missing_ok=True)
        return
    path.with_suffix(".js").write_text(
        f"window.MT_DATA=window.MT_DATA||{{}};window.MT_DATA[{json.dumps(name)}]={text};\n", encoding="utf-8")


def write_status(ok: bool, message: str, provider: str, token_days_left=None, fresh=None) -> None:
    save_data("status", {
        "lastRun": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "ok": ok, "message": message, "provider": provider,
        "tokenDaysLeft": None if token_days_left is None else round(token_days_left, 1),
        "freshness": fresh,
        "health": health(),
    })
    log_check(ok, message, fresh or {})


def log_check(ok: bool, message: str, fresh: dict) -> None:
    """One line per scanning run in data/check_log.txt, newest first. The page never shows it (Jeff, 2026-12-23)."""
    h = health()
    pend = _load("pending").get("days") or {}
    blank = sorted({*(h.get("missed") or []), *(d for d, v in pend.items() if v.get("partial") is None)})
    part = [f"{d} ({v['partial']}%)" for d, v in sorted(pend.items()) if v.get("partial") is not None]
    good = ok and not blank and not part and not h.get("noInfo") and not fresh.get("skipped")
    bits = [f"{_now_et():%Y-%m-%d %H:%M} ET", "OK   " if good else "CHECK", f"newest scan {h.get('newest', 'none')}"]
    if fresh.get("scanDay"):
        bits.append(f"{fresh['scanDay']} prices {fresh.get('pct')}%")
    if fresh.get("infoPct") is not None:
        bits.append(f"company data {fresh['infoPct']}%" + (f" ({h['noInfo']} still missing, {h['infoTries']} rechecks)" if h.get("noInfo") else ""))
    if (fresh.get("compared") or {}).get("day") == fresh.get("scanDay") and fresh.get("compared"):
        c = fresh["compared"]
        bits.append(f"second source: {c['fixed']} fixed, {c['stillOff']} still off")
    if fresh.get("splitsFixed"):
        bits.append("splits corrected: " + ", ".join(sorted(fresh["splitsFixed"])))
    bits.append("blank days: " + (", ".join(blank) or "none"))
    if part:
        bits.append("partial days: " + ", ".join(part))
    if fresh.get("filled"):
        bits.append("filled in: " + ", ".join(fresh["filled"]))
    if not ok or fresh.get("skipped"):
        bits.append(" ".join(str(message).split())[:200])
    path = DATA / "check_log.txt"
    old = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    path.write_text("\n".join([" | ".join(bits), *old][:400]) + "\n", encoding="utf-8")


def health() -> dict:
    """What the page needs to say whether every trading day is there, and to notice when no scan comes in at all."""
    from session import ALERT_AT, ET, LOOKBACK, missed_days, next_session
    dates = scan_dates()
    if not dates:
        return {}
    newest = dt.date.fromisoformat(dates[0][:10])
    missed = missed_days(newest, dates)
    due = next_session(newest)
    rc = _load("recheck")
    return {"newest": dates[0], "missed": missed, "lookback": LOOKBACK,
            "noInfo": len(rc.get("missing") or []) if rc.get("day") == dates[0] else 0, "infoTries": rc.get("tries", 0),
            "nextDay": due.isoformat(),
            "nextBy": dt.datetime.combine(due, dt.time(ALERT_AT + 1), ET).isoformat()}


# --------------------------------------------------------------------------
# Demo data (synthetic) for previewing the page without network access
# --------------------------------------------------------------------------
def make_demo_bars(seed: int = 7):
    rng = np.random.default_rng(seed)
    n = 340
    days = pd.bdate_range(end=pd.Timestamp("2026-12-11"), periods=n)
    bars, names = {}, {}

    def frame(close, vol, gap_at=None):
        close = np.asarray(close, float)
        o = np.concatenate([[close[0]], close[:-1]]) * (1 + rng.normal(0, 0.003, len(close)))
        if gap_at is not None:
            o[gap_at] = close[gap_at - 1] * 1.16
            close[gap_at] = o[gap_at] * 1.03
        spread = np.abs(rng.normal(0.03, 0.007, len(close)))
        hi = np.maximum(o, close) * (1 + spread / 2)
        lo = np.minimum(o, close) * (1 - spread / 2)
        return pd.DataFrame({"Open": o, "High": hi, "Low": lo, "Close": close, "Volume": vol}, index=days)

    for j in range(400):
        p = 40 * np.exp(np.cumsum(rng.normal(0.0006, 0.02, n)))
        vol = rng.uniform(1e6, 3e6, n)
        if j % 9 == 0:
            p[-1] = p[-2] * 1.055
            vol[-1] = vol[-2] * 1.8
        if j % 23 == 0:
            vol[-1] = 1.2e7
            p[-1] = p[-2] * 1.02
        if j % 37 == 0:
            p[-5:] = p[-6] * np.linspace(1.05, 1.24, 5)
        t = f"BG{j:03d}"
        bars[t], names[t] = frame(p, vol), f"Background {j}"

    def flag(breakout, base, run=0.7):
        p = np.empty(n)
        p[: n - 40 - base] = 30 * np.exp(np.cumsum(rng.normal(0.0008, 0.012, n - 40 - base)))
        start = p[n - 41 - base]
        p[n - 40 - base : n - base] = start * np.linspace(1.01, 1 + run, 40)
        top = p[n - base - 1]
        p[n - base :] = top * (0.96 + 0.02 * np.sin(np.linspace(0, 3, base)))
        p[-1] = top * (1.06 if breakout else 0.985)
        vol = rng.uniform(2e6, 3e6, n)
        if breakout:
            vol[-1] = 7e6
        return p, vol

    for t, nm, bo, base in [("DKQA", "Demo Flag Setup Inc", False, 12), ("DKQB", "Demo Flag Breakout Corp", True, 10),
                            ("DKQC", "Demo Momentum Leader", False, 15)]:
        p, vol = flag(bo, base)
        bars[t], names[t] = frame(p, vol), nm

    p = 20 * np.exp(np.cumsum(np.full(n, 0.003)))
    p[-25:-1] = p[-26] * (0.97 + 0.025 * np.abs(np.sin(np.linspace(0, 6, 24))))
    p[-2], p[-1] = p[-26] * 1.06, p[-26] * 1.07
    vol = rng.uniform(2e6, 3e6, n)
    vol[-2] = 6e6
    bars["DDBX"], names["DDBX"] = frame(p, vol), "Demo Box Systems"

    p = 50 * np.exp(np.cumsum(rng.normal(0.0005, 0.012, n)))
    p[-8:] = p[-9] * np.linspace(1.17, 1.24, 8)
    vol = rng.uniform(2e6, 3e6, n)
    vol[-8] = 1.4e7
    bars["DPEG"], names["DPEG"] = frame(p, vol, gap_at=n - 8), "Demo Earnings Gap Ltd"

    seg = lambda a, b, k: list(np.linspace(a, b, k))
    # VCP: uptrend, then 20% -> 11% -> 5% pullbacks with volume drying up
    vc = seg(30, 100, n - 38) + seg(100, 80, 6) + seg(80, 98, 8) + seg(98, 88, 5) + seg(88, 97, 6) + seg(97, 92.5, 4) + seg(92.5, 96.5, 5) + [96.6, 96.4, 96.5, 96.6]
    vv = np.r_[np.full(n - 14, 3e6), np.full(14, 1.6e6)]
    vv[-4] = 1.1e6
    dv = frame(vc, vv)
    dv["Open"] = np.r_[vc[0], vc[:-1]]
    dv["High"] = np.maximum(dv["Open"], dv["Close"]) * 1.006
    dv["Low"] = np.minimum(dv["Open"], dv["Close"]) * 0.994
    bars["DVCP"], names["DVCP"] = dv, "Demo Contraction Co"
    # Episodic Pivot: sleepy for months, then a 15% gap on 6x volume two days ago
    ec = seg(40, 42, n - 3) + [49.0, 49.8, 50.4]
    ev = np.r_[np.full(n - 3, 2e6), [1.2e7, 4e6, 3e6]]
    bars["DEPV"], names["DEPV"] = frame(ec, ev), "Demo Episodic Pivot Inc"
    bars["DEPV"].iloc[-3, 0] = 48.6
    # Power Play: +120% in 6 weeks, then a 10-day flag
    pc = seg(20, 22, n - 41) + seg(22, 48, 30) + seg(48, 46, 5) + seg(46, 47.2, 6)
    pv = np.full(n, 3e6)
    pv[n - 41:n - 11] = 7e6
    bars["DPPL"], names["DPPL"] = frame(pc, pv), "Demo Power Play Corp"
    # Parabolic: 8 straight up days, then the first red day
    rc = seg(25, 26, n - 9) + list(26 * np.cumprod(np.full(8, 1.08)))
    rc.append(rc[-1] * 0.95)
    bars["DPAR"], names["DPAR"] = frame(rc, np.full(n, 4e6)), "Demo Parabolic Holdings"
    bars["DPAR"].iloc[-1, 0] = rc[-2] * 1.01

    for sym in ALL_ETFS:
        bars[sym] = frame(100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n))), rng.uniform(4e6, 6e6, n))
    return bars, names


def run_demo() -> None:
    rng = np.random.default_rng(3)
    bars, names = make_demo_bars()
    etf_chg = etf_changes(bars)
    etf_bars = {sym: bars.pop(sym) for sym in ALL_ETFS if sym in bars}
    cands, scanned, as_of, uni = technical_pass(bars, names, bench=etf_bars.get("SPY"), qqq=etf_bars.get("QQQ"))
    pairs = [("Technology", "Software - Infrastructure"), ("Technology", "Semiconductors"),
             ("Technology", "Software - Application"), ("Healthcare", "Biotechnology"),
             ("Healthcare", "Diagnostics & Research"), ("Healthcare", "Medical Devices"),
             ("Industrials", "Aerospace & Defense"), ("Industrials", "Security & Protection Services"),
             ("Consumer Cyclical", "Internet Retail"), ("Consumer Cyclical", "Apparel Retail"),
             ("Consumer Cyclical", "Restaurants"), ("Energy", "Oil & Gas Midstream"),
             ("Financial Services", "Capital Markets"), ("Financial Services", "Banks - Regional"),
             ("Communication Services", "Internet Content & Information"), ("Basic Materials", "Gold")]
    profiles, info = {}, {}
    for k, u in enumerate(uni):
        sec, ind = pairs[k % len(pairs)]
        profiles[u["ticker"]] = {"sector": sec, "industry": ind, "name": names.get(u["ticker"]),
                                 "shares": float(rng.uniform(5e7, 2e9)), "updated": "2026-12-11"}
    for s in cands:
        ts = (dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc) + dt.timedelta(days=int(rng.integers(1, 40)))).timestamp()
        info[s["ticker"]] = {"marketCap": float(rng.uniform(1.2e9, 3e11)), "epsGrowth": float(rng.uniform(-0.2, 0.9)),
                             "salesGrowth": float(rng.uniform(-0.05, 0.6)), "earningsTs": [ts],
                             "roe": float(rng.uniform(-0.1, 0.4))}
    removed: list[dict] = []
    stocks = cap_per_scan(weinstein_groups(apply_info(cands, info, as_of, etf_chg, profiles=profiles), uni, profiles),
                          removed=removed)
    apply_market_flags(stocks, etf_bars)
    groups = compute_groups(uni, profiles, {s["ticker"] for s in stocks})
    kell_focus(stocks, groups)
    etfs = etf_table(etf_bars, uni)
    rename = lambda t: "DM" + t[2:] if t.startswith("BG") else t
    for s in stocks:
        if s["ticker"].startswith("BG"):
            s["name"] = "Demo Stock " + s["ticker"][2:]
        s["ticker"] = rename(s["ticker"])
        if "PEG" in s["badges"]:
            s["badges"]["PEG"]["earnings"] = True
        if "HV" in s["badges"]:
            s["badges"]["HV"]["years"] = int(rng.choice([1, 3, 5]))
    for sec in groups["sectors"]:
        for th in sec["themes"]:
            for ind in th["industries"]:
                for ld in ind["leaders"]:
                    ld["t"] = rename(ld["t"])
    path = write_output(stocks, len(bars), scanned, as_of, etf_chg, demo=True, groups=groups, etfs=etfs, removed=removed)
    print(f"demo: {len(stocks)} stocks -> {path}")
    print({c: sum(c in s["badges"] for s in stocks) for c, _ in SCANS})


def _now_et() -> dt.datetime:
    from zoneinfo import ZoneInfo
    return dt.datetime.now(ZoneInfo("America/New_York"))


def late_symbols(bars: dict, stale: list[str]) -> list[str]:
    """Symbols left out because their newest price is missing that trade enough to be on a list ($10+ and about
    $10M a day over their last 20 days), biggest first. Only for the log and status file."""
    out = []
    for t in stale:
        df = bars.get(t)
        if df is None or not len(df):
            continue
        dv = float((df["Close"] * df["Volume"]).tail(20).mean())
        if float(df["Close"].iloc[-1]) >= 10 and dv >= 10e6:
            out.append((dv, t))
    return [t for _, t in sorted(out, reverse=True)]


def bar_freshness(bars: dict[str, pd.DataFrame], day: dt.date) -> tuple[int, list[str]]:
    """Percent of symbols whose last bar is `day`, and the ones that aren't."""
    last = {t: pd.Timestamp(df.index[-1]).date() for t, df in bars.items() if df is not None and len(df)}
    stale = sorted(t for t, d in last.items() if d != day)
    pct = int(round(100 * (len(last) - len(stale)) / len(last))) if last else 0
    return pct, stale


def trim_after(bars_fn, day: dt.date):
    """Wrap a download function so bars newer than `day` are dropped. A run that starts late (overnight or
    during the next session) then scans `day`'s close, not a half-finished bar."""
    def fn(syms, start):
        out = {}
        for t, df in bars_fn(syms, start).items():
            df = df[[d <= day for d in pd.DatetimeIndex(df.index).date]]
            if len(df):
                out[t] = df
        return out
    return fn


def wait_for_fresh(bars_fn, until: str | None, cfg=CFG, day: dt.date | None = None, wait_min: int = 0) -> dict:
    """Check a sample of liquid stocks for `day`'s bar (default today). With `until` (HH:MM ET) or `wait_min`,
    keep re-checking every fresh_retry_min minutes until fresh_min_pct of them have it or time runs out."""
    import daycheck
    today = day or _now_et().date()
    start = (today - dt.timedelta(days=30)).isoformat()
    deadline = None
    if until:
        hh, mm = (int(x) for x in until.split(":"))
        deadline = _now_et().replace(hour=hh, minute=mm, second=0, microsecond=0)
    elif wait_min:
        deadline = _now_et() + dt.timedelta(minutes=wait_min)
    step = cfg["fresh_retry_min"]
    max_checks = 1 if deadline is None else max(1, int((deadline - _now_et()).total_seconds() // (step * 60)) + 1)
    checks = 0
    while True:
        checks += 1
        probe = bars_fn(FRESH_PROBE, start)
        pct, stale = bar_freshness(probe, today)
        problem, _, good = daycheck.check(probe, today)
        now = _now_et()
        print(f"freshness check {checks} at {now:%H:%M} ET: {pct}% of {len(probe)} probe stocks have {today} bars"
              + (f" (missing: {' '.join(stale[:12])})" if stale else "") + (f". {problem}" if problem else ""), flush=True)
        if (min(pct, good) >= cfg["fresh_min_pct"] and not problem) or deadline is None:
            break
        if checks >= max_checks or now + dt.timedelta(minutes=step) > deadline:
            print(f"deadline {deadline:%H:%M} ET reached", flush=True)
            break
        time.sleep(cfg["fresh_retry_min"] * 60)
    return {"day": today.isoformat(), "problem": problem, "probePct": pct, "checks": checks, "checkedAt": f"{_now_et():%H:%M}", "checkedOn": _now_et().date().isoformat(),
            "waitedMin": (checks - 1) * cfg["fresh_retry_min"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--provider", choices=["yahoo", "schwab"], default="yahoo",
                    help="where price bars come from (profiles/earnings always use Yahoo)")
    ap.add_argument("--log", action="store_true", help="append output to logs/scan.log")
    ap.add_argument("--wait-until", default=None, metavar="HH:MM",
                    help="wait (re-checking every 20 min) until today's bars are in, up to this time ET")
    ap.add_argument("--nightly", action="store_true",
                    help="kept for older commands: scanning the latest finished trading day is now the default")
    ap.add_argument("--live", action="store_true",
                    help="scan today's unfinished prices while the market is open (saved as today's scan)")
    ap.add_argument("--no-cache", action="store_true",
                    help="ignore the saved price history and download everything")
    ap.add_argument("--wait-min", type=int, default=0, metavar="N",
                    help="keep re-checking for that day's bars for up to N minutes")
    args = ap.parse_args()
    if args.log:
        (ROOT / "logs").mkdir(exist_ok=True)
        log = open(ROOT / "logs" / "scan.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
        print(f"\n===== {dt.datetime.now():%Y-%m-%d %H:%M:%S} =====")
    if args.demo:
        return run_demo()

    days_left = None
    try:
        days_left, fresh = run_scan(args)
        if fresh.get("skipped"):
            write_status(True, fresh["skipped"], args.provider, days_left, fresh)
        else:
            write_status(True, "Scan completed", args.provider, days_left, fresh)
    except Exception as e:
        msg = str(e)
        if isinstance(e, SchwabLoginExpired) or "refresh_token" in msg.lower() or "invalid_grant" in msg.lower():
            msg = "Schwab login expired. Double-click 'Relogin Schwab.bat', then 'Run Scan Now.bat'."
        write_status(False, msg, args.provider, days_left)
        print("ERROR:", msg)
        raise


_info_memo: dict[str, dict] = {}    # company data already fetched this run (a filled-in day reuses it)
_info_asked: set[str] = set()       # refused again in this run's recheck, so not worth asking a second time
NIGHT_INFO = ROOT / "cache" / "night_info.json"    # the newest scan's company data, so a recheck only asks for the rest


def recheck_info(target: dt.date) -> dict | None:
    """Ask again for the company data the newest scan never got. Returns the lookup report if any came in (the day is
    then rebuilt with it), else None. Gives up after session.RECHECKS runs, or once the next trading day is due."""
    from session import RECHECKS
    rc = _load("recheck")
    print(f"company data recheck {rc.get('tries', 0) + 1} of {RECHECKS} for {target}: {len(rc['missing'])} stocks", flush=True)
    report: dict = {}
    got = {t: i for t, i in fetch_info(rc["missing"], report=report).items() if has_info(i)}
    left = [t for t in report.pop("_left", []) if t not in got]
    save_data("recheck", {**rc, "tries": rc.get("tries", 0) + 1, "missing": left})
    if not got:
        print("  nothing new came in, so the published scan stays as it is", flush=True)
        return None
    try:
        night = json.loads(NIGHT_INFO.read_text(encoding="utf-8"))
    except Exception:
        night = {}
    if night.get("day") != target.isoformat():
        print("  the night's saved company data is gone, so every stock is asked again", flush=True)
        night = {}
    _info_memo.update(night.get("info") or {})
    _info_memo.update(got)
    _info_asked.update(left)
    return report


def run_scan(args):
    t0 = time.time()
    names = load_universe()
    tickers = sorted(names)[: args.limit] if args.limit else sorted(names)
    print(f"universe: {len(tickers)} symbols")
    start = (dt.date.today() - dt.timedelta(days=CFG["history_days"])).isoformat()
    etfs = ALL_ETFS
    days_left, bars_fn = None, download_bars
    quotes: dict = {}
    if args.provider == "schwab":
        import local_setup
        client = local_setup.get_client()
        days_left = local_setup.token_days_left(client)
        print(f"Schwab login valid for {days_left:.1f} more days")
        limiter = RateLimiter(110)
        tickers = schwab_prefilter(client, tickers, limiter=limiter, quotes_out=quotes)
        print(f"{len(tickers)} symbols pass the Schwab quote prefilter")
        bars_fn = lambda syms, st: schwab_bars(client, syms, st, limiter=limiter)
    import daycheck
    target = None
    if not args.live:   # never save a half-finished day as a full one, on GitHub or on the PC
        from session import MANUAL_AT, READY_AT, target_session
        target = target_session(ready=READY_AT if args.wait_min else MANUAL_AT)
        print(f"target trading day: {target}")
    cache = None
    if target and not args.no_cache:   # saved history: download only the last few days (never with --live)
        import barcache
        cache = barcache.BarCache()
        raw_fn = bars_fn
        bars_fn = barcache.cached_fetch(raw_fn, cache, target, start)
    if target:
        bars_fn = trim_after(bars_fn, target)
    if target:
        list_missed(target)
    # Days still blank because their prices weren't complete or no scan ran, newest first
    waiting = sorted((d for d in (_load("pending").get("days") or {}) if target and d < target.isoformat()), reverse=True)
    listed = _load("pending").get("days") or {}
    latest = _load("latest")
    done = bool(target and args.wait_min and latest.get("asOf") == target.isoformat() and latest.get("pricesChecked"))
    if done and target.isoformat() in listed:     # published with some stocks missing: see if the rest came in
        waiting.insert(0, target.isoformat())
    from session import recheck_due
    import crosscheck
    again, market, suspects = None, None, {}
    if done:      # an automatic run that's only here for the waiting days and missing company data
        print(f"{target} is already published; checking on {', '.join(waiting) or 'nothing'}")
        fresh = _load("status").get("freshness") or {}
        fresh.pop("skipped", None)
        # A day published without some stocks' prices gets a full redo below when they come in, so only recheck others
        if recheck_due(target, _load("recheck")) and target.isoformat() not in waiting:
            again = recheck_info(target)
        if crosscheck.due(target, latest) and target.isoformat() not in waiting:
            market = _second_source(target)
            if market and again is None:
                again = fresh.get("info") or {"stopped": "saved"}
                try:                      # the night's company data is still good: only prices are being checked
                    night = json.loads(NIGHT_INFO.read_text(encoding="utf-8"))
                    if night.get("day") == target.isoformat():
                        _info_memo.update(night.get("info") or {})
                except Exception:
                    pass
        if not waiting and again is None:
            return days_left, fresh
    else:
        fresh = wait_for_fresh(bars_fn, args.wait_until, day=target, wait_min=args.wait_min)
        problem = fresh.pop("problem")
        if target and problem:       # a failed day. A partial one goes on: the stocks that are complete get published
            return days_left, _held(fresh, target, problem, cache)
    if args.wait_until and not target and fresh["probePct"] == 0:
        fresh["skipped"] = f"No {fresh['day']} bars after {fresh['checks']} checks (market holiday, or the data provider is late). Kept the last scan."
        print(fresh["skipped"])
        return days_left, fresh
    pre: dict = {}
    if cache is not None and args.provider == "yahoo" and not args.limit:
        tickers, fresh["skippedFar"] = barcache.skip_far_symbols(tickers, cache, target, barcache.yahoo_wakeup(),
                                                                 protect=set(etfs) | set(FRESH_PROBE))
    if cache is not None and args.provider == "schwab" and quotes:
        pre, tickers = schwab_quote_bars(client, quotes, cache, target, tickers, limiter)
    n_tickers = len(tickers) + len(pre)
    bars = {**pre, **bars_fn(list(dict.fromkeys(tickers + etfs)), start)}
    compared = None
    if market:
        before = dt.date.fromisoformat(start).toordinal() - 30
        compared, suspects = crosscheck.refresh_day(bars, market, target, download_bars, cache, keep_from=before)
    if cache is not None:
        cache.save()
    if target and crosscheck.key() and args.provider == "yahoo":
        fresh.pop("splitsFixed", None)
        try:
            fresh["splitsFixed"] = crosscheck.fix_splits(bars, target)
        except Exception as e:            # a second source that's down never stops the scan
            print(f"splits not checked this run: {e if isinstance(e, crosscheck.Unavailable) else type(e).__name__}", flush=True)

    if not done:
        day = target
        if day is None:      # --live: today's unfinished prices, on the newest date most symbols have
            last = pd.Series([pd.Timestamp(df.index[-1]).date() for df in bars.values() if len(df)])
            day = max(d for d, k in last.value_counts().items() if k >= 0.5 * len(last))
        problem, leave, good = daycheck.check(bars, day)
        if problem:
            if target:
                return days_left, _held(fresh, target, problem, cache)
            raise RuntimeError(problem + " Kept the last scan.")
        scan_one_day(args, dict(bars), names, day, leave, fresh, n_tickers, cache, bars_fn, checked=bool(target), t0=t0)
        settle_day(day.isoformat(), good, len(leave))
    elif again is not None:
        problem, leave, good = daycheck.check(bars, target)
        if problem:
            print(f"keeping the published {target} scan: {problem}")
        else:
            scan_one_day(args, dict(bars), names, target, leave, fresh, n_tickers, cache, bars_fn, checked=True, t0=t0,
                         again=again, suspects=suspects)
            if market:
                crosscheck.save_state(day=target.isoformat(), done=True, fixed=compared, stillOff=sorted(suspects))
                fresh["compared"] = {"day": target.isoformat(), "fixed": compared, "stillOff": len(suspects)}
    filled = []
    for d in waiting:
        day = dt.date.fromisoformat(d)
        cut = {t: df[df.index <= pd.Timestamp(day)] for t, df in bars.items()}
        cut = {t: df for t, df in cut.items() if len(df)}
        problem, leave, good = daycheck.check(cut, day)
        was = listed[d].get("partial")
        if problem and was is None:
            hold_day(d, problem)
        elif was is not None and (problem or good <= was):
            print(f"{d}: still {was}% complete, so the published scan stays as it is")
            settle_day(d, was, listed[d].get("missing", 0))
        elif len(filled) < 2:        # at most two a run, so one run never takes too long; the rest go next time
            print(f"{d}: prices are complete now, filling it in")
            scan_one_day(args, cut, names, day, leave, fresh if day == target else {}, n_tickers, cache, trim_after(bars_fn, day), checked=True, t0=t0,
                         older=True)
            settle_day(d, good, len(leave))
            remark_next(d)
            filled.append(d)
    if filled:
        fresh["filled"] = filled
    return days_left, fresh


def _second_source(target: dt.date) -> dict | None:
    """Massive's prices for the published day, or None if they aren't out yet. Counts the try first, so a comparison
    that crashes can't repeat all night."""
    import crosscheck
    try:
        market = crosscheck.market_day(target.isoformat())
    except crosscheck.Unavailable as e:
        print(f"second source: {target} not compared: {e}", flush=True)
        return None
    if len(market) < crosscheck.MIN_ROWS:
        return None
    st = crosscheck._read(crosscheck.STATE)
    crosscheck.save_state(day=target.isoformat(), done=False,
                          tries=(st.get("tries", 0) if st.get("day") == target.isoformat() else 0) + 1)
    return market


def _held(fresh: dict, target: dt.date, why: str, cache) -> dict:
    """The target day didn't pass: leave it blank, throw out its saved prices, and let the next run check again."""
    hold_day(target.isoformat(), why)
    if cache is not None:
        cache.forget(target)
        cache.save()
    fresh["skipped"] = f"{target} isn't published yet. {why} It stays blank and gets checked again on the next run."
    return fresh


def scan_one_day(args, bars: dict, names: dict, scan_day: dt.date, leave: dict, fresh: dict, n_tickers: int, cache,
                 bars_fn, checked: bool, t0: float, older: bool = False, again: dict | None = None,
                 suspects: dict | None = None) -> None:
    """Scan `scan_day` from bars that already passed daycheck and publish it. `older` = filling in a past day.
    `again` = the lookup report when the newest day is rebuilt with company data that came in late."""
    etfs = ALL_ETFS
    # Drop symbols whose data stops earlier or has a hole, so nothing is scanned on an old or missing bar.
    pct, stale = bar_freshness(bars, scan_day)
    late = late_symbols(bars, stale)       # before they're removed: which of them trade enough to matter
    for t in {*stale, *leave}:
        bars.pop(t, None)
    fresh.update({"scanDay": scan_day.isoformat(), "pct": pct, "dropped": len(stale), "droppedLiquid": late[:100],
                  "holes": leave})
    print(f"{pct}% of symbols have {scan_day} bars; left out {len(stale)} that stop earlier")
    if stale:
        rest = sorted(set(stale) - set(late))
        print(f"  left out, $10+ and $10M+ a day: {len(late)} ({' '.join(late) or 'none'})")
        print(f"  left out, smaller: {len(rest)} ({' '.join(rest[:300])}{' ...' if len(rest) > 300 else ''})")
    if leave:
        print(f"  left out, a missing or repeated day: {len(leave)} (" + "; ".join(f"{t} {w}" for t, w in list(leave.items())[:60]) + ")")
    etf_chg = etf_changes(bars)
    etf_bars = {sym: (bars.get(sym) if sym in names else bars.pop(sym, None)) for sym in etfs}
    print(f"bars for {len(bars)} symbols ({time.time() - t0:.0f}s)")

    cands, scanned, as_of, uni = technical_pass(bars, names, bench=etf_bars.get("SPY"), qqq=etf_bars.get("QQQ"))
    if suspects:            # Yahoo and the second source still disagree: keep only badges that pass on both
        import crosscheck
        both = {t: crosscheck.with_market_bar(df, suspects[t]) if t in suspects else df for t, df in bars.items()}
        second = technical_pass(both, names, bench=etf_bars.get("SPY"), qqq=etf_bars.get("QQQ"))[0]
        off = crosscheck.keep_shared_badges(cands, second, suspects)
        print(f"badges left off, not the same on both sources: {len(off)}" + (f" ({'; '.join(off[:60])})" if off else ""))
    if not cands:
        raise RuntimeError("No stocks passed the filters. Check the data download in logs/scan.log.")
    print(f"{scanned} liquid stocks, {len(cands)} candidates as of {as_of}; fetching profiles...")
    profiles = load_profiles()
    want = [s["ticker"] for s in cands if not s["etf"]]
    lookups: dict = {}
    info = {t: _info_memo[t] for t in want if t in _info_memo}
    ask = [t for t in want if t not in info and t not in _info_asked]
    if ask:
        info.update(fetch_info(ask, report=lookups))
    fetch_eps_per_share([s["ticker"] for s in cands if not s["etf"]
                         and (s["_on"] or "CWH" in s["badges"] or "FB" in s["badges"])], info)
    _info_memo.update({t: i for t, i in info.items() if has_info(i)})
    fresh["infoPct"] = round(100 * sum(has_info(info.get(t)) for t in want) / len(want)) if want else 100
    left = lookups.pop("_left", [])
    fresh["info"] = lookups or again or {}     # retries, why it stopped, and which stocks are on saved data
    if scan_day.isoformat() >= (_load("latest").get("asOf") or ""):      # the newest scan: later runs ask for the rest
        if again is None:
            save_data("recheck", {"day": scan_day.isoformat(), "tries": 0, "missing": left})
        NIGHT_INFO.parent.mkdir(exist_ok=True)
        NIGHT_INFO.write_text(json.dumps({"day": scan_day.isoformat(), "info": {t: i for t, i in info.items() if has_info(i)}}),
                              encoding="utf-8")
    merge_profiles(profiles, info, dt.date.today().isoformat())
    if not older and again is None:
        extra = refresh_profiles(profiles, [u["ticker"] for u in uni], lambda ts: fetch_info(ts, background=True))
        print(f"profiles: {len(profiles)} cached, {extra} refreshed this run")
    save_profiles(profiles)
    removed: list[dict] = []
    stocks = cap_per_scan(weinstein_groups(apply_info(cands, info, as_of, etf_chg, profiles=profiles), uni, profiles),
                          removed=removed)
    apply_market_flags(stocks, etf_bars)
    print(f"{len(stocks)} stocks after market-cap filter ({time.time() - t0:.0f}s)")
    print(f"too quiet, left out: {len(removed)}" + (f" ({' '.join(x['t'] for x in removed)})" if removed else ""))
    verify_earnings(stocks)
    extend_hv(stocks, (dt.date.today() - dt.timedelta(days=int(365.25 * 5) + 20)).isoformat(), bars_fn)
    import options
    opts = options.load()
    if not older and again is None:
        opt_tickers = sorted({u["ticker"] for u in uni} | {s["ticker"] for s in stocks})
        fresh["options"] = options.update(opts, opt_tickers, dt.date.fromisoformat(as_of))
        options.save(opts)
    options.tag(stocks, opts)
    groups = compute_groups(uni, profiles, {s["ticker"] for s in stocks})
    kell_focus(stocks, groups)
    etf_tab = etf_table({k: v for k, v in etf_bars.items() if v is not None}, uni)
    print(f"groups: {len(groups['sectors'])} sectors ranked, {groups['coverage']}% of stocks have profiles")
    if cache is not None:
        cache.note_hits([s["ticker"] for s in stocks], as_of)
        cache.save()
    path = write_output(stocks, n_tickers, scanned, as_of, etf_chg, groups=groups, etfs=etf_tab, removed=removed,
                        checked=checked)
    print(f"wrote {path if not older else f'data/history/{as_of}.json'} in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
