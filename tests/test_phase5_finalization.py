"""Offline cross-checks of the public workflow and the original short fixture."""

import itertools
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

import run
from src.analytics.metrics import daily_returns
from src.analytics.replay import load_stage
from src.analytics.simulation import block_expectation, blocks, bootstrap, terminal
from test_analytics_runner import PERIODS, synthetic_replay

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("horizon", [1, 3, 5, 6, 8])
def test_block_expectation_exhaustive(horizon):
    x = [.02, .03, -.08, .07, np.nan, .2, -.12, .04]
    library = blocks(x, 3, stage="development")
    results = block_expectation(library, 125, horizon)
    outcomes, linear = [], []
    for draws in itertools.product(library, repeat=(horizon + 2)//3):
        r = np.concatenate(draws)[:horizon]
        outcomes.append(125 * (np.prod(1+r)-1))
        linear.append(125 * sum(r))
    assert results["expected_pnl"] == pytest.approx(np.mean(outcomes))
    assert results["weighted_linear_pnl"] == pytest.approx(np.mean(linear))


def test_short_fixture_drift_reverses_before_compounding_or_truncation(tmp_path):
    replay = synthetic_replay(tmp_path, periods=PERIODS[:1],
                              strategies=["bear_put_spread", "long_straddle"])
    stage = load_stage(replay, "development")
    for name, realized, exact, simulated in [
            ("long_straddle", -57, 155.264675, 159.053941),
            ("bear_put_spread", -28, 132.267167, 128.171112)]:
        book = stage.portfolios[name]
        r = daily_returns(book.initial, book.equity())
        assert book.equity()[-1]-book.initial == realized
        library = blocks(r, 10, stage=stage.name)
        # Independently count how many full candidate blocks cover each session.
        weights = np.convolve(np.ones(52), np.ones(10))
        assert r.mean() < 0 < r @ weights
        expected = block_expectation(library, book.initial, 252)
        assert expected["full_blocks_pnl"] > 0
        assert expected["expected_pnl"] == pytest.approx(exact, abs=.00001)
        levels = bootstrap(r, book.initial, stage=stage.name)
        _, _, stats = terminal(levels)
        assert stats["mean_pnl"] == pytest.approx(simulated, abs=.00001)
        assert abs(exact - stats["mean_pnl"]) < 3*stats["mean_pnl_mcse"]


def invoke(*args, stdin="", success=True):
    result = subprocess.run([sys.executable, str(ROOT / "run.py"), *map(str,args)],
                            input=stdin, text=True, capture_output=True, timeout=120)
    assert result.returncode == (0 if success else 2), result.stderr
    assert "Traceback" not in result.stderr
    return result.stdout if success else result.stderr


def test_help_settings_and_menu():
    assert "--demo" in invoke("--help")
    assert "synthetic demonstration" in invoke(stdin="0\n")
    assert json.loads(invoke("--settings", "--paths", 10))["analytics"]["paths"] == 10
    assert "install" in subprocess.run([sys.executable, "-S", str(ROOT / "run.py"), "--demo"],
                                       capture_output=True, text=True).stderr


@pytest.mark.parametrize("args,error", [
    (["--analytics"], "--replay"),
    (["--backtest"], "--dataset"),
    (["--all", "--dataset", "missing"], "--pm-code"),
    (["--demo", "--paths", "0"], "Invalid simulation"),
    (["--demo", "--stage", "holdout"], "development only"),
    (["--demo", "--dataset", "never-read"], "Only --backtest"),
    (["--demo", "--output", str(ROOT / "results")], "external"),
])
def test_friendly_cli_errors(args, error):
    assert error in invoke(*args, success=False)


def test_public_demo_and_independent_report(tmp_path):
    root = tmp_path / "demo"
    flags = ["--paths", "40", "--horizon", "17", "--no-figures", "--seed", "123"]
    assert "Synthetic illustration" in invoke("--demo", "--output", root, *flags)
    assert "Already exists" in invoke("--demo", "--output", root, *flags, success=False)
    report = root / "report"
    replay = root / "replay"
    stage = load_stage(replay, "development")
    assert len(stage.portfolios) == 12
    assert all(b.trades for b in stage.portfolios.values())
    # A second golden cross had no listed expiry inside 30 +/- 7 days.
    # Check where it stopped, independently of leg and settlement counts.
    session_log = replay / "development/sessions.jsonl"
    sessions = [json.loads(line) for line in session_log.read_text().splitlines()]
    assert len(sessions) == 502
    assert [r["day"] for r in sessions if "golden" in r["signal"]["active"]] == [
        "2024-04-19", "2024-11-21"]
    for name in ("long_call", "bull_call_spread"):
        folder = replay / "development" / name
        assert read(folder / "selection.jsonl") == {
            "day": "2024-11-21", "reason": "no eligible expiration within tolerance"}
        order = read(folder / "orders.jsonl")
        assert order["submitted"] == "2024-04-19" and order["reason"] is None
        book = stage.portfolios[name]
        assert len(book.trades) == 1 and not book.audit["open_at_end"]
        assert book.trades[0]["opened"] == "2024-04-22"
        assert book.trades[0]["closed"] == "2024-05-24"
    assert read(root / "market/manifest.json")["synthetic"]
    assert read(report / "methodology.json")["config"]["synthetic"]
    assert not (report / "development/figures").exists()
    repeat = tmp_path / "repeat"
    invoke("--analytics", "--replay", replay, "--output", repeat, *flags)
    for file in report.rglob("*"):
        if file.is_file():
            assert file.read_bytes() == (repeat / file.relative_to(report)).read_bytes()

    # Independent checks on the exported arrays, including rounded zero PnL.
    folder = report / "development/simulation"
    info = read(folder / "summary.json")
    for key in ["gbm", *stage.portfolios]:
        x = np.fromfile(folder / f"{key}_levels.f64", dtype="<f8").reshape(40,18)
        bands = read(folder / f"{key}_trajectory.json")
        np.testing.assert_allclose(x.mean(axis=0), bands["mean"])
        for field, p in zip(("p05","p25","median","p75","p95"),(5,25,50,75,95)):
            np.testing.assert_allclose(np.percentile(x,p,axis=0), bands[field])
        if key == "gbm":
            continue
        pnl = x[:,-1] - x[:,0]
        pnl[abs(pnl) <= 1e-14*x[:,0]] = 0
        dd = np.max(1-x/np.maximum.accumulate(x,axis=1),axis=1)
        table = np.loadtxt(folder / f"{key}_paths.csv", delimiter=",", skiprows=1)
        np.testing.assert_allclose(table, np.column_stack([pnl,dd]))
        stats = info["portfolios"][key]["baseline"]
        assert stats["probabilities"] == dict(positive=np.mean(pnl>0), negative=np.mean(pnl<0),
                                              zero=np.mean(pnl==0))
        assert stats["mean_pnl"] == pytest.approx(pnl.mean())
        assert stats["median_pnl"] == pytest.approx(np.median(pnl))
        assert stats["mean_max_drawdown"] == pytest.approx(dd.mean())
        assert stats["p95_max_drawdown"] == pytest.approx(np.percentile(dd,95))
        assert stats["var"] == pytest.approx(sorted(-pnl)[37])
        assert stats["expected_shortfall"] == pytest.approx(np.mean(sorted(-pnl)[-2:]))


def test_historical_launcher_with_invented_files_only(tmp_path):
    from src.demo import generate
    market = tmp_path/"generated"
    baseline = read(ROOT / "configs/phase-4.json")
    baseline["strategies"] = ["long_call"]
    cfg = generate(market,baseline)
    cfg["periods"] = [dict(stage=s,start=f"2023-0{i}-01",end=f"2023-0{i}-28")
                      for i,s in enumerate(run.STAGES,1)]
    cfg.pop("pm_code")
    config = tmp_path/"plan.json"
    config.write_text(json.dumps(cfg))
    common = ["--dataset",market,"--pm-code","fixture","--replay-config",config]
    output = tmp_path/"combined"
    flags = ["--all",*common,"--output",output,"--no-figures","--paths","4"]
    invoke(*flags)
    assert "previous" in invoke(*flags,"--stage","holdout",success=False)
    for stage in run.STAGES[1:]:
        invoke(*flags,"--stage",stage)
        assert (output / "reports" / stage / "complete.json").is_file()
    invoke("--backtest",*common,"--output",tmp_path/"solo")
    assert (tmp_path/"solo/development/complete.json").is_file()
    assert "Missing Phase 1" in invoke("--backtest","--dataset",tmp_path/"absent",
                                      "--pm-code","synthetic","--output",tmp_path/"dest",success=False)
    assert not (tmp_path/"dest").exists()
