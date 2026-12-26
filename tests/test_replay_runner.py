"""Exercise the local CLI with generated tables in a fresh temporary directory."""

import json
import sys
from decimal import Decimal
from math import log, sqrt
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")
xc = pytest.importorskip("exchange_calendars")

from src.replay.config import parse_config
from src.replay.runner import main, run


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def sample(tmp_path):
    dataset = tmp_path / "fixture"
    (dataset / "options").mkdir(parents=True)
    (dataset / "manifest.json").write_text('{"synthetic":true}')
    dates = list(xc.get_calendar("XNYS", start="2024-01-02", end="2024-06-28").sessions.date)
    signal, entry, expiry = dates[63], dates[64], dates[66]
    with duckdb.connect() as db:
        db.execute("CREATE TABLE spot(secid INTEGER, date DATE, close DOUBLE)")
        db.executemany("INSERT INTO spot VALUES (109820, ?, ?)",
                       [(d, 99 if d == dates[0] else 100) for d in dates if d != dates[70]])
        db.execute("COPY spot TO ? (FORMAT PARQUET)", [str(dataset / "underlying.parquet")])
        db.execute("""CREATE TABLE quotes(date DATE, optionid BIGINT, cp_flag VARCHAR,
                      exdate DATE, standard_contract BOOLEAN, am_settlement VARCHAR)""")
        db.executemany("INSERT INTO quotes VALUES (?, ?, ?, ?, ?, ?)",
                       [(d, i, side, expiry, i != 3, "unknown" if i == 4 else "pm")
                        for d in [signal, entry, dates[65]]
                        for i, side in enumerate("CPCC", 1)])
        db.execute("""COPY (SELECT *, 109820 AS secid, exdate-date AS dte,
                    100.0::DOUBLE AS strike, 100 AS contract_size, '0' AS ss_flag,
                    'A' AS exercise_style, 1.0::DOUBLE AS best_bid, 2.0::DOUBLE AS best_offer,
                    true AS usable_quote, .31::DOUBLE AS iv FROM quotes)
                    TO ? (FORMAT PARQUET)""", [str(dataset / "options/2024.parquet")])
        db.execute("""COPY (SELECT ?::DATE AS date, 1 AS days, .02::DOUBLE AS rate_decimal
                    UNION ALL SELECT ?::DATE, 30, .03::DOUBLE) TO ? (FORMAT PARQUET)""",
                   [dates[62], dates[62], str(dataset / "curves.parquet")])
    config = dict(american_convention="expiry_close_cash_no_early", pm_code="pm",
                  strategies=["long_straddle", "long_call"], near_days=(expiry-signal).days,
                  tolerance_days=0, assume_unknown_size=True,
                  diagnostic_yield=dict(known_on="2023-12-01", decimal=.01),
                  periods=[dict(stage=stage, start=str(dates[i]), end=str(dates[j]))
                           for stage, i, j in [("development", 0, 64), ("validation", 65, 75),
                                               ("holdout", 76, 85)]])
    return dataset, config


def test_cli_boundary_reproducibility_and_external_outputs(tmp_path, sample, monkeypatch):
    dataset, config = sample
    output = tmp_path / "one"
    file = tmp_path / "settings.json"
    file.write_text(json.dumps(config))
    monkeypatch.setattr(sys, "argv", ["replay", "--dataset", str(dataset), "--output", str(output),
                                      "--config", str(file), "--stage", "development",
                                      "--pm-code", "pm"])
    main()
    strategy = output / "development/long_straddle"
    daily = read(strategy / "daily.jsonl")
    assert len(daily) == 65 and daily[0]["equity"] == "150000"
    assert len(daily[-1]["positions"]) == 2 and daily[-1]["realized"] == "0"
    ledger = read(strategy / "ledger.jsonl")
    assert len(ledger) == 2 and all(t["fill"]["assumed_size"] for t in ledger)
    assert read(strategy / "initial.json")[0]["equity"] == "150000"
    assert read(output / "development/complete.json")[0]["strategies"]["long_straddle"]["open_at_end"]
    diagnostics = read(strategy / "diagnostics.jsonl")
    assert diagnostics[0]["observation"]["vendor_iv"] == .31
    assert diagnostics[0]["calculated_iv"]["status"] == "ok"
    assert diagnostics[0]["curve_date"] < daily[-2]["day"]
    assert read(output / "development/sessions.jsonl")[-1]["exclusions"] == {
        "nonstandard": 1, "incompatible exercise or timing": 1}
    assert not read(output / "development/long_call/ledger.jsonl")
    repeat = tmp_path / "two"
    run(dataset, repeat, config, "development")
    for path in output.rglob("*"):
        if path.is_file():
            assert path.read_bytes() == (repeat / path.relative_to(output)).read_bytes()
    with pytest.raises(FileExistsError):
        run(dataset, output, config, "development")
    with pytest.raises(ValueError, match="previous"):
        run(dataset, output, config, "holdout")
    run(dataset, output, config, "validation")
    fresh = read(output / "validation/long_straddle/daily.jsonl")
    assert all(not s["positions"] and s["equity"] == "150000" for s in fresh)
    assert read(output / "validation/sessions.jsonl")[5]["missing_close"]
    with pytest.raises(ValueError, match="Frozen"):
        run(dataset, output, dict(config, lots=2), "holdout")
    run(dataset, output, config, "holdout")
    assert not read(output / "holdout/long_straddle/ledger.jsonl")


def test_synthetic_settlement_and_strict_mode(tmp_path, sample):
    dataset, cfg = sample
    cfg["periods"] = [dict(cfg["periods"][0], end=cfg["periods"][1]["end"])]
    for assumed in (True, False):
        root = tmp_path / str(assumed)
        run(dataset, root, dict(cfg, assume_unknown_size=assumed), "development")
        path = root / "development/long_straddle"
        orders = read(path / "orders.jsonl")
        if assumed:
            ledger = read(path / "ledger.jsonl")
            assert [t["fill"]["action"] for t in ledger] == ["open", "open", "expire", "expire"]
            initial = read(path / "initial.json")[0]
            assert initial == {"cash": "150000", "equity": "150000"}
            rows = read(path / "daily.jsonl")
            assert all(r["equity"] == initial["equity"] and not r["positions"]
                       for r in rows if r["day"] < ledger[0]["fill"]["day"])
            assert rows[0]["day"] < ledger[0]["fill"]["day"]
            assert Decimal(rows[-1]["realized"]) == -410
            assert Decimal(rows[-1]["equity"]) == 149590
            # Compound adjacent equity ratios without adding realized PnL a second time.
            equity = [Decimal(initial["equity"])] + [Decimal(r["equity"]) for r in rows]
            growth = Decimal(1)
            for previous, current in zip(equity, equity[1:]):
                growth *= current / previous
            assert abs(growth - Decimal(149590) / 150000) < Decimal("1e-24")
        else:
            assert "unconfirmed size" in orders[0]["reason"]
            assert not read(path / "ledger.jsonl")


def test_cold_warmups_for_every_stage(tmp_path, sample):
    dataset, cfg = sample
    cfg["periods"] = []
    cfg["diagnostic_yield"] = None
    cfg["strategies"] = ["long_call"]
    with duckdb.connect() as db:
        db.execute("CREATE TABLE history(secid INTEGER, date DATE, close DOUBLE)")
        db.execute("CREATE TABLE empty_chain AS SELECT * FROM read_parquet(?) LIMIT 0",
                   [str(dataset / "options/2024.parquet")])
        for year, stage in enumerate(("development", "validation", "holdout"), 2021):
            dates = list(xc.get_calendar("XNYS", start=f"{year}-01-01",
                                         end=f"{year}-12-31").sessions.date)[:201]
            cfg["periods"].append(dict(stage=stage, start=str(dates[0]), end=str(dates[-1])))
            prices = [101.] + [100.] * 198 + [100.01, 101.]
            db.executemany("INSERT INTO history VALUES (109820, ?, ?)",
                           list(zip(dates, prices, strict=True)))
            db.execute("COPY empty_chain TO ? (FORMAT PARQUET)",
                       [str(dataset / f"options/{year}.parquet")])
        db.execute("COPY history TO ? (FORMAT PARQUET)", [str(dataset / "underlying.parquet")])
    root = tmp_path / "warmup"
    for period in cfg["periods"]:
        stage = period["stage"]
        run(dataset, root, cfg, stage)
        rows = [item["signal"] for item in read(root / stage / "sessions.jsonl")]
        assert len(rows) == 201
        assert rows[0]["ewma"] is None
        assert rows[1]["ewma"] == pytest.approx(abs(log(100/101)) * sqrt(252))
        assert all(r["historical"] is None for r in rows[:30])
        assert rows[30]["historical"] == pytest.approx(abs(log(100/101)) * sqrt(252/30))
        for key, first in (("drop", 90), ("above", 199), ("golden", 200)):
            assert all(key not in row["active"] for row in rows[:first])
            assert key in rows[first]["active"]


def test_exported_missing_mark_and_strategy_limitations(tmp_path, sample):
    dataset, cfg = sample
    del cfg["strategies"]
    cfg["stock_close_proxy"] = True
    cfg["periods"] = [dict(cfg["periods"][0], end=cfg["periods"][1]["end"])]
    path = dataset / "options/2024.parquet"
    with duckdb.connect() as db:
        db.execute("CREATE TABLE chain AS SELECT * FROM read_parquet(?)", [str(path)])
        db.execute("COPY (SELECT * FROM chain WHERE date < (SELECT max(date) FROM chain)) "
                   "TO ? (FORMAT PARQUET)", [str(path)])
    root = tmp_path / "missing"
    run(dataset, root, cfg, "development")
    complete = read(root / "development/complete.json")[0]
    results = complete["strategies"]
    assert len(results) == 12
    for name, result in results.items():
        limits = " ".join(result["limitations"])
        assert ("early assignment" in limits) == (name in {
            "cash_secured_short_put", "bear_put_spread", "covered_call", "bull_call_spread",
            "iron_condor", "collar", "short_straddle", "calendar_spread"})
        assert ("Incomplete historical comparison" in limits) == (name in {"covered_call", "collar"})
    rows = read(root / "development/long_straddle/daily.jsonl")
    assert len(rows) == complete["sessions"]
    assert results["long_straddle"]["missing_equity"] == 1
    audit = results["long_straddle"]["valuation_audit"]
    assert audit["missing_marks_by_side"]["long"] == {"missing contract observation": 2}
    assert audit["zero_bid_only_days"] == 0
    assert rows[65]["equity"] is rows[65]["unrealized"] is None
    assert rows[65]["issues"] and not rows[65]["marks"]
    assert rows[64]["equity"] is not None and rows[66]["equity"] is not None


def test_zero_bid_and_filtered_row_have_distinct_exported_diagnostics(tmp_path, sample):
    dataset, cfg = sample
    cfg["periods"] = [dict(cfg["periods"][0], end=cfg["periods"][1]["end"])]
    path = dataset / "options/2024.parquet"
    with duckdb.connect() as db:
        db.execute("CREATE TABLE chain AS SELECT * FROM read_parquet(?)", [str(path)])
        db.execute("""UPDATE chain SET usable_quote = false,
                   best_bid = CASE WHEN optionid = 1 THEN 0 ELSE 'NaN'::DOUBLE END
                   WHERE date = (SELECT max(date) FROM chain) AND optionid IN (1, 2)""")
        db.execute("COPY chain TO ? (FORMAT PARQUET)", [str(path)])
    root = tmp_path / "audit"
    run(dataset, root, cfg, "development")
    stage = root / "development"
    session = read(stage / "sessions.jsonl")[65]
    assert session["exclusions"]["zero bid with positive ask"] == 1
    assert session["exclusions"]["nonfinite side"] == 1
    row = read(stage / "long_straddle/daily.jsonl")[65]
    assert row["mark_issues"] == {"1": "zero bid with positive ask", "2": "nonfinite side"}
    assert not row["marks"] and row["equity"] is row["unrealized"] is None
    summary = read(stage / "complete.json")[0]["strategies"]["long_straddle"]
    assert summary["missing_equity"] == 1
    audit = summary["valuation_audit"]
    assert audit["zero_bid_only_days"] == 0
    assert audit["missing_marks_by_side"]["long"] == {
        "zero bid with positive ask": 1, "nonfinite side": 1}
    values = read(stage / "long_straddle/valuations.jsonl")[65]
    for valuation in values["policies"].values():
        assert valuation["equity"] is None and valuation["mark_issues"]["2"] == "nonfinite side"
    assert set(summary["missing_equity_by_policy"].values()) == {1}


def test_export_named_valuations_with_observed_inputs_and_missing_counts(tmp_path, sample):
    dataset, cfg = sample
    cfg["periods"] = [dict(cfg["periods"][0], end=cfg["periods"][1]["end"])]
    path = dataset / "options/2024.parquet"
    with duckdb.connect() as db:
        db.execute("CREATE TABLE chain AS SELECT * FROM read_parquet(?)", [str(path)])
        db.execute("""UPDATE chain SET usable_quote = false, best_bid = 0
                   WHERE date = (SELECT max(date) FROM chain) AND optionid = 1""")
        db.execute("COPY chain TO ? (FORMAT PARQUET)", [str(path)])
    root = tmp_path / "series"
    run(dataset, root, cfg, "development")
    manifest = read(root / "experiment.json")[0]
    assert manifest["schema"] == 4 and manifest["official_valuation"] == "strict"
    stage = root / "development"
    directory = stage / "long_straddle"
    daily = read(directory / "daily.jsonl")
    valuations = read(directory / "valuations.jsonl")
    summary = read(stage / "complete.json")[0]["strategies"]["long_straddle"]
    assert summary["missing_equity"] == 1
    assert summary["missing_equity_by_policy"] == {
        "strict": 1, "indicative_midpoint": 0, "conservative_extended": 0}
    assert daily[65]["equity"] is None and "incomplete daily valuation" in summary["warnings"]
    for original, row in zip(daily, valuations, strict=True):
        assert original["day"] == row["day"]
        assert row["policies"].keys() == manifest["valuation_policies"].keys()
        for field in ("equity", "unrealized", "marks", "mark_issues"):
            assert row["policies"]["strict"][field] == original[field]
    observed = valuations[65]["option_inputs"]["1"]
    assert observed["observed"] == daily[65]["day"]
    assert observed["condition"] == "zero bid with positive ask"
    assert Decimal(observed["bid"]) == 0 and Decimal(observed["ask"]) == 2
    # Cash 149590 plus two signed option marks, with the second bid still positive.
    assert Decimal(valuations[65]["policies"]["indicative_midpoint"]["equity"]) == 149840
    assert Decimal(valuations[65]["policies"]["conservative_extended"]["equity"]) == 149690
    assert all(Decimal(v["equity"]) == 149590 for v in valuations[66]["policies"].values())
    assert not valuations[66]["option_inputs"]


def test_frozen_settings_and_boundaries_across_both_transitions(tmp_path, sample):
    dataset, cfg = sample
    output = tmp_path / "frozen"
    run(dataset, output, cfg, "development")
    for stage in ("validation", "holdout"):
        periods = [dict(p) for p in cfg["periods"]]
        periods[-1]["end"] = "2024-06-28"
        for change in (dict(initial_cash="200000"), dict(commission="1"),
                       dict(assume_unknown_size=False), dict(periods=periods)):
            with pytest.raises(ValueError, match="Frozen"):
                run(dataset, output, dict(cfg, **change), stage)
            assert not (output / stage).exists()
        run(dataset, output, cfg, stage)
    assert len({read(output / p["stage"] / "complete.json")[0]["experiment_sha256"]
                for p in cfg["periods"]}) == 1


@pytest.mark.parametrize("change", [
    dict(strategies=["unknown"]), dict(strategies=[]), dict(pm_code=""),
    dict(american_convention="implicit"), dict(assume_unknown_size=1),
    dict(strategies=["cash_secured_short_put"], short_fraction=.2),
    dict(near_days=60), dict(lots=0), dict(hold_sessions=-1), dict(min_bid=-.01),
    dict(periods=[dict(stage="holdout", start="2024-01-01", end="2024-01-02")]),
    dict(periods=[dict(stage=s, start="2024-01-01", end="2024-01-02")
                  for s in ("development", "validation")]),
])
def test_reject_bad_plans(change):
    cfg = dict(american_convention="expiry_close_cash_no_early", pm_code="pm",
               periods=[dict(stage="development", start="2024-01-01", end="2024-01-02")])
    with pytest.raises(ValueError):
        parse_config(dict(cfg, **change))


def test_disallow_workspace_input_or_output(tmp_path):
    for left, right in ((Path.cwd(), tmp_path), (tmp_path, Path.cwd()), (tmp_path, tmp_path)):
        with pytest.raises(ValueError, match="external"):
            run(left, right, {}, "development")
