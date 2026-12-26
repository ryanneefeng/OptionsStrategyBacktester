"""Trailing close-to-close volatility. Gaps restart the observation history."""

from math import sqrt

import numpy as np
import pandas as pd

from .models import finite


def _returns(closes, min_observations, annualization):
    if not isinstance(closes, pd.Series) or not isinstance(closes.index, pd.DatetimeIndex):
        raise ValueError("Supply a Series with a DatetimeIndex")
    dates = closes.index.normalize()
    if dates.hasnans or not dates.is_monotonic_increasing or not dates.is_unique:
        raise ValueError("Expected one observation per day in increasing order")
    if type(min_observations) is not int or min_observations < 1:
        raise ValueError("Expected positive integer min_observations")
    periods = finite(annualization, "annualization")
    if periods <= 0:
        raise ValueError("Expected positive annualization")
    if closes.dtype.kind not in "iuf":
        raise ValueError("Expected numeric closes")
    prices = closes.astype(float)
    if (prices <= 0).any() or np.isinf(prices).any():
        raise ValueError("Expected positive finite closes or missing values")
    return np.log(prices).diff(), sqrt(periods)


def rolling_volatility(closes: pd.Series, *, window: int, min_observations: int,
                       annualization: float) -> pd.Series:
    """Annualized sample SD over at most window consecutive daily log returns."""
    returns, scale = _returns(closes, min_observations, annualization)
    if type(window) is not int or not 2 <= min_observations <= window:
        raise ValueError("Require 2 <= min_observations <= integer window")
    groups = returns.groupby(returns.isna().cumsum())
    return groups.transform(lambda x: x.rolling(window, min_periods=min_observations)
                            .std(ddof=1)) * scale


def ewma_volatility(closes: pd.Series, *, decay: float, min_observations: int,
                    annualization: float) -> pd.Series:
    """Annualized zero-mean EWMA RMS, seeded by the first squared log return."""
    returns, scale = _returns(closes, min_observations, annualization)
    decay = finite(decay, "decay")
    if not 0 < decay < 1:
        raise ValueError("Expected decay strictly between zero and one")
    groups = returns.pow(2).groupby(returns.isna().cumsum())
    variance = groups.transform(lambda x: x.ewm(alpha=1 - decay, adjust=False,
                                                min_periods=min_observations).mean())
    return np.sqrt(variance) * scale
