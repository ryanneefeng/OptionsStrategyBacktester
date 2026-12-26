"""Frozen comparison settings and disjoint evaluation windows."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from src.engine import Execution, Margin
from src.engine.account import Rejected
from src.engine.market import check_day, number
from src.pricing.market import YieldAssumption

from .strategies import STRATEGIES

STAGES = ("development", "validation", "holdout")


@dataclass(frozen=True)
class Period:
    stage: str
    start: date
    end: date

    def __post_init__(self):
        check_day(self.start)
        check_day(self.end)
        if self.stage not in STAGES or self.end < self.start:
            raise ValueError("Invalid evaluation period")


@dataclass(frozen=True)
class Settings:
    pm_code: str
    american_convention: str
    strategies: tuple[str, ...] = tuple(STRATEGIES)
    initial_cash: Decimal = Decimal("150000")
    lots: int = 1
    near_days: int = 30
    far_days: int = 60
    tolerance_days: int = 7
    strike_tolerance: Decimal = Decimal(".02")
    hold_sessions: int | None = None
    min_bid: Decimal = Decimal(0)
    max_spread: Decimal | None = None
    commission: Decimal = Decimal("5")
    slippage: Decimal = Decimal(0)
    short_fraction: Decimal = Decimal(1)
    cash_reserve: Decimal = Decimal(0)
    max_capital: Decimal | None = None
    assume_unknown_size: bool = False
    stock_close_proxy: bool = False
    diagnostic_yield: YieldAssumption | None = None

    def __post_init__(self):
        if not isinstance(self.pm_code, str) or not self.pm_code.strip():
            raise ValueError("Supply verified PM settlement code")
        if self.american_convention != "expiry_close_cash_no_early":
            raise ValueError("Only explicit expiry_close_cash_no_early is supported")
        names = tuple(self.strategies)
        if not names or len(set(names)) != len(names) or set(names) - STRATEGIES.keys():
            raise ValueError("Expected distinct known strategies")
        object.__setattr__(self, "strategies", names)
        for field in ("initial_cash", "strike_tolerance", "min_bid", "max_spread",
                      "commission", "slippage", "short_fraction", "cash_reserve", "max_capital"):
            value = getattr(self, field)
            if value is None and field in ("max_capital", "max_spread"):
                continue
            object.__setattr__(self, field, number(value))
        if any(type(n) is not int or n <= 0 for n in (self.lots, self.near_days, self.far_days)):
            raise ValueError("Positive integer lots and calendar tenors required")
        if self.hold_sessions is not None and (type(self.hold_sessions) is not int
                                               or self.hold_sessions < 1):
            raise ValueError("Expected positive holding period or null for expiry")
        if (type(self.tolerance_days) is not int or self.tolerance_days < 0
                or self.near_days >= self.far_days):
            raise ValueError("Invalid tenor ordering or tolerance")
        if self.initial_cash <= 0 or self.min_bid < 0 or not 0 <= self.strike_tolerance < 1:
            raise ValueError("Invalid funding, bid floor or fractional strike tolerance")
        if self.max_spread is not None and self.max_spread < 0:
            raise ValueError("Negative spread limit")
        if self.short_fraction < 1 and "cash_secured_short_put" in names:
            raise ValueError("Cash-secured put requires full collateral")
        self.margin()
        self.execution()

    def margin(self):
        return Margin(self.short_fraction, self.cash_reserve, self.max_capital)

    def quality(self, quote):
        # Called after the engine's mandatory current, positive two-sided checks.
        return (quote.bid >= self.min_bid and
                (self.max_spread is None or quote.ask - quote.bid <= self.max_spread))

    def execution(self):
        def accept(order, quotes):
            for quote in quotes:
                if not self.quality(quote):
                    raise Rejected(f"{quote.contract.option_id}: bid floor or spread limit")
            return True

        return Execution(commission=self.commission, slippage=self.slippage,
                         assume_unknown_size=self.assume_unknown_size, physical_cash_proxy=True,
                         stock_close_proxy=self.stock_close_proxy, accept=accept)


def parse_config(raw):
    settings = dict(raw)
    periods = tuple(Period(p["stage"], date.fromisoformat(p["start"]), date.fromisoformat(p["end"]))
                    for p in settings.pop("periods"))
    if (not periods or tuple(p.stage for p in periods) != STAGES[:len(periods)]
            or any(a.end >= b.start for a, b in zip(periods, periods[1:]))):
        raise ValueError("Use ordered disjoint development, validation and holdout periods")
    if settings.get("diagnostic_yield") is not None:
        y = settings["diagnostic_yield"]
        known = date.fromisoformat(y["known_on"])
        if known >= periods[0].start:
            raise ValueError("Diagnostic assumption must predate the experiment")
        settings["diagnostic_yield"] = YieldAssumption(known, float(number(y["decimal"])))
    return Settings(**settings), periods
