"""Synthetic option observations. No market data, model prices or inferred fills."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import product

import pytest

from src.engine import Contract, Engine, Execution, Leg, Order, Quote, Session
from src.engine.account import Rejected
from src.engine.simulation import Replay
from src.replay.runner import _valuation_audit
from src.replay.valuation import value_close


MONDAY = date(2024, 6, 3)
PUT = Contract(1, 100, date(2024, 6, 21), "P")
CALL = replace(PUT, right="C", option_id=2)
ENGINE = Engine(150000, execution=Execution(physical_cash_proxy=True))


def day(n):
    return MONDAY + timedelta(days=n)


def quote(n, bid=1, ask=2, contract=PUT, size=5):
    return Quote(contract, day(n), bid, ask, size, size)


def test_strict_execution_matches_original_predicate_for_both_sides():
    for bid, ask, qty in product((None, -1, 0, 1, 2), (None, -1, 0, 1, 2), (-1, 1)):
        q = quote(1, bid, ask)
        session = Session(day(1), (q,))
        order = Order((Leg(1, qty, "open"),))
        allowed = bid is not None and ask is not None and bid > 0 and ask >= bid
        assert (q.problem(day(1)) is None) == allowed
        if allowed:
            fill, = ENGINE.execution.propose(order, session, {})
            assert fill.price == (ask if qty > 0 else bid)
        else:
            with pytest.raises(Rejected):
                ENGINE.execution.propose(order, session, {})


@pytest.mark.parametrize("qty", [-1, 1])
@pytest.mark.parametrize("observation, reason", [
    (quote(2, 0, ".10"), "zero bid with positive ask"),
    (quote(2, -1, ".10"), "negative bid"),
    (quote(2, None, ".10"), "missing bid"),
    (quote(2, 0, 0), "nonpositive ask"),
    (quote(2, 1, -1), "nonpositive ask"),
    (quote(2, 0, None), "missing ask"),
    (quote(2, None, None), "missing bid and ask"),
    (quote(2, 2, 1), "crossed quote"),
    (quote(1, 0, ".10"), "stale quote"),
    (None, "missing contract observation"),
])
def test_missing_mark_has_specific_cause_without_trading_or_filling_gap(qty, observation, reason):
    orders = {day(0): [Order((Leg(1, qty, "open"),))],
              day(1): [Order((Leg(1, -qty, "close"),))]}
    sessions = [Session(day(0), (quote(0),)), Session(day(1), (quote(1),)),
                Session(day(2), (observation,) if observation else ()),
                Session(day(3), (quote(3, ".05", ".10", size=0),))]
    result = ENGINE.run(sessions, lambda s, _: orders.get(s.day, ()))
    _, entry, gap, recovered = result.daily
    assert len(result.transactions) == 1 and result.decisions[1].reason
    assert gap.positions == entry.positions and gap.realized == entry.realized == 0
    assert gap.cash == entry.cash and gap.margin == entry.margin
    assert gap.free_cash == entry.free_cash and gap.capital_used == entry.capital_used
    assert gap.mark_issues == {1: reason} and not gap.marks
    assert gap.equity is gap.unrealized is None
    analysis = value_close(sessions[2], gap)
    if reason != "zero bid with positive ask":
        for valuation in analysis.policies.values():
            assert valuation.equity is valuation.unrealized is None
            assert valuation.mark_issues == gap.mark_issues and not valuation.marks
    with pytest.raises(ValueError, match="Missing portfolio valuation"):
        result.performance()
    # No displayed quantity. The current prices still support a strict mark.
    assert recovered.marks[1] == Decimal(".10" if qty < 0 else ".05")
    assert recovered.equity == (150090 if qty < 0 else 149805)
    assert not recovered.mark_issues
    result.reconcile()


def test_count_position_observations_separately_from_incomplete_days():
    spread = Order((Leg(1, -2, "open"), Leg(2, 2, "open")))
    sessions = [Session(day(i), (quote(i), quote(i, contract=CALL))) for i in (0, 1)]
    sessions.extend([
        Session(day(2), (quote(2, 0, 1), quote(2, contract=CALL))),
        Session(day(3), (quote(3, 0, 1), quote(3, 0, 1, CALL))),
        Session(day(4), (quote(4, 0, 1),)),
    ])
    result = ENGINE.run(sessions, lambda s, _: [spread] if s.day == MONDAY else [])
    assert result.daily[2].marks == {2: 1}
    assert all(row.equity is None and row.margin == 20000 for row in result.daily[2:])
    assert _valuation_audit(result.daily) == {
        "missing_marks_by_side": {
            "short": {"zero bid with positive ask": 3},
            "long": {"zero bid with positive ask": 1, "missing contract observation": 1},
            "stock": {},
        },
        "zero_bid_only_days": 2,
        "short_zero_bid_only_days": 1,
    }


def test_missing_final_settlement_dominates_zero_bid():
    opening = Order((Leg(1, -1, "open"),))
    sessions = [Session(day(i), (quote(i),)) for i in (0, 1)]
    sessions.append(Session(PUT.expiry, (Quote(PUT, PUT.expiry, 0, 1),)))
    result = ENGINE.run(sessions, lambda s, _: [opening] if s.day == MONDAY else [])
    last = result.daily[-1]
    assert last.mark_issues == {1: "missing final settlement level"}
    assert last.equity is None and last.margin == 10000
    assert _valuation_audit(result.daily)["zero_bid_only_days"] == 0
    for valuation in value_close(sessions[-1], last).policies.values():
        assert valuation.equity is None and valuation.mark_issues == last.mark_issues


def test_zero_bid_on_existing_short_cannot_authorize_new_exposure():
    orders = {day(0): [Order((Leg(1, -1, "open"),))],
              day(1): [Order((Leg(2, 1, "open"),))]}
    sessions = [Session(day(0), (quote(0),)),
                Session(day(1), (quote(1), quote(1, contract=CALL))),
                Session(day(2), (quote(2, 0, ".10"), quote(2, contract=CALL)))]
    result = ENGINE.run(sessions, lambda s, _: orders.get(s.day, ()))
    assert result.decisions[-1].reason == "unavailable portfolio mark"
    assert len(result.transactions) == 1 and set(result.daily[-1].positions) == {1}
    assert result.daily[-1].equity is None
    assert result.daily[-1].cash == 150100 and result.daily[-1].margin == 10000
    # Repeat the same stream, valuing after every advance, including the
    # pending opening instruction. The engine result must match in full.
    book = Replay(ENGINE)
    for session in sessions:
        state = book.advance(session, lambda s, _: orders.get(s.day, ()))
        snapshot = value_close(session, state)
    assert snapshot.policies["indicative_midpoint"].equity == 150095
    assert snapshot.policies["conservative_extended"].equity == 150090
    assert book.finish() == result


def test_analytical_marks_cannot_override_assignment_block_or_use_a_later_session():
    sessions = [Session(day(i), (quote(i),)) for i in (0, 1)]
    sessions.append(Session(day(2), (quote(2, 0, 1),), exercise_notices=(1,)))
    opening = Order((Leg(1, -1, "open"),))
    result = ENGINE.run(sessions, lambda s, _: [opening] if s.day == MONDAY else [])
    last = result.daily[-1]
    for valuation in value_close(sessions[-1], last).policies.values():
        assert not valuation.marks and valuation.equity is None
        assert "assignment notice" in valuation.mark_issues[1]
    with pytest.raises(ValueError, match="matching session"):
        value_close(sessions[-1], result.daily[1])
