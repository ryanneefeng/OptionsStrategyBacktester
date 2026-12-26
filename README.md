# Options Strategy Backtester

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)](https://www.python.org/)

**All performance figures and charts in this README, [ANALYSIS.md](ANALYSIS.md)
and `results/` are legacy V1 results.** V1 used Yahoo Finance closes and modeled
premiums. No V2 performance results are reported here.

## V2 data infrastructure

The primary historical source is **OptionMetrics IvyDB US**, accessed through
**Wharton Research Data Services (WRDS)** via Cornell University. The SPY
pipeline selects SECID 109820 and processes option prices, daily underlying
prices, zero curves and distributions. Licensed files stay local under
`data/raw/` and `data/processed/`. The MIT license covers the code only.

With authorized local exports and Python 3.11+, follow the
[Phase 1 guide](docs/phase-1.md) and [aggregate manifest](docs/ivydb-manifest.json).
`python -m src.ivydb` validates input schemas and builds compressed Parquet
with yearly option partitions. `python -m src.ivydb --verify` checks local file
integrity. The as-of helpers restrict rate and realized dividend lookups to
information from earlier dates.

Run `python -m pytest -q` for the offline suite. The licensed integration test
requires a separate, explicit local opt-in with `--with-wrds`.

## V2 execution and pricing

The [Phase 2 engine](docs/phase-2.md) executes against observed quotes.
[Phase 3](docs/phase-3.md) adds optional European BSM and European/American
CRR prices, implied volatility diagnostics and trailing volatility estimates.
The continuous-yield models still need discrete dividend support and validation
before historical American-style SPY valuations can be relied on.

## V2 historical strategy replay

[Phase 4](docs/phase-4.md) maps all 12 V1 strategies to independent SPY
portfolios with next-session execution, explicit assignment and stock
conventions, and chronological development, validation and holdout runs.
The [smoke configuration](configs/phase-4-smoke.json) and
[full configuration](configs/phase-4.json) enable assumed quote-only fills.

Each replay keeps official **strict** equity in `daily.jsonl` and exports
[three daily valuation series](docs/phase-4.md#daily-valuation-policies) in
`valuations.jsonl`. `indicative_midpoint` uses the midpoint on every valid
option. `conservative_extended` marks longs at bid and shorts at ask.
Both analytical series accept current verified zero bids with positive asks.
Neither guarantees a liquidation price. Strict capital checks can still
block trades when official equity is unavailable. The three series share
one trading history, one cash ledger and the same settlements.

**Regenerate all pre-correction historical results before comparing performance.**
The repository tests use synthetic inputs for valuation exports. Run licensed
experiments separately in an authorized environment with fresh external
output directories.

## Legacy V1 baseline

V1 tests 12 options strategies across put, call, combined and implied-volatility
categories on a 25-ticker S&P 500 basket over a 5-year window (2021–2026).

Extends [OptionsPricingEngine](https://github.com/ryaneefeng/OptionsPricingEngine)
(Black-Scholes pricing, Greeks, Newton-Raphson implied vol solver) with a data
pipeline, signal generation, a pluggable multi-strategy backtest engine, and
performance analysis.

### V1 quick start
```bash
pip install -r requirements.txt
cd src
python main.py
```
Pick a category (Put / Call / Combined / Implied Volatility), pick a strategy,
confirm, and it fetches live prices, runs the backtest, prints performance
metrics, and saves an equity curve + drawdown chart to `results/<category>/`.

## Project structure
```
OptionsStrategyBacktester/
├── configs/
├── data/                (local only)
├── docs/
├── notebooks/
│   ├── check_long_put.py
│   ├── check_worst_trade.py
├── results/
│   ├── put/
│   ├── call/
│   ├── combined/
│   └── iv/
├── src/
│   ├── engine/
│   ├── ivydb/
│   ├── pricing/
│   ├── replay/
│   ├── main.py
│   ├── core/
│   │   ├── data_pipeline.py
│   │   ├── pricing.py
│   │   ├── signals.py
│   │   ├── backtest.py
│   │   ├── metrics.py
│   │   └── plotting.py
│   └── strategies/
│       ├── put_strategies.py
│       ├── call_strategies.py
│       ├── combined_strategies.py
│       └── iv_strategies.py
├── tests/
│   ├── conftest.py
│   ├── test_backtest.py
│   ├── test_data_pipeline.py
│   ├── test_ivydb.py
│   ├── test_metrics.py
│   ├── test_pricing.py
│   ├── test_replay.py
│   ├── test_replay_runner.py
│   └── test_signals.py
├── requirements.txt
├── requirements-ivydb.txt
├── README.md
└── ANALYSIS.md
```

## The 12 legacy V1 strategies

| Category | Strategies |
|---|---|
| Put | Long Put, Cash-Secured Short Put, Bear Put Spread |
| Call | Long Call, Covered Call, Bull Call Spread |
| Combined | Long Straddle, Iron Condor, Collar |
| Implied Volatility | Short Straddle (vol spike), Long Strangle (vol compression), Calendar Spread |

## Legacy V1 results (ranked by Sharpe)

| Rank | Strategy | Trades | Total PnL | Sharpe | Max Drawdown |
|---|---|---|---|---|---|
| 1 | Long Straddle | 475 | +2301.35 | 1.72 | -54.02 |
| 2 | Collar | 616 | +1080.90 | 1.28 | -293.42 |
| 3 | Long Call | 90 | +194.32 | 1.07 | -43.57 |
| 4 | Covered Call | 616 | +614.22 | 0.43 | -782.65 |
| 5 | Bull Call Spread | 90 | +35.15 | 0.33 | -62.74 |
| 6 | Long Strangle | 128 | +51.53 | 0.17 | -126.39 |
| 7 | Short Straddle | 86 | -307.36 | -0.52 | -463.57 |
| 8 | Cash-Secured Short Put | 613 | -539.49 | -0.76 | -592.72 |
| 9 | Calendar Spread | 544 | -140.02 | -0.82 | -181.94 |
| 10 | Long Put | 86 | -116.65 | -0.93 | -112.86 |
| 11 | Bear Put Spread | 86 | -112.87 | -1.00 | -120.01 |
| 12 | Iron Condor | 86 | -116.81 | -1.03 | -138.37 |

**The headline finding isn't any single strategy's number, it's the pattern
across all 12: every pure long-options strategy was profitable, every pure
short-options strategy lost money.** Full explanation, case studies, and
equity curve charts in [ANALYSIS.md](ANALYSIS.md).

Top performer (Long Straddle) vs. bottom performer (Iron Condor):

<table>
<tr>
<td><img src="results/combined/Long_Straddle.png" alt="Long Straddle equity curve" width="420"></td>
<td><img src="results/combined/Iron_Condor.png" alt="Iron Condor equity curve" width="420"></td>
</tr>
</table>

## Legacy V1 methodology
- **Universe**: 25 liquid S&P 500 names across 10 sectors, 5 years of daily
  closes (2021-2026).
- **Vol proxy**: no free source of historical single-name options data exists,
  so a RiskMetrics-style EWMA volatility (λ=0.94) stands in for market-implied
  vol, compared against 30-day trailing realized volatility. This choice
  materially shapes the results, see ANALYSIS.md.
- **Trend signal**: 50/200-day moving average crossover (golden cross / death
  cross) for directional strategies.
- **Hold period**: 30 trading days per position, one open position per ticker
  at a time.
- **Costs**: $0.05 per option leg.

## Author

**Ryan Feng**
Cornell University | B.A. Mathematics | Class of 2029

- LinkedIn: [linkedin.com/in/ryanneefeng](https://linkedin.com/in/ryanneefeng)
- Email: ryanneefeng@gmail.com
- GitHub: [@ryanneefeng](https://github.com/ryanneefeng)

## License

This project is licensed under the MIT License - see the LICENSE file for details.
