# Options Strategy Backtester

How much of an option strategy's measured return comes from its exposure, and how much depends on the prices, costs and capital rules used to simulate it?

V2 studies that question with 12 independently funded portfolios on one SPY option chain. It separates signal formation, contract selection, next-session execution, valuation and settlement. Three ways of marking the same portfolio show how quote availability affects measured risk. Two simulation models address different questions about underlying prices and portfolio returns.

**The public demo uses invented data.** Its figures and estimates illustrate the research method. No historical V2 performance or licensed market data are published here.

## Quick start

Use Python 3.11 or newer. The demo needs no credentials, data downloads, MATLAB or paid APIs. From a terminal, clone the project and create a virtual environment.

```bash
git clone https://github.com/ryanneefeng/OptionsStrategyBacktester.git
cd OptionsStrategyBacktester
python -m venv .venv
```

Activate with `.\.venv\Scripts\Activate.ps1` in Windows PowerShell or `source .venv/bin/activate` on macOS and Linux. Use `python3` to create the environment if needed.

```bash
python -m pip install -r requirements.txt -r requirements-ivydb.txt
python run.py --demo
```

The demo generates a market, runs all 12 strategies, calculates risk and returns, and simulates 10,000 paths per model. Follow the printed path to **`report/development/figures/`**. The default destination is a new timestamped folder under `~/OptionsResearch/`. The 13 path matrices alone occupy about 251 MiB. For a smaller first run use `python run.py --demo --paths 500 --horizon 63`.

Run **`python run.py`** for the interactive menu. Choose option 6 to inspect the experiment and adjust session settings. Use `python run.py --help` for all flags.

| Command | Inputs and outputs |
| --- | --- |
| `--demo` | Creates `market/`, `replay/` and `report/` under a fresh destination |
| `--backtest` | Replays one authorized stage from `--dataset` into the specified replay root |
| `--analytics` | Reads a completed `--replay` and writes metrics, development simulations and optional figures |
| `--simulate` | Generates the same reproducible report with plotting off by default |
| `--visualize` | Regenerates the report and figures from a replay with the requested settings |
| `--settings` | Prints replay and analytics configuration |
| `--all` | Replays one authorized stage, then evaluates through that stage under `reports/<stage>/` |

Select `--config` for [analytics](configs/phase-5.json), `--replay-config` for [historical replay](configs/phase-4.json), and `--output` for an external destination. Reports never overwrite earlier runs. The [reproduction guide](docs/phase-5.md#reproduction) covers cost variants, MATLAB and the advanced module CLIs.

## Experiment design

V1 used adjusted closes for 25 Yahoo Finance tickers, synthetic strikes and modeled premiums with per-share PnL. Its [archived results](docs/legacy-v1.md), [analysis](ANALYSIS.md) and original code remain available. V2 uses unadjusted closes, individually identified contracts, explicit quote sides and a USD portfolio ledger. The different universes and funding conventions preclude a direct performance comparison.

### Strategies

Targets below are percentages of the signal close. Each option leg represents one contract per lot. Near and far target approximately 30 and 60 calendar days to expiration. Exposures describe the intended structure and vary with price and time.

| Strategy | Position | Principal exposure |
| --- | --- | --- |
| Long put | Buy 95 put | Downside moves, long volatility |
| Cash-secured short put | Sell 95 put, reserve strike cash | Premium income with downside exposure |
| Bear put spread | Buy 98 put, sell 92 put | Bounded bearish exposure |
| Long call | Buy 105 call | Upside moves, long volatility |
| Covered call | Hold 100 shares, sell 105 call | Stock downside and capped upside |
| Bull call spread | Buy 102 call, sell 108 call | Bounded bullish exposure |
| Long straddle | Buy 100 call and put | Large moves in either direction |
| Iron condor | Sell 95 put and 105 call, buy 90 put and 110 call | Range exposure with protective wings |
| Collar | Hold 100 shares, buy 95 put, sell 105 call | Stock exposure with a floor and cap |
| Short straddle | Sell 100 call and put | Short volatility and unbounded upside loss |
| Long strangle | Buy 95 put and 105 call | Large moves beyond the strikes |
| Calendar spread | Sell near 100 call, buy far call at the same strike | Relative time decay and volatility term structure |

### From signal to portfolio return

1. **Selection.** Trailing moving averages, historical volatility and a periodic schedule generate signals. The volatility rules use past returns. The selector requires a complete eligible basket and resolves strikes, tenor and ties on the signal date. Legal expiration and the final trading session can differ.
2. **Execution.** The next close provides one atomic execution attempt. Buys pay ask plus slippage and sells receive bid less slippage. The baseline charges USD 5 per option contract per executed purchase or sale, with zero additional slippage. It explicitly assumes size when displayed quantities are unavailable.
3. **Funding.** Each account starts with USD 150,000 and trades one lot at a time. Funded long basis plus gross strike collateral on every short leg determines capital used. There are no spread offsets. Utilization divides by initial funding. Cash earns no modeled interest.
4. **Valuation.** Equity equals cash plus signed position marks. Strict bid/ask valuation alone governs trading. The primary `conservative_extended` series additionally accepts a current zero bid with positive ask. `indicative_midpoint` uses eligible midpoints for sensitivity. One cash ledger and the same fills underlie all three.
5. **Measurement.** A completed trade spans flat inventory to the next flat inventory, including settlements. Daily returns require adjacent observed valuations and positive prior equity. A null invalidates both adjacent returns. Coverage and per-statistic sample counts accompany estimates. Gaps can conceal deeper drawdowns.
6. **Evaluation.** Development, validation and holdout start separately with fresh cash and cold indicators. Only development calibrates simulation. Freeze assumptions before holdout. A manifest checks the code, environment, settings and input snapshot across stages.

For daily portfolio returns $r_t=E_t/E_{t-1}-1$, annualized volatility is $\sqrt{252}\,s_r$ and Sharpe is $\sqrt{252}\,\bar r/s_r$. Sortino replaces sample standard deviation with the root mean square of $\min(r_t,0)$ over **all** eligible days. The benchmark and target are zero. See [metric conventions](docs/phase-5.md#performance-conventions) for CAGR, Calmar, duration and undefined values.

## Selected results from the synthetic demo

The generated chain spans 502 XNYS sessions. A recurring price cycle, noise and intermittent shocks exercise the actual V2 signal rules. The dates identify a calendar only. Every quote and underlying level is invented. All results below use the default demo, extended valuation, one lot and 10,000 simulated paths with seed 42.

![Synthetic portfolio equity for twelve separately funded strategies. The short straddle rises above the other portfolios while the long strangle declines.](docs/synthetic/equity.png)

The table shows a cross-section of structures. Dollar PnL includes marked open positions. Basket counts include only completed trades. Drawdowns are positive loss magnitudes.

| Strategy | Baskets | PnL (USD) | Return | Annual volatility | Sharpe | Max drawdown | Mean capital used |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Long put | 2 | −232 | −0.155% | 0.037% | −2.08 | 0.155% | 0.006% |
| Bear put spread | 2 | −311 | −0.207% | 0.059% | −1.77 | 0.207% | 0.422% |
| Long call | 1 | −126 | −0.084% | 0.059% | −0.71 | 0.097% | 0.004% |
| Bull call spread | 1 | −166 | −0.111% | 0.095% | −0.59 | 0.119% | 0.377% |
| Covered call | 7 | 451 | 0.301% | 0.799% | 0.19 | 0.754% | 4.243% |
| Long straddle | 7 | −328 | −0.219% | 0.373% | −0.29 | 0.819% | 0.100% |
| Iron condor | 13 | −58 | −0.039% | 0.260% | −0.07 | 0.401% | 8.086% |
| Short straddle | 13 | 1,736 | 1.157% | 0.446% | 1.30 | 0.541% | 8.065% |

**Why only one long call and one bull call spread?** After the moving averages warmed up, the 50-session average crossed above the 200-session average just twice. Both strategies traded the April signal. The November signal had no listed expiration within 23–37 calendar days. The [basket-count audit](docs/phase-5.md#synthetic-basket-counts) traces each step. With only one or two completed trades, the directional strategies' annualized ratios offer little evidence about repeatability.

The two straddles entered on different signals, so their PnLs need not offset. Fixed contract sizing leaves much of the portfolio idle and reduces the scale of account returns. A covered call carried more portfolio volatility than the short straddle in this particular price sequence.

![Synthetic annualized portfolio volatility against CAGR. The covered call is farthest right.](docs/synthetic/risk_return.png)

**Costs and missing quotes matter.** Replaying the same generated market with commission reduced from USD 5 to zero changed iron condor PnL from −58 to +222 USD. Both runs recorded 108 ledger events, including settlements, and ended with open inventory. The [cost experiment](docs/phase-5.md#synthetic-illustration) uses separate replays. Strict iron condor equity was available on 497 of 502 closes. Both analytical policies covered all 502. Annualized volatility was 0.260% under extended marks and 0.252% at midpoint.

![Missing session counts by strategy and policy. Strict valuation loses up to five closes and both alternatives have zero missing closes.](docs/synthetic/policies_coverage.png)

## Stochastic modeling

### Underlying price

Physical geometric Brownian motion uses adjacent log price changes to estimate annual drift and volatility. Each independent normal shock $Z$ advances the price exactly under constant parameters.

$$
S_{t+\Delta t}=S_t\exp\left[(\mu-\tfrac12\sigma^2)\Delta t+\sigma\sqrt{\Delta t}\,Z\right]
$$

The synthetic calibration gives annual drift 5.57% and volatility 20.38%. The chart shows underlying prices only. Risk-neutral pricing paths have a separate interface. Neither simulation reprices an options portfolio.

![All 10,000 synthetic GBM price paths with the first six highlighted by index.](docs/synthetic/gbm_all_paths.png)

### Strategy equity

The moving-block bootstrap samples overlapping 10-session windows of adjacent portfolio returns without crossing gaps. It draws windows independently with replacement, truncates the final draw to the 252-session horizon and compounds from initial funding. The shaded regions are pointwise 5th–95th and 25th–75th percentiles. Estimator confidence intervals are exported separately.

![Long straddle simulated equity with initial funding, median, mean and pointwise percentile bands.](docs/synthetic/long_straddle_bands.png)

The synthetic long straddle finished positive on 3,405 paths and negative on 6,595, with no flat outcomes. Mean terminal PnL was **−172.43 USD**. The empirical 95% loss VaR was **904.23 USD**. Expected shortfall averaged the worst 5% of losses at **1,081.31 USD**.

![Synthetic long straddle terminal PnL histogram with zero marked and sign probabilities.](docs/synthetic/long_straddle_terminal.png)

For each path, maximum drawdown measures the greatest decline from a prior peak including initial funding. The mean was 0.393% and the 95th percentile was 0.719%. A path can recover before the horizon, so terminal PnL alone misses some losses experienced along the way.

![Synthetic long straddle distribution of pathwise maximum drawdown.](docs/synthetic/long_straddle_drawdown.png)

**Why can a losing sample produce a positive bootstrap mean?** Interior observations belong to more overlapping blocks than endpoints. In a separate 61-session regression fixture this weighting reversed the sign for two strategies even before compounding. The [exact expectation and numerical audit](docs/phase-5.md#expected-bootstrap-drift) explain why extrapolating that sample to 252 sessions is particularly fragile. The bootstrap uses the original returns without centering.

## Authorized historical research

The historical adapter expects a locally authorized OptionMetrics IvyDB US export from WRDS, processed for SPY (SECID 109820). Follow the [data guide](docs/phase-1.md) and verify the snapshot. Keep raw files, processed files, credentials and every derived output outside the checkout. Supply an external folder containing `manifest.json`, `underlying.parquet`, `options/YYYY.parquet` for each year, and `curves.parquet` for optional rate diagnostics.

On an authorized machine, replace the example paths and the PM code with locally verified values. Use the same experiment root for later stages. Each invocation processes only one new replay stage.

```bash
python run.py --all --dataset "/private/processed" --pm-code "VERIFIED_CODE" --stage development --output "/private/experiment"
python run.py --analytics --replay "/private/experiment/replay" --stage development --policy strict --output "/private/strict-report"
```

Review execution assumptions, rejected orders, coverage and cutoff inventory before proceeding to validation. Reserve holdout for the final frozen design. Earlier replays require the corrected expiration calendar and Schema 4. Experienced users can still run `python -m src.replay` and `python -m src.analytics`.

## Verification and project guide

```bash
python -m pytest -q -rs
```

**391 tests passed and one licensed integration check was intentionally skipped.** The offline suite exercises the original baseline, historical adapters with generated inputs, trade accounting, GBM moments, exact block expectations, stage isolation, CLI errors and report reconciliation. Two full demo runs yielded identical Python reports. MATLAB independently checked the path summaries. See [validation results](docs/phase-5.md#validation-and-limitations) for the tested environment.

| Component | Code | Guide |
| --- | --- | --- |
| Input validation and processing | [src/ivydb](src/ivydb/) | [Phase 1](docs/phase-1.md) |
| Orders, cash, positions and settlement | [src/engine](src/engine/) | [Phase 2](docs/phase-2.md) |
| Vanilla pricing and volatility diagnostics | [src/pricing](src/pricing/) | [Phase 3](docs/phase-3.md) |
| Strategy selection and replay | [src/replay](src/replay/) | [Phase 4](docs/phase-4.md) |
| Demo, statistics, simulation and plots | [run.py](run.py), [market generator](src/demo.py), [analytics](src/analytics/), [optional MATLAB](matlab/) | [Phase 5](docs/phase-5.md) |

## Limitations and future research

- American early exercise and assignment, physical delivery, pin risk and intraday paths are absent. The replay uses a PM close cash-settlement proxy. Covered calls and collars omit dividends and use closing stock prices without stock execution costs.
- Displayed quotes cannot guarantee executable size. Gross collateral omits offsets, broker liquidation rules and margin calls. Naked calls can lose more than posted collateral. Idle capital earns no interest.
- Missing marks can be informative. The bootstrap assumes a representative stationary history and preserves dependence only inside each block. It cannot create unseen regimes or rerun contract sizing and margin decisions. Repeating simulations does not create additional historical evidence.
- Constant-parameter GBM excludes jumps, volatility clustering and a joint implied-volatility surface. The synthetic quote generator is a controlled test fixture. Its trading outcomes provide no evidence of real-world profitability.

Future research could evaluate volatility forecasts and conditional strategy selection out of sample, measure Greeks and hedging costs, and investigate delta hedging and gamma capture. These remain outside Phase 5.

## Author and license

[Ryan Feng](https://github.com/ryanneefeng) · Cornell University · B.A. Mathematics, Class of 2029 · [LinkedIn](https://linkedin.com/in/ryanneefeng) · [Email](mailto:ryanneefeng@gmail.com)

The [MIT license](LICENSE) covers the code. Market data remain subject to their providers' terms.
