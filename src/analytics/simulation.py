"""Underlying GBM and separate moving-block portfolio experiments."""

from math import ceil, isfinite, sqrt

import numpy as np

from .metrics import TOL, YEAR, tail_risk


class InsufficientData(ValueError):
    """A valid replay need not identify a simulation."""


def _positive_counts(*counts):
    if any(type(n) is not int or n <= 0 for n in counts):
        raise ValueError("Expected positive integer counts")


def _development(stage):
    if stage != "development":
        raise ValueError("Only development data may calibrate simulations")


def calibrate_gbm(closes, *, stage):
    _development(stage)
    levels = np.asarray(closes, dtype=float)
    if levels.ndim != 1 or np.isinf(levels).any() or np.any(levels <= 0):
        raise ValueError("Expected positive closes or gaps")
    increments = np.diff(np.log(levels))
    x = increments[np.isfinite(increments)]
    if len(x) < 2:
        raise InsufficientData("Need two adjacent-pair log returns")
    sigma = float(x.std(ddof=1) * sqrt(YEAR))
    return dict(mu=float(YEAR * x.mean() + sigma**2 / 2), sigma=sigma, n=len(x),
                excluded=len(increments)-len(x))


def _gbm(initial, mu, sigma, *, paths, horizon, dt, seed):
    _positive_counts(paths, horizon)
    if (not all(map(isfinite, (initial, mu, sigma, dt)))
            or initial <= 0 or sigma < 0 or dt <= 0):
        raise ValueError("Invalid GBM inputs")
    values = np.empty((paths, horizon + 1))
    values[:, 0] = initial
    steps = values[:, 1:]
    steps[:] = np.random.default_rng(seed).standard_normal(steps.shape)
    steps *= sigma * sqrt(dt)
    steps += (mu - .5 * sigma**2) * dt
    np.cumsum(steps, axis=1, out=steps)
    np.exp(steps, out=steps)
    steps *= initial
    if not np.isfinite(steps).all() or np.any(steps <= 0):
        raise ArithmeticError("GBM outside floating point range")
    return values


def physical_gbm(initial, mu, sigma, *, paths=10000, horizon=252, dt=1/YEAR, seed=42):
    """Physical annual price drift. Matrix shape (paths, horizon + 1)."""
    return _gbm(initial, mu, sigma, paths=paths, horizon=horizon, dt=dt, seed=seed)


def risk_neutral_gbm(initial, rate, yield_rate, sigma, *, paths=10000, horizon=252,
                     dt=1/YEAR, seed=42):
    """Pricing measure with continuous annual rate and dividend yield."""
    return _gbm(initial, rate - yield_rate, sigma, paths=paths, horizon=horizon, dt=dt, seed=seed)


def blocks(returns, length, *, stage, with_counts=False):
    """Overlapping candidates. NaNs separate runs, including both sides of gaps."""
    _development(stage)
    _positive_counts(length)
    x = np.asarray(returns, dtype=float)
    if x.ndim != 1 or np.isinf(x).any():
        raise ValueError("Expected a series of returns with NaN gaps")
    if np.any(x <= -1):
        raise InsufficientData("Nonpositive wealth transition prevents proportional simulation")
    if len(x) >= length:
        windows = np.lib.stride_tricks.sliding_window_view(x, length)
        starts = np.flatnonzero(np.isfinite(windows).all(axis=1))
        if len(starts):
            valid = windows[starts]
            if with_counts:
                covered = length + int(np.minimum(np.diff(starts), length).sum())
                return valid, covered
            return valid
    raise InsufficientData("No complete development block")


def _draw(candidates, paths, horizon, rng):
    indexes = rng.integers(len(candidates), size=(paths, ceil(horizon / candidates.shape[1])))
    return candidates[indexes].reshape(paths, -1)[:, :horizon]


def block_expectation(candidates, initial, horizon):
    """Conditional expectations under uniform iid draws of whole eligible blocks."""
    _positive_counts(horizon)
    q, r = divmod(horizon, candidates.shape[1])
    gross = np.prod(1 + candidates, axis=1)
    prefix = np.prod(1 + candidates[:, :r], axis=1)
    full = gross.mean()**q
    linear = q * candidates.sum(axis=1).mean() + candidates[:, :r].sum(axis=1).mean()
    return dict(full_blocks=q, prefix_sessions=r,
                weighted_linear_pnl=float(initial * linear),
                full_blocks_pnl=float(initial * (full - 1)),
                expected_pnl=float(initial * (full * prefix.mean() - 1)))


def bootstrap(returns, initial, *, stage, length=10, paths=10000, horizon=252, seed=42):
    candidates = blocks(returns, length, stage=stage)
    return compound_blocks(candidates, initial, paths, horizon, seed)


def compound_blocks(candidates, initial, paths, horizon, seed):
    """Simulate from a prevalidated development block library."""
    _positive_counts(paths, horizon)
    if not isfinite(initial) or initial <= 0:
        raise ValueError("Expected positive initial capital")
    samples = _draw(candidates, paths, horizon, np.random.default_rng(seed))
    values = np.empty((paths, horizon + 1))
    values[:, 0] = initial
    np.cumprod(1 + samples, axis=1, out=values[:, 1:])
    values[:, 1:] *= initial
    if not np.isfinite(values).all() or np.any(values <= 0):
        raise ArithmeticError("Bootstrap outside floating point range")
    return values


def uncertainty(returns, *, stage, length=10, reps=2000, seed=42):
    """Percentile intervals for two estimators, distinct from trajectory quantiles."""
    _positive_counts(reps)
    candidates, n = blocks(returns, length, stage=stage, with_counts=True)
    if n < max(30, 2 * length) or len(candidates) < 2:
        raise InsufficientData("Need 30 returns, two block lengths and two candidates")
    rng = np.random.default_rng(seed)
    estimates = []
    for start in range(0, reps, 256):
        sample = _draw(candidates, min(reps - start, 256), n, rng)
        estimates.append(np.column_stack([sample.mean(axis=1), sample.std(axis=1, ddof=1)
                                           * sqrt(YEAR)]))
    mean, vol = np.quantile(np.vstack(estimates), [.025, .975], axis=0).T
    return dict(n=n, reps=reps, daily_mean=mean.tolist(), annualized_volatility=vol.tolist())


def trajectory(values):
    quantiles = np.quantile(values, [.05, .25, .5, .75, .95], axis=0)
    return dict(mean=values.mean(axis=0).tolist(),
                **dict(zip(("p05", "p25", "median", "p75", "p95"), quantiles.tolist())))


def terminal(values, confidence=0.95):
    """Return pathwise observations for export and their aggregate statistics."""
    pnl = values[:, -1] - values[:, 0]
    # Absorb roundoff from compounding a mathematically flat trajectory.
    pnl[np.abs(pnl) <= TOL * values[:, 0]] = 0
    peaks = np.maximum.accumulate(values, axis=1)
    drawdown = 1 - np.min(values / peaks, axis=1)
    counts = dict(positive=int((pnl > 0).sum()), negative=int((pnl < 0).sum()),
                  zero=int((pnl == 0).sum()))
    stats = dict(counts=counts, probabilities={k: v / len(pnl) for k, v in counts.items()},
                 mean_pnl=float(pnl.mean()), median_pnl=float(np.median(pnl)),
                 mean_pnl_mcse=float(pnl.std(ddof=1) / sqrt(len(pnl))) if len(pnl) > 1 else None,
                 mean_max_drawdown=float(drawdown.mean()),
                 p95_max_drawdown=float(np.quantile(drawdown, .95)),
                 **tail_risk(pnl, confidence))
    return pnl, drawdown, stats
