"""Authorized-local adapter for processed Phase 1 tables. No raw inputs."""

from collections import Counter
from datetime import timedelta
from itertools import groupby
from math import isfinite
from operator import itemgetter
from pathlib import Path

import duckdb
import exchange_calendars as xc
import pandas as pd

from src.engine import Session
from src.engine.expiry import UnsupportedExpiry
from src.pricing.market import from_phase1

from .experiment import Frame
from .strategies import signals


def calendar(period, settings):
    end = period.end + timedelta(days=settings.far_days + settings.tolerance_days + 14)
    dates = list(xc.get_calendar("XNYS", start=period.start, end=end).sessions.date)
    schedule = {a: b for a, b in zip(dates, dates[1:]) if a <= period.end}
    return schedule, set(dates)


def _rows(db, dataset: Path, period, settings):
    """Sort at most one yearly projection in DuckDB. Stream batches into Python."""
    for year in range(period.start.year, period.end.year + 1):
        path = dataset / "options" / f"{year}.parquet"
        cursor = db.execute("""
            SELECT date, secid, optionid, exdate, dte, cp_flag, strike, contract_size,
                   ss_flag, standard_contract, exercise_style, am_settlement,
                   best_bid, best_offer, usable_quote, iv
            FROM read_parquet(?)
            WHERE date BETWEEN ? AND ? AND dte BETWEEN 0 AND ?
            ORDER BY date, optionid
        """, [str(path), period.start, period.end, settings.far_days + settings.tolerance_days])
        columns = [item[0] for item in cursor.description]
        while batch := cursor.fetchmany(4096):
            for row in batch:
                yield dict(zip(columns, row))


def _chain(rows, settings):
    quotes, vendor, excluded = [], {}, Counter()
    filtered = {}
    for row in rows:
        if not row["standard_contract"]:
            reason = "nonstandard"
        elif row["exercise_style"] != "A" or row["am_settlement"] != settings.pm_code:
            reason = "incompatible exercise or timing"
        elif any(x is not None and not isfinite(x) for x in (row["best_bid"], row["best_offer"])):
            reason = "nonfinite side"
        else:
            try:
                obs = from_phase1(row, pm_code=settings.pm_code)
            except UnsupportedExpiry as exc:
                reason = str(exc)
            else:
                quotes.append(obs.quote)
                vendor[row["optionid"]] = obs.vendor_iv
                problem = obs.quote.problem(row["date"])
                if problem:
                    excluded[problem] += 1
                continue
        excluded[reason] += 1
        filtered[row["optionid"]] = reason
    return tuple(quotes), vendor, dict(excluded), filtered


def frames(dataset, period, settings, schedule, scratch):
    """Provide an explicit observation even when an entire chain or close is absent."""
    with duckdb.connect(config={"threads": 2, "memory_limit": "768MB",
                                "temp_directory": str(scratch)}) as db:
        rows = db.execute("""
            SELECT date, close FROM read_parquet(?) WHERE secid=109820 AND date BETWEEN ? AND ?
            ORDER BY date
        """, [str(dataset / "underlying.parquet"), period.start, period.end]).fetchall()
        spot = dict(rows)
        if len(spot) != len(rows) or spot.keys() - schedule.keys():
            raise ValueError("Duplicate or unexpected underlying dates")
        closes = pd.Series([spot.get(day) for day in schedule],
                           index=pd.DatetimeIndex(schedule.keys()), dtype=float)
        features = signals(closes)
        grouped = groupby(_rows(db, dataset, period, settings), itemgetter("date"))
        current = next(grouped, None)
        for day in schedule:
            if current and current[0] < day:
                raise ValueError("Unexpected option session")
            matched = current is not None and current[0] == day
            quotes, vendor, reasons, filtered = _chain(current[1] if matched else (), settings)
            session = Session(day, quotes, underlying_close=spot.get(day), excluded_quotes=filtered)
            yield Frame(session, features[day], vendor, reasons)
            if matched:
                current = next(grouped, None)
        if current is not None:
            raise ValueError("Unexpected option session")
