"""Only invented positions, option prices, observations and closing levels."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from src.engine import Contract, Quote, Session
from src.replay.config import Settings
from src.replay.experiment import Frame, run_period
from src.replay.strategies import STRATEGIES, Signals


DAYS = tuple(date(2024, 6, 3) + timedelta(days=i) for i in range(5))
CALL = Contract(1, 105, DAYS[3], "C")
PUT = Contract(2, 95, DAYS[3], "P")
ATM_CALL = Contract(3, 100, DAYS[3], "C")
ATM_PUT = Contract(4, 100, DAYS[3], "P")
POLICIES = ("strict", "indicative_midpoint", "conservative_extended")


def replay(name, listings, observed, *, spot=100, final=110, **settings):
    config = Settings("pm", "expiry_close_cash_no_early", strategies=(name,),
                      near_days=3, far_days=8, tolerance_days=0, stock_close_proxy=True,
                      commission=1, **settings)
    frames = []
    for i, day in enumerate(DAYS[:4]):
        quotes = tuple(Quote(c, day, 1, 2, 10, 10) for c in listings)
        if i == 2:
            quotes = observed
        if i == 3:
            quotes = ()  # the proxy only needs the final underlying close
        active = (STRATEGIES[name].trigger,) if i == 0 else ()
        session = Session(day, quotes, underlying_close=(100, 100, spot, final)[i])
        frames.append(Frame(session, Signals(day, .2, .15, active)))
    schedule = dict(zip(DAYS, DAYS[1:]))
    return run_period(config, frames, schedule, set(DAYS))[name]


@pytest.mark.parametrize("name,contract,sign", [
    ("long_call", CALL, 1), ("cash_secured_short_put", PUT, -1),
])
@pytest.mark.parametrize("bid,ask", [(0, ".01"), (".20", ".51"), (".10", ".10")])
def test_signed_policy_marks_and_daily_reconciliation(name, contract, sign, bid, ask):
    q = Quote(contract, DAYS[2], bid, ask)
    out = replay(name, [contract], (q,), lots=2)
    key = contract.option_id
    before = out.result
    assert len(before.transactions) == 2
    assert before.transactions[0].quantity == 2 * sign
    assert before.transactions[0].price == (2 if sign > 0 else 1)
    cash = D(150000) - 2 - sign * 200 * before.transactions[0].price
    assert before.daily[2].cash == cash
    expected = {
        "strict": None if not bid else (D(bid) if sign > 0 else D(ask)),
        "indicative_midpoint": (D(bid) + D(ask)) / 2,
        "conservative_extended": D(bid) if sign > 0 else D(ask),
    }
    for policy, mark in expected.items():
        series = out.equity_series(policy)
        assert tuple(d for d, _ in series) == DAYS[:4]
        assert series[0][1] == before.initial
        assert series[2][1] == (None if mark is None else cash + sign * 200 * mark)
        assert series[3][1] == before.daily[3].cash == cash + (1000 if sign > 0 else 0)
        row = out.valuations[2].policies[policy]
        assert row.marks.get(key) == mark
        assert (key in row.mark_issues) == (mark is None)
        for state, snapshot in zip(before.daily, out.valuations, strict=True):
            value = snapshot.policies[policy]
            assert state.day == snapshot.day
            if value.mark_issues:
                assert value.equity is value.unrealized is None
                continue
            assert value.marks.keys() == state.positions.keys()
            signed = sum(value.marks[k] * p.quantity * p.contract.multiplier
                         for k, p in state.positions.items())
            assert value.equity == state.cash + signed
            assert value.equity == before.initial + state.realized + value.unrealized
    assert out.equity_series("strict") == tuple((s.day, s.equity) for s in before.daily)
    assert out.valuations[2].option_inputs[key].observed == DAYS[2]
    assert not out.valuations[3].option_inputs
    with pytest.raises(ValueError, match="Unknown valuation policy"):
        out.equity_series("best_available")
    with pytest.raises(TypeError):
        out.valuations[2].policies["conservative_extended"].marks[key] = 999
    before.reconcile()


def test_short_straddle_midpoints_every_leg_and_preserves_early_close_rejection():
    quotes = (Quote(ATM_CALL, DAYS[2], 0, ".20", 5, 5),
              Quote(ATM_PUT, DAYS[2], 1, 3, 5, 5))
    out = replay("short_straddle", [ATM_CALL, ATM_PUT], quotes, hold_sessions=1)
    state = out.result.daily[2]
    assert state.equity is None and state.marks == {4: 3}
    assert state.cash == 150198 and state.margin == state.capital_used == 20000
    assert state.free_cash == 130198
    assert "zero bid" in out.result.decisions[-1].reason
    assert not out.result.decisions[-1].fills
    policies = out.valuations[2].policies
    assert policies["indicative_midpoint"].marks == {3: D(".1"), 4: 2}
    assert policies["indicative_midpoint"].equity == 149988
    assert policies["conservative_extended"].marks == {3: D(".2"), 4: 3}
    assert policies["conservative_extended"].equity == 149878
    assert all(v.equity == 149198 for v in out.valuations[3].policies.values())


@pytest.mark.parametrize("spot", [None, 101])
def test_stock_mark_and_unresolved_settlement_are_shared(spot):
    out = replay("covered_call", [CALL], (Quote(CALL, DAYS[2], 0, 1),), spot=spot, final=None)
    for policy in POLICIES:
        valuation = out.valuations[2].policies[policy]
        assert valuation.marks.get(0) == spot
        if spot is None or policy == "strict":
            assert valuation.equity is None
        else:
            assert valuation.equity == (150149 if policy == "indicative_midpoint" else 150099)
        last = out.valuations[3].policies[policy]
        assert last.equity is last.unrealized is None
        assert last.mark_issues == {0: "missing stock liquidation price",
                                    1: "missing final settlement level"}
    assert len(out.result.transactions) == 2 and out.result.daily[-1].margin == 10500


def test_invalid_leg_keeps_whole_portfolio_unknown_despite_valid_zero_bid():
    quotes = (Quote(ATM_CALL, DAYS[2], 0, 1), Quote(ATM_PUT, DAYS[2], 3, 2))
    out = replay("long_straddle", [ATM_CALL, ATM_PUT], quotes)
    assert out.valuations[2].policies["conservative_extended"].marks == {3: 0}
    for policy in POLICIES:
        row = out.valuations[2].policies[policy]
        assert row.mark_issues[4] == "crossed quote"
        assert row.equity is row.unrealized is None
        assert out.equity_series(policy)[3][1] == 150598
