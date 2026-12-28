"""Read-only Schema 4 adapter. Only consume exported sessions, statements and flows."""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from src.engine.market import number
from src.replay.config import STAGES, parse_config
from src.replay.feed import calendar
from src.replay.valuation import POLICIES

PRIMARY = "conservative_extended"


@dataclass(frozen=True)
class Portfolio:
    initial: float
    equities: dict[str, np.ndarray]
    capital: np.ndarray
    collateral: np.ndarray
    trades: tuple[dict, ...]
    audit: dict

    def equity(self, policy: str = PRIMARY) -> np.ndarray:
        if policy not in POLICIES:
            raise ValueError(f"Unknown valuation policy {policy!r}")
        return self.equities[policy]


@dataclass(frozen=True)
class Stage:
    manifest: dict
    completion: dict
    dates: tuple[date, ...]
    closes: np.ndarray
    portfolios: dict[str, Portfolio]

    @property
    def name(self):
        return self.completion["period"]["stage"]


def _rows(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def _optional(value):
    return np.nan if value is None else float(number(value))


def completed_trades(ledger, daily, initial):
    """Reconcile every closing inventory and cash balance, retaining flat-to-flat PnL."""
    events = defaultdict(list)
    previous = ""
    for row in ledger:
        day = row["fill"]["day"]
        if day < previous:
            raise ValueError("Ledger is out of order")
        previous = day
        events[day].append(row)

    inventory = {}
    cash = number(initial)
    trades = []
    for state in daily:
        day = state["day"]
        for row in events.pop(day, ()):
            fill = row["fill"]
            key = str(fill["contract"]["option_id"])
            q = fill["quantity"]
            old = inventory.get(key, 0)
            if not inventory:
                opened, basis = day, cash
            if fill["action"] == "open":
                if old * q < 0:
                    raise ValueError("Offsetting opening fill")
            elif (fill["action"] not in {"close", "sell_shares", "expire", "cash_settle",
                                         "exercise_proxy", "assignment_proxy"}
                  or q * old >= 0 or abs(q) > abs(old)):
                raise ValueError("Invalid closing fill")
            cash += number(row["cash_change"])
            if old + q:
                inventory[key] = old + q
            else:
                del inventory[key]
            if not inventory:
                trades.append(dict(opened=opened, closed=day, pnl=float(cash - basis)))
        if (inventory != {k: p["quantity"] for k, p in state["positions"].items()}
                or cash != number(state["cash"])):
            raise ValueError(f"Ledger mismatch on {day}")
    if events:
        raise ValueError("Ledger outside session schedule")
    return tuple(trades)


def _portfolio(directory, days, initial, audit):
    funding = json.loads((directory / "initial.json").read_text(encoding="utf-8"))
    if number(funding["equity"]) != initial or number(funding["cash"]) != initial:
        raise ValueError("Inconsistent initial funding")
    daily = list(_rows(directory / "daily.jsonl"))
    ledger = list(_rows(directory / "ledger.jsonl"))
    values = {policy: [] for policy in POLICIES}
    valuations = _rows(directory / "valuations.jsonl")
    for day, state, row in zip(days, daily, valuations, strict=True):
        if state["day"] != day or row["day"] != day or row["policies"].keys() != POLICIES.keys():
            raise ValueError(f"Misaligned statement or policies on {day}")
        if row["policies"]["strict"]["equity"] != state["equity"]:
            raise ValueError(f"Strict equity mismatch on {day}")
        for key, valuation in row["policies"].items():
            equity = valuation["equity"]
            unrealized = valuation["unrealized"]
            if ((equity is None) != (unrealized is None) or
                    (equity is not None and number(equity) !=
                     initial + number(state["realized"]) + number(unrealized))):
                raise ValueError(f"Equity mismatch on {day}")
            values[key].append(_optional(equity))
    missing = {key: int(np.isnan(series).sum()) for key, series in values.items()}
    if (missing != audit["missing_equity_by_policy"] or missing["strict"] != audit["missing_equity"]
            or audit["transactions"] != len(ledger)
            or bool(daily[-1]["positions"]) != audit["open_at_end"]):
        raise ValueError("Strategy completion mismatch")
    return Portfolio(float(initial), {k: np.array(v) for k, v in values.items()},
                     np.array([float(number(s["capital_used"])) for s in daily]),
                     np.array([float(number(s["margin"])) for s in daily]),
                     completed_trades(ledger, daily, initial), audit)


def load_stage(root: Path, stage: str) -> Stage:
    """Require a complete, calendar-aligned stage from a frozen replay."""
    manifest = json.loads((root / "experiment.json").read_text(encoding="utf-8"))
    if (manifest["schema"] != 4 or manifest["official_valuation"] != "strict"
            or manifest["valuation_policies"] != dict(POLICIES)):
        raise ValueError("Expected Schema 4 valuation conventions")
    digest = hashlib.sha256(json.dumps(manifest, allow_nan=False, sort_keys=True).encode()).hexdigest()
    settings, periods = parse_config(dict(manifest["settings"], periods=manifest["periods"]))
    index = STAGES.index(stage)
    if index >= len(periods):
        raise ValueError("Stage absent from experiment")
    directory = root / stage
    summary = json.loads((directory / "complete.json").read_text(encoding="utf-8"))
    if (summary["experiment_sha256"] != digest or summary["period"] != manifest["periods"][index]
            or summary["strategies"].keys() != set(settings.strategies)):
        raise ValueError("Incompatible experiment or completion marker")
    schedule, _ = calendar(periods[index], settings)
    dates = tuple(schedule)
    days = list(map(str, dates))
    rows = list(_rows(directory / "sessions.jsonl"))
    if not days or summary["sessions"] != len(days) or [r["day"] for r in rows] != days:
        raise ValueError("Missing, duplicate or out-of-order sessions")
    closes = np.array([_optional(r["close"]) for r in rows])
    if np.any(closes <= 0):
        raise ValueError("Expected positive observed closes")
    portfolios = {name: _portfolio(directory / name, days, settings.initial_cash,
                                   summary["strategies"][name]) for name in settings.strategies}
    return Stage(manifest, summary, dates, closes, portfolios)


def check_cost_variant(base: Stage, other: Stage):
    """Cost changes can alter execution. Require an independent, otherwise identical run."""
    def without_costs(stage):
        settings = dict(stage.manifest["settings"])
        costs = tuple(number(settings.pop(k)) for k in ("commission", "slippage"))
        return dict(stage.manifest, settings=settings), costs

    left, a = without_costs(base)
    right, b = without_costs(other)
    if (left != right or a == b or base.name != other.name or base.dates != other.dates
            or not np.array_equal(base.closes, other.closes, equal_nan=True)):
        raise ValueError("Cost comparison requires only commission or slippage to differ")
