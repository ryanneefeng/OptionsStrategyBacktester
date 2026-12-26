"""Immutable observations and order instructions. Prices are per underlying unit."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum
from types import MappingProxyType
from typing import Literal, Mapping


def number(value) -> Decimal:
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Non-finite price or parameter")
    return result


def check_day(day):
    if type(day) is not date:
        raise ValueError("Expected a calendar date without a time component")


@dataclass(frozen=True)
class Contract:
    """Listed terms. Expiry is the legal date, even when the PM close is earlier."""
    option_id: int
    strike: Decimal
    expiry: date
    right: Literal["C", "P"]
    multiplier: int = 100
    settlement: str = "physical"
    exercise: str = "A"
    timing: str = "PM"
    last_trading_day: date | None = None
    valuation_date: date | None = None

    def __post_init__(self):
        check_day(self.expiry)
        object.__setattr__(self, "strike", number(self.strike))
        if type(self.option_id) is not int or self.option_id <= 0:
            raise ValueError("Expected positive listed option ID")
        if self.strike <= 0 or self.right not in ("C", "P"):
            raise ValueError("Invalid strike or option type")
        if type(self.multiplier) is not int or self.multiplier <= 0:
            raise ValueError("Missing or invalid contract multiplier")
        if self.valuation_date is not None:
            check_day(self.valuation_date)
            if self.valuation_date > self.expiry:
                raise ValueError("Valuation date follows contractual expiry")
        if self.last_trading_day is not None:
            check_day(self.last_trading_day)
            if self.last_trading_day > self.reference_day:
                raise ValueError("Last trading date follows valuation date")

    @property
    def reference_day(self) -> date:
        """Phase 2 same-day default. Historical adapters supply explicit terms."""
        return self.valuation_date or self.expiry

    def intrinsic(self, level: Decimal) -> Decimal:
        difference = level - self.strike
        return max(Decimal(0), difference if self.right == "C" else -difference)


@dataclass(frozen=True)
class ShareLot:
    """Funded underlying, liquidated at the companion options' reference close.

    Portfolio key zero is reserved for shares and never indexes a listed quote.
    """
    expiry: date
    valuation_date: date | None = None
    option_id: int = field(default=0, init=False)
    multiplier: int = field(default=1, init=False)

    def __post_init__(self):
        check_day(self.expiry)
        if self.valuation_date is not None:
            check_day(self.valuation_date)
            if self.valuation_date > self.expiry:
                raise ValueError("Share liquidation follows companion expiry")

    @property
    def reference_day(self) -> date:
        return self.valuation_date or self.expiry


class QuoteCondition(str, Enum):
    """One observation category, independent of order size or portfolio policy."""

    TWO_SIDED = "positive two-sided quote"
    ZERO_BID = "zero bid with positive ask"
    MISSING_SIDES = "missing bid and ask"
    MISSING_BID = "missing bid"
    NEGATIVE_BID = "negative bid"
    MISSING_ASK = "missing ask"
    NONPOSITIVE_ASK = "nonpositive ask"
    CROSSED = "crossed quote"
    STALE = "stale quote"
    PAST_TRADING = "past last trading day"


@dataclass(frozen=True)
class Quote:
    contract: Contract
    observed: date
    bid: Decimal | None
    ask: Decimal | None
    bid_size: int | None = None
    ask_size: int | None = None

    def __post_init__(self):
        check_day(self.observed)
        for side in ("bid", "ask"):
            value = getattr(self, side)
            if value is not None:
                object.__setattr__(self, side, number(value))
        for size in (self.bid_size, self.ask_size):
            if size is not None and (type(size) is not int or size < 0):
                raise ValueError("Invalid displayed quantity")

    def condition(self, day: date) -> QuoteCondition:
        """Check timing first. Only a current, literal zero can be indicative."""
        if self.observed != day:
            return QuoteCondition.STALE
        if day > (self.contract.last_trading_day or self.contract.reference_day):
            return QuoteCondition.PAST_TRADING
        if self.bid is None and self.ask is None:
            return QuoteCondition.MISSING_SIDES
        if self.bid is None:
            return QuoteCondition.MISSING_BID
        if self.ask is None:
            return QuoteCondition.MISSING_ASK
        if self.bid < 0:
            return QuoteCondition.NEGATIVE_BID
        if self.ask <= 0:
            return QuoteCondition.NONPOSITIVE_ASK
        if self.bid == 0:
            return QuoteCondition.ZERO_BID
        if self.bid > self.ask:
            return QuoteCondition.CROSSED
        return QuoteCondition.TWO_SIDED

    def problem(self, day: date) -> str | None:
        """Strict base execution gate. Size, costs and other checks still apply."""
        condition = self.condition(day)
        return None if condition is QuoteCondition.TWO_SIDED else condition.value


@dataclass(frozen=True)
class Session:
    day: date
    quotes: tuple[Quote, ...] = ()
    # Explicit final underlying levels by option ID, never inferred from a later close.
    settlements: Mapping[int, Decimal] = field(default_factory=dict)
    exercise_notices: tuple[int, ...] = ()
    underlying_close: Decimal | None = None
    excluded_quotes: Mapping[int, str] = field(default_factory=dict)
    chain: Mapping[int, Quote] = field(init=False, repr=False)

    def __post_init__(self):
        check_day(self.day)
        if self.underlying_close is not None:
            price = number(self.underlying_close)
            if price <= 0:
                raise ValueError("Invalid underlying close")
            object.__setattr__(self, "underlying_close", price)
        quotes = tuple(self.quotes)
        chain = {q.contract.option_id: q for q in quotes}
        if len(chain) != len(quotes):
            raise ValueError("Duplicate option ID in session")
        if chain.keys() & self.excluded_quotes.keys():
            raise ValueError("Conflicting included and excluded quotes")
        if any(q.observed > self.day for q in quotes):
            raise ValueError("Future quote in session")
        levels = {key: number(value) for key, value in self.settlements.items()}
        if any(level < 0 for level in levels.values()):
            raise ValueError("Negative settlement level")
        object.__setattr__(self, "quotes", quotes)
        object.__setattr__(self, "chain", MappingProxyType(chain))
        object.__setattr__(self, "excluded_quotes", MappingProxyType(dict(self.excluded_quotes)))
        object.__setattr__(self, "settlements", MappingProxyType(levels))
        object.__setattr__(self, "exercise_notices", tuple(self.exercise_notices))

    def select(self, expiry: date, right: str, strike: Decimal,
               option_id: int | None = None) -> Contract | None:
        """Exact live listing only. Ambiguous terms require the vendor ID."""
        target = number(strike)
        matches = []
        for quote in self.quotes:
            c = quote.contract
            if option_id is not None and c.option_id != option_id:
                continue
            if (c.expiry, c.right, c.strike) == (expiry, right, target) and not quote.problem(self.day):
                matches.append(c)
        if len(matches) > 1:
            raise ValueError("Ambiguous listing. Specify option_id")
        return next(iter(matches), None)


@dataclass(frozen=True)
class Leg:
    option_id: int
    quantity: int  # positive buys, negative sells
    effect: Literal["open", "close"]

    def __post_init__(self):
        if type(self.option_id) is not int or self.option_id <= 0:
            raise ValueError("Invalid option ID")
        if type(self.quantity) is not int or not self.quantity:
            raise ValueError("Expected a nonzero integer quantity")
        if self.effect not in ("open", "close"):
            raise ValueError("Specify open or close")


@dataclass(frozen=True)
class Order:
    legs: tuple[Leg, ...]
    shares: int = 0

    def __post_init__(self):
        object.__setattr__(self, "legs", tuple(self.legs))
        if not self.legs or len({leg.option_id for leg in self.legs}) != len(self.legs):
            raise ValueError("Order requires distinct contract legs")
        if type(self.shares) is not int or (self.shares and
                any(leg.effect != ("open" if self.shares > 0 else "close") for leg in self.legs)):
            raise ValueError("Shares must open long or close with the entire option basket")
