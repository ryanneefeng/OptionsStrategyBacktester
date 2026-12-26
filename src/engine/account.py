"""Strategy-independent signed cost basis, cash ledger and daily valuation."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_EVEN
from types import MappingProxyType
from typing import Mapping

from .market import Contract, QuoteCondition, Session, ShareLot, check_day, number

ZERO = Decimal(0)


class Rejected(ValueError):
    """Expected order rejection, with no state change."""


@dataclass(frozen=True)
class Fill:
    day: date
    contract: Contract | ShareLot
    quantity: int
    action: str
    price: Decimal
    fee: Decimal = ZERO
    assumed_size: bool = False

    def __post_init__(self):
        check_day(self.day)
        if self.day.weekday() >= 5:
            raise ValueError("No weekend trades or PM cash events")
        object.__setattr__(self, "price", number(self.price))
        object.__setattr__(self, "fee", number(self.fee))
        if type(self.quantity) is not int or not self.quantity:
            raise ValueError("Invalid transaction quantity")
        if self.price < 0 or self.fee < 0:
            raise ValueError("Invalid transaction price or fee")
        reference = self.contract.reference_day
        if self.action in ("open", "close"):
            if (self.price == 0 or self.day >= reference
                    or (isinstance(self.contract, Contract) and self.contract.last_trading_day
                        and self.day > self.contract.last_trading_day)):
                raise ValueError("Invalid trade price or date")
        elif isinstance(self.contract, ShareLot):
            if self.action != "sell_shares" or self.day != reference:
                raise ValueError("Invalid share liquidation")
        elif self.action not in ("cash_settle", "expire", "exercise_proxy", "assignment_proxy"):
            raise ValueError("Unknown transaction action")
        elif self.day != reference:
            raise ValueError("Settlement outside valuation session")

    @property
    def cash_change(self) -> Decimal:
        return -self.quantity * self.contract.multiplier * self.price - self.fee


@dataclass(frozen=True)
class Position:
    contract: Contract | ShareLot
    quantity: int
    basis: Decimal  # signed total cost, including opening fees


@dataclass(frozen=True)
class Margin:
    short_fraction: Decimal = Decimal(1)
    cash_reserve: Decimal = ZERO
    max_capital: Decimal | None = None

    def __post_init__(self):
        for name in ("short_fraction", "cash_reserve", "max_capital"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, number(value))
        if self.short_fraction <= 0 or self.cash_reserve < 0:
            raise ValueError("Invalid short collateral or reserve")
        if self.max_capital is not None and self.max_capital < 0:
            raise ValueError("Invalid capital limit")

    def collateral(self, position: Position) -> Decimal:
        contract = position.contract
        if isinstance(contract, ShareLot):
            return ZERO  # long shares are paid for in cash
        return (max(-position.quantity, 0) * contract.multiplier
                * contract.strike * self.short_fraction)


@dataclass(frozen=True)
class Statement:
    day: date
    positions: Mapping[int, Position]
    marks: Mapping[int, Decimal]
    cash: Decimal
    realized: Decimal
    unrealized: Decimal | None
    equity: Decimal | None
    margin: Decimal
    capital_used: Decimal
    free_cash: Decimal
    breach: bool | None
    issues: tuple[str, ...]
    mark_issues: Mapping[int, str]


def _option_mark(position: Position, session: Session,
                 blocked: Mapping[int, str]) -> tuple[Decimal | None, str | None]:
    """Strict portfolio policy, independent of order eligibility and liquidity."""
    key = position.contract.option_id
    quote = session.chain.get(key)
    if quote and quote.contract != position.contract:
        raise ValueError(f"{key}: changed valuation terms")
    if key in blocked:
        return None, blocked[key]
    if quote is None:
        return None, session.excluded_quotes.get(key, "missing contract observation")
    condition = quote.condition(session.day)
    # A zero bid with positive ask is an indicative candidate only. No imputation.
    if condition is not QuoteCondition.TWO_SIDED:
        return None, condition.value
    return (quote.bid if position.quantity > 0 else quote.ask), None


@dataclass(frozen=True)
class Portfolio:
    initial: Decimal
    cash: Decimal
    realized: Decimal = ZERO
    positions: Mapping[int, Position] = field(default_factory=dict)

    @classmethod
    def funded(cls, cash):
        cash = number(cash)
        if cash <= 0:
            raise ValueError("Initial funding must be positive")
        return cls(cash, cash)

    def __post_init__(self):
        object.__setattr__(self, "positions", MappingProxyType(dict(self.positions)))
        basis = sum((p.basis for p in self.positions.values()), ZERO)
        if self.initial + self.realized - basis != self.cash:
            raise ArithmeticError("Cash and position basis do not reconcile")

    def apply(self, fills: tuple[Fill, ...]) -> "Portfolio":
        """Project the entire basket. A rejected leg never changes the original."""
        positions = dict(self.positions)
        cash, realized = self.cash, self.realized
        for fill in fills:
            key = fill.contract.option_id
            old = positions.get(key, Position(fill.contract, 0, ZERO))
            if old.contract != fill.contract:
                raise Rejected(f"{key}: changed contract terms")
            quantity = old.quantity + fill.quantity
            if isinstance(fill.contract, ShareLot) and quantity < 0:
                raise Rejected("short stock unsupported")
            if fill.action == "open":
                if old.quantity * fill.quantity < 0:
                    raise Rejected(f"{key}: open would offset existing position")
                basis = old.basis - fill.cash_change
            else:
                if old.quantity * fill.quantity >= 0 or abs(fill.quantity) > abs(old.quantity):
                    raise Rejected(f"{key}: invalid closing quantity")
                # Allocate to cents on partial closes. The final close absorbs the residual.
                allocated = old.basis
                if quantity:
                    allocated = (old.basis * abs(fill.quantity) / abs(old.quantity)).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                realized += fill.cash_change - allocated
                basis = old.basis - allocated
            cash += fill.cash_change
            if quantity:
                positions[key] = Position(old.contract, quantity, basis)
            else:
                del positions[key]
        return Portfolio(self.initial, cash, realized, positions)

    def statement(self, session: Session, policy: Margin,
                  blocked: Mapping[int, str]) -> Statement:
        marks, mark_issues = {}, {}
        value = collateral = long_cost = ZERO
        for key, position in self.positions.items():
            collateral += policy.collateral(position)
            if position.quantity > 0:
                long_cost += position.basis
            if isinstance(position.contract, ShareLot):
                if key in blocked or session.underlying_close is None:
                    mark_issues[key] = blocked.get(key, "missing stock mark")
                else:
                    marks[key] = session.underlying_close
                    value += session.underlying_close * position.quantity
                continue
            mark, reason = _option_mark(position, session, blocked)
            if reason:
                mark_issues[key] = reason
                continue
            marks[key] = mark
            value += mark * position.quantity * position.contract.multiplier

        issues = [f"{key}: {reason}" if key else reason for key, reason in mark_issues.items()]
        equity = unrealized = None
        if not issues:
            equity = self.cash + value
            unrealized = value - sum((p.basis for p in self.positions.values()), ZERO)
            if equity != self.initial + self.realized + unrealized:
                raise ArithmeticError("Equity and PnL do not reconcile")

        used = long_cost + collateral
        free = self.cash - collateral - policy.cash_reserve
        breach = None if equity is None else equity < collateral
        if free < 0 or (policy.max_capital is not None and used > policy.max_capital):
            breach = True
        if breach:
            issues.append("margin breach")
        return Statement(session.day, self.positions, MappingProxyType(marks), self.cash,
                         self.realized, unrealized, equity, collateral, used, free,
                         breach, tuple(issues), MappingProxyType(mark_issues))
