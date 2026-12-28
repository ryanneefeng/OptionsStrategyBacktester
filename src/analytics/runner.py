"""Run through a specified evaluation stage. Never join stage time series."""

import argparse
import hashlib
import json
import platform
from dataclasses import asdict, dataclass
from importlib.metadata import version
from math import isfinite
from pathlib import Path

import numpy as np
import pandas as pd

from src.replay.config import STAGES
from src.replay.valuation import POLICIES

from .metrics import YEAR, daily_returns, drawdowns, performance
from .replay import PRIMARY, check_cost_variant, load_stage
from .simulation import (InsufficientData, block_expectation, blocks, calibrate_gbm, compound_blocks,
                         physical_gbm, terminal, trajectory, uncertainty)

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Config:
    stage: str = "development"
    policy: str = PRIMARY
    paths: int = 10000
    horizon: int = 252
    seed: int = 42
    length: int = 10
    confidence: float = .95
    alternate_lengths: tuple[int, ...] = (5, 21)
    alternate_horizons: tuple[int, ...] = (63,)
    interval_reps: int = 2000
    figures: bool = True
    synthetic: bool = False

    def __post_init__(self):
        if self.stage not in STAGES or self.policy not in POLICIES:
            raise ValueError("Unknown stage or policy")
        counts = (self.paths, self.horizon, self.length, self.interval_reps,
                  *self.alternate_lengths, *self.alternate_horizons)
        if (any(type(n) is not int or n <= 0 for n in counts)
                or type(self.seed) is not int or self.seed < 0
                or type(self.figures) is not bool or type(self.synthetic) is not bool
                or not 0 < self.confidence < 1):
            raise ValueError("Invalid simulation settings")


def _write(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")


def _series(path, stage, policy):
    def clean(value):
        return float(value) if isfinite(value) else None

    with path.open("x", encoding="utf-8", newline="\n") as stream:
        for name, book in stage.portfolios.items():
            equity = book.equity(policy)
            returns = daily_returns(book.initial, equity)
            dd, _ = drawdowns(book.initial, equity)
            for i, day in enumerate(stage.dates):
                row = dict(strategy=name, day=str(day), policy=policy,
                           equity={k: clean(v[i]) for k, v in book.equities.items()},
                           daily_return=clean(returns[i]), drawdown=clean(dd[i]),
                           capital_used=float(book.capital[i]), margin=float(book.collateral[i]))
                stream.write(json.dumps(row, allow_nan=False, sort_keys=True) + "\n")


def _export_paths(directory, key, paths):
    """One little-endian path at a time on disk, including the initial level."""
    with (directory / f"{key}_levels.f64").open("xb") as stream:
        paths.astype("<f8", copy=False).tofile(stream)
    summary = trajectory(paths)
    _write(directory / f"{key}_trajectory.json", summary)
    return summary


def _gbm(stage, config, directory, charts):
    closes = stage.closes
    info = dict(measure="physical", dt=1/YEAR, paths=config.paths, horizon=config.horizon,
                calibration=stage.name, flags=[])
    try:
        fit = calibrate_gbm(closes, stage=stage.name)
        info.update(fit)
        if np.isnan(closes[-1]):
            raise InsufficientData("Missing final development close")
    except InsufficientData as exc:
        return dict(info, unavailable=str(exc))
    if fit["n"] < 30 or fit["excluded"] or not fit["sigma"]:
        info["flags"].append("Short, incomplete or constant calibration sample")
    info["initial"] = float(closes[-1])
    info["sensitivity"] = []
    for scale in (1., .8, 1.2):
        paths = physical_gbm(info["initial"], fit["mu"], scale * fit["sigma"],
                             paths=config.paths, horizon=config.horizon, seed=config.seed)
        end = paths[:, -1]
        info["sensitivity"].append(dict(sigma_scale=scale, mean=float(end.mean()),
                                        p05=float(np.quantile(end, .05)),
                                        p95=float(np.quantile(end, .95))))
        if scale == 1:
            summary = _export_paths(directory, "gbm", paths)
            if charts:
                charts.gbm(paths, summary, fit)
    return info


def _strategy(stage, name, config, directory, charts):
    book = stage.portfolios[name]
    equity = book.equity(config.policy)
    x = daily_returns(book.initial, equity)
    n = int(np.isfinite(x).sum())
    flags = []
    if n < len(x):
        flags.append("Incomplete adjacent returns. Block selection can bias results.")
    if n < 30 or config.paths * (1-config.confidence) < 5:
        flags.append("Small calibration sample or simulated tail")
    if n and np.nanstd(x) <= 1e-14:
        flags.append("Zero variance")
    info = dict(initial=book.initial, eligible_returns=n, policy=config.policy, flags=flags,
                warnings=book.audit["warnings"], limitations=book.audit["limitations"],
                sensitivity=[])
    if np.any(equity <= 0) or any(w.startswith("unsupported:") for w in book.audit["warnings"]):
        return dict(info, unavailable="Nonpositive equity or unsupported strategy")
    scenarios = [(config.length, config.horizon)]
    scenarios.extend((b, config.horizon) for b in config.alternate_lengths)
    scenarios.extend((config.length, h) for h in config.alternate_horizons)
    for i, (length, horizon) in enumerate(dict.fromkeys(scenarios)):
        result = dict(length=length, horizon=horizon, paths=config.paths)
        if i:
            info["sensitivity"].append(result)
        else:
            info["baseline"] = result
        try:
            candidates, covered = blocks(x, length, stage=stage.name, with_counts=True)
            result["candidate_blocks"] = len(candidates)
            result["returns_in_blocks"] = covered
            if len(candidates) < 2 or covered < 2 * length:
                result["warning"] = "Low block diversity"
            values = compound_blocks(candidates, book.initial, config.paths, horizon, config.seed)
        except InsufficientData as exc:
            result["unavailable"] = str(exc)
            continue
        pnl, dd, stats = terminal(values, config.confidence)
        result["drift"] = block_expectation(candidates, book.initial, horizon)
        result["drift"]["uniform_linear_pnl"] = float(book.initial * horizon * np.nanmean(x))
        result.update(stats)
        if i == 0:
            summary = _export_paths(directory, name, values)
            pd.DataFrame(dict(terminal_pnl=pnl, max_drawdown=dd)).to_csv(
                directory / f"{name}_paths.csv", mode="x", index=False, lineterminator="\n")
            if charts:
                charts.bootstrap(name, values, summary, pnl, dd, stats, length)
    try:
        info["estimator_intervals"] = uncertainty(x, stage=stage.name, length=config.length,
                                                   reps=config.interval_reps, seed=config.seed)
    except InsufficientData as exc:
        info["estimator_intervals"] = dict(unavailable=str(exc))
    return info


def _simulate(stage, config, directory, charts, progress):
    directory.mkdir()
    progress(f"Development simulations with {config.paths:,} paths and {config.horizon} sessions")
    gbm = _gbm(stage, config, directory, charts)
    portfolios = {}
    for name in stage.portfolios:
        progress(f"  Bootstrap {name}")
        portfolios[name] = _strategy(stage, name, config, directory, charts)
    info = dict(calibration=stage.name, experiment_sha256=stage.completion["experiment_sha256"],
                config=asdict(config), first=str(stage.dates[0]), last=str(stage.dates[-1]),
                levels_format="little-endian float64, paths by horizon+1, row-major",
                assumptions=["Stationary and representative development returns within blocks",
                             "Independent block draws, proportional compounding, no repricing",
                             "Pointwise simulation bands differ from estimator intervals"],
                gbm=gbm, portfolios=portfolios)
    _write(directory / "summary.json", info)


def _metrics(stage, config, policy):
    return {name: performance(book, policy, config.confidence)
            for name, book in stage.portfolios.items()}


def run(replay: Path, output: Path, config: Config, cost_replay: Path | None = None,
        *, progress=lambda message: None):
    roots = [replay.resolve(), output.resolve()]
    if cost_replay is not None:
        roots.append(cost_replay.resolve())
    for i, path in enumerate(roots):
        if any(path.is_relative_to(p) or p.is_relative_to(path) for p in [ROOT, *roots[:i]]):
            raise ValueError("Use separate external replay and report directories")
    names = STAGES[:STAGES.index(config.stage) + 1]
    if roots[1].exists():
        raise FileExistsError(f"Report already exists at {roots[1]}")
    progress("Checking Schema 4 replays through " + config.stage)
    stages = [load_stage(roots[0], s) for s in names]
    if any(s.manifest != stages[0].manifest for s in stages):
        raise ValueError("Stages belong to different experiments")
    variants = {}
    if cost_replay is not None:
        for stage in stages:
            other = load_stage(roots[2], stage.name)
            check_cost_variant(stage, other)
            variants[stage.name] = other
        if any(v.manifest != variants["development"].manifest for v in variants.values()):
            raise ValueError("Cost variant changed across stages")

    output = roots[1]
    output.mkdir(parents=True, exist_ok=False)
    code = hashlib.sha256()
    for module in sorted(Path(__file__).parent.glob("*.py")):
        code.update(module.name.encode())
        code.update(module.read_bytes())
    _write(output / "methodology.json", dict(
        schema=1, config=asdict(config), code_sha256=code.hexdigest(),
        python=platform.python_version(),
        packages={p: version(p) for p in ("numpy", "pandas", "matplotlib", "exchange-calendars")},
        replay=stages[0].manifest, cost_replay=variants["development"].manifest if variants else None,
        stages=list(names), calibration="development", sessions_per_year=YEAR, risk_free=0,
        capital_denominator="initial funding", loss_sign="positive for losses",
        methodology="docs/phase-5.md",
        limitations=["Observed drawdown may miss intragap peaks and troughs",
                     "No dividends or early assignment, proxy settlement and simplified collateral",
                     "Covered call and collar comparisons are incomplete",
                     "No pooling, selection or optimization across stages"]))
    for stage in stages:
        progress(f"Analyzing {stage.name} portfolios")
        directory = output / stage.name
        directory.mkdir()
        primary = _metrics(stage, config, config.policy)
        policies = {p: primary if p == config.policy else _metrics(stage, config, p)
                    for p in POLICIES}
        _write(directory / "metrics.json", primary)
        _write(directory / "policies.json", policies)
        _write(directory / "audit.json", stage.completion)
        _write(directory / "trades.json", {k: b.trades for k, b in stage.portfolios.items()})
        _series(directory / "daily.jsonl", stage, config.policy)
        if variants:
            variant = variants[stage.name]
            _write(directory / "cost_variant.json",
                   dict(audit=variant.completion, metrics=_metrics(variant, config, config.policy)))
        charts = None
        if config.figures:
            from .figures import Charts
            charts = Charts(directory / "figures", stage, config.policy, config.synthetic)
            charts.history(primary, policies)
        if stage.name == "development":
            _simulate(stage, config, directory / "simulation", charts, progress)
    _write(output / "complete.json", {s.name: s.completion["experiment_sha256"] for s in stages})


def main():
    parser = argparse.ArgumentParser(description="Phase 5 Schema 4 portfolio analytics")
    parser.add_argument("--replay", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cost-replay", type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--stage", choices=STAGES, help="Last stage to include, reported separately")
    parser.add_argument("--policy", choices=POLICIES)
    for flag in ("paths", "horizon", "seed", "length"):
        parser.add_argument(f"--{flag}", type=int)
    parser.add_argument("--figures", action=argparse.BooleanOptionalAction)
    args = vars(parser.parse_args())
    options = json.loads(args.pop("config").read_text(encoding="utf-8"))
    replay, output, cost = args.pop("replay"), args.pop("output"), args.pop("cost_replay")
    options.update({k: v for k, v in args.items() if v is not None})
    run(replay, output, Config(**options), cost)
    print("Report complete. Review methodology, stage audits and metric flags before comparison.")
