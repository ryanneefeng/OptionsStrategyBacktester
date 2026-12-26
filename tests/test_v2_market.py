"""Synthetic, in-memory SPY-shaped observations and an isolated temporary curve."""

from datetime import date, timedelta
from decimal import Decimal
from functools import partial
from types import SimpleNamespace

import pytest

from src.engine import Engine, Execution, Leg, Order, Session
from src.pricing.market import YieldAssumption, analyze, from_phase1

DAY = date(2025, 3, 4)
PRIOR = DAY - timedelta(days=1)
EXPIRY = DAY + timedelta(days=30)
YIELD = YieldAssumption(PRIOR, .02)
ROW = dict(secid=109820, optionid=1, date=DAY, exdate=EXPIRY, dte=30, cp_flag="P", strike=100.,
           standard_contract=True, contract_size=100, ss_flag="0", exercise_style="A",
           am_settlement="pm_fixture", best_bid=2., best_offer=3., usable_quote=True,
           iv=.41)


def listing(**changes):
    return from_phase1(dict(ROW, **changes), pm_code="pm_fixture")


def session(obs, close=100):
    return Session(obs.quote.observed, (obs.quote,), underlying_close=close)


def curve(day, days):
    return SimpleNamespace(curve_date=day - timedelta(days=1), decimal=.05)


def report(obs, side="mid", **changes):
    kwargs = dict(rate_lookup=curve, dividend=YIELD, volatility=.2)
    return analyze(session(obs), obs, side=side, **dict(kwargs, **changes))


def test_vendor_and_calculated_ivs_are_separate_and_side_specific():
    obs = listing()
    reports = [report(obs, side) for side in ("bid", "mid", "ask")]
    assert [r.observed_premium for r in reports] == [2, Decimal("2.5"), 3]
    bid, mid, ask = reports
    assert bid.calculated_iv.volatility < mid.calculated_iv.volatility < ask.calculated_iv.volatility
    for r in reports:
        assert r.observation.vendor_iv == .41
        assert r.calculated_iv.volatility != .41
        assert r.inputs.years == 30/365 and r.inputs.strike == 100
        assert r.model == "crr_american"
        assert r.tree_steps == 256 and r.assumed_volatility == .2
        assert r.inputs.dividend_yield == .02
        assert 2 < r.theoretical_premium < 3 and not r.flags
    assert report(listing(iv=None, exercise_style="E")).model == "bsm"


def test_curve_lookup_uses_calendar_tenor_prior_date_and_decimal_rate(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    from src.ivydb.asof import zero_rate

    with duckdb.connect() as db:
        db.execute("""COPY (SELECT * FROM (VALUES
                    (DATE '2025-03-03', 20, .02::DOUBLE),
                    (DATE '2025-03-03', 40, .04::DOUBLE),
                    (DATE '2025-03-04', 30, .99::DOUBLE),
                    (DATE '2025-03-05', 30, .60::DOUBLE))
                    t(date, days, rate_decimal)) TO ? (FORMAT PARQUET)""",
                   [str(tmp_path / "curves.parquet")])
    result = report(listing(), rate_lookup=partial(zero_rate, tmp_path))
    assert result.curve_date == PRIOR
    assert result.inputs.rate == pytest.approx(.03)
    assert result.inputs.years == pytest.approx(30/365)


@pytest.mark.parametrize("offset", [0, 1, -8])
def test_refuse_future_same_day_or_stale_rate(offset):
    def wrong(day, days):
        return SimpleNamespace(curve_date=day + timedelta(days=offset), decimal=.05)

    with pytest.raises(ValueError, match="prior curve"):
        report(listing(), rate_lookup=wrong)


@pytest.mark.parametrize("offset", [0, 1])
def test_reject_hindsight_yield(offset):
    with pytest.raises(ValueError, match="prior dividend"):
        report(listing(), dividend=YieldAssumption(DAY + timedelta(days=offset), .02))


def test_missing_assumptions_preserve_observed_price_and_vendor_iv():
    obs = listing()
    for result in [report(obs, dividend=None), report(obs, rate_lookup=lambda *_: None),
                   analyze(session(obs, None), obs, side="bid", rate_lookup=curve, dividend=YIELD)]:
        assert result.observed_premium is not None and result.observation.vendor_iv == .41
        assert result.calculated_iv.status == "unavailable"
        assert result.theoretical_premium is None and result.flags


def test_expiry_no_rate_lookup_or_iv():
    obs = listing(exdate=DAY, dte=0, strike=102.)
    result = report(obs, "bid", rate_lookup=lambda *_: pytest.fail("zero tenor"), dividend=None)
    assert result.theoretical_premium == 2
    assert result.calculated_iv.status == "unidentifiable"


@pytest.mark.parametrize("change", [
    dict(secid=42), dict(am_settlement=None), dict(exercise_style="X"), dict(standard_contract=False),
    dict(ss_flag="1"), dict(contract_size=10), dict(dte=1), dict(usable_quote=False),
])
def test_unsupported_or_inconsistent_terms(change):
    with pytest.raises(ValueError):
        listing(**change)


def test_stale_mismatched_or_unspecified_side_rejected():
    obs = listing()
    for s in [Session(DAY + timedelta(days=1), (obs.quote,)), session(listing(best_bid=2.5))]:
        with pytest.raises(ValueError, match="current observation"):
            analyze(s, obs, side="mid", rate_lookup=curve, dividend=YIELD)
    with pytest.raises(ValueError, match="Select"):
        report(obs, side="last")


def test_spread_flags_distinguish_impossible_side_from_whole_spread():
    wide = listing(strike=110., best_bid=9., best_offer=12.)
    result = report(wide, "bid")
    assert result.calculated_iv.status == "invalid"
    assert not result.flags  # Intrinsic and model price are inside the spread.
    low = listing(strike=110., best_bid=8., best_offer=9.)
    result = report(low)
    assert result.flags == ("spread outside model bounds", "theory outside spread")
    assert session(low).select(EXPIRY, "P", 110) == low.quote.contract


def test_invalid_scenario_does_not_prevent_independent_inversion():
    result = report(listing(), volatility=.00001)
    assert result.theoretical_premium is None and "probability" in result.flags[0]
    assert result.calculated_iv.status == "ok"
    assert result.observation.quote.ask == 3


@pytest.mark.parametrize("bid,ask,usable", [
    (2., 3., True), (None, 3., False), (0., 3., False), (4., 3., False),
])
def test_execution_uses_only_observed_sides_even_when_theory_exists(bid, ask, usable):
    first = listing()
    next_day = DAY + timedelta(days=1)
    second = listing(date=next_day, dte=29, best_bid=bid, best_offer=ask, usable_quote=usable)
    result = report(second)
    assert result.theoretical_premium is not None
    assert result.theoretical_premium != ask
    engine = Engine(10000, execution=Execution(assume_unknown_size=True, physical_cash_proxy=True))
    order = Order((Leg(1, 1, "open"),))
    run = engine.run([session(first), session(second)],
                     lambda s, _: [order] if s.day == DAY else [])
    if usable:
        assert run.transactions[0].price == ask
        assert run.transactions[0].assumed_size
        assert run.transactions[0].price != result.observed_premium
    else:
        assert result.observed_premium is None
        assert result.calculated_iv.status == "unavailable"
        assert not run.transactions and run.decisions[0].reason
