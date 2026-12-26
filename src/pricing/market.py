"""Optional bridge from normalized SPY rows to observed quotes and separate analytics."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal, Protocol

from src.engine import Contract, Quote, Session
from src.engine.expiry import UnsupportedExpiry, is_spy_session, spy_pm_reference
from src.engine.market import check_day

from .implied import IVResult, implied_volatility
from .models import DEFAULT_STEPS, Model, Vanilla


class CurvePoint(Protocol):
    """Structural match for Phase 1's asof.Rate, without importing DuckDB."""
    curve_date: date
    decimal: float


@dataclass(frozen=True)
class YieldAssumption:
    known_on: date
    decimal: float


@dataclass(frozen=True)
class Observation:
    quote: Quote
    vendor_iv: float | None


def from_phase1(row: Mapping, *, pm_code: str) -> Observation:
    """Adapt a processed standard physical SPY listing. Verify PM encoding externally."""
    if (row["secid"] != 109820 or row["standard_contract"] is not True
            or row["contract_size"] != 100
            or row["ss_flag"] != "0" or row["exercise_style"] not in ("A", "E")
            or not isinstance(pm_code, str) or not pm_code.strip()
            or row["am_settlement"] != pm_code):
        raise ValueError("Unsupported contract or unverified settlement timing")
    check_day(row["date"])
    check_day(row["exdate"])
    if row["exdate"].weekday() == 5 and row["exercise_style"] != "A":
        raise UnsupportedExpiry("Saturday convention requires standard American SPY terms")
    reference = spy_pm_reference(row["exdate"])
    contract = Contract(row["optionid"], row["strike"], row["exdate"], row["cp_flag"],
                        multiplier=row["contract_size"], exercise=row["exercise_style"],
                        last_trading_day=reference, valuation_date=reference)
    if row["date"] > contract.expiry or row["dte"] != (contract.expiry - row["date"]).days:
        raise ValueError("Inconsistent calendar tenor")
    if row["date"] > reference:
        raise UnsupportedExpiry("observation after final PM session")
    if not is_spy_session(row["date"]):
        raise ValueError("Observation outside an exchange session")
    # Retain crossed, zero and missing sides. Nonfinite sides cannot be represented
    # by Phase 2 Decimal prices and must not be imported as executable quotes.
    quote = Quote(contract, row["date"], row["best_bid"], row["best_offer"])
    if row["usable_quote"] != (quote.problem(row["date"]) is None):
        raise ValueError("Inconsistent Phase 1 eligibility")
    return Observation(quote, row["iv"])


@dataclass(frozen=True)
class Analysis:
    observation: Observation
    model: Model
    inputs: Vanilla | None
    side: Literal["bid", "ask", "mid"]
    observed_premium: Decimal | None
    theoretical_premium: float | None
    calculated_iv: IVResult
    flags: tuple[str, ...]
    curve_date: date | None
    yield_assumption: YieldAssumption | None
    assumed_volatility: float | None
    tree_steps: int | None


def analyze(session: Session, observation: Observation, *, side: Literal["bid", "ask", "mid"],
            rate_lookup: Callable[[date, int], CurvePoint | None],
            dividend: YieldAssumption | None, volatility: float | None = None,
            steps: int = DEFAULT_STEPS, tree_iv_tol: float = 0.002) -> Analysis:
    """Read-only EOD analysis. Quote problems never induce model-based fills or marks."""
    quote = observation.quote
    c = quote.contract
    if session.chain.get(c.option_id) != quote or quote.observed != session.day:
        raise ValueError("Expected matching current observation")
    if (c.exercise not in ("E", "A") or c.timing != "PM" or session.day > c.reference_day
            or c.reference_day.weekday() >= 5):
        raise ValueError("Unsupported or expired contract")
    if side not in ("bid", "ask", "mid"):
        raise ValueError("Select bid, ask or mid")
    model = "crr_american" if c.exercise == "A" else "bsm"
    problem = quote.problem(session.day)
    flags = [problem] if problem else []
    observed = None
    if not problem:
        observed = {"bid": quote.bid, "ask": quote.ask, "mid": (quote.bid + quote.ask) / 2}[side]

    # Economic time ends at the observable PM payoff, including the rate tenor.
    days = (c.reference_day - session.day).days
    curve = rate_lookup(session.day, days) if days else None
    if curve is not None:
        check_day(curve.curve_date)
        if not 1 <= (session.day - curve.curve_date).days <= 7:
            raise ValueError("Expected a strictly prior curve at most seven days old")
    if dividend is not None:
        check_day(dividend.known_on)
        if dividend.known_on >= session.day:
            raise ValueError("Expected a strictly prior dividend assumption")
    if session.underlying_close is None:
        flags.append("missing underlying close")
    if days and curve is None:
        flags.append("missing rate")
    if days and dividend is None:
        flags.append("missing dividend assumption")

    inputs = theoretical = None
    if session.underlying_close is None or (days and (curve is None or dividend is None)):
        iv = IVResult("unavailable", ", ".join(flags))
    else:
        # At expiry discount factors are one, irrespective of carry.
        inputs = Vanilla(c.right, session.underlying_close, c.strike, days / 365,
                         curve.decimal if days else 0., dividend.decimal if days else 0.)
        if volatility is not None:
            try:
                theoretical = inputs.price(volatility, model=model, steps=steps)
            except (ValueError, ArithmeticError) as exc:
                # Invalid scenario inputs need not prevent independent quote inversion.
                flags.append(f"theoretical premium unavailable: {exc}")
        iv = implied_volatility(inputs, observed, model=model, steps=steps,
                                tree_iv_tol=tree_iv_tol)
        if not problem:
            lower, upper = inputs.bounds(model)
            bid, ask = float(quote.bid), float(quote.ask)
            if ask < lower - 1e-8 or bid > upper + 1e-8:
                flags.append("spread outside model bounds")
            if theoretical is not None and not bid - 1e-8 <= theoretical <= ask + 1e-8:
                flags.append("theory outside spread")
    return Analysis(observation=observation, model=model, inputs=inputs, side=side,
                    observed_premium=observed, theoretical_premium=theoretical,
                    calculated_iv=iv, flags=tuple(flags),
                    curve_date=curve.curve_date if curve else None,
                    yield_assumption=dividend, assumed_volatility=volatility,
                    tree_steps=steps if model == "crr_american" else None)
