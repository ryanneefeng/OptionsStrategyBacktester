"""Conservative pre-session lookups. No same-day observations or future fills."""

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import duckdb


@dataclass(frozen=True)
class Rate:
    curve_date: date
    decimal: float


def zero_rate(dataset: Path, as_of: date, days: int, max_age_days: int = 7) -> Rate | None:
    """Linearly interpolate within the latest prior curve at calendar-day tenor."""
    if days <= 0 or max_age_days <= 0:
        raise ValueError("Tenor and age limit must be positive")
    with duckdb.connect() as db:
        curve_date, lo, hi, low_rate, high_rate = db.execute("""
            WITH eligible AS (
                SELECT * FROM read_parquet(?) WHERE date >= ? AND date < ?
            ), latest AS (
                SELECT * FROM eligible WHERE date = (SELECT max(date) FROM eligible)
            )
            SELECT max(date), max(days) FILTER (days <= ?), min(days) FILTER (days >= ?),
                   arg_max(rate_decimal, days) FILTER (days <= ?),
                   arg_min(rate_decimal, days) FILTER (days >= ?)
            FROM latest
        """, [str(dataset / "curves.parquet"), as_of - timedelta(days=max_age_days),
              as_of, days, days, days, days]).fetchone()
    if lo is None or hi is None:
        return None
    weight = (days - lo) / (hi - lo) if hi != lo else 0
    return Rate(curve_date, low_rate + weight * (high_rate - low_rate))


def realized_dividends(dataset: Path, as_of: date) -> list[tuple[date, date, float]]:
    """Return (ex-date, payment date, USD/share) for prior realized events only."""
    with duckdb.connect() as db:
        return db.execute("""
            SELECT ex_date, payment_date, amount FROM read_parquet(?)
            WHERE realized_on < ? ORDER BY ex_date, record_date, seq_num
        """, [str(dataset / "dividends.parquet"), as_of]).fetchall()
