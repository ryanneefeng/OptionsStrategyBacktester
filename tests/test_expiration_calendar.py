"""Public XNYS sessions and invented option terms, prices, IDs and balances."""

import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

xc = pytest.importorskip("exchange_calendars")

from src.engine import Contract, Engine, Execution, Leg, Order, Quote, Session
from src.engine.account import Fill, Rejected
from src.engine.expiry import UnsupportedExpiry
from src.pricing.market import YieldAssumption, analyze, from_phase1
from src.replay.config import Period, Settings
from src.replay.experiment import Frame, run_period
from src.replay.feed import _chain, calendar
from src.replay.selection import Unavailable, select
from src.replay.strategies import STRATEGIES, Signals


START = date(2014, 3, 20)
THURSDAY = date(2014, 4, 17)
SATURDAY = date(2014, 4, 19)
MONDAY = date(2014, 4, 21)
FAR = date(2014, 5, 17)
CFG = Settings("pm", "expiry_close_cash_no_early", assume_unknown_size=True, stock_close_proxy=True)


def row(day, expiry=SATURDAY, key=1, strike=105, **changes):
    base = dict(secid=109820, optionid=key, date=day, exdate=expiry, dte=(expiry-day).days,
                last_date=day - timedelta(days=4), cp_flag="C", strike=strike,
                standard_contract=True, contract_size=100, ss_flag="0", exercise_style="A",
                am_settlement="pm", best_bid=1., best_offer=2., usable_quote=True, iv=.25)
    return dict(base, **changes)


@pytest.mark.parametrize("expiration, close", [
    ("2005-02-19", "2005-02-18"), ("2014-02-22", "2014-02-21"),
    ("2014-04-19", "2014-04-17"),
    ("2015-01-17", "2015-01-16"), ("2015-12-19", "2015-12-18"),
    ("2024-06-21", "2024-06-21"), ("2025-04-17", "2025-04-17"),
])
def test_legal_identity_reference_and_pricing_clocks(expiration, close):
    expiry, reference = map(date.fromisoformat, (expiration, close))
    day = reference - timedelta(days=7)
    original = row(day, expiry)
    before = dict(original)
    obs = from_phase1(original, pm_code="pm")
    c = obs.quote.contract
    assert original == before
    assert c.expiry == expiry and c.option_id == original["optionid"]
    assert c.last_trading_day == c.valuation_date == reference
    assert reference != original["last_date"]
    session = Session(day, (obs.quote,), underlying_close=100)
    assert session.select(expiry, "C", 105) == c
    lookups = []

    def curve(as_of, days):
        lookups.append((as_of, days))
        return SimpleNamespace(curve_date=as_of - timedelta(days=1), decimal=.03)

    result = analyze(session, obs, side="bid", rate_lookup=curve,
                     dividend=YieldAssumption(day - timedelta(days=2), .01))
    assert result.inputs.years == 7 / 365 and lookups == [(day, 7)]
    final = from_phase1(row(reference, expiry), pm_code="pm")
    assert final.quote.contract == c
    report = analyze(Session(reference, (final.quote,), underlying_close=110), final,
                     side="mid", rate_lookup=curve, dividend=None, volatility=.3)
    assert report.inputs.years == 0 and report.theoretical_premium == 5
    assert lookups == [(day, 7)]


@pytest.mark.parametrize("expiry, reason", [
    (date(2014, 4, 12), "third Friday"), (date(2014, 4, 20), "Sunday"),
    (date(2015, 3, 21), "unverified grandfathered"), (date(2025, 4, 18), "exchange closure"),
])
def test_no_general_weekend_or_holiday_roll(expiry, reason):
    record = row(START, expiry)
    with pytest.raises(UnsupportedExpiry, match=reason):
        from_phase1(record, pm_code="pm")
    quotes, _, exclusions, filtered = _chain([record], CFG)
    assert not quotes and reason in next(iter(exclusions))
    assert reason in filtered[record["optionid"]]


def test_closed_session_never_supplies_a_quote_or_an_execution_date():
    holiday = date(2014, 4, 18)
    with pytest.raises(UnsupportedExpiry, match="after final PM session"):
        from_phase1(row(holiday), pm_code="pm")
    with pytest.raises(ValueError, match="outside an exchange session"):
        from_phase1(row(holiday, FAR), pm_code="pm")
    frame = Frame(Session(THURSDAY), Signals(THURSDAY, .2, .15, ()))
    with pytest.raises(ValueError, match="schedule mismatch"):
        run_period(CFG, [frame], {THURSDAY: holiday}, {THURSDAY, holiday})


@pytest.mark.parametrize("terms, reason", [
    (dict(valuation_date=date(2014, 4, 18)), "inconsistent PM valuation"),
    (dict(last_trading_day=date(2014, 4, 16)), "unsupported last trading day"),
])
def test_supplied_terms_cannot_be_silently_overridden(terms, reason):
    quote = Quote(Contract(1, 105, SATURDAY, "C", **terms), START, 1, 2)
    frame = Frame(Session(START, (quote,), underlying_close=100), Signals(START, .2, .15, ("golden",)))
    schedule, dates = calendar(Period("development", START, START), CFG)
    outcome = run_period(CFG, [frame], schedule, dates)["long_call"]
    assert reason in outcome.events[0]["reason"] and not outcome.result.decisions


def test_exact_tolerance_edge_uses_contractual_dte_not_reference_dte():
    day = date(2014, 3, 27)
    schedule, dates = calendar(Period("development", day, day), CFG)
    # A different listed expiry outside tolerance previously left no eligible tenor.
    near = Quote(Contract(7, 105, SATURDAY, "C"), day, 1, 2)
    other = Quote(Contract(8, 105, date(2014, 4, 4), "C"), day, 1, 2)
    session = Session(day, (near, other), underlying_close=100)
    assert SATURDAY not in dates and THURSDAY in dates
    assert (SATURDAY - day).days == 23 and (THURSDAY - day).days == 21
    order = select(STRATEGIES["long_call"], session, CFG, schedule[day], dates)
    assert order.legs == (Leg(7, 1, "open"),)
    with pytest.raises(Unavailable, match="within tolerance"):
        select(STRATEGIES["long_call"], session, replace(CFG, tolerance_days=6), schedule[day], dates)
    with pytest.raises(Unavailable, match="absent from exchange calendar"):
        select(STRATEGIES["long_call"], replace(session, quotes=(near,)), CFG,
               schedule[day], dates - {THURSDAY})


def replay(name, terms, *, end=MONDAY, final=110, later=777, missing_far=False, cfg=CFG):
    cfg = replace(cfg, strategies=(name,))
    schedule, dates = calendar(Period("development", START, end), cfg)

    def stream():
        for day in schedule:
            spot = 100 if day < THURSDAY else final if day == THURSDAY else later
            quotes = []
            for key, strike, expiry in terms:
                if day >= THURSDAY and (expiry == SATURDAY or (missing_far and day == THURSDAY)):
                    continue  # no final quote required for the expiring legs
                bid = 11 if day >= THURSDAY else 1
                quotes.append(Quote(Contract(key, strike, expiry, "C"), day, bid, bid+1))
            active = (STRATEGIES[name].trigger,) if day == START else ()
            yield Frame(Session(day, tuple(quotes), underlying_close=spot),
                        Signals(day, .2, .15, active))

    return run_period(cfg, stream(), schedule, dates)[name]


@pytest.mark.parametrize("name, terms, profit, actions", [
    ("bull_call_spread", [(1, 102, SATURDAY), (2, 108, SATURDAY)], 490,
     ["exercise_proxy", "assignment_proxy"]),
    ("covered_call", [(1, 105, SATURDAY)], 595, ["assignment_proxy", "sell_shares"]),
])
def test_holiday_settlement_reconciles_and_ignores_future_spot(name, terms, profit, actions):
    result = replay(name, terms).result
    assert result == replay(name, terms, later=1).result
    assert result.decisions[0].submitted == START
    assert result.decisions[0].attempted == date(2014, 3, 21)
    settlements = result.transactions[-2:]
    assert [f.action for f in settlements] == actions
    assert all(f.day == THURSDAY and f.contract.expiry == SATURDAY for f in settlements)
    assert all(f.contract.reference_day == THURSDAY for f in result.transactions)
    assert all(s.day.weekday() < 5 for s in result.daily)
    assert result.daily[-2].day == THURSDAY and result.daily[-1].day == MONDAY
    for state in result.daily[-2:]:
        assert state.cash == state.equity == result.initial + profit
        assert state.realized == profit and not state.positions and state.margin == 0
    result.reconcile()


def test_missing_thursday_never_uses_wednesday_or_monday():
    out = replay("covered_call", [(1, 105, SATURDAY)], final=None)
    assert len(out.result.transactions) == 2
    assert "unresolved settlement" in out.warnings
    for s in out.result.daily[-2:]:
        assert s.equity is s.unrealized is None and s.margin == 10500
        assert set(s.positions) == {0, 1}


def test_period_cutoff_does_not_move_valuation_to_last_observation():
    out = replay("long_call", [(1, 105, SATURDAY)], end=date(2014, 4, 16))
    assert len(out.result.transactions) == 1
    assert out.result.daily[-1].positions[1].contract.reference_day == THURSDAY
    assert "open positions at evaluation boundary" in out.warnings


def test_calendar_exit_submitted_wednesday_attempted_thursday():
    terms = [(1, 100, SATURDAY), (2, 100, FAR)]
    result = replay("calendar_spread", terms).result
    close = result.decisions[-1]
    assert (close.submitted, close.attempted) == (date(2014, 4, 16), THURSDAY)
    assert close.order.legs == (Leg(2, -1, "close"),)
    assert close.fills[0].price == 11 and close.fills[0].contract.expiry == FAR
    assert result.transactions[-1].action == "assignment_proxy"
    assert result.transactions[-1].day == THURSDAY
    assert result.daily[-1].realized == -15
    assert not result.daily[-1].positions
    missed = replay("calendar_spread", terms, missing_far=True)
    assert missed.result.daily[-2].equity is None and missed.result.daily[-2].margin == 0
    assert set(missed.result.daily[-2].positions) == {2}
    assert "calendar exit missed, residual far leg" in missed.warnings


def test_calendar_cannot_pair_legal_expiries_with_same_pm_close():
    cfg = replace(CFG, near_days=28, far_days=30, tolerance_days=0)
    schedule, dates = calendar(Period("development", START, START), cfg)
    quotes = tuple(Quote(Contract(i, 100, d, "C"), START, 1, 2)
                   for i, d in enumerate((THURSDAY, SATURDAY), 1))
    with pytest.raises(Unavailable, match="strictly increasing"):
        select(STRATEGIES["calendar_spread"], Session(START, quotes, underlying_close=100),
               cfg, schedule[START], dates)


def test_trade_cutoff_cash_release_and_no_late_expiry_processing():
    expiry = date(2015, 12, 19)
    friday = date(2015, 12, 18)
    wednesday, thursday, monday = date(2015, 12, 16), date(2015, 12, 17), date(2015, 12, 21)
    c = from_phase1(row(wednesday, expiry), pm_code="pm").quote.contract
    other = Contract(2, 105, date(2016, 1, 15), "C")

    def observe(day, levels=None):
        quotes = (Quote(c, day, 1, 2), Quote(other, day, 2, 3))
        return Session(day, quotes, settlements=levels or {}, underlying_close=120)

    execution = Execution(assume_unknown_size=True, physical_cash_proxy=True)
    engine = Engine(200, execution)
    orders = {wednesday: [Order((Leg(1, 1, "open"),))],
              thursday: [Order((Leg(1, -1, "close"),)), Order((Leg(2, 1, "open"),))],
              friday: [Order((Leg(2, 1, "open"),))]}
    sessions = [observe(wednesday), observe(thursday), observe(friday, {1: 120}), observe(monday)]
    result = engine.run(sessions, lambda s, _: orders.get(s.day, ()))
    assert "expiry cutoff" in result.decisions[1].reason
    assert "portfolio expiry cutoff" in result.decisions[2].reason
    assert result.daily[1].cash == 0 and result.daily[2].cash == 1500
    assert result.decisions[3].fills[0].day == monday
    assert result.daily[3].cash == 1200
    assert observe(monday).chain[1].problem(monday) == "past last trading day"
    with pytest.raises(Rejected, match="past last trading day"):
        execution.propose(orders[wednesday][0], observe(monday), {})
    with pytest.raises(Rejected, match="weekend"):
        execution.propose(orders[wednesday][0], observe(expiry), {})
    with pytest.raises(ValueError, match="weekend"):
        Fill(expiry, c, -1, "exercise_proxy", 15)
    with pytest.raises(ValueError, match="unexpected settlement"):
        engine.run([observe(wednesday), observe(thursday), observe(monday, {1: 150})],
                   lambda s, _: orders.get(s.day, ()))
    missed = engine.run([observe(wednesday), observe(thursday), observe(monday)],
                        lambda s, _: orders.get(s.day, ()))
    assert missed.daily[-1].equity is None and missed.daily[-1].cash == 0


def test_next_attempt_must_precede_reference_close():
    day = date(2014, 4, 16)
    obs = from_phase1(row(day), pm_code="pm")
    cfg = replace(CFG, near_days=3)
    with pytest.raises(Unavailable, match="PM valuation cutoff"):
        select(STRATEGIES["long_call"], Session(day, (obs.quote,), underlying_close=100),
               cfg, THURSDAY, {day, THURSDAY})


def test_saturday_replay_through_generated_phase_one_partitions(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    from src.replay.runner import run

    dataset, output = tmp_path / "synthetic", tmp_path / "output"
    (dataset / "options").mkdir(parents=True)
    (dataset / "manifest.json").write_text('{"synthetic":true}')
    dates = list(xc.get_calendar("XNYS", start="2014-01-01", end="2014-06-23").sessions.date)
    # The first post-warmup periodic signal targets the sole listed expiration.
    dates = dates[dates.index(date(2014, 5, 22)) - 63:]
    signal, entry, reference = dates[63], dates[64], dates[-2]
    assert reference == date(2014, 6, 20)
    with duckdb.connect() as db:
        db.execute("CREATE TABLE prices(secid INTEGER, date DATE, close DOUBLE)")
        db.executemany("INSERT INTO prices VALUES (109820, ?, ?)",
                       [(d, {dates[0]: 99, reference: 110, dates[-1]: 1}.get(d, 100)) for d in dates])
        db.execute("COPY prices TO ? (FORMAT PARQUET)", [str(dataset / "underlying.parquet")])
        db.execute("""COPY (SELECT secid, date, optionid, cp_flag, DATE '2014-06-21' AS exdate,
                        exdate - date AS dte, 100 AS strike, 100 AS contract_size, '0' AS ss_flag,
                        true AS standard_contract, 'A' AS exercise_style, 'pm' AS am_settlement,
                        1 AS best_bid, 2 AS best_offer, true AS usable_quote, .25 AS iv
                        FROM prices CROSS JOIN (VALUES (41, 'C'), (42, 'P')) c(optionid, cp_flag)
                        WHERE date >= ? AND date < ?) TO ? (FORMAT PARQUET)""",
                   [signal, reference, str(dataset / "options/2014.parquet")])
    cfg = dict(pm_code="pm", american_convention="expiry_close_cash_no_early",
               strategies=["long_straddle"], assume_unknown_size=True, tolerance_days=0,
               periods=[dict(stage="development", start=str(dates[0]), end=str(dates[-1]))])
    summary = run(dataset, output, cfg, "development")["long_straddle"]
    assert summary["transactions"] == 4 and summary["missing_equity"] == 0
    assert summary["assumed_fills"] == 2 and not summary["warnings"]
    root = output / "development/long_straddle"
    ledger = [json.loads(line)["fill"] for line in (root / "ledger.jsonl").read_text().splitlines()]
    assert [t["day"] for t in ledger] == [str(entry)] * 2 + [str(reference)] * 2
    assert [t["contract"]["option_id"] for t in ledger] == [41, 42, 41, 42]
    for t in ledger:
        terms = t["contract"]
        assert terms["expiry"] == "2014-06-21"
        assert terms["last_trading_day"] == terms["valuation_date"] == str(reference)
    daily = [json.loads(line) for line in (root / "daily.jsonl").read_text().splitlines()]
    assert [s["day"] for s in daily] == list(map(str, dates))
    assert Decimal(daily[-2]["cash"]) == Decimal(daily[-1]["equity"]) == 150590
    assert not (root / "selection.jsonl").read_text()
