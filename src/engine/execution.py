"""All-or-none EOD execution and explicit expiry conventions."""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from .account import Fill, Position, Rejected, ZERO
from .market import Contract, Order, Quote, Session, ShareLot, number


@dataclass(frozen=True)
class Execution:
    commission: Decimal = ZERO       # per contract per transaction
    slippage: Decimal = ZERO         # adverse price change per underlying unit
    assume_unknown_size: bool = False
    physical_cash_proxy: bool = False
    # Optional deterministic venue model may refuse an otherwise eligible basket.
    accept: Callable[[Order, tuple[Quote, ...]], bool] | None = None
    stock_close_proxy: bool = False

    def __post_init__(self):
        if any(type(flag) is not bool for flag in (self.assume_unknown_size,
                                                   self.physical_cash_proxy, self.stock_close_proxy)):
            raise ValueError("Execution assumptions must be explicit booleans")
        for name in ("commission", "slippage"):
            value = number(getattr(self, name))
            if value < 0:
                raise ValueError("Costs must be nonnegative")
            object.__setattr__(self, name, value)

    def check_contract(self, contract: Contract):
        if contract.timing != "PM" or contract.exercise not in ("A", "E"):
            raise Rejected("unsupported settlement timing or exercise style")
        if contract.settlement == "physical" and not self.physical_cash_proxy:
            raise Rejected("physical delivery requires explicit cash proxy")
        if contract.settlement not in ("cash", "physical"):
            raise Rejected("unsupported settlement type")
        if contract.reference_day.weekday() >= 5:
            raise Rejected("weekend expiry requires a verified weekday reference close")

    def propose(self, order: Order, session: Session,
                consumed: dict[tuple[int, bool], int]) -> tuple[Fill, ...]:
        if session.day.weekday() >= 5:
            raise Rejected("no weekend trading")
        fills = []
        for leg in order.legs:
            key = leg.option_id
            quote = session.chain.get(key)
            problem = quote.problem(session.day) if quote else "missing quote"
            if problem:
                raise Rejected(f"{key}: {problem}")
            contract = quote.contract
            self.check_contract(contract)
            if session.day >= contract.reference_day:
                raise Rejected(f"{key}: expiry cutoff")
            buying = leg.quantity > 0
            size = quote.ask_size if buying else quote.bid_size
            required = consumed.get((key, buying), 0) + abs(leg.quantity)
            if size is None and not self.assume_unknown_size:
                raise Rejected(f"{key}: unconfirmed size")
            if size is not None and size < required:
                raise Rejected(f"{key}: insufficient size")
            price = quote.ask + self.slippage if buying else quote.bid - self.slippage
            if price <= 0:
                raise Rejected(f"{key}: slippage exhausts bid")
            fills.append(Fill(session.day, contract, leg.quantity, leg.effect,
                              price, self.commission * abs(leg.quantity),
                              assumed_size=size is None))
        if order.shares:
            if not self.stock_close_proxy or session.underlying_close is None:
                raise Rejected("stock close proxy unavailable")
            expiries = {(fill.contract.expiry, fill.contract.reference_day) for fill in fills}
            if len(expiries) != 1:
                raise Rejected("stock basket requires one liquidation date")
            fills.append(Fill(session.day, ShareLot(*expiries.pop()), order.shares,
                              order.legs[0].effect, session.underlying_close, assumed_size=True))
        if self.accept is not None:
            quotes = tuple(session.chain[leg.option_id] for leg in order.legs)
            if not self.accept(order, quotes):
                raise Rejected("execution policy declined basket")
        return tuple(fills)

    def settle(self, position: Position, session: Session) -> Fill:
        contract = position.contract
        if session.day != contract.reference_day:
            raise Rejected("missing expiry session (valuation close)")
        if isinstance(contract, ShareLot):
            if not self.stock_close_proxy or session.underlying_close is None:
                raise Rejected("missing stock liquidation price")
            return Fill(session.day, contract, -position.quantity, "sell_shares",
                        session.underlying_close, assumed_size=True)
        self.check_contract(contract)
        level = session.settlements.get(contract.option_id)
        if level is None:
            raise Rejected("missing final settlement level")
        amount = contract.intrinsic(level)
        if not amount:
            action = "expire"
        elif contract.settlement == "cash":
            action = "cash_settle"
        else:
            action = "exercise_proxy" if position.quantity > 0 else "assignment_proxy"
        return Fill(session.day, contract, -position.quantity, action, amount)
