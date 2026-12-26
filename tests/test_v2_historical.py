"""Synthetic daily estimation without data downloads or future observations."""

import math
from statistics import stdev

import numpy as np
import pandas as pd
import pytest

from src.pricing import ewma_volatility, rolling_volatility


def series(values):
    return pd.Series(values, index=pd.bdate_range("2025-01-02", periods=len(values)))


def test_rolling_sample_sd_and_configurable_warmup():
    returns = [.03, -.02, .01, .09]
    prices = series(100 * np.exp(np.cumsum([0., *returns])))
    actual = rolling_volatility(prices, window=3, min_observations=2, annualization=252)
    assert actual.iloc[:2].isna().all()
    for i in (2, 3, 4):
        expected = stdev(returns[max(0, i-3):i]) * math.sqrt(252)
        assert actual.iloc[i] == pytest.approx(expected, abs=1e-12)


def test_ewma_recursion_and_scale():
    prices = series(np.exp(np.cumsum([0., .1, -.2, .3])))
    actual = ewma_volatility(prices, decay=.75, min_observations=2, annualization=100)
    second = .75*.1**2 + .25*.2**2
    assert actual.iloc[:2].isna().all()
    assert actual.iloc[2] == pytest.approx(math.sqrt(second)*10)
    assert actual.iloc[3] == pytest.approx(math.sqrt(.75*second + .25*.3**2)*10)


@pytest.mark.parametrize("estimator,params", [
    (rolling_volatility, {"window": 6}), (ewma_volatility, {"decay": .94}),
])
def test_causal_prefix_invariance_and_missing_close_reset(estimator, params):
    prices = series([99, 105, 97, 100, np.nan, 88, 88, 88, 200])
    kwargs = dict(params, min_observations=2, annualization=252)
    result = estimator(prices, **kwargs)
    assert result.iloc[3] > 0
    assert result.iloc[4:7].isna().all()
    assert result.iloc[7] == 0
    assert result.iloc[8] > 0
    for i in range(1, len(prices)):
        pd.testing.assert_series_equal(estimator(prices.iloc[:i], **kwargs), result.iloc[:i])


@pytest.mark.parametrize("bad", [
    series([0, 2]), series([1, -1]), series([1, np.inf]), series([1, 2])[::-1],
    series([1, 2]).rename(index=lambda _: pd.Timestamp("2024-01-01")),
    pd.Series([1, 2]), series(["bad", "3"]),
])
def test_invalid_price_history(bad):
    with pytest.raises(ValueError):
        rolling_volatility(bad, window=5, min_observations=2, annualization=252)


@pytest.mark.parametrize("fn, kwargs", [
    (rolling_volatility, dict(window=1, min_observations=2)),
    (rolling_volatility, dict(window=5, min_observations=1)),
    (rolling_volatility, dict(window=5, min_observations=2, annualization=0)),
    (ewma_volatility, dict(decay=1, min_observations=2)),
    (ewma_volatility, dict(decay=0, min_observations=2)),
    (ewma_volatility, dict(decay=.94, min_observations=0)),
])
def test_invalid_estimation_settings(fn, kwargs):
    with pytest.raises(ValueError):
        fn(series([1, 2, 3]), **dict({"annualization": 252}, **kwargs))
