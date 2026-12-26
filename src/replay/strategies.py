"""V1 entry rules expressed as intentions. No contract IDs, prices or balances here."""

from dataclasses import dataclass
from datetime import date

import pandas as pd

from src.pricing import ewma_volatility, rolling_volatility


@dataclass(frozen=True)
class Strategy:
    trigger: str
    # Each target is (right, percent of signal spot, signed lots).
    legs: tuple[tuple[str, int, int], ...]
    shares: int = 0
    calendar: bool = False

    @property
    def limitations(self) -> tuple[str, ...]:
        issues = []
        if any(quantity < 0 for _, _, quantity in self.legs):
            issues.append("Short American options: early assignment is not modeled")
        if self.shares:
            issues.append("Incomplete historical comparison: stock dividends are excluded")
        return tuple(issues)


STRATEGIES = {
    "long_put": Strategy("death", (("P", 95, 1),)),
    "cash_secured_short_put": Strategy("above", (("P", 95, -1),)),
    "bear_put_spread": Strategy("death", (("P", 98, 1), ("P", 92, -1))),
    "long_call": Strategy("golden", (("C", 105, 1),)),
    "covered_call": Strategy("above", (("C", 105, -1),), shares=100),
    "bull_call_spread": Strategy("golden", (("C", 102, 1), ("C", 108, -1))),
    "long_straddle": Strategy("periodic", (("C", 100, 1), ("P", 100, 1))),
    "iron_condor": Strategy("high", (("C", 105, -1), ("C", 110, 1),
                                     ("P", 95, -1), ("P", 90, 1))),
    "collar": Strategy("above", (("P", 95, 1), ("C", 105, -1)), shares=100),
    "short_straddle": Strategy("high", (("C", 100, -1), ("P", 100, -1))),
    "long_strangle": Strategy("low", (("C", 105, 1), ("P", 95, 1))),
    "calendar_spread": Strategy("drop", (("C", 100, -1), ("C", 100, 1)), calendar=True),
}


@dataclass(frozen=True)
class Signals:
    day: date
    ewma: float | None
    historical: float | None
    active: tuple[str, ...]


def signals(closes: pd.Series) -> dict[date, Signals]:
    """Causal features for one evaluation period. Only today's row reaches a strategy."""
    ewma = ewma_volatility(closes, decay=.94, min_observations=1, annualization=252)
    hv = rolling_volatility(closes, window=30, min_observations=30, annualization=252)
    slow = closes.rolling(200).mean()
    difference = closes.rolling(50).mean() - slow
    prior = difference.shift(1)
    triggers = {
        "death": (difference < 0) & (prior >= 0),
        "golden": (difference > 0) & (prior <= 0),
        "above": closes > slow,
        "periodic": pd.Series([i % 63 == 0 for i in range(len(closes))], index=closes.index),
        "high": ewma > 1.3 * hv,
        "low": (hv > 0) & (ewma < .8 * hv),
        "drop": ewma < .9 * ewma.rolling(90).mean(),
    }
    result = {}
    for i, stamp in enumerate(closes.index):
        day = stamp.date()
        e, h = ewma.iloc[i], hv.iloc[i]
        active = tuple(key for key, mask in triggers.items() if e > 0 and mask.iloc[i])
        result[day] = Signals(day, None if pd.isna(e) else float(e),
                              None if pd.isna(h) else float(h), active)
    return result
