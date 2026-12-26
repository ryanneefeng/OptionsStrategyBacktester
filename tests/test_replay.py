"""Deterministic strategy, engine and accounting checks using only invented fixtures."""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal

import exchange_calendars as xc
import pandas as pd
import pytest

from src.engine import Contract, Quote, Session
from src.pricing.market import YieldAssumption
from src.replay.config import Settings
from src.replay.experiment import Frame, run_period
from src.replay.selection import Unavailable, select
from src.replay.strategies import STRATEGIES, Signals, signals

DAY = date(2024, 6, 3)
SESSIONS = list(xc.get_calendar("XNYS", start="2023-06-01", end="2024-08-01").sessions.date)
START = SESSIONS.index(DAY)


def day(i):
    return SESSIONS[START + i]


def config(*names, **changes):
    base = dict(pm_code="fixture", american_convention="expiry_close_cash_no_early",
                strategies=names or tuple(STRATEGIES), near_days=3, far_days=8,
                tolerance_days=0, commission=1, assume_unknown_size=True, stock_close_proxy=True)
    return Settings(**dict(base, **changes))


def chain(i, *, expiry=3, bid=1, ask=2):
    return tuple(Quote(Contract(k + (1000 if right == "P" else 0), k, day(expiry), right),
                       day(i), bid, ask)
                 for right in "CP" for k in (90, 92, 95, 98, 100, 102, 105, 108, 110)) + (
                     Quote(Contract(2000, 100, day(expiry + 3), "C"), day(i), bid, ask),)


def frame(i, *, spot=100, quotes=None, active=()):
    session = Session(day(i), chain(i) if quotes is None else quotes, underlying_close=spot)
    return Frame(session, Signals(day(i), .2, .15, active))


def simulate(settings, data, **kwargs):
    following = dict(zip(SESSIONS, SESSIONS[1:]))
    schedule = {f.session.day: following[f.session.day] for f in data}
    return run_period(settings, iter(data), schedule, set(SESSIONS), **kwargs)


# Independent expected IDs, signed quantities (zero is shares) and dollar outcomes.
CASES = {
    "long_put": ("death", {1095: 1}, -201),
    "cash_secured_short_put": ("above", {1095: -1}, 99),
    "bear_put_spread": ("death", {1098: 1, 1092: -1}, -102),
    "long_call": ("golden", {105: 1}, 299),
    "covered_call": ("above", {105: -1, 0: 100}, 599),
    "bull_call_spread": ("golden", {102: 1, 108: -1}, 498),
    "long_straddle": ("periodic", {100: 1, 1100: 1}, 598),
    "iron_condor": ("high", {105: -1, 110: 1, 1095: -1, 1090: 1}, -704),
    "collar": ("above", {1095: 1, 105: -1, 0: 100}, 398),
    "short_straddle": ("high", {100: -1, 1100: -1}, -802),
    "long_strangle": ("low", {105: 1, 1095: 1}, 98),
    "calendar_spread": ("drop", {100: -1, 2000: 1}, -1003),
}


def history(trigger):
    return {"death": [101.] * 200 + [100.], "golden": [99.] * 200 + [100.],
            "above": [99.] * 200 + [100.], "periodic": [99.] + [100.] * 63,
            "high": [99.] * 30 + [100.], "low": [99.] * 3 + [100.] * 29,
            "drop": [99.] + [100.] * 90}[trigger]


@pytest.mark.parametrize("name", CASES)
def test_real_signal_to_final_cash(name):
    trigger, expected, pnl = CASES[name]
    prices = history(trigger)
    start = 1 - len(prices)
    series = pd.Series(prices + [100., 100., 110.],
                       index=pd.DatetimeIndex(SESSIONS[START + start:START + 4]))
    rows = signals(series)
    assert trigger in rows[DAY].active
    data = [Frame(Session(d, chain((d - DAY).days) if d >= DAY else (),
                          underlying_close=series.loc[pd.Timestamp(d)]), signal)
            for d, signal in rows.items()]
    outcome = simulate(config(name), data)[name]
    result = outcome.result
    for state, snapshot in zip(result.daily, outcome.valuations, strict=True):
        strict = snapshot.policies["strict"]
        assert state.day == snapshot.day
        assert (strict.equity, strict.unrealized, strict.marks, strict.mark_issues) == (
            state.equity, state.unrealized, state.marks, state.mark_issues)
        assert snapshot.policies["conservative_extended"] == strict
        if not state.positions:
            assert snapshot.policies["indicative_midpoint"].equity == state.cash
    decision = result.decisions[0]
    assert (decision.submitted, decision.attempted) == (DAY, day(1))
    assert {f.contract.option_id: f.quantity for f in decision.fills} == expected
    for fill in decision.fills:
        assert fill.price == (100 if not fill.contract.option_id else 2 if fill.quantity > 0 else 1)
        assert fill.fee == int(bool(fill.contract.option_id))
        assert fill.assumed_size
    assert result.daily[0].equity == result.initial
    assert result.daily[-1].realized == pnl
    assert result.daily[-1].equity == result.initial + pnl == result.daily[-1].cash
    assert not result.daily[-1].positions and not outcome.warnings
    assert all(s.equity == result.initial + s.realized + s.unrealized for s in result.daily)
    if name == "calendar_spread":
        exit_order = result.decisions[-1]
        assert exit_order.submitted == day(2) and exit_order.attempted == day(3)
        assert exit_order.fills[0].price == 1
    result.reconcile()


def test_joint_selection_deterministic_ties_missing_expiries_and_strike_rules():
    cfg = config(tolerance_days=1)
    quotes = [Quote(Contract(i, k, day(t), r), DAY, 1, 2)
              for i, k, t, r in [(9, 99, 2, "C"), (1, 99, 2, "C"), (2, 99, 2, "P"),
                                 (3, 100, 2, "C"), (4, 100, 4, "C"), (5, 100, 4, "P")]]
    def choose(available, settings):
        return select(STRATEGIES["long_straddle"], Session(DAY, tuple(available), underlying_close=100),
                      settings, day(1), {day(2), day(4)})
    assert [leg.option_id for leg in choose(reversed(quotes), cfg).legs] == [1, 2]
    assert [leg.option_id for leg in choose(quotes, replace(cfg, strike_tolerance=0)).legs] == [4, 5]
    with pytest.raises(Unavailable, match="expiration"):
        choose(quotes, config())
    with pytest.raises(Unavailable, match="strikes"):
        choose(quotes[:2], cfg)


@pytest.mark.parametrize("bad", ["missing", "crossed", "zero", "wide", "size", "capital"])
def test_atomic_rejections(bad):
    settings = config("bull_call_spread", max_spread=1, assume_unknown_size=bad != "size",
                      max_capital=5000 if bad == "capital" else None)
    changes = {"missing": dict(ask=None), "crossed": dict(bid=3), "zero": dict(bid=0),
               "wide": dict(ask=4)}
    quotes = [replace(q, **changes.get(bad, {})) if q.contract.option_id == 108 else q
              for q in chain(1)]
    result = simulate(settings, [frame(0, active=("golden",)), frame(1, quotes=quotes)])
    run = result["bull_call_spread"].result
    assert run.decisions[0].reason and not run.transactions
    assert run.daily[-1].cash == run.initial and not run.daily[-1].positions


def test_repeated_entries_sizing_slippage_and_overlap():
    name = "long_call"
    cfg = config(name, lots=2, hold_sessions=1, slippage=".10", near_days=4, tolerance_days=1)
    data = []
    for i in range(6):
        listed = Contract(1 if i < 3 else 2, 105, day(4 if i < 3 else 6), "C")
        data.append(frame(i, quotes=(Quote(listed, day(i), 1, 2),), active=("golden",)))
    out = simulate(cfg, data)[name]
    assert [t.day for t in out.result.transactions] == [day(i) for i in (1, 2, 4, 5)]
    assert out.result.transactions[0].quantity == 2
    assert out.result.transactions[0].price == Decimal("2.1")
    assert out.result.transactions[1].price == Decimal(".9")
    assert out.result.daily[-1].realized == -488
    assert any(e["reason"] == "overlap suppressed" for e in out.events)


def test_missing_marks_and_unresolved_expiry_remain_unknown():
    name = "long_put"
    data = [frame(0, active=("death",)), frame(1), frame(2, quotes=()),
            frame(3, spot=None), frame(4, spot=80, quotes=())]
    out = simulate(config(name), data)[name]
    assert all(s.equity is s.unrealized is None for s in out.result.daily[2:])
    assert "unresolved settlement" in out.warnings
    assert len(out.result.transactions) == 1


def test_missed_calendar_close_disclosed_then_retried():
    name = "calendar_spread"
    data = [frame(0, active=("drop",)), frame(1), frame(2), frame(3, quotes=()), frame(4), frame(5)]
    out = simulate(config(name), data)[name]
    assert out.result.decisions[1].reason == "2000: missing quote"
    assert out.result.daily[3].equity is None
    assert out.result.daily[3].margin == 0 and out.result.daily[3].capital_used == 201
    assert out.result.daily[4].equity == 149998
    with pytest.raises(ValueError, match="Missing portfolio valuation"):
        out.result.performance()
    assert "calendar exit missed, residual far leg" in out.warnings
    assert out.result.transactions[-1].day == day(5)
    assert not out.result.daily[-1].positions


def test_calendar_residual_reconciles_in_exported_equity_and_capital(tmp_path):
    from src.replay.runner import _save

    name = "calendar_spread"
    cfg = config(name, max_spread=1, cash_reserve=1000)
    # A wide market blocks the sale but still supplies a bid mark on the far call.
    data = [frame(0, active=("drop",)), frame(1), frame(2),
            frame(3, spot=105, quotes=chain(3, bid=6, ask=8)),
            frame(4, spot=105, quotes=chain(4, bid=7, ask=8))]
    out = simulate(cfg, data)[name]
    path = tmp_path / name
    summary = _save(path, out, cfg)
    assert summary["rejected"] == 1 and summary["missing_equity"] == 0
    assert "calendar exit missed, residual far leg" in summary["warnings"]
    event = json.loads((path / "selection.jsonl").read_text())
    assert (event["day"], event["option_id"], event["quantity"]) == (str(day(3)), 2000, 1)
    rows = [json.loads(line) for line in (path / "daily.jsonl").read_text().splitlines()]
    assert len(rows) == 5
    assert rows[2]["margin"] == "10000" and rows[2]["capital_used"] == "10201"
    residual = rows[3]
    assert list(residual["positions"]) == ["2000"] and residual["marks"] == {"2000": "6"}
    assert residual["margin"] == "0" and residual["capital_used"] == "201"
    assert residual["cash"] == "149398" and residual["free_cash"] == "148398"
    assert residual["realized"] == "-401" and residual["unrealized"] == "399"
    assert residual["equity"] == "149998"
    assert rows[-1]["equity"] == "150097" and rows[-1]["capital_used"] == "0"
    assert not rows[-1]["positions"]


def test_stock_proxy_requires_consent_cash_and_observable_close():
    name = "covered_call"
    data = [frame(0, active=("above",)), frame(1)]
    blocked = simulate(config(name, stock_close_proxy=False), data)[name]
    assert blocked.events and blocked.warnings and not blocked.result.transactions
    underfunded = simulate(config(name, initial_cash=15000), data)[name]
    assert "capital" in underfunded.result.decisions[0].reason
    data[1] = frame(1, spot=None)
    assert not simulate(config(name), data)[name].result.transactions


def test_features_and_orders_have_no_future_input():
    prices = pd.Series(history("golden") + [200., 80.],
                       index=pd.DatetimeIndex(SESSIONS[START - 200:START + 3]))
    before = signals(prices.iloc[:-2])
    assert before == {d: s for d, s in signals(prices).items() if d <= DAY}
    name = "long_call"
    start = replace(frame(0), signal=before[DAY])
    a = simulate(config(name), [start, frame(1, spot=200)])[name]
    b = simulate(config(name), [start, frame(1, quotes=())])[name]
    assert a.result.decisions[0].order == b.result.decisions[0].order
    assert not b.result.transactions
    assert "open positions at evaluation boundary" in a.warnings
    with pytest.raises(ValueError, match="mismatch"):
        simulate(config(name), [replace(start, signal=signals(prices)[day(1)])])


def test_diagnostic_failure_does_not_change_execution():
    name = "long_call"
    data = [frame(0, active=("golden",)), frame(1)]
    cfg = config(name, diagnostic_yield=YieldAssumption(day(-1), .02))
    out = simulate(cfg, data, rate_lookup=lambda *_: None)[name]
    assert out.diagnostics[0].calculated_iv.status == "unavailable"
    assert out.result == simulate(config(name), data)[name].result


def test_frictionless_v1_equivalence_with_identical_premium_and_payoff():
    # Supply the V1 modeled premium as a locked synthetic quote to isolate accounting.
    from strategies.call_strategies import run_long_call

    closes = pd.DataFrame({"SPY": history("golden") + [100., 100., 110.]},
                          index=pd.DatetimeIndex(SESSIONS[START - 200:START + 4]))
    v1 = run_long_call(closes, hold_days=3, cost_per_leg=0)
    assert len(v1) == 1
    row = v1.iloc[0]
    premium = float(row.premium_paid)
    assert premium > 0 and row.strike == 105
    data = [frame(0, active=("golden",)),
            frame(1, quotes=chain(1, bid=premium, ask=premium)), frame(2), frame(3, spot=110)]
    result = simulate(config("long_call", commission=0), data)["long_call"].result
    assert result.transactions[0].day > row.entry_date.date()
    assert float(result.daily[-1].realized) == pytest.approx(100 * row.pnl, abs=1e-9)


@pytest.mark.parametrize("term", [dict(multiplier=10), dict(timing="AM"),
                                  dict(exercise="E"), dict(settlement="cash")])
def test_incompatible_listing_never_substituted(term):
    quote = Quote(Contract(1, 105, day(3), "C", **term), DAY, 1, 2)
    out = simulate(config("long_call"), [frame(0, quotes=[quote], active=("golden",))])
    assert "incompatible" in out["long_call"].events[0]["reason"]
    assert not out["long_call"].result.decisions


def test_explicit_stock_exit_is_atomic_and_missing_mark_is_not_filled():
    cfg = config("collar", hold_sessions=1, near_days=8, far_days=11)
    data = [frame(i, quotes=chain(i, expiry=6), spot=None if i == 2 else 100,
                  active=("above",)) for i in range(4)]
    out = simulate(cfg, data)["collar"]
    assert out.result.daily[2].equity is None and len(out.result.daily[2].positions) == 3
    assert out.result.decisions[1].reason == "stock close proxy unavailable"
    assert len(out.result.decisions[2].fills) == 3
    assert out.result.daily[3].equity == out.result.initial - 204


def test_margin_includes_funded_shares_and_gross_short_collateral():
    data = [frame(0, active=("above",)), frame(1)]
    result = simulate(config("covered_call"), data)["covered_call"].result
    state = result.daily[1]
    assert state.margin == 10500 and state.capital_used == 20500
    assert state.free_cash == state.cash - 10500
    assert state.unrealized == -101


def test_unavailable_signal_date_and_end_of_stream_reasons():
    name = "long_put"
    out = simulate(config(name), [frame(0, quotes=(), active=("death",))])[name]
    assert "no eligible" in out.events[0]["reason"]
    out = simulate(config(name), [frame(0, active=("death",))])[name]
    assert out.result.decisions[0].reason == "end of stream"


def test_early_assignment_notice_blocks_held_position():
    data = [frame(0, active=("above",)), frame(1), frame(2), frame(3)]
    data[2] = replace(data[2], session=replace(data[2].session, exercise_notices=(1095,)))
    result = simulate(config("cash_secured_short_put"), data)["cash_secured_short_put"].result
    assert result.daily[-1].equity is None
    assert "unsupported exercise" in result.daily[-1].issues[0]
