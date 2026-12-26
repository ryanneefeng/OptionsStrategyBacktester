"""Process a chronological stream one observation at a time."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import mean, stdev

from .account import Fill, Margin, Portfolio, Rejected, Statement
from .execution import Execution
from .market import Contract, Order, Session

Signal = Callable[[Session, Statement], Iterable[Order]]


@dataclass(frozen=True)
class Decision:
    order: Order
    submitted: date
    attempted: date | None
    reason: str | None = None
    fills: tuple[Fill, ...] = ()


@dataclass(frozen=True)
class Performance:
    daily_returns: tuple[tuple[date, Decimal], ...]
    total_return: Decimal
    sharpe: Decimal | None
    max_drawdown: Decimal


@dataclass(frozen=True)
class Result:
    initial: Decimal
    daily: tuple[Statement, ...]
    decisions: tuple[Decision, ...]
    transactions: tuple[Fill, ...]

    def performance(self, *, expected_sessions: Iterable[date] | None = None) -> Performance:
        """Require complete, dated marks before computing any performance statistic."""
        if not self.daily:
            raise ValueError("No portfolio observations")
        if expected_sessions is not None:
            dates = tuple(s.day for s in self.daily)
            if dates != tuple(expected_sessions):
                raise ValueError("Observed dates do not match expected sessions")

        for state in self.daily:
            if (state.equity is None or not state.equity.is_finite()
                    or state.marks.keys() != state.positions.keys()):
                raise ValueError(f"Missing portfolio valuation on {state.day}")

        # The first close is the baseline. Never skip or bridge a missing close.
        returns = []
        peak = self.initial
        drawdown = Decimal(0)
        previous = None
        for state in self.daily:
            equity = state.equity
            if previous is not None:
                if previous.equity <= 0:
                    raise ValueError(f"Nonpositive return denominator on {previous.day}")
                returns.append((state.day, (equity - previous.equity) / previous.equity))
            peak = max(peak, equity)
            drawdown = min(drawdown, (equity - peak) / peak)
            previous = state

        changes = [value for _, value in returns]
        volatility = stdev(changes) if len(changes) >= 2 else None
        sharpe = mean(changes) * Decimal(252).sqrt() / volatility if volatility else None
        total = (self.daily[-1].equity - self.initial) / self.initial
        return Performance(tuple(returns), total, sharpe, drawdown)

    def reconcile(self):
        """Independently sum ledger cash and signed quantities at every close."""
        cash = self.initial
        holdings = {}
        index = 0
        for state in self.daily:
            while index < len(self.transactions) and self.transactions[index].day == state.day:
                fill = self.transactions[index]
                key = fill.contract.option_id
                holdings[key] = holdings.get(key, 0) + fill.quantity
                if not holdings[key]:
                    del holdings[key]
                cash -= fill.quantity * fill.price * fill.contract.multiplier + fill.fee
                index += 1
            if cash != state.cash or holdings != {k: p.quantity for k, p in state.positions.items()}:
                raise ArithmeticError(f"Ledger mismatch on {state.day}")
        if index != len(self.transactions):
            raise ArithmeticError("Transactions outside reported sessions")


@dataclass(frozen=True)
class Engine:
    initial_cash: Decimal
    execution: Execution = Execution()
    margin: Margin = Margin()

    def _attempt(self, portfolio, session, order, blocked, consumed):
        fills = self.execution.propose(order, session, consumed)
        if any(f.contract.option_id in blocked for f in fills):
            raise Rejected("unresolved exercise or settlement")
        projected = portfolio.apply(fills)
        if any(f.action == "open" for f in fills):
            statement = projected.statement(session, self.margin, blocked)
            if statement.equity is None:
                raise Rejected("unavailable portfolio mark")
            if statement.breach:
                raise Rejected("margin or capital limit")
        for fill in fills:
            side = (fill.contract.option_id, fill.quantity > 0)
            consumed[side] = consumed.get(side, 0) + abs(fill.quantity)
        return projected, fills

    def run(self, observations: Iterable[Session], signal: Signal) -> Result:
        replay = Replay(self)
        for session in observations:
            replay.advance(session, signal)
        return replay.finish()


class Replay:
    """One independent portfolio, advanced one session at a time across a shared feed."""

    def __init__(self, engine: Engine):
        self.engine = engine
        self.portfolio = Portfolio.funded(engine.initial_cash)
        self.daily: list[Statement] = []
        self.decisions: list[Decision] = []
        self.transactions: list[Fill] = []
        self.pending: list[Order] = []
        self.referenced: dict[int, Contract] = {}
        self.blocked: dict[int, str] = {}

    def advance(self, session: Session, signal: Signal) -> Statement:
        previous = self.daily[-1].day if self.daily else None
        portfolio = self.portfolio
        decisions, transactions = self.decisions, self.transactions
        referenced, blocked = self.referenced, self.blocked
        if previous is not None and session.day <= previous:
            raise ValueError("Sessions must be strictly increasing")
        for key, quote in session.chain.items():
            if key in referenced and quote.contract != referenced[key]:
                raise ValueError(f"{key}: contract terms changed")
        for key in session.settlements:
            contract = referenced.get(key) or (
                session.chain[key].contract if key in session.chain else None)
            if contract is None or contract.reference_day != session.day:
                raise ValueError(f"{key}: unexpected settlement date or ID")

        # A notice or missing final level cannot be fixed using a later price.
        for key in session.exercise_notices:
            if key not in portfolio.positions:
                raise ValueError(f"{key}: exercise notice without holding")
            blocked[key] = "unsupported exercise or assignment notice"
        # Each prior-close basket gets one attempt at this close, in submission order.
        # Do not use final levels or release collateral before the closing auction.
        due = [p for p in portfolio.positions.values()
               if p.contract.reference_day <= session.day and p.contract.option_id not in blocked]
        consumed = {}
        for order in self.pending:
            try:
                if due and any(leg.effect == "open" for leg in order.legs):
                    raise Rejected("opening rejected at portfolio expiry cutoff")
                portfolio, fills = self.engine._attempt(portfolio, session, order, blocked, consumed)
            except Rejected as exc:
                decisions.append(Decision(order, previous, session.day, str(exc)))
            else:
                decisions.append(Decision(order, previous, session.day, fills=fills))
                transactions.extend(fills)

        for position in due:
            try:
                expiry = self.engine.execution.settle(position, session)
            except Rejected as exc:
                blocked[position.contract.option_id] = str(exc)
            else:
                portfolio = portfolio.apply((expiry,))
                transactions.append(expiry)

        state = portfolio.statement(session, self.engine.margin, blocked)
        self.daily.append(state)
        self.pending = []
        for order in signal(session, state):
            for leg in order.legs:
                quote = session.chain.get(leg.option_id)
                if quote is None or quote.observed != session.day:
                    decisions.append(Decision(order, session.day, None,
                                              f"{leg.option_id}: no current listing"))
                    break
                referenced[leg.option_id] = quote.contract
            else:
                self.pending.append(order)
        self.portfolio = portfolio
        return state

    def finish(self) -> Result:
        decisions = list(self.decisions)
        for order in self.pending:
            decisions.append(Decision(order, self.daily[-1].day, None, "end of stream"))
        result = Result(self.portfolio.initial, tuple(self.daily), tuple(decisions),
                        tuple(self.transactions))
        result.reconcile()
        return result
