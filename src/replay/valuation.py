"""Read-only close valuations for Phase 4. No execution or funding inputs."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from typing import Mapping

from src.engine.account import Statement
from src.engine.market import QuoteCondition, Session, ShareLot


POLICIES = MappingProxyType({
    "strict": "Official statement. Positive two-sided quotes only, long bid and short ask.",
    "indicative_midpoint": "Current (bid + ask) / 2 for every eligible option, including zero bids.",
    "conservative_extended": "Current long bid and short ask, including zero bids.",
})


@dataclass(frozen=True)
class OptionInput:
    observed: date
    bid: Decimal
    ask: Decimal
    condition: str


@dataclass(frozen=True)
class Valuation:
    equity: Decimal | None
    unrealized: Decimal | None
    marks: Mapping[int, Decimal]
    mark_issues: Mapping[int, str]


@dataclass(frozen=True)
class DailyValuations:
    day: date
    option_inputs: Mapping[int, OptionInput]
    policies: Mapping[str, Valuation]


def _analytical(state: Statement, marks: dict[int, Decimal],
                issues: Mapping[int, str]) -> Valuation:
    equity = unrealized = None
    if not issues:
        value = sum((marks[key] * p.quantity * p.contract.multiplier
                     for key, p in state.positions.items()), Decimal(0))
        equity = state.cash + value
        unrealized = value - sum((p.basis for p in state.positions.values()), Decimal(0))
    return Valuation(equity, unrealized, MappingProxyType(marks), issues)


def value_close(session: Session, state: Statement) -> DailyValuations:
    """Read only remaining holdings after execution, settlement and the next signal."""
    if session.day != state.day:
        raise ValueError("Valuation requires the matching session")
    strict = Valuation(state.equity, state.unrealized, state.marks, state.mark_issues)
    inputs, midpoint, extended = {}, {}, {}
    issues = dict(state.mark_issues)
    for key, position in state.positions.items():
        if isinstance(position.contract, ShareLot):
            if key in state.marks:
                midpoint[key] = extended[key] = state.marks[key]
            continue

        # Never override a blocked settlement, early notice or other strict issue.
        reason = issues.get(key)
        if reason is not None and reason != QuoteCondition.ZERO_BID.value:
            continue
        quote = session.chain.get(key)
        if quote is None or quote.contract != position.contract:
            raise ValueError(f"{key}: statement and valuation observation disagree")
        condition = quote.condition(state.day)
        expected = QuoteCondition.ZERO_BID if reason else QuoteCondition.TWO_SIDED
        if condition is not expected:
            raise ValueError(f"{key}: quote condition differs from statement")
        # Eligibility requires the actual current sides, never a missing bid default.
        issues.pop(key, None)
        inputs[key] = OptionInput(quote.observed, quote.bid, quote.ask, condition.value)
        midpoint[key] = (quote.bid + quote.ask) / 2
        extended[key] = quote.bid if position.quantity > 0 else quote.ask

    missing = MappingProxyType(issues)
    return DailyValuations(state.day, MappingProxyType(inputs), MappingProxyType({
        "strict": strict,
        "indicative_midpoint": _analytical(state, midpoint, missing),
        "conservative_extended": _analytical(state, extended, missing),
    }))
