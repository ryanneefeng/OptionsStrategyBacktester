"""Generate an entirely invented Phase 4 input snapshot, including listed terms."""

import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from src.pricing.models import bsm
from src.replay.config import parse_config
from src.replay.feed import calendar

MARKET_SEED = 2024
PM = "DEMO_PM"
PERIOD = dict(stage="development", start="2023-01-03", end="2024-12-31")


def _quotes(days, sessions, prices):
    # List both rights every ten sessions. IDs and strikes stay fixed for
    # the whole contract life, including after a move away from the money.
    expiries = sessions[10::10]
    dte = (expiries[None, :] - days[:, None]).astype(int)
    day, expiry = np.nonzero((dte >= 0) & (dte <= 67))
    strikes = np.arange(60, 142, 2)
    observations, k, right = np.meshgrid(np.arange(len(day)), strikes, ["C", "P"], indexing="ij")
    i, j = day[observations.ravel()], expiry[observations.ravel()]
    k, right = k.ravel(), right.ravel()
    tenor = dte[i, j]
    spot = prices[i]
    iv = .24 + .04 * np.cos(i * 2 * np.pi / 80)
    call = bsm("C", spot, k, tenor / 365, 0, 0, iv)
    mid = np.where(right == "C", call, call + k - spot)
    bid = np.maximum(.01, np.round(mid - .025, 2))
    # Sparse zero bids test valuation coverage without changing execution rules.
    bid[(i % 67 == 40) & (mid < 1)] = 0
    ask = np.maximum(bid + .01, np.round(mid + .025, 2)).round(2)
    return pd.DataFrame(dict(date=days[i], exdate=expiries[j], dte=tenor,
                             optionid=1000 * (j + 1) + k * 2 + (right == "P"),
                             cp_flag=right, strike=k, best_bid=bid, best_offer=ask,
                             usable_quote=bid > 0, iv=iv))


def generate(dataset: Path, baseline: dict):
    """Use the baseline rules with a short synthetic period and dedicated PM code."""
    plan = dict(baseline, pm_code=PM, periods=[PERIOD])
    settings, (period,) = parse_config(plan)
    schedule, sessions = calendar(period, settings)
    days = np.array(list(schedule), dtype="datetime64[D]")
    t = np.arange(len(days))
    rng = np.random.default_rng(MARKET_SEED)
    # Smooth trend reversals, noise and alternating price shocks exercise the
    # normal SMA, volatility and periodic triggers without supplying signals.
    prices = (100 + 9 * np.sin(2*np.pi*t/150) + rng.normal(0, .45, len(t))
              + np.where(t % 60 == 35, 6 * (-1.)**(t//60), 0)).round(2)
    spot = pd.DataFrame(dict(date=days, close=prices))
    quotes = _quotes(days, np.array(sorted(sessions), dtype="datetime64[D]"), prices)
    dataset.mkdir(parents=True, exist_ok=False)
    (dataset / "options").mkdir()
    with duckdb.connect(config={"threads": 1}) as db:
        db.register("spots", spot)
        db.register("chain", quotes)
        db.execute("COPY (SELECT 109820 AS secid, date::DATE AS date, close FROM spots) "
                   "TO ? (FORMAT PARQUET)", [str(dataset / "underlying.parquet")])
        for year in sorted(set(day.year for day in schedule)):
            db.execute("""COPY (SELECT 109820 AS secid, date::DATE AS date,
                    exdate::DATE AS exdate, dte, optionid, cp_flag, strike, best_bid,
                    best_offer, usable_quote, iv, 100 AS contract_size, '0' AS ss_flag,
                    true AS standard_contract, 'A' AS exercise_style, ? AS am_settlement
                    FROM chain WHERE year(date) = ?) TO ? (FORMAT PARQUET)""",
                       [PM, year, str(dataset / f"options/{year}.parquet")])
    metadata = dict(synthetic=True, seed=MARKET_SEED, sessions=len(days),
                    generator_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                    files={p.relative_to(dataset).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                           for p in sorted(dataset.rglob("*.parquet"))})
    (dataset / "manifest.json").write_text(json.dumps(metadata, sort_keys=True), encoding="utf-8")
    return plan
