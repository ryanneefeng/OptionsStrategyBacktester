# Phase 4 · Historical strategy migration

**All historical results generated before the expiration-calendar correction
are invalid for comparative performance analysis.** Requiring a session on
the legal expiration date excluded valid Saturday listings. This could leave
no eligible tenor, change which contract won, or produce zero transactions.
Regenerate in fresh directories with the corrected engine before comparing
any strategies or stages. Keep old runs separate. Schema 2 introduced
explicit date conventions. Schema 3 added valuation diagnostics. Schema 4
adds [daily valuation policies](#daily-valuation-policies). Each change
alters the experiment digest. Use a fresh output root for schema 4.

## Audit at 2ae077b

The starting suite passed 228 tests with one licensed test skipped. V1 remains
in `src/strategies` and `src/core`. Its results concern 25 Yahoo names and
adjusted closes. V2 targets one SPY chain and uses the contemporaneous
unadjusted close. No V2 historical results are reported.

The table gives V1 default rules and the corresponding V2 intentions. Numbers
are percentages of the signal close. Each signed option leg is one unit,
scaled together by the positive integer lot count. Stock requires 100 shares
per standard option. L means cash for long premiums, S means gross collateral
on **each** short strike and F means fully funded shares. V1 had no funded
portfolio or margin check. These capital requirements apply to V2.

| V2 name | Entry | Legs | Capital |
| --- | --- | --- | --- |
| long_put | death cross | +P95 | L |
| cash_secured_short_put | above | −P95 | S |
| bear_put_spread | death cross | +P98 −P92 | L + S |
| long_call | golden cross | +C105 | L |
| covered_call | above | stock −C105 | F + S |
| bull_call_spread | golden cross | +C102 −C108 | L + S |
| long_straddle | every 63 rows starting at zero | +C100 +P100 | L |
| iron_condor | high | −C105 +C110 −P95 +P90 | L + 2S |
| collar | above | stock +P95 −C105 | F + L + S |
| short_straddle | high | −C100 −P100 | 2S |
| long_strangle | low | +C105 +P95 | L |
| calendar_spread | drop | −C100 near +C100 far | L + S |

Death and golden crosses require the 50-close SMA to cross strictly below or
above the 200-close SMA from the opposite side or equality. Above means
close strictly above SMA200. All entries require positive EWMA volatility.
High means EWMA > 1.3 × trailing 30-return sample SD, low means EWMA/SD < 0.8
with positive SD, and drop means EWMA below 90% of its 90-observation mean.
EWMA uses decay 0.94 and squared log returns. Annualization uses 252.
The original IV category uses historical volatility, without a vendor IV signal.

V1 priced at the signal close using synthetic strikes, EWMA, a 5% rate and
European BSM without dividends. It booked intrinsic and stock price changes
30 rows later, using 30/365 years at entry. The calendar sold the far
60-day call at a modeled remaining 30/365 years on the near exit date.
V1 deducted 0.05 per option leg once in per-share arithmetic. It suppressed
overlap through the exit row except for the periodic schedule. It checked
future exit availability before admitting trades. The migration removes
this look-ahead and separates order, execution, mark and settlement dates.

## Architecture and chronology

1. `src/replay/feed.py` uses the [Phase 1](phase-1.md) processed schema,
   XNYS session calendar and the [Phase 3](phase-3.md) standard listing
   adapter. Each expected session gets a row even for a missing chain or
   missing underlying. An absent yearly file stops the run. No later close
   repairs an earlier gap.
2. `strategies.py` maps each name to an immutable trigger and leg targets.
   It computes trailing averages, Phase 3 rolling volatility and EWMA over
   that period's dated closes. Missing closes reset volatility history and
   interrupt full-window means. Each strategy receives just today's signal,
   session, post-event statement and scheduled dates. Future quotes, next
   prices and realized volatility are unavailable to the selection rules.
3. `selection.py` resolves the entire intention against that session.
   `experiment.py` tracks occupancy and submits orders. A position starts
   only on an actual fill. One basket per strategy can be open. Fresh entry
   signals while holding, including on the exit close, are logged and
   suppressed. A rejected opening needs another eligible signal. Independent
   portfolios do not share cash or compete for quote size.
4. `src/engine/simulation.Replay` exposes the [Phase 2](phase-2.md) loop
   one observation at a time. `Engine.run` uses the same implementation.
   Each strategy has its own pending orders, ledger and margin state.
   At each new close, try pending instructions once, process expiries, mark
   holdings and only then form the next instructions. Once `advance` returns,
   `src/replay/valuation.py` reads the session and official statement for
   analysis. The engine reconciles quantities and cash at the end of every period.
5. `runner.py` writes structured records, summarizes warnings and enforces
   independent chronological periods. No strategy computes returns or
   searches parameters.

### Baseline choices

These are fixed modeling decisions, chosen without a historical run.
See [the full configuration](../configs/phase-4.json). An omitted `strategies`
runs all names in the table. For a subset add e.g.
`"strategies": ["long_call", "calendar_spread"]`.

- Each portfolio starts with USD 150,000, one lot, zero extra cash reserve,
  and no additional capital cap. `lots` scales all legs and any shares.
  Orders face projected cash, equity and collateral checks. `cash_reserve`
  protects additional cash and `max_capital` caps long cost plus collateral.
  `short_fraction` defaults to 1 on gross strike × multiplier × short count.
  Cash-secured puts require at least 1. No offsets for spreads, covered stock
  or calendars. Capital usage can be high even for defined-risk structures.
  This simplified rule cannot bound naked call losses. No interest, taxes,
  stock borrowing, short stock, broker margin calls or forced liquidation.
  Subsequent breaches are flagged.
- Signal-day targets are `near_days=30` and `far_days=60` **calendar days
  to contractual expiration**. Require the next scheduled execution to
  precede the PM reference close. The adapter requires standard size 100,
  `ss_flag="0"`, American exercise and the operator-verified PM code.
  Adjusted deliverables and AM settlements remain unsupported.
- Search expirations within `tolerance_days=7` by smallest absolute error,
  earlier date first. Calendars minimize summed error with near strictly
  before far in both expiration and reference dates, then prefer earlier
  near and far dates. Use the first complete
  basket. Each leg must be within `strike_tolerance=0.02` times spot of
  its target. Use normalized `strike` in USD/share without rescaling.
  Straddles and calendars require an identical strike, nearest spot.
  Preserve OTM direction and strict inner/outer ordering. Minimize summed
  absolute strike errors on each side, then smaller strikes in leg order,
  then lowest option ID for identical eligible terms. Zero tolerances
  require exact matches. No missing contract is created.
- Require current positive uncrossed two-sided quotes, including locked
  quotes. `min_bid` and optional `max_spread` are USD/share, checked at
  selection and execution. Actual displayed quantity is checked on the
  transaction side. Phase 1 lacks those quantities. Library defaults are
  strict. Both example files explicitly enable `assume_unknown_size`,
  marking affected fills as assumed. Set it to false to reject unknown
  sizes. Volume and open interest provide no execution guarantee.
- Option buys pay next ask plus `slippage`, sells receive next bid less
  `slippage`, in USD/share. Default slippage is zero. Commission defaults
  to USD 5 per option contract on every executed purchase or sale, translating
  V1's arithmetic of 0.05 per share to standard contracts. There is no fee
  for expiry. Bid/ask marks retain the engine's original rules even when
  optional entry filters fail. Missing marks make daily equity and unrealized
  PnL null. Realized PnL is already in cash. Equity is cash plus signed marks
  and must equal initial cash plus realized and unrealized PnL.
- Both examples enable `stock_close_proxy` for covered calls and collars.
  A separate funded share lot (ledger key 0, unit multiplier) buys 100 shares
  per lot at the execution session's underlying close in the same atomic
  order. Mark at each close and sell at the exit close. Share fills carry
  assumed size, with no stock spread, fees, slippage or dividends. Missing
  stock prices prevent a paired execution or make a held mark unknown.
  This is a price-only proxy. Disabling it marks both strategies unsupported
  and prevents opening uncovered substitutes. No other strategy buys stock.

### Valuation audit

Selection and execution previously shared `Quote.problem` with portfolio
marking. A zero bid, a negative bid and a crossed market all produced
`nonpositive or crossed quote`. Even a short marked on the ask lost its
mark if the bid was zero. One missing leg makes the whole portfolio's
equity and unrealized PnL unknown. This mechanism affects both longs and
shorts. The old message alone cannot establish which cause predominated.

The engine now classifies the current observation once per check.
Execution and portfolio marking apply separate rules to that classification.
**Official valuation and execution thresholds are unchanged.** Current positive locked
quotes qualify for the base price check. Orders still require all existing
execution checks. A strict mark needs no displayed size and uses the current
bid for a long or ask for a short. A missing strict mark still blocks new
exposure during the projected portfolio check in `Engine._attempt`.

| Observation | Execution price check | Strict portfolio mark |
| --- | --- | --- |
| Current positive bid at or below ask | Pass | Long bid, short ask |
| Literal zero bid with positive ask | Reject | Unknown |
| Missing bid, negative bid, missing ask, both missing or nonpositive ask | Reject | Unknown, distinct reason |
| Positive bid above positive ask | Reject | Unknown, crossed quote |
| Stale, past trading cutoff, filtered row or absent contract | Reject | Unknown, distinct reason |

An unresolved settlement or assignment takes priority over a quote issue.
For a retained quote, check timing first, then missing sides, negative bid,
nonpositive ask, zero bid and crossing in that order. A null bid is never
converted to zero. A nonfinite side is filtered before building a quote.
`missing contract observation` means the current replay slice supplied
neither a quote nor an exclusion for that ID. It says nothing about records
outside that slice. No prior mark, theoretical price or future price repairs
a gap. Cash, realized PnL and collateral remain reportable.

#### Reading the audit

- `sessions.jsonl` counts exclusions across the feed, including unheld
  contracts. `daily.jsonl` gives `mark_issues` by held ID, with key 0 for
  stock. Join to that day's positions for signed quantities and terms.
- Each strategy in `complete.json` retains `missing_equity` as a count of
  days. Its `valuation_audit.missing_marks_by_side` counts one missing mark
  per ID per day under `long`, `short` or `stock`, regardless of lot count.
  Two missing legs on one day count twice here and once in `missing_equity`.
- `zero_bid_only_days` counts days when **every** missing mark had a zero
  bid and positive ask. `short_zero_bid_only_days` is the subset where all
  affected legs were short. A simultaneous absent contract, missing stock
  price or blocked settlement rules out both counts. Under the verified
  source convention, the drop in missing days for either analytical
  policy should equal `zero_bid_only_days`.

### Daily valuation policies

One replay produces three dated equity series on the same post-settlement
holdings. The option marks below are per underlying unit. A valid positive
market has a current, finite bid B and ask A with 0 < B ≤ A.

| Policy ID | Positive market | Verified B = 0, A > 0 |
| --- | --- | --- |
| `strict` (official) | Long B, short A | Unknown for both |
| `indicative_midpoint` | (B + A) / 2 for both | A / 2 for both |
| `conservative_extended` | Long B, short A | Long 0, short A |

The midpoint applies to **every eligible option**, even on days with
complete strict equity. For one short with multiplier 100, bid USD 0 and
ask USD 0.10, strict equity is unknown. The midpoint liability is USD 5
and the extended liability is USD 10. For a long the corresponding asset
values are USD 5 and USD 0. The observed zero is essential. These analytical
prices carry no guarantee of liquidation, available size or transaction cost.
Midpoints can overstate sale proceeds or understate buyback costs. Even a
bid or ask mark can differ from a fill after fees, slippage and size limits.

The source must encode a genuine zero bid as numeric zero. Phase 1 derives
its zero-bid flag from that same value. Replay checks the original current
bid and positive ask, observation date, trading cutoff, contract identity
and the strict reason for the missing mark. Only the zero-bid classification
qualifies for the extension. The source convention must be verified before
using the series with another feed. No bid is inferred from a null,
sentinel, missing row or absent trade. The Phase 1 execution flag and
stored execution-eligible midpoint remain unchanged.

All policies use the same funded stock close, cash and realized PnL. A
stale, crossed, invalid or absent quote, missing stock price, unresolved
settlement or early notice leaves the affected mark unknown. If any leg
is unknown under a policy, retain its reason and the other valid marks,
and set that policy's equity and unrealized PnL to null. Never reuse a
previous mark or pick whichever policy has a price. Settled legs have
already left the portfolio. Their proceeds enter through cash exactly once.

For each complete policy, sum mark × signed quantity × multiplier over
holdings. Add this signed value to cash for equity. Subtract signed open
basis from the value for unrealized PnL. Equity reconciles to initial
cash plus common realized PnL plus policy-specific unrealized PnL.
All three start from the same pre-trade balance in `initial.json`.

**Strict capital controls remain binding.** Missing official marks can
still prevent an opening even when both analytical series are complete.
The engine alone determines orders, sizing, fills, margin, available cash
and settlement. The analytical series measure the same trades and cannot
show which trades a less restrictive funding policy would have allowed.
The existing engine performance method continues to use strict equity.

### Historical expiration calendar

The [OCC By-Laws, Article I, Expiration Date](https://www.theocc.com/getcontentasset/3309eceb-56cf-48fc-b3b3-498669a24572/dfc3d011-8f63-43f6-9ed8-4b444333a1d0/occ_bylaws.pdf#page=25)
and [SEC Release 34-69772](https://www.sec.gov/files/rules/sro/occ/2013/34-69772.pdf)
describe the transition from Saturday to Friday for standard monthly
options, including exceptions for outstanding series. The replay distinguishes
three dates for its supported physical SPY PM contracts.

| Field | Use |
| --- | --- |
| `expiry` | Original Phase 1 `exdate`. Preserve the option ID, contract grouping and raw calendar DTE for the feed filter, tenor ranking and tolerance. |
| `last_trading_day` | Last eligible exchange session under the contract terms. An observed last trade or a gap in the chain cannot establish this date. |
| `valuation_date` | Session whose underlying close determines the simulated payoff. For supported SPY PM terms this coincides with the last trading session. Pricing, IV and the prior curve tenor use calendar days to this close, with ACT/365F and zero time at the close. |

The resolver uses the full XNYS session schedule from `exchange_calendars`,
independent of quote availability and evaluation boundaries. A listed weekday
must itself be a session. For expirations before February 1, 2015, accept
the Saturday immediately following the third Friday and take the last
session on or before that Friday. For example, April 19, 2014 uses Thursday,
April 17 because Good Friday was closed, as documented in
[Cboe IC14-016](https://cdn.cboe.com/resources/regulation/circulars/general/IC-CBOE-2014-016.pdf#page=1).
After the transition the verified SPY exception is December 19, 2015,
with a December 18 close. See the [MIAX listing alert](https://www.miaxglobal.com/alert/2013/09/19/miax-listing-alert-option-industry-expiration-date-move-saturday-friday)
and [Cboe RG13-118](https://res-certification.cboe.com/resources/regulation/circulars/regulatory/RG13-118.pdf#page=3).

XNYS is the project's session proxy. It assumes the installed schedule,
including closures, is known in advance. It does not model intraday cutoffs,
venue differences or special settlement terms. Sundays, off-cycle Saturdays,
unverified grandfathered dates and weekday closures have separate exclusion
reasons in `sessions.jsonl`. Selection also rejects inconsistent terms and
missing reference sessions. No canonical dates are rewritten.

### Exit, assignment and valuation limits

`hold_sessions=null` follows the selected contract's PM reference close.
The calendar schedules a sale of the far call at the bid on the near
reference session by submitting one session earlier.
The near option expires separately. If the sale fails, mandatory near expiry
still occurs. The remaining far call is explicitly flagged, marked and
offered for sale again on subsequent sessions until sold or expired.
Treat a missed calendar exit as a deviation requiring review.

A positive `hold_sessions=N` is a **separate early-close experiment**.
Submit the closing basket for the Nth session after the actual entry fill.
Retry failed closes with fresh orders while possible. Natural expiry takes
precedence. The EOD engine excludes trades in an expiring option at its
final close, even if the exchange allowed trading earlier that day. A missing
leg rejects the entire submitted basket. Mandatory settlements are not orders.

The runner requires `american_convention="expiry_close_cash_no_early"`.
Use only the unadjusted underlying close on the exact reference session.
This **simulation proxy** resolves ITM physical options in cash at intrinsic,
expires others worthless and liquidates companion shares at the same close.
Pending orders run first. Opening trades are blocked on a portfolio's
settlement close. Proxy cash and released collateral enter the closing
statement and can support later sessions only. There is no Saturday trading
or cash event, and the ledger makes no claim about actual clearing or broker
availability. A missing close leaves exposure unresolved, collateral reserved
and equity unknown. Neither an earlier mark nor a future price can replace it.
There is no delivery, pin risk, intraday path, early exercise or assignment
model. An explicit early notice in a synthetic stream locks the affected
holding for review. Phase 1 provides no such notifications. Ex-dividend
exercise incentives and stock distributions can materially change results.
The Phase 3 continuous yield cannot model discrete cash events. This convention
permits a controlled experiment and cannot establish actual exercise outcomes.

Early assignment is unmodeled for **all eight strategies with short legs**.
These are the cash-secured short put, bear put spread, covered call, bull call
spread, iron condor, collar, short straddle and calendar spread. Another
leg or funded shares do not resolve assignment timing. Each affected strategy
has this limitation in its stage summary, including when it makes no trades.

**Covered-call and collar historical comparisons are incomplete.** The
[Phase 1 realized dividend interface](phase-1.md#units-and-information-timing)
can support a retrospective check against prior share holdings. It returns
ex-date, payment date and amount only when `realized_on < as_of`, after
payment, record and known declaration dates. Unknown payment dates are
excluded. In particular, a payment at a stage's last close is unavailable
within that stage. Crediting the current holding on discovery can misallocate
cash if shares were sold after the ex-date. Backdating a later disclosure
could change an earlier order's funding. A reliable daily total-return ledger
needs point-in-time entitlement and amount information, treatment of unpaid
receivables across exits and cutoffs, and verified cash availability dates.
Neither a forecast yield nor a delayed cash credit is used as a substitute.

The runner uses raw underlying levels on the strike basis. Verify corporate
actions, split history and terms separately. It does not infer adjustments
from retrospective prices. Contract changes on a referenced ID stop replay.
Gross short collateral and stock cash requirements can change which signals
execute compared with V1.

For optional **selection-time** midpoint diagnostics replace the null
`diagnostic_yield` with an independently justified prior assumption, for
example `{"known_on":"2004-12-01","decimal":0.02}` for a synthetic scenario.
The date must precede development. Phase 1 `zero_rate` uses a strictly prior
curve at the calendar tenor to the PM reference close. Phase 3 prices at current EWMA and
reports independent midpoint IV status alongside vendor IV. Unavailable
rates do not supply a price. The default records vendor IV and sides and
leaves model diagnostics disabled. These model diagnostics never supply
execution, marks or settlement. Analytical midpoint marks use observed
quote sides independently of the pricing and IV settings.

## Chronological evaluation

| Configuration | Inclusive period | Scheduled XNYS sessions |
| --- | --- | ---: |
| Smoke, development only | 2005-01-10 to 2005-04-29 | 77 |
| Development | 2005-01-10 to 2014-12-31 | 2,512 |
| Validation | 2015-01-01 to 2019-12-31 | 1,258 |
| Holdout | 2020-01-01 to 2025-08-29 | 1,423 |

These dates are explicit defaults based on documented coverage. Counts come
from calendar generation only. Use ordered, disjoint periods. Each begins
flat with equal funding and cold indicators, including a fresh 63-row clock.
Warmup can prevent signals entirely in a short run. At cutoff keep open
positions marked and flagged, with no forced sale, post-cutoff outcome or
carry into the next period. End-of-stream orders remain unfilled. Do not
stitch independent portfolios into a continuous return series.

With consecutive closes, the first EWMA uses close 2, the 30-return sample
SD uses close 31 and the 90-observation EWMA mean uses close 91. SMA50 and
SMA200 require 50 and 200 closes. Crossovers require the preceding pair of
averages as well, so the first possible crossover is at close 201.

The CLI runs one stage per invocation. Development writes a manifest of the
resolved plan, software versions, code digest and input manifest digest.
Validation and holdout check every earlier completion record against the
experiment digest and its own stage dates. The digest includes all periods,
settings, code, package versions and snapshot manifest identity. Existing stage directories cannot be
overwritten. Reserve holdout until the design is final. Never select parameters
from holdout data or repeat it under a new plan for selection. The runner
does not optimize. A local manifest enforces consistency within a run, not
access control across different copies or result directories.

## Authorized local runs

Use a separate authorized machine or environment outside the AI-accessible
workspace. Keep input, temporary storage and results private and outside
version control. The CLI rejects dataset and output roots inside its source
tree or inside each other. Use a clean, unmodified copy of the code. From
its root with Python 3.11+ and an activated environment, install the two
requirements files. Supply these PowerShell environment variables locally.

- `IVYDB_ROOT` points to a separately verified Phase 1 processed directory
  containing `manifest.json`, `underlying.parquet`, `options/YYYY.parquet` and,
  for optional pricing, `curves.parquet`. The runner fingerprints the manifest
  without rechecking file hashes. Use Phase 1 integrity verification separately.
- `SPY_PM_CODE` is the verified string encoding of PM in `am_settlement`.
  Do not infer it from an option symbol or assume an undocumented value.
- `REPLAY_ROOT` is an external private parent for new result directories.
  Review the JSON examples and their enabled assumptions before use.

```powershell
python -m pip install -r requirements.txt -r requirements-ivydb.txt
$feed = @("--dataset", $env:IVYDB_ROOT, "--pm-code", $env:SPY_PM_CODE)
$smoke = Join-Path $env:REPLAY_ROOT "smoke-calendar-v2"
python -m src.replay @feed --config configs/phase-4-smoke.json --output $smoke --stage development
Get-Content (Join-Path $smoke "development/complete.json")
```

Inspect counts and warnings. Zero trades can follow from warmup, no signal,
ineligible expiries, missing PM matches or strict size checking. Review
`sessions.jsonl`, `selection.jsonl` and `orders.jsonl` before proceeding.
In particular, zero usable quotes needs investigation. Do not infer liquidity
from successful quote-only attempts. Keep historical smoke results private.

For the full design use a fresh destination. Issue these commands separately,
reviewing completion and data quality after each. Keep the final command
reserved for the locked holdout evaluation.

```powershell
$full = Join-Path $env:REPLAY_ROOT "baseline-calendar-v2"
$plan = @("--config", "configs/phase-4.json", "--output", $full)
python -m src.replay @feed @plan --stage development
python -m src.replay @feed @plan --stage validation
python -m src.replay @feed @plan --stage holdout
```

The documented universe has about 13 million options. DuckDB projects
required columns and filters dates and DTE to the largest target plus
tolerance. It sorts one yearly partition at a time with two threads, a
768 MB database memory setting and temporary spill space under the external
stage directory. Python fetches 4,096 rows at a time and shares the daily
chain across strategies. Period closes, statements, ledgers, valuation
series and selected diagnostics remain in memory. Budget extra RAM beyond DuckDB's setting and
disk for spill and private JSON. Optional repeated rate lookups and quadratic
CRR inversion can dominate time. Measure the smoke run locally. Full-scale
runtime, memory use and historical coverage have not been measured.

## Output contract for Phase 5

Files are UTF-8 JSON or one JSON object per line in chronological order.
Dates are ISO dates. Decimal money and marks serialize as strings. Missing
numbers are null. Parse portfolio and option keys as integers when joining.
Keep each output tree together. The root `experiment.json` contains assumptions,
resolved settings, periods and reproducibility metadata. Within each stage:

| File | Meaning |
| --- | --- |
| `sessions.jsonl` | Day, close, active trigger names, EWMA, historical SD, chain count, missing flags and exclusions by reason |
| `complete.json` | Written last. Experiment digest, period, session and observation counts, per-strategy limitations, warnings, assumed fills, rejected orders, open positions and missing valuations |
| `<strategy>/initial.json` | Cash and equity before the first observation |
| `<strategy>/daily.jsonl` | Unchanged official statement with strict equity, cash, realized and unrealized PnL, positions, basis, marks, capital controls and issues |
| `<strategy>/valuations.jsonl` | One matching day per official row. Each named policy contains equity, unrealized PnL, marks and mark issues. Shared option inputs record observation date, bid, ask and quote condition for each option used. |
| `<strategy>/ledger.jsonl` | Transactions with day, instrument, action, quantity, per-unit execution or settlement price, fee, assumed size, cash change and embedded slippage cost |
| `<strategy>/orders.jsonl` | Submitted legs and shares, signal and attempt dates, rejection reason or fills. Repeated fill details are references for audit, not additional transactions |
| `<strategy>/selection.jsonl` | Failed selections, suppressed signals and each residual calendar session with far option ID and signed quantity |
| `<strategy>/diagnostics.jsonl` | Entry selection observations by date and option ID, vendor IV and optional independent pricing, IV status and flags |

Select one policy ID explicitly for the entire comparison. In Python,
`outcome.equity_series("indicative_midpoint")` returns ordered dates and
Decimal values including any gaps. Unknown IDs raise an error. In an
export, read `row["policies"][policy_id]["equity"]` from `valuations.jsonl`.
Join `option_inputs` to the same day's positions by option ID for contract
terms and quantities. Key 0 uses the official stock mark. Keep these quote
inputs private with the other replay outputs.

`experiment.json` names `official_valuation` and describes each method in
`valuation_policies`. The per-strategy `missing_equity_by_policy` counts
null days separately in `complete.json`. The existing `missing_equity`,
valuation audit and incomplete valuation warning refer to strict equity.

Use `ledger.jsonl` alone for cash flows. Slippage is already in fill prices.
For a complete sequence of marks, use adjacent equity ratios minus one,
starting from `initial.json`. Never add realized PnL to equity or bridge a
null or absent observation. Reconcile dates to `sessions.jsonl` first.
`margin` is reserved short collateral in dollars. `capital_used` adds funded
long basis. `free_cash` deducts collateral and the configured reserve from cash.
After a near short call settles, a residual long call retains its basis in
capital used and its bid value in equity, with no short collateral. A missing
bid leaves equity unknown even while collateral and cost remain available.

A missing completion file means the stage is incomplete. Preserve failed
output for review and use a new plan directory for a clean rerun. Completion
indicates processing finished, with no guarantee that a portfolio is suitable
for comparison. Review missing values, execution assumptions, margin breaches,
residual calendar legs, no-trade periods and boundary positions first.

## Validation and readiness

Run `python -m pytest -q -rs` from the repository root. Default discovery
is scoped to `tests` and excludes `data` and `results` via `pytest.ini`.
Leave the licensed test disabled. On Windows, if pytest cannot access its
usual per-user scratch folder, use a fresh child of the system temp directory.
If the whole temp root is restricted, use another writable external parent.
Pytest clears an existing `--basetemp` target, so never point it at a shared
folder, the repository, or an input or output directory.

```powershell
$scratch = Join-Path ([System.IO.Path]::GetTempPath()) ("options-pytest-" + [guid]::NewGuid().ToString("N"))
python -m pytest -q -rs tests --basetemp "$scratch"
```

**342 passed, one licensed test skipped.** Synthetic cases verify the
three series, daily reconciliation, identical strict accounting, missing
inputs, settlement, capital rejection and the exported policy counts.
The 25 original valuation audit cases
cover execution equivalence, signed marks, invalid or absent observations,
independent position and day counts, filtered rows, projected capital
checks and settlement priority. The 24 calendar regressions
cover normal, holiday and grandfathered Saturdays,
weekday expirations, rejected terms, pricing horizons, the tenor tolerance
edge, missing and future prices, funded shares, spreads and cash timing.
A generated Phase 1 partition reproduces the former zero-trade case with
a June 21, 2014 straddle. Both legs open on May 23 and resolve on June 20.
The synthetic ledger ends at USD 150,590 from USD 150,000 initial capital.

The twelve strategy cases generate closing histories that activate the actual triggers
and compare legs, sides, dates, fees, quantities and terminal cash with
independent expectations. Further cases cover rejection, overlap, missing
marks, early notices, calendar failure, current-only selection, repeated
trades and capital. Generated Parquet tests exercise the CLI, prior rates,
frozen settings, cutoff isolation, unknown size and byte-identical repeats.
An additional temporary integration check ran all twelve portfolios together
over 481 synthetic sessions across two generated annual partitions. Each
executed, and re-reading the exports confirmed final cash against ledger
flows and every daily equity against initial capital plus both PnL components.

For example, with a synthetic 105 call, spot 100 at purchase, 110 at expiry,
ask 2 and USD 1 commission, the long call pays 201 and settles for 500.
Realized PnL is 299. With 100 funded shares and a short 105 call at bid 1,
the covered position earns 1,000 on stock plus 99 net premium less 500 at
settlement, or 599. A separate frictionless test supplies the V1 call
premium as a locked synthetic quote, keeps the entry spot unchanged and
matches the exit payoff. V2 PnL agrees with 100 times V1 per-share PnL.
Live timing, spreads, listed strikes and capital can cause divergence.

Run historical verification separately in an authorized environment.
Before drawing historical conclusions, verify licensed coverage, settlement
codes and levels, dividend and assignment treatment, actual deliverables,
calendar and close timing, cash requirements and the practical effect of
execution assumptions. This repository reports no V2 historical strategy
performance. Optimization, visualizations and Phase 5 analytics remain out of scope.
