"""Local-only, sequential evaluation with a frozen experiment manifest."""

import argparse
import hashlib
import json
import platform
from collections import Counter
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from src.engine.market import QuoteCondition
from src.ivydb.asof import zero_rate

from .config import STAGES, parse_config
from .experiment import run_period
from .feed import calendar, frames
from .valuation import POLICIES

ROOT = Path(__file__).resolve().parents[2]


def _default(value):
    if isinstance(value, (Decimal, date)):
        return str(value)
    if is_dataclass(value):
        return {f.name: getattr(value, f.name) for f in fields(value)}
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError(type(value))


def _encode(value):
    return json.dumps(value, default=_default, allow_nan=False, sort_keys=True)


def _write(path, records):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        for record in records:
            stream.write(_encode(record) + "\n")


def _manifest(settings, periods, dataset):
    code = hashlib.sha256()
    for package in ("replay", "engine", "pricing", "ivydb"):
        for module in sorted((ROOT / "src" / package).glob("*.py")):
            code.update(module.name.encode())
            code.update(module.read_bytes())
    return dict(schema=4, settings=settings, periods=periods, code_sha256=code.hexdigest(),
                official_valuation="strict", valuation_policies=POLICIES,
                snapshot_manifest_sha256=hashlib.sha256((dataset / "manifest.json").read_bytes()).hexdigest(),
                python=platform.python_version(),
                packages={p: version(p) for p in ("duckdb", "exchange-calendars", "numpy", "pandas")},
                assumptions=["independent SPY portfolios", "raw closes, no dividend income",
                             "next EOD attempt", "gross short strike collateral, no offsets",
                             "no early exercise or assignment", "PM reference close cash proxy",
                             "contractual DTE selection, XNYS reference close for pricing and settlement",
                             "proxy proceeds available only after reference close execution",
                             "only strict statements authorize trades and determine capital",
                             "analytical marks are not guaranteed liquidation prices",
                             "current uncrossed sides only, literal zero bid requires positive ask",
                             "same post-settlement cash and stock close for every policy, no gap filling",
                             "no overlap", "fresh capital and indicators each period"])


def _record_feed(source, stream, counts):
    for frame in source:
        session = frame.session
        row = dict(day=session.day, close=session.underlying_close, signal=frame.signal,
                   missing_close=session.underlying_close is None,
                   empty_chain=not session.quotes, quote_count=len(session.quotes),
                   exclusions=frame.exclusions)
        stream.write(_encode(row) + "\n")
        counts["empty_chains"] += int(row["empty_chain"])
        counts["missing_closes"] += int(row["missing_close"])
        counts["usable_quotes"] += sum(q.problem(session.day) is None for q in session.quotes)
        yield frame


def _valuation_audit(daily):
    """Count missing position marks separately from portfolio days."""
    counts = {side: Counter() for side in ("long", "short", "stock")}
    zero_only = short_only = 0
    for state in daily:
        if not state.mark_issues:
            continue
        for key, reason in state.mark_issues.items():
            side = "long" if state.positions[key].quantity > 0 else "short"
            counts[side if key else "stock"][reason] += 1
        if all(reason == QuoteCondition.ZERO_BID.value for reason in state.mark_issues.values()):
            zero_only += 1
            if all(state.positions[key].quantity < 0 for key in state.mark_issues):
                short_only += 1
    return dict(missing_marks_by_side=counts, zero_bid_only_days=zero_only,
                short_zero_bid_only_days=short_only)


def _save(directory, outcome, settings):
    directory.mkdir()
    result = outcome.result
    _write(directory / "initial.json", [dict(cash=result.initial, equity=result.initial)])
    _write(directory / "daily.jsonl", result.daily)
    _write(directory / "valuations.jsonl", outcome.valuations)
    _write(directory / "orders.jsonl", result.decisions)
    _write(directory / "selection.jsonl", outcome.events)
    _write(directory / "diagnostics.jsonl", outcome.diagnostics)
    _write(directory / "ledger.jsonl", (
        dict(fill=fill, cash_change=fill.cash_change,
             slippage_cost=(settings.slippage * abs(fill.quantity) * fill.contract.multiplier
                            if fill.action in ("open", "close") and fill.contract.option_id else 0))
        for fill in result.transactions))
    return dict(warnings=outcome.warnings, limitations=outcome.limitations,
                transactions=len(result.transactions),
                rejected=sum(d.reason is not None for d in result.decisions),
                missing_equity=sum(s.equity is None for s in result.daily),
                missing_equity_by_policy={
                    policy: sum(row.policies[policy].equity is None for row in outcome.valuations)
                    for policy in POLICIES},
                valuation_audit=_valuation_audit(result.daily),
                assumed_fills=sum(f.assumed_size for f in result.transactions),
                open_at_end=bool(result.daily[-1].positions))


def run(dataset: Path, output: Path, config: dict, stage: str):
    dataset, output = dataset.resolve(), output.resolve()
    if (dataset.is_relative_to(ROOT) or output.is_relative_to(ROOT)
            or output.is_relative_to(dataset) or dataset.is_relative_to(output)):
        raise ValueError("Use separate external dataset and results directories")
    settings, periods = parse_config(config)
    period = next((p for p in periods if p.stage == stage), None)
    if period is None:
        raise ValueError("Stage absent from config")
    manifest = _manifest(settings, periods, dataset)
    encoded = _encode(manifest)
    plan_id = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    plan = output / "experiment.json"
    if stage == "development":
        output.mkdir(parents=True, exist_ok=False)
        _write(plan, [manifest])
    else:
        for prior in periods[:STAGES.index(stage)]:
            marker = output / prior.stage / "complete.json"
            if not marker.is_file():
                raise ValueError("Complete previous stage first")
            previous = json.loads(marker.read_text(encoding="utf-8"))
            if (previous.get("experiment_sha256") != plan_id
                    or previous.get("period") != json.loads(_encode(prior))):
                raise ValueError("Frozen experiment differs from completed stage")
        if plan.read_text(encoding="utf-8").strip() != encoded:
            raise ValueError("Frozen configuration, snapshot or environment changed")
    directory = output / stage
    directory.mkdir()
    schedule, exchange_dates = calendar(period, settings)
    counts = dict(empty_chains=0, missing_closes=0, usable_quotes=0)
    with TemporaryDirectory(dir=directory) as scratch, (directory / "sessions.jsonl").open(
            "x", encoding="utf-8", newline="\n") as log:
        source = frames(dataset, period, settings, schedule, scratch)
        outcomes = run_period(settings, _record_feed(source, log, counts), schedule, exchange_dates,
                              partial(zero_rate, dataset))
    summary = {name: _save(directory / name, outcome, settings)
               for name, outcome in outcomes.items()}
    _write(directory / "complete.json", [dict(period=period, experiment_sha256=plan_id,
                                             sessions=len(schedule),
                                             observations=counts, strategies=summary)])
    return summary


def main():
    parser = argparse.ArgumentParser(description="Run one authorized Phase 4 evaluation period")
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--pm-code", required=True, help="Verified Phase 1 PM settlement code")
    parser.add_argument("--stage", choices=STAGES, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    config["pm_code"] = args.pm_code
    run(args.dataset, args.output, config, args.stage)
    print(f"Completed {args.stage}. Review complete.json for warnings before using the outputs.")
