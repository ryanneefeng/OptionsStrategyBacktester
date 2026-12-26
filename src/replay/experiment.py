"""Run independent Phase 2 portfolios over one stream of observed chains."""

from dataclasses import dataclass, field, replace
from datetime import date
from typing import Iterable

from src.engine import Engine, Leg, Order, Session
from src.engine.simulation import Replay, Result
from src.pricing.market import Analysis, Observation, analyze

from .config import Settings
from .selection import Unavailable, select
from .strategies import STRATEGIES, Signals


@dataclass(frozen=True)
class Frame:
    session: Session
    signal: Signals
    vendor_iv: dict[int, float | None] = field(default_factory=dict)
    exclusions: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Outcome:
    result: Result
    events: tuple[dict, ...]
    diagnostics: tuple[dict | Analysis, ...]
    warnings: tuple[str, ...]
    limitations: tuple[str, ...]


class Manager:
    """One live basket per portfolio. The engine alone changes positions."""

    def __init__(self, name, settings):
        self.strategy = STRATEGIES[name]
        self.settings = settings
        self.entry_index = None
        self.events = []
        self.warnings = set()
        if self.strategy.shares and not settings.stock_close_proxy:
            self.warnings.add("unsupported: stock close proxy disabled")

    def orders(self, session, statement, signal, index, next_day, exchange_dates):
        active = self.strategy.trigger in signal.active
        positions = statement.positions
        if positions:
            if self.entry_index is None:
                self.entry_index = index
            if active:
                self.events.append(dict(day=session.day, reason="overlap suppressed"))
            if any(p.contract.expiry <= session.day for p in positions.values()):
                self.warnings.add("unresolved settlement")
                return ()
            options = [p for key, p in positions.items() if key]
            if not options:
                raise ArithmeticError("Unpaired shares")
            first = min(p.contract.expiry for p in options)
            hold = self.settings.hold_sessions
            closing = hold is not None and index + 1 - self.entry_index >= hold
            if self.strategy.calendar and len(options) == 1:
                # Mandatory near settlement cannot wait for a missing far quote.
                reason = "calendar exit missed, residual far leg"
                self.warnings.add(reason)
                far = options[0]
                self.events.append(dict(day=session.day, reason=reason,
                                        option_id=far.contract.option_id, quantity=far.quantity))
                closing = True
            if next_day == first:
                if not self.strategy.calendar or len(options) == 1:
                    return ()  # natural expiry
                options = [p for p in options if p.contract.expiry > first]
                closing = True
            if closing:
                legs = tuple(Leg(p.contract.option_id, -p.quantity, "close") for p in options)
                return (Order(legs, -positions[0].quantity if 0 in positions else 0),)
            return ()

        if self.entry_index is not None:
            self.entry_index = None  # exclude the exit row as in V1
            if active:
                self.events.append(dict(day=session.day, reason="exit session suppressed"))
            return ()
        if not active:
            return ()
        try:
            order = select(self.strategy, session, self.settings, next_day, exchange_dates)
        except Unavailable as exc:
            self.events.append(dict(day=session.day, reason=str(exc)))
            return ()
        return (order,)


def _diagnostics(frame, order, settings, rate_lookup):
    """Optional independent midpoint analysis only at selection, never used for fills."""
    for leg in order.legs:
        quote = frame.session.chain[leg.option_id]
        obs = Observation(quote, frame.vendor_iv.get(leg.option_id))
        if settings.diagnostic_yield is None:
            yield dict(observation=obs, calculated_iv=None, reason="model diagnostics disabled")
        else:
            yield analyze(frame.session, obs, side="mid", rate_lookup=rate_lookup,
                          dividend=settings.diagnostic_yield, volatility=frame.signal.ewma)


def run_period(settings: Settings, frames: Iterable[Frame], schedule: dict[date, date],
               exchange_dates: set[date], rate_lookup=None) -> dict[str, Outcome]:
    """Schedule maps every expected day to its next scheduled session, even at cutoff."""
    if not schedule:
        raise ValueError("Empty evaluation window")
    if settings.diagnostic_yield and rate_lookup is None:
        raise ValueError("Model diagnostics require an as-of rate lookup")
    engine = Engine(settings.initial_cash, settings.execution(), settings.margin())
    books = {name: Replay(engine) for name in settings.strategies}
    managers = {name: Manager(name, settings) for name in books}
    diagnostics = {name: [] for name in books}
    previous_next = None
    for index, ((day, next_day), frame) in enumerate(zip(schedule.items(), frames, strict=True)):
        base = frame.session
        if (base.day != day or frame.signal.day != day or next_day <= day
                or (previous_next is not None and day != previous_next)):
            raise ValueError("Session, signal or schedule mismatch")
        if base.settlements:
            raise ValueError("Expiry-close replay cannot mix external settlement conventions")
        previous_next = next_day
        for name, book in books.items():
            session = base
            # Explicit expiry-only convention. A missing close stays unresolved.
            levels = {key: base.underlying_close for key, p in book.portfolio.positions.items()
                      if key and p.contract.expiry == day and base.underlying_close is not None}
            if levels:
                session = replace(base, settlements=levels)
            manager = managers[name]

            def decide(current, state):
                return manager.orders(current, state, frame.signal, index, next_day, exchange_dates)

            book.advance(session, decide)
            for order in book.pending:
                if order.legs[0].effect == "open":
                    diagnostics[name].extend(_diagnostics(frame, order, settings, rate_lookup))
    outcomes = {}
    for name, book in books.items():
        result = book.finish()
        manager = managers[name]
        if result.daily[-1].positions:
            manager.warnings.add("open positions at evaluation boundary")
        if any(s.equity is None for s in result.daily):
            manager.warnings.add("incomplete daily valuation")
        if any(s.breach for s in result.daily):
            manager.warnings.add("margin breach")
        if not result.transactions:
            manager.warnings.add("no executions")
        outcomes[name] = Outcome(result, tuple(manager.events), tuple(diagnostics[name]),
                                 tuple(sorted(manager.warnings)), manager.strategy.limitations)
    return outcomes
