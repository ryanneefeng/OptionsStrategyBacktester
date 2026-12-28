# Phase 5 · Performance analytics and simulation

The [Phase 4 output contract](phase-4.md#output-contract-for-phase-5)
is the only historical input. No historical findings are reported here.
All numerical examples below are **synthetic illustrations**. Keep licensed
inputs, replays and derived figures private until publication rights are clear.

## Architecture and boundaries

- `src/analytics/replay.py` reads Schema 4 JSON and JSONL. It recomputes the
  Phase 4 sorted JSON manifest digest, checks completion records, settings,
  strategies and exact XNYS session order, then checks strict equity,
  policy reconciliation, missing counts, opening capital, ledger balances
  and end-of-day inventories. An absent or misdated row stops analysis.
  An explicit null mark stays null. Monetary inputs reconcile as decimals
  before conversion to float64 for statistical work.
- `metrics.py` evaluates one whole policy at a time.
  `conservative_extended` is primary, `indicative_midpoint` measures sensitivity
  and `strict` shows official valuation availability. The first two permit a
  verified zero bid with positive ask. The midpoint changes even positive
  two-sided marks. These analytical marks do not alter fills, accounting,
  funding or strict capital checks and cannot guarantee liquidation prices.
- `simulation.py` provides underlying-price GBM and independent strategy
  return resampling. `runner.py` manages compatibility, configuration and
  private exports. `figures.py` uses Matplotlib without a display. NumPy
  handles path matrices and statistics. Pandas writes tabular path outcomes.
  The MATLAB functions consume these exports without recalibrating.
- Each stage starts with its own capital and cold signals. A request through
  validation includes separate development and validation folders. A request
  through holdout includes all three. Only development supplies simulation
  parameters, returns and estimation intervals. No pooling, compounded
  cross-stage returns, ranking or parameter selection is performed.
  Lock the design and cost assumptions before examining holdout.

### Library example

```python
from pathlib import Path
from src.analytics.replay import load_stage
from src.analytics.metrics import daily_returns, performance
from src.analytics.simulation import bootstrap

dev = load_stage(Path(replay_directory), "development")
book = dev.portfolios["long_straddle"]
policy = "conservative_extended"
dated = list(zip(dev.dates, book.equity(policy), strict=True))
report = performance(book, policy)
r = daily_returns(book.initial, book.equity(policy))
paths = bootstrap(r, book.initial, stage=dev.name, length=10, seed=42)
```

The CLI checks external locations. Library callers must use authorized
locations and supply the actual stage of any detached array. No software
check can authenticate an incorrectly labeled array or a forged export.

## Performance conventions

Let $E_0>0$ be pre-session equity, $E_t$ the chosen closing equity and
$T$ the number of scheduled sessions. Use $A=252$ sessions per year.
Coverage is observed closes divided by $T$. Return $r_t=E_t/E_{t-1}-1$
exists only for adjacent observed levels with strictly positive prior
equity. The first session uses $E_0$. A gap invalidates that return and the
return into the next observed close. Keep both rows. No carry, interpolation,
substitution or multi-session return enters the daily sample.

Use the $n$ eligible simple portfolio returns, arithmetic mean $m$,
sample standard deviation $s$ with denominator $n-1$ and downside
$D=\sqrt{\sum_t\min(r_t,0)^2/n}$. Both the benchmark rate and downside
target are zero. Idle cash earns no modeled interest. Annualization assumes
a stable daily process and ignores serial covariance. Raw USD changes are
never inputs to Sharpe or Sortino.

| Metric | Formula and units | Availability |
| --- | --- | --- |
| Cumulative PnL, total return | $E_T-E_0$ USD and $E_T/E_0-1$ | Both endpoints required, including the actual final session |
| CAGR | $(E_T/E_0)^{A/T}-1$ per year | Positive final equity, elapsed sessions include gaps |
| Volatility | $s\sqrt A$ per year | At least two returns |
| Sharpe, Sortino | $m\sqrt A/s$ and $m\sqrt A/D$ | At least two returns and positive respective denominator |
| Maximum drawdown | Maximum observed $1-E_t/\max(E_0,\ldots,E_t)$ | At least one observed close, peaks use only known levels |
| Drawdown duration | Longest consecutive run below a known peak in sessions | Ties recover, gaps interrupt, include an unrecovered run at cutoff |
| Calmar | CAGR divided by maximum drawdown | Defined CAGR and positive drawdown |
| VaR and expected shortfall | Empirical daily loss quantile and worst-tail mean, as fractions | At least one eligible return |
| Win rate | Strictly profitable baskets divided by all completed baskets | At least one, ties count in denominator |
| Profit factor | Sum of gains divided by magnitude of gross losses | Requires a loss |
| Average trade PnL | Arithmetic mean of completed basket cash flows, USD | At least one basket |
| Mean and maximum utilization | Mean and maximum of daily `capital_used / E0` and `margin / E0` | Every scheduled close, including idle and unmarked days |

Initial funding is a fixed utilization denominator. Capital includes funded
long basis plus gross short collateral. Collateral is the margin component
alone. Neither ratio is capped at one. Trade PnL is the sum of signed
`ledger.jsonl` cash changes from flat inventory through the next flat
inventory. Phase 4 permits one active basket. Opening and closing legs,
stock liquidations and expiries are cash flows within that basket. A
residual far leg keeps it open. Fees and slippage already affect the flows.
Exclude still-open trades from trade statistics while retaining their marks
in equity. Never add realized PnL or duplicate order fills.

For confidence $c$ (default 0.95), sort losses $L=-r$ in ascending order.
VaR is order statistic $\lceil cn\rceil$ (one-based empirical inverse CDF).
ES averages the largest $n(1-c)$ observations with fractional weight on
the boundary observation when needed. This handles ties without averaging
all observations equal to VaR. Losses have positive sign. An all-gain
sample can have negative VaR or ES. Terminal risk uses the same definition
on negative terminal USD PnL, without annualization.

### Reliability and missing values

Each metric stores `value`, `n` and `flags`. Undefined values serialize
as JSON null. Endpoint counts include initial equity. Drawdown and Calmar
counts refer to observed closes, excluding initial funding. Other counts
are eligible daily returns, completed baskets or utilization sessions.
Tail statistics also include `tail_n`, the number of observations with
positive ES weight. Daily standard deviation and downside at or below
$10^{-14}$ are treated as zero denominators. Flat portfolios retain zero
volatility. With constant negative returns Sortino can remain defined.

Flags highlight fewer than 30 returns or baskets, annual growth over less
than 252 sessions, tail mass under five observations, zero variance,
incomplete daily samples and undefined denominators. These thresholds are
review heuristics. They do not establish statistical significance.
Endpoint returns can be identified through internal gaps. Missing marks
can be informative, biasing available-return comparisons. The true
intragap maximum drawdown may be unobserved. The plotted high-water mark
survives a gap, but duration measures only consecutive observed
underwater sessions. Charts show drawdown below zero, tables give positive
loss magnitude. Review audit warnings even with full analytical coverage.

## Simulations

### Underlying physical GBM

For independent standard normal increments and a time step in years,

$$
S_{t+\Delta t}=S_t\exp\left[(\mu-\sigma^2/2)\Delta t+
\sigma\sqrt{\Delta t}Z_t\right].
$$

`physical_gbm(initial, mu, sigma, paths=10000, horizon=252, dt=1/252, seed=42)`
accepts annual price drift and annual volatility. Horizon counts steps.
The runner uses the last development underlying close and only adjacent
development log price differences $x$. With at least two eligible pairs,
$\sigma=\sqrt A\,s_x$ and $\mu=A\bar x+\sigma^2/2$. A missing last
close prevents projection. Annual drift can be particularly unstable.
The runner also reports terminal price sensitivity to multiplying fitted
volatility by 0.8 and 1.2 at fixed drift and seed.

`risk_neutral_gbm(initial, rate, yield_rate, sigma, ...)` separately takes
continuous annual pricing inputs with drift $r-q$. The runner uses only
the physical measure. Neither variant estimates option-strategy PnL.
There is no joint volatility surface model, synthetic repricing, jump
process or discrete distribution adjustment.

### Strategy moving-block bootstrap

For block length $b$, enumerate each overlapping window of $b$ consecutive
eligible daily returns. Never span a missing or invalid return. Draw windows
uniformly with replacement, retain their internal order, concatenate and
truncate the last block at horizon $H$. From original portfolio funding,

$$
V_j=E_0\prod_{i=1}^j(1+r_i^*),\qquad P=V_H-E_0.
$$

Missing blocks, unsupported strategies and observed nonpositive portfolio
equity prevent a baseline projection. No shorter block is silently substituted.
`returns_in_blocks` counts unique eligible session indices represented by
at least one candidate. Short runs can be wholly excluded and interior
returns can appear more frequently than edge returns. The method assumes
stationarity and representative development history. It preserves local
dependence only within blocks and can splice unrelated trade states.
Proportional compounding does not reproduce fixed-lot sizing, path-dependent
margin decisions or changing execution conditions. Zero-execution histories
can produce degenerate cash-only projections. Review all flags.

The baseline uses 10,000 paths, 252 sessions and 10-session blocks.
For each time step export the mean, median and linear empirical 5th, 25th,
75th and 95th percentiles. These are pointwise simulation bands, with no
simultaneous path coverage claim. Compute pathwise maximum drawdown including
initial capital, terminal PnL, sign counts and probabilities, terminal VaR
and ES. Treat absolute terminal PnL up to $10^{-14}E_0$ as zero for floating
point roundoff. Paths share a seed across models and scenarios for repeatability.
They cannot be combined into a joint portfolio distribution.

Sensitivity summaries vary block length (5 and 21) and horizon (63) one at
a time. Separate approximate 95% percentile confidence intervals estimate
the daily mean and annualized sample volatility using 2,000 block resamples
of length equal to the number of represented returns. Require at least
30 represented returns, two block lengths and two candidate blocks.
These intervals target the represented development sample process. Short,
sparse, constant or nonstationary histories can make them misleading.
They neither describe future path dispersion nor correct for multiple testing.

### Expected bootstrap drift

Let the $M$ eligible blocks have length $b$, with returns $r_{ij}$ for
block $i$ and position $j$. Write the horizon as $H=qb+s$ with
$0\le s<b$. Define $G_i(k)=\prod_{j=1}^k(1+r_{ij})$ and
$\bar G(k)=M^{-1}\sum_i G_i(k)$, with $G_i(0)=1$. The simulated terminal
level is a product of $q$ full gross factors and the prefix of a fresh
independent draw when $s>0$. Although candidates overlap in the source
series, their **sampled indices are independent** conditional on the library.
Expectation therefore factors exactly.

$$
\mathbb E[P\mid\text{blocks}]
= E_0\left[\bar G(b)^q\,\bar G(s)-1\right].
$$

To isolate the effect of weights, remove compounding for a diagnostic.
For each source return $r_t$, let $w_t(k)$ count eligible blocks whose
first $k$ positions contain it. The expected linearized PnL is

$$
\frac{E_0}{M}\sum_t\left[q\,w_t(b)+w_t(s)\right]r_t .
$$

With 61 complete returns and $b=10$, there are 52 possible starts.
Full-block weights rise from one at the first return to ten in the
interior and fall back to one at the end. The final two-session prefix
uses only the first two returns of each candidate. Missing valuations
can create additional boundaries. The uniform linear comparison uses
$E_0 H\bar r$ on all eligible returns. Neither diagnostic changes the draws.

**Original 61-session synthetic regression fixture, USD.** The tests
in `tests/test_analytics_runner.py` supply simultaneous triggers every
eight sessions, with seven completed baskets. This controlled fixture
differs from the public demo, which computes all triggers from prices.

| Quantity | Long straddle | Bear put spread |
| --- | ---: | ---: |
| Original realized development PnL | −57.00 | −28.00 |
| Uniform daily weights, linear, 252 sessions | −232.35 | −113.82 |
| Overlap weights, linear, 25 full blocks only | +155.66 | +136.69 |
| Overlap weights, linear, including last two sessions | +156.92 | +133.89 |
| Compounded expectation, full blocks only | +154.02 | +135.07 |
| Increment from the two-session prefix | +1.25 | −2.80 |
| Exact expected terminal PnL, 252 sessions | +155.26 | +132.27 |
| 10,000-path mean, seed 42 | +159.05 | +128.17 |
| Monte Carlo standard error | 5.44 | 3.19 |

The reversal occurs before compounding or truncation. For example, the
straddle lost USD 50 and 141 on sessions two and three. They appear
in just two and three full blocks, respectively. Other observations
also change weight. Compounding shifts the two 252-session linear
expectations by roughly −1.66 and −1.63 USD. The simulated means lie
within 1.3 Monte Carlo standard errors of their exact targets. Standard
error here is sample terminal PnL SD divided by the square root of the
path count. It estimates numerical sampling noise conditional on this
library, not uncertainty about future returns. Values are rounded separately.
No drift adjustment or recentering is applied.

Each baseline and sensitivity scenario exports `drift` with full block
count, prefix length, uniform and block-weighted linear PnL, compounded
full-block expectation and exact `expected_pnl`. `mean_pnl_mcse` is
null for one path. The tests enumerate every draw combination on a small
gapped sample, including horizons shorter than a block and exact multiples.

## Reproduction

Use Python 3.11+ from the repository root with an activated environment.
Keep data, reports and scratch space outside the source tree and other
version-controlled locations. The runner requires a new output directory
and rejects resolved roots inside one another or the project. It never
writes to the replay. Use only the documented synthetic procedure here.
Run historical commands separately on an authorized local system.

```powershell
python -m pip install -r requirements.txt -r requirements-ivydb.txt
python -m src.analytics --help
```

### Synthetic illustration

Run `python run.py` for the menu or use the following non-interactive
commands. All example destinations must be new. The demo requires neither
a historical dataset nor a MATLAB installation.

```powershell
$demo = Join-Path $HOME "OptionsResearch/public-demo"
python run.py --demo --output $demo
$report = Join-Path $demo "report"
Get-Content (Join-Path $report "complete.json")
```

`src/demo.py` generates a 502-session market on the 2023–2024 XNYS calendar
with fixed market seed 2024. The close is a 150-session sine wave about
100 with amplitude 9, Gaussian noise of SD 0.45 and alternating six-dollar
shocks every 60 sessions. Prices have two decimal places. Each tenth
session supplies an expiration. Both rights have strikes 60 to 140 in
steps of two. The generated quotes use Phase 3 European BSM with zero
rates and yield, volatility $0.24+0.04\cos(2\pi t/80)$, a 2.5-cent
half-spread, cent rounding and a positive spread floor. Occasional zero
bids for low-valued options exercise the analytical valuation extension.
These are invented inputs for the American expiry proxy. They do not
establish a realistic joint price and volatility process.

The external `market/` folder contains generated Parquet tables with the
columns consumed by Phase 4 and a manifest fingerprinting the generator
and files. The real historical feed, indicators, contract selection,
next-session execution, ledger, settlement, three valuations and analytics
all run on these inputs. The demo uses the baseline rules with its own
period and reserved PM code. The CLI seed controls Monte Carlo separately
from the generated market. The public path never imports the test suite.
The root launcher recognizes the reserved code on subsequent reports.

For a smaller demo use `--paths 500 --horizon 63 --no-figures`.
To reproduce the README commission comparison from the project root,
keep the original demo and create a separate cost variant. Only
`commission` and `slippage` may differ from the demo replay plan.
The comparison reads both experiments and checks their compatibility.

```powershell
$plan = Join-Path $demo "zero-cost-plan.json"
python -c "import json,sys,pathlib; p=pathlib.Path; c=json.loads(p('configs/phase-4.json').read_text()); c['commission']='0'; p(sys.argv[1]).write_text(json.dumps(c))" $plan
$other = Join-Path $HOME "OptionsResearch/no-commission"
python run.py --demo --replay-config $plan --output $other --no-figures
python run.py --analytics --replay (Join-Path $demo "replay") --cost-replay (Join-Path $other "replay") --output (Join-Path $HOME "OptionsResearch/comparison") --no-figures
```

The synthetic long straddle in the public demo recorded −328 USD
over 502 sessions. Its exact 252-session bootstrap expectation was
−167.06 USD and its sample mean was −172.43 USD with a Monte Carlo
standard error of 4.54 USD. The bear spread recorded −311 USD with
expected and simulated PnLs of −159.01 and −157.49 USD. Neither series
has the sign reversal in the short fixture.

### Synthetic basket counts

The default demo completed 82 baskets across 12 independently funded
accounts. Five more baskets remained open at the cutoff. The 502 sessions
include indicator warmup and days spent holding positions. One signal
can generate several option and stock ledger events, while many signal
days can occur during a single holding period.

The long call and bull call spread require a **golden cross**. The
50-session SMA minus the 200-session SMA must move from nonpositive
to positive. Remaining above zero does not retrigger entry. The first
complete pair on October 18, 2023 already had a positive difference.
Only sessions 201–502 have both today's and yesterday's pair. The
150-session synthetic price cycle generated two upward and two downward
crossings in those 302 comparisons.

- **April 19, 2024, session 326.** The difference moved from −0.04030
  to +0.07515 USD. The May 24 expiry was 35 calendar days away. Both
  orders filled on April 22. The long call bought strike 114. The
  spread bought 110 and sold 116. All calls expired worthless at a
  simulated close of 107.48. Net losses were USD 126 and 166 respectively.
- **November 21, 2024, session 476.** The difference moved from −0.21210
  to +0.05210 USD. The generator lists expiries every ten trading
  sessions. The available calendar tenors were 8, 22, 39 and 55 days.
  December 13 and December 30 straddled the inclusive 30 ± 7 day
  selection window. Both selectors logged `no eligible expiration within
  tolerance`. Neither submitted a second order. There was no execution
  rejection, capital breach or uncounted closing event for these trades.

The table reconciles the recorded active signal days for **each** named
account. Suppressed counts include both overlaps and signals on exit
days. A signal on the final close can leave an order without an execution
session. Open positions at cutoff remain in portfolio equity.

| Strategies sharing a trigger | Active days | Suppressed | No eligible expiry | Unfilled at cutoff | Filled baskets | Completed | Open |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Long call, bull call spread | 2 | 0 | 1 | 0 | 1 | 1 | 0 |
| Long put, bear put spread | 2 | 0 | 0 | 0 | 2 | 2 | 0 |
| Cash-secured short put, covered call, collar | 150 | 142 | 0 | 0 | 8 | 7 | 1 |
| Long straddle | 7 | 0 | 0 | 0 | 7 | 7 | 0 |
| Iron condor, short straddle | 168 | 154 | 0 | 0 | 14 | 13 | 1 |
| Long strangle | 86 | 78 | 0 | 0 | 8 | 8 | 0 |
| Calendar spread | 231 | 216 | 0 | 1 | 14 | 14 | 0 |

To reproduce the audit, compare `signal.active` in the replay's
`development/sessions.jsonl` with each strategy's `selection.jsonl`,
`orders.jsonl` and `ledger.jsonl`. Check completed baskets against
`report/development/trades.json` and open positions against
`report/development/audit.json`. No crossover, tenor or holding rules
were changed to increase the sample. More bootstrap paths cannot add
independent trades to the development history.

### Authorized historical commands

Start from completed corrected [Schema 4 runs](phase-4.md#authorized-local-runs).
Supply `REPLAY_ROOT` as the external parent in that guide and
`ANALYTICS_ROOT` as a separate private parent. Choose fresh names each
time. Issue each command only after the matching replay has been completed
and reviewed. The last evaluation is reserved for the frozen holdout.
The CLI reads only the stages through the requested boundary.

```powershell
$base = Join-Path $env:REPLAY_ROOT "baseline-calendar-v2"
$plan = @("--config", "configs/phase-5.json", "--replay", $base)
$report = Join-Path $env:ANALYTICS_ROOT "development-v1"
python -m src.analytics @plan --stage development --output $report
python -m src.analytics @plan --stage validation --output (Join-Path $env:ANALYTICS_ROOT "through-validation-v1")
python -m src.analytics @plan --stage holdout --output (Join-Path $env:ANALYTICS_ROOT "through-holdout-v1")
```

For a cost sensitivity, run Phase 4 separately in another fresh root using
the same snapshot, code, packages, calendar, strategies, funding and dates.
Change only `commission` or `slippage` or both. Both manifests must agree
on every other field. Matching session dates and underlying closes are
required. Compare corresponding rows of `metrics.json` and
`cost_variant.json`. Execution and trade counts may change.

```powershell
$cost = Join-Path $env:REPLAY_ROOT "predeclared-cost-variant"
python -m src.analytics @plan --stage development --cost-replay $cost --output (Join-Path $env:ANALYTICS_ROOT "cost-v1")
python -m src.analytics @plan --policy indicative_midpoint --stage development --paths 10000 --horizon 252 --seed 42 --length 10 --no-figures --output (Join-Path $env:ANALYTICS_ROOT "midpoint-v1")
```

The [JSON plan](../configs/phase-5.json) sets stage, policy, paths,
horizon, seed, length and figures. Corresponding CLI options override
these fields, including `--figures` and `--no-figures`. Set tail
`confidence`, `interval_reps`, `alternate_lengths`, `alternate_horizons`
and the illustration flag `synthetic` in JSON. Empty sensitivity lists
disable those alternatives. Path arrays remain available with figures off.
Use the same package versions, inputs and seed for numerical repeats.
NumPy's default generator starts afresh for each scenario. Different
platforms, graphics backends and fonts can affect rendering.

### MATLAB and Python figures

Run the following after setting `$report` to the **analytics report root**
as above. MATLAB needs only the report and the five files in `matlab/`.
The entry function checks the completion marker, matrix sizes, means,
linearly interpolated percentiles, terminal outcomes, probabilities,
VaR, ES and pathwise drawdown statistics. It skips unavailable models and
refuses to overwrite an existing `matlab_figures` directory.

```powershell
$env:PHASE5_REPORT = $report
matlab -batch "addpath('matlab'); plot_phase5(getenv('PHASE5_REPORT'))"
```

Alternatively, from MATLAB in the project root, for a fresh report with
only selected plots requested, use

```matlab
addpath('matlab')
plot_phase5(getenv('PHASE5_REPORT'), ["gbm","long_straddle"])
```

Python writes 300 dpi PNG and vector PDF pairs under each stage's
`figures/`. The 19 historical figures for a full stage cover combined
equity, 12 equity/drawdown panels, risk versus return, ratios, utilization
and three policy comparisons. In development both languages produce
two GBM plots and four plots per eligible strategy, up to 50 simulation
figures per language. MATLAB places them in `matlab_figures/`.
Each all-path plot includes every path. A repeating six-color palette
encodes only path index. The first six paths are traced again for clarity.
Only the dense layer is rasterized in PDFs. Separate mean and median
lines and pointwise bands aid comparison. Each portfolio adds terminal
PnL and maximum drawdown histograms. The displayed dates are calibration
or evaluation dates. Future simulation time uses session numbers.

## Output contract

All amounts are USD, all reported rates and drawdowns are decimal
fractions. UTF-8 JSON objects use null for missing numbers. A report without
its root completion marker is incomplete. Keep the entire tree private.

| Relative path | Contents |
| --- | --- |
| `methodology.json` | Analytics schema 1, resolved plan, source digest, package versions, original replay manifests, assumptions and limitations |
| `complete.json` | Stage to baseline experiment digest, written last by Python |
| `<stage>/audit.json` | Original stage completion record, including assumed fills, missing marks, warnings and strategy limitations |
| `<stage>/metrics.json` | Strategy to selected policy, initial funding, coverage, sample counts, limitations and metric objects |
| `<stage>/policies.json` | Policy to the same strategy table for all three series |
| `<stage>/daily.jsonl` | One row per strategy and session, ISO day, all equities, selected return and drawdown, USD capital and margin |
| `<stage>/trades.json` | Strategy to completed baskets with opened and closed dates and net PnL |
| `<stage>/cost_variant.json` | Optional matched alternative audit and selected-policy metrics |
| `development/simulation/summary.json` | Calibration dates, config, GBM inputs and stress results, portfolio baselines, scenario summaries, estimator intervals and unavailable reasons |
| `development/simulation/<key>_levels.f64` | Baseline matrix for `gbm` or strategy name, little-endian IEEE float64, no header, one contiguous path per row |
| `development/simulation/<key>_trajectory.json` | Time-ordered arrays `mean`, `median`, `p05`, `p25`, `p75`, `p95` including step zero |
| `development/simulation/<strategy>_paths.csv` | One row per baseline path in matrix order with `terminal_pnl,max_drawdown` |

Read a matrix with `np.fromfile(file, dtype="<f8").reshape(paths, horizon+1)`.
MATLAB reads the same bytes column-wise into a time-by-path matrix.
The default 13 matrices use about 251 MiB before figures and tables.
Memory scales with paths times horizon. Report generation processes
strategies sequentially. Full licensed replay runtime and memory use
have not been measured.

## Validation and limitations

Run the offline suite in a fresh temporary directory. Pytest clears
its base directory, so never reuse an existing location.

```powershell
$scratch = Join-Path ([System.IO.Path]::GetTempPath()) ("options-pytest-" + [guid]::NewGuid().ToString("N"))
python -m pytest -q -rs tests --basetemp "$scratch"
```

**391 passed, 1 licensed test intentionally skipped.** The new tests
cover independent numerical expectations, gaps, zero variance, negative
returns, ledger grouping, stage and policy isolation, cost compatibility,
binary exchange, deterministic repeats and full synthetic figure export.
MATLAB R2026a Update 5 ran on the full synthetic export. It verified
the means of the 13 path matrices and reconciled terminal PnL and
maximum drawdown for all 12 strategy matrices. The Python run produced
69 PNG/PDF pairs. MATLAB produced 50 simulation pairs. Two full public
demos, one in a separate source tree, produced 184 byte-identical Python
report files on Windows with Python 3.14.5, NumPy 2.5.5, pandas 3.1.2,
Matplotlib 3.11.2, DuckDB 2.0.1 and exchange-calendars 4.13.4.

**Synthetic benchmarks only**

- From USD 100, closes of 110, 88, 96.80 and 96.80 give −3.2% total
  return, USD −3.20 PnL, 20% maximum drawdown and three underwater
  sessions. Mean daily return is zero even though wealth fell.
- For $S_0=100$, $\mu=0.06$, $\sigma=0.20$, 12 monthly steps, seed 42
  and 10,000 paths, terminal sample mean, variance and median were
  105.9218, 462.4805 and 103.5263. For elapsed years $u$, the corresponding
  population values $S_0 e^{\mu u}$, $S_0^2 e^{2\mu u}(e^{\sigma^2u}-1)$
  and $S_0 e^{(\mu-\sigma^2/2)u}$ give 106.1837, 460.1402 and 104.0811.
- The original invented 61-session fixture exercised all 12 portfolios. Its long
  straddle completed seven baskets, earning USD −57. Strict equity covered
  60 sessions with 59 eligible returns. Extended equity covered all 61.
  With the default bootstrap, 6,098 paths finished positive, 3,902 negative
  and zero exactly flat. Mean terminal PnL was USD 159.05, 95% loss VaR
  USD 714.57 and ES USD 933.21. The short fixture, repeated signals and
  block weighting make these software checks unsuitable as forecasts.

The original limitations remain binding. Covered calls and collars use
a stock close proxy without dividends or realistic stock execution costs.
Early American exercise and assignment are absent. PM intrinsic cash
settlement substitutes for physical delivery. Missing reference closes
can leave unresolved exposures. Gross collateral has no offsets or
broker liquidation rules and cannot bound naked-call losses. Inspect
margin breaches, unconfirmed size, remaining calendar legs, open boundary
positions and no-execution flags. Preserve V1 separately. No historical
performance comparison or publication permission follows from these tests.
