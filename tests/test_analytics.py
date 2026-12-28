"""Independent checks in USD, simple returns and annualized fractions."""

from math import exp, log, sqrt

import numpy as np
import pytest

from src.analytics.metrics import daily_returns, drawdowns, performance, tail_risk
from src.analytics.replay import PRIMARY, Portfolio, completed_trades
from src.analytics.simulation import (InsufficientData, blocks, bootstrap, calibrate_gbm,
                                      physical_gbm, risk_neutral_gbm, terminal, trajectory,
                                      uncertainty)


def portfolio(levels, trades=()):
    return Portfolio(100, {PRIMARY: np.array(levels, float)}, np.arange(len(levels)) * 10,
                     np.arange(len(levels)) * 5, tuple(dict(pnl=x) for x in trades),
                     dict(warnings=[], limitations=[]))


def test_independent_portfolio_statistics():
    # Simple daily returns +10%, -20%, +10%, 0%. Mean exactly zero.
    book = portfolio([110, 88, 96.8, 96.8], [10, -4, 0, 2])
    m = performance(book, PRIMARY, .75)["metrics"]
    annual = .968**63 - 1
    expected = dict(cumulative_pnl=-3.2, total_return=-.032, cagr=annual,
                    annualized_volatility=sqrt(.02 * 252), sharpe=0, sortino=0,
                    max_drawdown=.2, calmar=annual / .2, drawdown_duration=3,
                    var=0, expected_shortfall=.2, win_rate=.5, profit_factor=3,
                    average_trade_pnl=2, average_capital_utilization=.15,
                    max_capital_utilization=.30, average_collateral_utilization=.075,
                    max_collateral_utilization=.15)
    assert {k: v["value"] for k, v in m.items()} == pytest.approx(expected)
    assert m["total_return"]["n"] == 2
    assert m["sharpe"]["n"] == 4 and m["var"]["tail_n"] == 1
    assert "less than one year" in m["cagr"]["flags"]


def test_negative_returns_and_downside_denominator():
    # +10%, -20%. Sample SD = .30/sqrt(2), downside RMS = .20/sqrt(2).
    m = performance(portfolio([110, 88]), PRIMARY)["metrics"]
    assert m["sharpe"]["value"] == pytest.approx(-.05 * sqrt(504) / .3)
    assert m["sortino"]["value"] == pytest.approx(-.05 * sqrt(504) / .2)
    assert m["total_return"]["value"] == pytest.approx(-.12)
    tail = tail_risk([-6, -3, -2, 4, 8], .7)
    assert tail == pytest.approx(dict(var=3, expected_shortfall=5, tail_n=2))


def test_flat_and_constant_growth():
    m = performance(portfolio([100] * 252), PRIMARY)["metrics"]
    for key in ("sharpe", "sortino", "calmar", "profit_factor", "win_rate", "average_trade_pnl"):
        assert m[key]["value"] is None and m[key]["flags"]
    for key in ("cagr", "max_drawdown", "drawdown_duration", "annualized_volatility", "var"):
        assert m[key]["value"] == 0
    m = performance(portfolio([110, 121, 133.1], [2]), PRIMARY)["metrics"]
    assert m["profit_factor"]["value"] is None and m["win_rate"]["value"] == 1
    assert m["sharpe"]["value"] is None and m["sortino"]["value"] is None
    assert "zero variance" in m["annualized_volatility"]["flags"]


def test_gaps_no_bridging_and_recovery():
    y = [120, 110, np.nan, 90, 99, 120, 108]
    np.testing.assert_allclose(daily_returns(100, y), [.2, -1/12, np.nan, np.nan, .1, 120/99-1, -.1])
    depth, duration = drawdowns(100, y)
    np.testing.assert_allclose(depth, [0, 1/12, np.nan, .25, .175, 0, .1])
    np.testing.assert_array_equal(duration, [0, 1, 0, 1, 2, 0, 1])
    report = performance(portfolio(y), PRIMARY)
    m = report["metrics"]
    assert report["coverage"] == 6/7 and report["eligible_returns"] == 5
    assert m["max_drawdown"]["value"] == .25 and m["max_drawdown"]["n"] == 6
    assert "intragap" in m["max_drawdown"]["flags"][0]
    assert m["drawdown_duration"]["value"] == 2
    assert m["total_return"]["value"] == pytest.approx(.08)
    assert m["sharpe"]["n"] == 5 and m["average_capital_utilization"]["n"] == 7


@pytest.mark.parametrize("levels", [[None], [100, None], [None, None]])
def test_unknown_endpoint(levels):
    m = performance(portfolio(levels), PRIMARY)["metrics"]
    for key in ("total_return", "cagr", "cumulative_pnl", "sharpe", "sortino", "calmar"):
        assert m[key]["value"] is None and m[key]["flags"]
    assert m["annualized_volatility"]["value"] is None
    if levels[0] is None:
        assert m["max_drawdown"]["value"] is None


def test_nonpositive_equity_and_policy_errors():
    book = portfolio([0, 20, -10])
    np.testing.assert_allclose(daily_returns(100, book.equity()), [-1, np.nan, -1.5])
    assert performance(book, PRIMARY)["metrics"]["cagr"]["value"] is None
    with pytest.raises(ValueError, match="policy"):
        book.equity("best")


def test_completed_baskets_include_residual_and_exclude_boundary():
    def event(day, key, quantity, action, flow):
        fill = dict(day=str(day), quantity=quantity, action=action, contract=dict(option_id=key))
        return dict(fill=fill, cash_change=str(flow))

    def state(day, cash, positions):
        return dict(day=str(day), cash=str(cash),
                    positions={str(k): dict(quantity=q) for k, q in positions.items()})

    ledger = [event(1, 1, -1, "open", 10), event(1, 2, 1, "open", -15),
              event(2, 1, 1, "assignment_proxy", -5), event(3, 2, -1, "close", 20),
              event(4, 0, 100, "open", -90)]
    daily = [state(1, 95, {1: -1, 2: 1}), state(2, 90, {2: 1}), state(3, 110, {}),
             state(4, 20, {0: 100})]
    assert completed_trades(ledger, daily, 100) == (dict(opened="1", closed="3", pnl=10.),)


def test_gbm_moments_terminal_distribution_and_measure():
    paths = physical_gbm(100, .06, .2, horizon=12, dt=1/12)
    assert paths.shape == (10000, 13)
    np.testing.assert_array_equal(paths[:, 0], 100)
    increments = np.diff(np.log(paths), axis=1)
    assert increments.mean() == pytest.approx(.04/12, abs=.0006)
    assert increments.var() == pytest.approx(.04/12, rel=.02)
    end = paths[:, -1]
    assert end.mean() == pytest.approx(100 * exp(.06), rel=.008)
    assert end.var() == pytest.approx(10000 * exp(.12) * (exp(.04) - 1), rel=.05)
    assert np.median(end) == pytest.approx(100 * exp(.04), rel=.01)
    assert np.mean(end < 100 * exp(.04 - 1.644854*.2)) == pytest.approx(.05, abs=.01)
    np.testing.assert_array_equal(paths, physical_gbm(100, .06, .2, horizon=12, dt=1/12, seed=42))
    neutral = risk_neutral_gbm(100, .05, .02, 0, paths=3, horizon=2, dt=.5)
    np.testing.assert_allclose(neutral[:, -1], 100 * exp(.03))


def test_calibration_skips_nonadjacent_prices():
    fit = calibrate_gbm([100, 110, np.nan, 40, 36], stage="development")
    a, b = log(1.1), log(.9)
    variance = 126 * (a-b)**2
    assert fit == pytest.approx(dict(n=2, excluded=2, sigma=sqrt(variance),
                                     mu=126 * (a+b) + variance/2))
    with pytest.raises(InsufficientData):
        calibrate_gbm([10, None, 12], stage="development")


@pytest.mark.parametrize("stage", ["holdout", "validation"])
def test_evaluation_cannot_calibrate(stage):
    with pytest.raises(ValueError, match="development"):
        calibrate_gbm([1, 2, 3], stage=stage)
    with pytest.raises(ValueError, match="development"):
        bootstrap([.1]*20, 100, stage=stage)
    with pytest.raises(ValueError, match="development"):
        uncertainty([.1]*50, stage=stage)


def test_moving_blocks_and_compounding():
    x = [.1, -.1, .2, np.nan, np.nan, .3, -.2]
    b = blocks(x, 2, stage="development")
    np.testing.assert_allclose(b, [[.1, -.1], [-.1, .2], [.3, -.2]])
    options = dict(paths=50, length=2, horizon=5, stage="development", seed=12)
    values = bootstrap(x, 150, **options)
    assert values.shape == (50, 6)
    np.testing.assert_array_equal(values, bootstrap(x, 150, **options))
    pairs = (values[:, 1:5] / values[:, :4] - 1).reshape(-1, 2)
    assert all(any(np.allclose(row, pair) for row in b) for pair in pairs)
    constant = bootstrap([.1, -.1], 100, **options)
    np.testing.assert_allclose(constant[0], [100, 110, 99, 108.9, 98.01, 107.811])
    with pytest.raises(InsufficientData):
        bootstrap(x, 100, length=4, stage="development")
    with pytest.raises(InsufficientData):
        bootstrap([.1, -1], 100, length=1, stage="development")


def test_block_coverage_excludes_isolated_returns_and_counts_overlaps_once():
    series = [0, .01, .02, .03, np.nan, .02, np.nan, .02, .03, .04]
    candidates, covered = blocks(series, 3, stage="development", with_counts=True)
    assert len(candidates) == 3
    assert covered == 7


def test_terminal_classification_and_path_summaries():
    paths = np.array([[100., 120, 108], [100, 90, 80], [100, 75, 100], [100, 80, 110]])
    pnl, dd, stats = terminal(paths, .75)
    np.testing.assert_allclose(pnl, [8, -20, 0, 10])
    np.testing.assert_allclose(dd, [.1, .2, .25, .2])
    assert stats["counts"] == dict(positive=2, negative=1, zero=1)
    assert stats["probabilities"] == dict(positive=.5, negative=.25, zero=.25)
    assert stats["expected_shortfall"] == 20 and stats["var"] == 0
    summary = trajectory(paths)
    assert summary["mean"] == [100, 91.25, 99.5]
    assert summary["median"] == [100, 85, 104]
    assert summary["p25"][-1] == 95 and summary["p95"][-1] == 109.7


def test_estimator_intervals_reproducible_and_too_short():
    x = [.01, .02, -.01, np.nan] * 20
    result = uncertainty(x, stage="development", length=2, reps=500)
    assert result == uncertainty(x, stage="development", length=2, reps=500)
    assert result["n"] == 60
    assert result["daily_mean"][0] < result["daily_mean"][1]
    with pytest.raises(InsufficientData):
        uncertainty(x[:12], stage="development", length=2)
