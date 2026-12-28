"""Exercise Phase 4's real serializer using only invented chains and trigger schedules."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest
from unittest.mock import patch

from src.analytics.replay import load_stage
from src.analytics.runner import Config, main, run
from src.engine import Contract, Quote, Session
from src.replay import runner
from src.replay.experiment import Frame
from src.replay.strategies import STRATEGIES, Signals

PERIODS = [dict(stage=name, start=f"2024-{month:02}-01", end=f"2024-{month+2:02}-28")
           for month, name in [(1, "development"), (4, "validation"), (7, "holdout")]]


def synthetic_frames(dataset, period, settings, schedule, scratch):
    days = list(schedule)
    rng = np.random.default_rng(period.start.month)
    for i, day in enumerate(days):
        offset = i % 8
        start = i - offset
        chain, active = [], ()
        spot = 100 if offset <= 1 else round(100 + rng.normal(0, 3), 2)
        if start + 7 < len(days) and offset <= 4:
            if not offset:
                active = tuple(sorted({s.trigger for s in STRATEGIES.values()}))
            for side in "CP":
                for k in (90, 92, 95, 98, 100, 102, 105, 108, 110):
                    key = start * 1000 + k + (200 if side == "P" else 0)
                    contract = Contract(key, k, days[start + 4], side)
                    bid = 0 if i == 2 and k == 100 else round(.4 + rng.random(), 2)
                    chain.append(Quote(contract, day, bid, round(bid + .2, 2)))
            far = Contract(start * 1000 + 500, 100, days[start + 7], "C")
            chain.append(Quote(far, day, 2, 2.2))
        yield Frame(Session(day, tuple(chain), underlying_close=spot),
                    Signals(day, .2, .15, active))


def synthetic_replay(parent, label="base", periods=PERIODS, **changes):
    dataset = parent / "invented"
    dataset.mkdir(exist_ok=True)
    (dataset / "manifest.json").write_text('{"synthetic":true}')
    plan = dict(pm_code="synthetic", american_convention="expiry_close_cash_no_early",
                periods=periods, near_days=6, far_days=10, tolerance_days=4,
                stock_close_proxy=True, assume_unknown_size=True, **changes)
    root = parent / label
    with patch.object(runner, "frames", synthetic_frames):
        for period in periods:
            runner.run(dataset, root, plan, period["stage"])
    return root


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_report_cli_all_strategies(tmp_path, monkeypatch):
    replay = synthetic_replay(tmp_path, periods=PERIODS[:1])
    config = tmp_path / "config.json"
    config.write_text(json.dumps(dict(synthetic=True, paths=100, horizon=16, interval_reps=100)))
    out = tmp_path / "analysis"
    monkeypatch.setattr(sys, "argv", ["analytics", "--replay", str(replay), "--output", str(out),
                                      "--config", str(config), "--length", "3", "--figures"])
    main()
    assert read(out / "methodology.json")["config"]["length"] == 3
    dev = out / "development"
    metrics = read(dev / "metrics.json")
    assert metrics.keys() == STRATEGIES.keys()
    assert all(row["completed_trades"] > 0 for row in metrics.values())
    assert metrics["collar"]["limitations"] and metrics["covered_call"]["limitations"]
    policies = read(dev / "policies.json")
    assert metrics == policies["conservative_extended"]
    strict = policies["strict"]["long_straddle"]
    assert strict["observed"] == strict["sessions"] - 1
    assert strict["eligible_returns"] == strict["sessions"] - 2
    daily = [json.loads(line) for line in (dev / "daily.jsonl").read_text().splitlines()]
    gap = [row for row in daily if row["strategy"] == "long_straddle"][2]
    assert gap["equity"]["strict"] is None and gap["daily_return"] is not None
    assert gap["equity"]["indicative_midpoint"] > gap["equity"]["conservative_extended"]
    sims = dev / "simulation"
    info = read(sims / "summary.json")["portfolios"]["long_straddle"]
    assert sum(info["baseline"]["counts"].values()) == 100
    assert len(info["sensitivity"]) == 3
    assert len(info["estimator_intervals"]["daily_mean"]) == 2
    assert len(read(sims / "long_call_trajectory.json")["median"]) == 17
    levels = np.fromfile(sims / "long_call_levels.f64", dtype="<f8").reshape(100, 17)
    outcomes = np.loadtxt(sims / "long_call_paths.csv", delimiter=",", skiprows=1)
    np.testing.assert_allclose(levels[:, -1] - levels[:, 0], outcomes[:, 0], atol=1e-8)
    np.testing.assert_allclose(1 - (levels / np.maximum.accumulate(levels, axis=1)).min(axis=1),
                               outcomes[:, 1])
    gbm = np.fromfile(sims / "gbm_levels.f64", dtype="<f8").reshape(100, 17)
    np.testing.assert_allclose(gbm.mean(axis=0), read(sims / "gbm_trajectory.json")["mean"])
    figures = list((dev / "figures").glob("*.png"))
    assert len(figures) == 69 and all(f.stat().st_size > 10000 for f in figures)
    assert all(f.with_suffix(".pdf").read_bytes().startswith(b"%PDF") for f in figures)
    assert read(out / "complete.json")["development"]


def test_evaluation_costs_and_reproducibility(tmp_path):
    base = synthetic_replay(tmp_path, strategies=["long_straddle"])
    other = synthetic_replay(tmp_path, "cost", commission="8", strategies=["long_straddle"])
    cfg = Config(stage="holdout", paths=32, horizon=10, interval_reps=60, policy="strict",
                 synthetic=True, figures=False)
    out = tmp_path / "report"
    run(base, out, cfg, other)
    for stage in ("development", "validation", "holdout"):
        folder = out / stage
        assert (folder / "simulation").exists() == (stage == "development")
        metrics = read(folder / "metrics.json")["long_straddle"]
        assert metrics["policy"] == "strict"
        cost = read(folder / "cost_variant.json")["metrics"]["long_straddle"]
        assert cost["metrics"]["total_return"]["value"] < metrics["metrics"]["total_return"]["value"]
    with pytest.raises(FileExistsError):
        run(base, out, cfg)
    with pytest.raises(ValueError, match="external"):
        run(base, base / "development", cfg)
    with pytest.raises(ValueError, match="external"):
        run(Path.cwd(), tmp_path / "bad", cfg)
    repeat = tmp_path / "repeat"
    run(base, repeat, cfg, other)
    for f in out.rglob("*"):
        if f.is_file():
            assert f.read_bytes() == (repeat / f.relative_to(out)).read_bytes()
    mismatch = synthetic_replay(tmp_path, "changed", strategies=["long_straddle"], lots=2)
    with pytest.raises(ValueError, match="commission"):
        run(base, tmp_path / "bad", cfg, mismatch)
    marker = base / "validation/complete.json"
    marker.write_bytes((other / "validation/complete.json").read_bytes())
    with pytest.raises(ValueError, match="Incompatible"):
        run(base, tmp_path / "bad", cfg)
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("target", ["sessions.jsonl", "long_call/daily.jsonl",
                                     "long_call/valuations.jsonl", "long_call/ledger.jsonl"])
def test_reject_missing_export_rows(tmp_path, target):
    base = synthetic_replay(tmp_path, periods=PERIODS[:1], strategies=["long_call"])
    file = base / "development" / target
    file.write_text("\n".join(file.read_text().splitlines()[1:]))
    with pytest.raises(ValueError):
        load_stage(base, "development")


@pytest.mark.parametrize("options", [dict(policy="auto"), dict(stage="full"), dict(seed=-1),
                                      dict(horizon=0), dict(length=1.5), dict(paths=False),
                                      dict(alternate_lengths=[0]), dict(confidence=1)])
def test_invalid_config(options):
    with pytest.raises(ValueError):
        Config(**options)


def test_evaluation_changes_cannot_affect_development_paths(tmp_path):
    replay = synthetic_replay(tmp_path, strategies=["long_call"])
    options = dict(paths=30, horizon=10, figures=False, synthetic=True, interval_reps=50)
    run(replay, tmp_path / "dev", Config(**options))
    # An evaluation price must never become a calibration input.
    file = replay / "validation/sessions.jsonl"
    rows = [json.loads(line) for line in file.read_text().splitlines()]
    rows[-1]["close"] = "99999"
    file.write_text("\n".join(map(json.dumps, rows)))
    run(replay, tmp_path / "evaluation", Config(**options, stage="validation"))
    for f in (tmp_path / "dev/development/simulation").glob("*.f64"):
        assert f.read_bytes() == (tmp_path / "evaluation/development/simulation" / f.name).read_bytes()


def test_short_stage_still_exports_metrics_without_inventing_simulations(tmp_path):
    day = dict(stage="development", start="2024-01-02", end="2024-01-02")
    replay = synthetic_replay(tmp_path, periods=[day], strategies=["long_call"])
    out = tmp_path / "report"
    run(replay, out, Config(synthetic=True, figures=False))
    summary = read(out / "development/simulation/summary.json")
    assert "unavailable" in summary["gbm"]
    assert "unavailable" in summary["portfolios"]["long_call"]["baseline"]
    assert read(out / "development/metrics.json")["long_call"]["sessions"] == 1
    assert not list((out / "development/simulation").glob("*.f64"))
