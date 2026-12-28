"""Session-frequency portfolio statistics. Rates are fractions, losses positive."""

from math import ceil, expm1, log, sqrt

import numpy as np

YEAR = 252
TOL = 1e-14


def daily_returns(initial, equity):
    levels = np.r_[initial, np.asarray(equity, dtype=float)]
    if initial <= 0 or not np.isfinite(initial) or np.isinf(levels).any():
        raise ValueError("Invalid initial funding or infinite equity")
    previous = levels[:-1]
    eligible = (previous > 0) & np.isfinite(levels[1:])
    return np.divide(levels[1:], previous, out=np.full(previous.shape, np.nan),
                     where=eligible) - 1


def drawdowns(initial, equity):
    """Observed high-water mark persists. Count only consecutive known underwater days."""
    levels = np.asarray(equity, dtype=float)
    peaks = np.fmax.accumulate(np.r_[initial, levels])[1:]
    depths = 1 - levels / peaks
    underwater = depths > 0
    index = np.arange(1, len(levels) + 1)
    runs = index - np.maximum.accumulate(np.where(underwater, 0, index))
    return depths, runs


def tail_risk(outcomes, confidence=0.95):
    """Empirical loss quantile and mean of the worst fractional tail mass."""
    if not 0 < confidence < 1:
        raise ValueError("Confidence must be between zero and one")
    x = np.sort(np.asarray(outcomes, dtype=float))
    if x.ndim != 1 or not len(x) or not np.isfinite(x).all():
        raise ValueError("Expected finite observations")
    mass = len(x) * (1 - confidence)
    nearest = round(mass)
    if nearest and abs(mass - nearest) < 1e-10:
        mass = float(nearest)
    k = int(mass)
    var = -x[min(k, len(x)-1)]
    es = (-x[:k].sum() + (mass - k) * var) / mass
    return dict(var=float(var), expected_shortfall=float(es), tail_n=ceil(mass))


def performance(book, policy, confidence=0.95):
    equity = book.equity(policy)
    initial = book.initial
    total = len(equity)
    if not total or not 0 < confidence < 1:
        raise ValueError("Expected sessions and a valid confidence level")
    returns = daily_returns(initial, equity)
    valid = returns[np.isfinite(returns)]
    n = len(valid)
    observed = int(np.isfinite(equity).sum())
    depths, runs = drawdowns(initial, equity)
    trades = np.array([t["pnl"] for t in book.trades])
    metrics = {}

    def put(name, value, count, *flags):
        if value is not None and not np.isfinite(value):
            value, flags = None, (*flags, "numeric overflow")
        metrics[name] = dict(value=None if value is None else float(value),
                             n=count, flags=[s for s in flags if s])

    gap = "missing valuations" if observed < total else ""
    short = "less than one year" if total < YEAR else ""
    last = equity[-1]
    endpoints = 2 if np.isfinite(last) else 1
    missing_end = "missing terminal equity" if endpoints == 1 else ""
    put("cumulative_pnl", last - initial if not missing_end else None, endpoints, missing_end)
    put("total_return", last / initial - 1 if not missing_end else None, endpoints, missing_end)
    cagr = None
    if last > 0:
        try:
            cagr = expm1(log(last / initial) * YEAR / total)
        except OverflowError:
            pass
    put("cagr", cagr, endpoints, short, missing_end,
        "nonpositive terminal equity" if last <= 0 else "",
        "numeric overflow" if last > 0 and cagr is None else "")
    dd = np.nanmax(depths) if observed else None
    dd_flag = "intragap maximum drawdown may be unobserved" if gap else ""
    put("max_drawdown", dd, observed, dd_flag)
    put("drawdown_duration", runs.max() if observed else None, observed, dd_flag,
        "gaps interrupt duration" if gap else "", "unrecovered at cutoff" if runs[-1] else "")
    put("calmar", cagr / dd if dd and cagr is not None else None, observed,
        *metrics["cagr"]["flags"], dd_flag, "zero drawdown" if dd == 0 else "")

    sample = [gap, "nonpositive prior equity" if np.any(equity[:-1] <= 0) else "",
              "fewer than 30 returns" if n < 30 else ""]
    mean = valid.mean() if n else None
    sd = valid.std(ddof=1) if n >= 2 else None
    downside = np.sqrt(np.mean(np.minimum(valid, 0)**2)) if n else None
    if sd is not None and sd <= TOL:
        sd = 0
        sample.append("zero variance")
    put("annualized_volatility", sd * sqrt(YEAR) if sd is not None else None, n, *sample)
    put("sharpe", mean * sqrt(YEAR) / sd if sd else None, n, *sample,
        "need two returns" if n < 2 else "")
    put("sortino", mean * sqrt(YEAR) / downside if n >= 2 and downside > TOL else None,
        n, *sample, "need two returns" if n < 2 else "",
        "zero downside" if n and downside <= TOL else "")
    tail = tail_risk(valid, confidence) if n else dict(var=None, expected_shortfall=None, tail_n=0)
    for key in ("var", "expected_shortfall"):
        put(key, tail[key], n, *sample, "tail mass below five" if n * (1-confidence) < 5 else "")
        metrics[key]["tail_n"] = tail["tail_n"]

    count = len(trades)
    few = "fewer than 30 completed baskets" if count < 30 else ""
    losses = -trades[trades < 0].sum()
    put("win_rate", (trades > 0).mean() if count else None, count, few)
    put("profit_factor", trades[trades > 0].sum() / losses if losses else None,
        count, few, "no gross loss" if not losses else "")
    put("average_trade_pnl", trades.mean() if count else None, count, few)
    for name, amounts in (("capital", book.capital), ("collateral", book.collateral)):
        put(f"average_{name}_utilization", amounts.mean() / initial, total)
        put(f"max_{name}_utilization", amounts.max() / initial, total)

    return dict(policy=policy, initial=initial, sessions=total, observed=observed,
                coverage=observed / total, eligible_returns=n, completed_trades=count,
                nonpositive_equity=int((equity <= 0).sum()), metrics=metrics,
                warnings=book.audit["warnings"], limitations=book.audit["limitations"])
