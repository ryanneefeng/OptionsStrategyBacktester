"""Offline fixtures. All listings, price paths and settlement levels are synthetic."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from engine import Contract, Engine, Execution, Leg, Margin, Order, Quote, Session


def day(i):
    return date(2030, 1, 7) + timedelta(days=i)


CALL = Contract(1, 100, day(4), "C", settlement="cash", exercise="E")
PUT = replace(CALL, option_id=2, right="P")
HIGH = replace(CALL, option_id=3, strike=105)


def quote(i, contract=CALL, bid=2, ask=3, size=10):
    return Quote(contract, day(i), bid, ask, size, size)


def close(i, *quotes, **kwargs):
    return Session(day(i), quotes, **kwargs)


def order(qty=1, contract=CALL, effect="open"):
    return Order((Leg(contract.option_id, qty, effect),))


def run(stream, schedule, cash=50000, **config):
    return Engine(cash, **config).run(stream, lambda s, p: schedule.get(s.day, ()))


def test_only_select_real_unambiguous_current_listings():
    other = replace(CALL, option_id=4, multiplier=10)
    s = close(0, quote(0), quote(0, other), quote(0, PUT), quote(0, HIGH))
    assert s.select(day(4), "P", 100) == PUT
    assert s.select(day(4), "C", 105) == HIGH
    assert s.select(day(4), "C", 100, 4) == other
    assert s.select(day(4), "C", 103) is None
    assert s.select(day(3), "P", 100) is None
    with pytest.raises(ValueError, match="Ambiguous"):
        s.select(day(4), "C", 100)
    with pytest.raises(TypeError):
        s.chain[1] = quote(0)
    assert close(1, quote(0)).select(day(4), "C", 100) is None


def test_close_signal_has_no_access_to_next_observation_or_same_day_fill():
    log = []

    def stream():
        for i in (0, 2, 3):
            log.append(("observe", i))
            yield close(i, quote(i, bid=1+i, ask=2+i))

    def callback(s, state):
        log.append(("signal", len(state.positions)))
        return [order()] if s.day in (day(0), day(3)) else []

    result = Engine(1000).run(stream(), callback)
    assert log == [("observe", 0), ("signal", 0), ("observe", 2), ("signal", 1),
                   ("observe", 3), ("signal", 1)]
    trade, = result.transactions
    assert trade.day == day(2) and trade.price == 4
    assert result.daily[0].cash == 1000
    assert result.decisions[-1].reason == "end of stream"
    assert result.decisions[-1].attempted is None


def test_unseen_id_cannot_be_selected_from_future_chain():
    result = run([close(0, quote(0)), close(1, quote(1, PUT))], {day(0): [order(1, PUT)]})
    assert not result.transactions
    assert "no current listing" in result.decisions[0].reason


def test_reject_lookahead_duplicate_sessions_and_contract_changes():
    with pytest.raises(ValueError, match="Future"):
        close(0, quote(1))
    with pytest.raises(ValueError, match="Duplicate"):
        close(0, quote(0), quote(0))
    for i in (0, 1):
        with pytest.raises(ValueError, match="increasing"):
            run([close(1), close(i)], {})
    with pytest.raises(ValueError, match="terms changed"):
        run([close(0, quote(0)), close(1, quote(1, replace(CALL, strike=90)))],
            {day(0): [order()]})
    with pytest.raises(ValueError, match="unexpected settlement"):
        close_with_level = close(0, quote(0), settlements={1: 123})
        run([close_with_level], {})


@pytest.mark.parametrize("qty,entry,exit_price,cash1,unrealized,profit", [
    (2, "3.05", "4.95", "9937.50", "-22.50", "35.00"),
    (-2, "1.95", "6.05", "10037.50", "-22.50", "-85.00"),
])
def test_round_trip_costs_multiplier_and_signed_marks(qty, entry, exit_price, cash1,
                                                     unrealized, profit):
    mini = replace(PUT, multiplier=10)
    stream = [close(0, quote(0, mini)), close(1, quote(1, mini)),
              close(2, quote(2, mini, 5, 6))]
    result = run(stream, {day(0): [order(qty, mini)], day(1): [order(-qty, mini, "close")]},
                 cash=10000, execution=Execution(commission="0.75", slippage="0.05"))
    a, b = result.transactions
    assert (a.price, b.price, a.fee, b.fee) == (D(entry), D(exit_price), D("1.5"), D("1.5"))
    middle, end = result.daily[1:]
    assert middle.cash == D(cash1) and middle.unrealized == D(unrealized)
    assert middle.marks[2] == (2 if qty > 0 else 3)
    assert middle.equity == 10000 + D(unrealized)
    assert end.realized == D(profit) and end.unrealized == 0
    assert end.cash == end.equity == 10000 + D(profit)
    assert not end.positions and end.margin == end.capital_used == 0
    assert a.cash_change + b.cash_change == end.realized
    with pytest.raises(ArithmeticError, match="Ledger"):
        replace(result, transactions=(a,)).reconcile()


def test_add_partial_close_and_rounding_remainder():
    c = replace(CALL, expiry=day(8))
    stream = [close(i, quote(i, c, bid, ask)) for i, (bid, ask) in enumerate(
        [(1, 2), (1, 2), (2, 3), (4, 5), (4, 5)])]
    r = run(stream, {day(0): [order(2)], day(1): [order()],
                     day(2): [order(-1, effect="close")], day(3): [order(-2, effect="close")]},
            execution=Execution(commission="0.01"))
    partial, final = r.daily[-2:]
    assert partial.positions[1].quantity == 2
    assert partial.positions[1].basis == D("466.69")
    assert partial.realized == D("166.65")
    assert partial.unrealized == D("333.31")
    assert final.realized == D("499.94") and final.cash == D("50499.94")
    assert r.daily[1].positions[1].basis == D("400.02")


def test_atomic_vertical_open_and_close_one_ledger():
    basket = Order((Leg(1, 2, "open"), Leg(3, -2, "open")))
    unwind = Order((Leg(1, -2, "close"), Leg(3, 2, "close")))
    result = run([close(0, quote(0), quote(0, HIGH)),
                  close(1, quote(1, CALL, 4, 5), quote(1, HIGH, 2, 3)),
                  close(2, quote(2, CALL, 7, 8), quote(2, HIGH, 2, 3))],
                 {day(0): [basket], day(1): [unwind]}, execution=Execution(commission=1))
    opened, end = result.daily[1:]
    assert opened.cash == 49396 and opened.equity == 49596
    assert opened.margin == 21000 and opened.capital_used == 22002
    assert len(result.transactions) == 4 and not end.positions
    assert end.cash == end.equity == 50192 and end.realized == 192


@pytest.mark.parametrize("bad_leg, reason", [
    (None, "missing quote"), (quote(0, HIGH), "stale"),
    (quote(1, HIGH, 0, 1), "zero bid with positive ask"), (quote(1, HIGH, 3, 2), "crossed"),
    (quote(1, HIGH, 1, None), "missing ask"),
    (quote(1, HIGH, size=0), "insufficient size"),
    (quote(1, HIGH, size=None), "unconfirmed size"),
])
def test_one_bad_leg_cancels_basket_without_charges_or_later_retry(bad_leg, reason):
    basket = Order((Leg(1, 1, "open"), Leg(3, -1, "open")))
    second = [quote(1)] + ([bad_leg] if bad_leg else [])
    r = run([close(0, quote(0), quote(0, HIGH)), close(1, *second),
             close(2, quote(2), quote(2, HIGH))],
            {day(0): [basket]}, execution=Execution(commission=2))
    assert reason in r.decisions[0].reason and not r.transactions
    assert r.daily[-1].cash == 50000 and not r.daily[-1].positions


def test_size_consumed_once_and_only_after_acceptance():
    r = run([close(0, quote(0)), close(1, quote(1, size=1))],
            {day(0): [order(-1, effect="close"), order(), order()]})
    assert len(r.transactions) == 1
    assert "invalid closing" in r.decisions[0].reason
    assert "insufficient size" in r.decisions[2].reason
    optional = run([close(0, quote(0)), close(1, quote(1, size=None))],
                   {day(0): [order()]}, execution=Execution(assume_unknown_size=True))
    assert optional.daily[-1].positions[1].quantity == 1


def test_invalid_offset_and_overclose_preserve_holding():
    r = run([close(i, quote(i)) for i in range(3)],
            {day(0): [order()], day(1): [order(-1), order(-2, effect="close")]})
    assert len(r.transactions) == 1 and r.daily[-1].positions[1].quantity == 1
    assert "offset" in r.decisions[1].reason and "invalid closing" in r.decisions[2].reason


@pytest.mark.parametrize("qty,cash,policy", [
    (1, 299, Margin()), (1, 300, Margin(cash_reserve=1)),
    (-1, 9000, Margin()), (-1, 50000, Margin(max_capital=9999)),
])
def test_projected_margin_rejection(qty, cash, policy):
    r = run([close(0, quote(0)), close(1, quote(1))], {day(0): [order(qty)]},
            cash=cash, margin=policy)
    assert not r.transactions and r.daily[-1].cash == cash
    assert "margin" in r.decisions[0].reason


def test_short_margin_breach_allows_reducing_close():
    stream = [close(0, quote(0)), close(1, quote(1)), close(2, quote(2, ask=12)),
              close(3, quote(3, ask=15))]
    r = run(stream, {day(0): [order(-1)], day(2): [order(1, effect="close")]},
            cash=5500, margin=Margin(short_fraction="0.5"))
    opened, breached, end = r.daily[1:]
    assert opened.margin == 5000 and opened.free_cash == 700 and not opened.breach
    assert breached.equity == 4500 and breached.breach
    assert "margin breach" in breached.issues
    assert end.equity == 4200 and not end.breach and end.margin == 0


@pytest.mark.parametrize("absent", [(), (quote(1),), (quote(2, bid=0),)])
def test_unpriced_position_freezes_new_risk_and_recovers(absent):
    r = run([close(0, quote(0)), close(1, quote(1), quote(1, PUT)),
             close(2, *absent, quote(2, PUT)), close(3, quote(3, bid=4, ask=5))],
            {day(0): [order()], day(1): [order(1, PUT)]})
    gap, restored = r.daily[-2:]
    assert gap.issues and gap.equity is gap.unrealized is gap.breach is None
    assert not gap.marks and gap.cash == 49700 and len(gap.positions) == 1
    assert "unavailable" in r.decisions[-1].reason
    assert restored.equity == 50100 and restored.unrealized == 100


@pytest.mark.parametrize("contract,qty,level,action,profit", [
    (CALL, 1, 108, "cash_settle", 500),
    (PUT, -2, 95, "cash_settle", -600),
    (CALL, -1, 90, "expire", 200),
    (PUT, 1, 100, "expire", -300),
    (replace(PUT, multiplier=10), 3, 94, "cash_settle", 90),
    (replace(CALL, settlement="physical", exercise="A"), -1, 108, "assignment_proxy", -600),
    (replace(PUT, settlement="physical", exercise="A"), 1, 93, "exercise_proxy", 400),
])
def test_expiry_without_quote_uses_explicit_final_level(contract, qty, level, action, profit):
    r = run([close(0, quote(0, contract)), close(1, quote(1, contract)),
             close(4, settlements={contract.option_id: level}), close(7)],
            {day(0): [order(qty, contract)]}, execution=Execution(physical_cash_proxy=True))
    opening, final = r.transactions
    assert final.day == day(4) and final.action == action and final.quantity == -qty
    assert opening.cash_change + final.cash_change == profit
    for s in r.daily[-2:]:
        assert not s.issues and not s.positions
        assert s.cash == s.equity == 50000 + profit
        assert s.unrealized == s.margin == 0 and s.realized == profit


@pytest.mark.parametrize("contract,reason", [
    (replace(CALL, timing="AM"), "timing"),
    (replace(PUT, settlement="physical"), "physical delivery"),
    (replace(CALL, settlement="unknown"), "settlement type"),
    (replace(CALL, exercise="?"), "exercise style"),
    (replace(PUT, last_trading_day=day(0)), "last trading day"),
])
def test_unsupported_terms_fail_explicitly(contract, reason):
    r = run([close(i, quote(i, contract)) for i in (0, 1)],
            {day(0): [order(1, contract)]})
    assert not r.transactions and reason in r.decisions[0].reason


def test_pending_close_does_not_trade_after_expiration_settlement():
    r = run([close(0, quote(0)), close(1, quote(1)), close(3, quote(3)),
             close(4, quote(4, bid=9, ask=10), settlements={1: 100})],
            {day(0): [order()], day(3): [order(-1, effect="close")]})
    assert r.decisions[-1].reason == "1: expiry cutoff"
    assert r.transactions[-1].action == "expire" and r.daily[-1].realized == -300


@pytest.mark.parametrize("gap,reason", [
    (close(4, quote(4)), "missing final settlement"),
    (close(7), "missing expiry session"),
])
def test_missing_expiry_inputs_remain_unresolved(gap, reason):
    r = run([close(0, quote(0)), close(1, quote(1)), gap, close(8, quote(8, bid=7, ask=8))],
            {day(0): [order(-1)]})
    assert len(r.transactions) == 1
    for state in r.daily[-2:]:
        assert state.equity is None and reason in state.issues[0]
        assert state.cash == 50200 and state.positions[1].quantity == -1


def test_early_assignment_notice_does_not_invent_delivery():
    c = replace(CALL, settlement="physical", exercise="A")
    r = run([close(0, quote(0, c)), close(1, quote(1, c)),
             close(2, quote(2, c), exercise_notices=(1,)), close(4, settlements={1: 120})],
            {day(0): [order(-1)], day(1): [order(1, c, "close")]},
            execution=Execution(physical_cash_proxy=True))
    assert "unresolved" in r.decisions[-1].reason
    assert len(r.transactions) == 1 and r.daily[-1].equity is None
    assert "unsupported exercise" in r.daily[-1].issues[0]


@pytest.mark.parametrize("invalid", [
    lambda: replace(CALL, multiplier=-99), lambda: replace(PUT, right="X"),
    lambda: quote(0, ask="NaN"), lambda: quote(1, size=-1),
    lambda: order(0), lambda: order(1.5),
    lambda: Order((Leg(1, 1, "open"), Leg(1, -1, "close"))),
    lambda: Execution(slippage=-1), lambda: Margin(short_fraction=0),
    lambda: close(4, settlements={1: -10}),
])
def test_invalid_inputs(invalid):
    with pytest.raises(ValueError):
        invalid()


def test_settlement_cash_is_only_available_after_the_expiry_close():
    later = replace(PUT, expiry=day(10))
    stream = [close(0, quote(0)), close(1, quote(1)), close(3, quote(3), quote(3, later)),
              close(4, quote(4, later), settlements={1: 110}), close(7, quote(7, later))]
    result = run(stream, {day(0): [order()], day(3): [order(1, later)],
                          day(4): [order(1, later)]}, cash=300)
    assert "portfolio expiry cutoff" in result.decisions[1].reason
    assert result.daily[3].cash == 1000 and not result.daily[3].positions
    assert result.daily[4].cash == 700
    assert result.transactions[-1].day == day(7)


def test_venue_can_decline_even_with_displayed_size():
    def decline(order, quotes):
        assert quotes == (quote(1),)
        return False

    result = run([close(0, quote(0)), close(1, quote(1))], {day(0): [order()]},
                 execution=Execution(accept=decline))
    assert "declined" in result.decisions[0].reason and not result.transactions


def test_underlying_close_is_never_a_default_settlement_level():
    result = run([close(0, quote(0)), close(1, quote(1)), close(4, underlying_close=110)],
                 {day(0): [order()]})
    assert result.daily[-1].equity is None
    assert "missing final settlement" in result.daily[-1].issues[0]


def test_rejected_roll_keeps_original_exposure_and_cash():
    roll = Order((Leg(1, -1, "close"), Leg(3, -1, "open")))
    r = run([close(i, quote(i), quote(i, HIGH)) for i in range(3)],
            {day(0): [order()], day(1): [roll]}, cash=1000)
    assert "margin" in r.decisions[-1].reason
    assert r.daily[-1].cash == r.daily[1].cash
    assert r.daily[-1].positions == r.daily[1].positions
    assert len(r.transactions) == 1


@pytest.mark.parametrize("quantity,expected", [(1, "3.05"), (-1, "1.95")])
def test_quote_only_execution_requires_opt_in_and_labels_assumptions(quantity, expected):
    stream = [close(0, quote(0)), close(1, quote(1, size=None)), close(2, quote(2))]
    orders = {day(0): [order(quantity)], day(1): [order(-quantity, effect="close")]}
    strict = run(stream, orders)
    assert not strict.transactions and "unconfirmed size" in strict.decisions[0].reason
    simulation = run(stream, orders, execution=Execution(
        assume_unknown_size=True, slippage="0.05", commission="0.50"))
    opening, closing = simulation.transactions
    assert opening.assumed_size and not closing.assumed_size
    assert opening.price == D(expected) and opening.fee == D("0.50")


@pytest.mark.parametrize("unusable", [
    quote(1, size=0), quote(1, size=1), quote(0, size=None),
    quote(1, bid=4, size=None), quote(1, ask=None, size=None),
])
def test_assumed_fills_never_override_known_size_or_quote_checks(unusable):
    r = run([close(0, quote(0)), close(1, unusable)], {day(0): [order(2)]},
            execution=Execution(assume_unknown_size=True))
    assert not r.transactions and r.decisions[0].reason


def test_performance_uses_every_close_and_preserves_dates():
    stream = [close(0, quote(0)), close(1, quote(1)), close(2, quote(2, bid="3.8", ask=4))]
    r = run(stream, {day(0): [order()]}, cash=1000)
    metrics = r.performance(expected_sessions=map(day, range(3)))
    assert metrics.daily_returns == ((day(1), D("-0.1")), (day(2), D("0.2")))
    assert metrics.total_return == D("0.08")
    assert metrics.max_drawdown == D("-0.1")
    assert float(metrics.sharpe) == pytest.approx(14 ** 0.5)


@pytest.mark.parametrize("gap", [close(2), close(2, quote(1)), close(2, quote(2, bid=0))])
def test_performance_refuses_to_bridge_missing_valuations(gap):
    r = run([close(0, quote(0)), close(1, quote(1)), gap, close(3, quote(3))],
            {day(0): [order()]})
    assert r.daily[-1].equity is not None
    with pytest.raises(ValueError, match=f"Missing portfolio valuation on {day(2)}"):
        r.performance()


def test_missing_expiry_blocks_final_performance():
    r = run([close(0, quote(0)), close(1, quote(1)), close(4)], {day(0): [order()]})
    with pytest.raises(ValueError, match=str(day(4))):
        r.performance()


def test_performance_checks_calendar_and_undefined_sharpe():
    r = run([close(0), close(2), close(3)], {})
    with pytest.raises(ValueError, match="expected sessions"):
        r.performance(expected_sessions=map(day, range(4)))
    assert r.performance().sharpe is None
    with pytest.raises(ValueError, match="No portfolio observations"):
        run([], {}).performance()
