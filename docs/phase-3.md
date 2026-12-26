# Phase 3 · Pricing and volatility

**Scope.** The models support synthetic valuation and independent quote analysis.
Historical execution still uses observed quotes. Historical American-style SPY
valuation needs additional dividend modeling and validation before Phase 4.

## Architecture and quick start

The audit at `9494e9b` found an independent [Phase 2 engine](phase-2.md)
with immutable sessions, next-observation fills, side-specific marks and a
ledger. Its settlement proxy does not simulate optimal early assignment.
V1's `core.pricing.Option` assumes zero yield, requires positive time and
volatility, and uses Newton updates sensitive to small vega. Its rolling SD
and EWMA share dependencies with downloads and signals. All remain unchanged.

The independent `src.pricing` package uses existing NumPy and pandas dependencies.
`models.py` supplies a broadcasting European function and a scalar `Vanilla`
shared with `implied.py`. `historical.py` accepts dated closes. Only the optional
`market.py` bridge imports the engine. Nothing in the engine imports pricing.
No model reads files or calls the network.

From the repository root with the existing requirements installed, try this
synthetic example.

```python
import pandas as pd
from src.pricing import (Vanilla, bsm, implied_volatility,
                         rolling_volatility, ewma_volatility)

call = Vanilla("C", spot=100, strike=100, years=1, rate=.05, dividend_yield=.02)
premium = call.price(.20)
grid = bsm("C", 100, [95, 100, 105], 30/365, .05, .02, .20)
put = Vanilla("P", 100, 100, 1, .05, .02)
tree = dict(model="crr_american", steps=256)
value = put.price(.20, **tree)
result = implied_volatility(put, value, **tree)
assert result.status == "ok" and abs(result.volatility - .20) < 1e-9

prices = pd.Series([100., 101., 99., 102.], index=pd.bdate_range("2025-01-02", periods=4))
settings = dict(min_observations=2, annualization=252)
rolling = rolling_volatility(prices, window=3, **settings)
ewma = ewma_volatility(prices, decay=.94, **settings)
```

## Units and assumptions

| Input or output | Convention |
| --- | --- |
| `right` | `"C"` call or `"P"` put, one right per invocation |
| `spot`, `strike` | Positive USD/share on the same share basis |
| `years` | Nonnegative calendar years, ACT/365 fixed. EOD uses calendar days to the PM valuation close divided by 365 |
| `rate`, `dividend_yield` | Explicit continuously compounded annual decimals, flat through maturity. Use 0.05 for 5%. Negative values are supported |
| `volatility`, IV, historical estimates | Nonnegative annual decimal volatility, 0.20 for 20% |
| Premium, bounds, residual | USD/share, unrounded float for models. Only accounting applies the contract multiplier |
| `steps` | Positive integer for CRR, default 256. BSM has no grid |
| `annualization` | Positive number of return periods per year, supplied explicitly. 252 for the daily examples |

The bridge keeps observed sides in engine Decimal units. The standalone `bsm`
broadcasts numeric inputs to a common NumPy shape and returns a float for
scalar inputs. Inputs must be finite. Invalid prices, model selections and
tree probabilities raise errors in direct pricing. Out-of-range exponentials
or nodes can also fail. No automatic percent conversion or trading-day maturity
conversion occurs.

## Pricing and bounds

Assume frictionless lognormal dynamics with constant volatility and risk-neutral
drift $r-q$. Let $A=S e^{-qT}$, $B=K e^{-rT}$, $w=\sigma\sqrt T$ and
$h(S)=\max(\eta(S-K),0)$, with $\eta=1$ for calls and $-1$ for puts.
At expiry every model returns $h(S)$.

**European BSM.** For $w>0$, $d_1=\log(A/B)/w+w/2$ and $d_2=d_1-w$.
With standard normal CDF $\Phi$,

$$
C=A\Phi(d_1)-B\Phi(d_2),\qquad P=B\Phi(-d_2)-A\Phi(-d_1).
$$

The implementation prices the out-of-the-money side using `erfc` for tails
and `erf` near the forward, then uses $C-P=A-B$ for the other side.
`log1p` reduces loss near equal discounted inputs. With zero volatility the
European value is $\max(\eta(A-B),0)$. This is the European lower bound.
The upper bound is $A$ for calls and $B$ for puts.

**CRR.** For $N$ steps let $\Delta=T/N$, $x=\sigma\sqrt\Delta$,
$u=e^x$, $d=e^{-x}$ and $g=e^{(r-q)\Delta}$. Compute
$p=(g-d)/(u-d)$ with `expm1`. Positive volatility requires $d<g<u$ and
$0<p<1$. If carry is too large for the step size, increase depth or review
inputs. Clipping probabilities would change the dynamics. Starting from
intrinsic at maturity, propagate

$$
H=e^{-r\Delta}\left[pV_{\rm up}+(1-p)V_{\rm down}\right].
$$

`crr_european` uses $H$. `crr_american` uses $\max(H,h(S_i))$ at each node,
including today. The exercise grid approximates continuous exercise. At zero
volatility maximize $\max(\eta(S e^{-qt}-K e^{-rt}),0)$ over grid dates for
American exercise. An interior date can dominate both endpoints.

American lower bounds include immediate exercise and the European lower
bound. For inversion, the deterministic grid optimum further tightens the
floor by convexity at each exercise date. American upper bounds are
$\max(S,A)$ and $\max(K,B)$ respectively, allowing negative yields or rates.
At expiry both bounds collapse to intrinsic. Necessary bounds do not guarantee
an attainable finite IV.

CRR takes quadratic time and linear storage per price. Strike alignment and
exercise boundaries can move with step count. Errors need not decrease on
each refinement, as discussed by [Leisen and Reimer](https://www.tandfonline.com/doi/abs/10.1080/13504869600000015).
A full-chain throughput study remains outstanding.

## Implied volatility and failure handling

`implied_volatility(option, premium, model=...)` uses the same model names as
`price`. It expands the upper bracket up to `max_vol=8.0`, then bisects for
at most `max_iterations=100` at fixed depth. For CRR the lower limiting
volatility is $|r-q|\sqrt{\Delta}$. The deterministic path supplies the limit
without evaluating an invalid tree. Success requires bracket width at most
`vol_tol=1e-9` and absolute repricing residual at most `price_tol=1e-8`.

Values within 16 floating-point spacings of a bound at the input price scale
are treated conservatively. A local sensitivity check probes a volatility
change of $\max(4\,\mathrm{vol\_tol},10^{-7})$ where admissible.
For CRR, the observed price must also lie inside the prices at the candidate
IV plus and minus `tree_iv_tol=0.002` (0.2 volatility percentage points)
on **both** $2N$ and $2N+1$ grids. The deterministic limit applies below
the admissible range. This is a stability screen, with no guarantee of
continuous-time accuracy. Tighten it and increase depth for sensitivity studies.

| `IVResult.status` | Meaning |
| --- | --- |
| `ok` | Identified numerical root on the requested model and grid |
| `unavailable` | Missing premium, unusable quote or missing market inputs |
| `invalid` | Invalid solver configuration, nonfinite or negative premium, or violation of a model bound |
| `unidentifiable` | Expiry, bound, exercise plateau or inadequate price sensitivity |
| `nonconvergent` | Unbracketed under the cap, iteration or numeric failure, or unstable refined trees |

Inspect `reason`, `iterations` (bisections), `bracket` (annual decimals) and
`residual` (model minus observation) when available. Failures always have
`volatility=None`. Even a price matching the deterministic floor is reported
as unidentifiable because rounding or exercise can conceal a range of IVs.
A root for a midpoint is conditional on that choice of price and model.

## Historical volatility and information timing

Supply a numeric Series with a unique, strictly increasing daily DatetimeIndex.
Use a complete expected session calendar and insert NaN for absent closes.
The estimators cannot detect an omitted row. Missing closes break both adjacent
returns and reset the history. No filling or bridging occurs. Nonpositive
prices and infinities are errors.

At close $t$, compute $x_t=\log P_t-\log P_{t-1}$. Rolling volatility is
the sample standard deviation (denominator $n-1$) over up to `window`
consecutive returns multiplied by $\sqrt{a}$ for annualization $a$.
EWMA assumes zero mean and seeds $v_1=x_1^2$, then uses
$v_t=\lambda v_{t-1}+(1-\lambda)x_t^2$ and returns $\sqrt{a v_t}$.
Require $0<\lambda<1$. Warmup counts returns, with at least two for sample
SD or one for EWMA. Earlier values are NaN.

- **Historical volatility** includes the current close only after observation.
  Use the prior available estimate for decisions earlier in the day.
- **Forecast volatility** needs an explicit prediction rule and horizon.
- **Subsequently realized volatility** uses later returns for evaluation only.
  Neither estimator reads a forward window or supplies labels to the engine.
- **Implied volatility** inverts a contemporaneous premium under model assumptions.

No corporate action adjustments are inferred. Raw closes include ex-dividend
drops and can show artificial jumps on splits. For total returns use a validated
point-in-time series incorporating splits and distributions exactly once.
Check adjustment vintages, revisions and deliverable changes. Do not use a
retrospectively adjusted level with an unadjusted listed strike.

## Market integration and diagnostics

`from_phase1(row, pm_code=...)` consumes a normalized [Phase 1](phase-1.md)
mapping with Python dates and native scalar types. It checks SPY SECID, standard
size and settlement flags, exercise style, DTE and quote eligibility. Supply
an independently verified PM code for `am_settlement`. The adapter assumes
standard physical delivery and uses `strike` directly. The
[SPY expiration calendar](phase-4.md#historical-expiration-calendar) preserves
contractual DTE and sets the last trading session and PM valuation date.
The rate lookup and model horizon both end at that valuation close. Verify
deliverables separately before replay. Unknown timing, nonstandard
contracts, inconsistent rows or nonfinite sides require explicit review.
No displayed sizes are inferred.

```python
from datetime import date
from types import SimpleNamespace
from src.engine import Contract, Quote, Session
from src.pricing.market import Observation, YieldAssumption, analyze

today, prior = date(2025, 3, 4), date(2025, 3, 3)
contract = Contract(1, 100, date(2025, 4, 3), "P")
obs = Observation(Quote(contract, today, 2, 3), vendor_iv=.41)
session = Session(today, (obs.quote,), underlying_close=100)
report = analyze(session, obs, side="mid", volatility=.20,
                 rate_lookup=lambda day, days: SimpleNamespace(curve_date=prior, decimal=.05),
                 dividend=YieldAssumption(prior, .02))
assert report.observation.vendor_iv == .41 and report.calculated_iv.status == "ok"
```

Use `from_phase1` to produce `obs` from a row. The rate callback signature
matches `functools.partial(src.ivydb.asof.zero_rate, dataset)`. It receives
the session date and calendar tenor. The helper interpolates only within the
latest prior curve. The bridge enforces age 1–7 calendar days, requires a
strictly prior dated yield assumption and uses the same session's spot.
The supplied maturity rate is held flat across tree steps. No carry is needed
at expiry. Missing inputs leave valuation unavailable. Callers must ensure
the assumed scenario volatility and all input vintages were observable.

For usable two-sided quotes explicitly select `bid`, `ask` or `mid`.
The original sides and vendor IV stay attached to the observation. Theory,
selected premium and calculated IV have separate fields. Missing, crossed
and zero-bid quotes remain in the session. A scenario value cannot supply a
missing side, fill, settlement or mark. The [engine](phase-2.md) still requires
its explicit assumptions for unknown size and physical delivery.

Model tests enforce European parity, monotonicity and convexity via ordered
divided differences at unequal strikes, and American dominance on matched
grids. A market discrepancy merits investigation. No European parity test
runs against American quotes. A single side may violate a bound even when the
spread overlaps it. The bridge flags a whole spread only if ask is below the
lower bound or bid exceeds the upper bound. It separately flags theory outside
the spread, allowing $10^{-8}$ per share for roundoff. Flags never remove quotes.

## Validation and Phase 4 prerequisites

Run `python -m pytest -q -rs tests` with both requirements files installed.
At baseline 105 passed. After Phase 3 **228 passed, one licensed test skipped**.
All 123 additions use synthetic inputs. No historical replay was run.

For $S=K=100$, $T=1$, $r=0.05$, $q=0.02$, $\sigma=0.20$, prices in USD/share
were as follows.

| Model or steps | European call | European put | American put | Absolute European call error |
| --- | ---: | ---: | ---: | ---: |
| BSM | 9.227006 | 6.330081 | — | — |
| CRR 16 | 9.106526 | 6.209601 | 6.599058 | 0.120479 |
| CRR 64 | 9.196691 | 6.299766 | 6.645682 | 0.030315 |
| CRR 256 | 9.219415 | 6.322491 | 6.657008 | 0.007590 |
| CRR 1024 | 9.225107 | 6.328182 | 6.659780 | 0.001898 |

The 256-step American put recovered 0.20000000014. A four-step round trip
failed refinement despite a residual below $10^{-8}$. Independent checks
include a forward-ATM error-function identity, a normal-quantile IV formula
and hand-worked two-step trees. With up/down factors 2 and 0.5, one-step
growth 1.25, zero yield and $S=K=100$, the European put is 12 and the American
put is 20. Model grid tests allow $10^{-10}$ for parity and shape roundoff.

**Cash dividends remain a material gap.** SPY's American exercise opportunities
make the timing of distributions important. A constant yield spreads carry
over time and cannot reproduce a discrete ex-date jump or the associated
pre-dividend exercise decision. See the [OIC exercise guide](https://www.optionseducation.org/getcontentasset/86b32e5f-c816-4a0c-968f-5b9a36b6363f/dfc3d011-8f63-43f6-9ed8-4b444333a1d0/understandingassignment_1.pdf)
and [Forsyth, section 5.5.2](https://cs.uwaterloo.ca/~paforsyt/agon.pdf#page=56).

The following work remains before historical American valuations are reliable.

1. Obtain point-in-time forecasts or verified announcement vintages for ex-dates,
   payment dates and amounts. Phase 1 declaration dates alone cannot establish
   when final amounts were known. `realized_dividends` is retrospective.
2. Implement an event-aligned tree or finite-difference grid. For a cash drop
   $D$, compare pre-event exercise with continuation evaluated at the post-event
   spot $S-D$, interpolating between nodes. Specify payment lag, a nonnegative
   spot boundary, special distributions and exercise cutoffs. Avoid double
   counting cash in the yield. See [the grid method, section 4.3](https://homepage.tudelft.nl/d2b4e/numanal/huang_paper.pdf#page=12).
3. Validate price, exercise boundary and IV convergence around events against
   an independent reference. Check curve basis and term structure, session
   calendars, PM codes, quote timing and corporate actions in an authorized
   environment. Establish assignment and settlement rules separately for replay.

Phase 3 is ready for synthetic integration and review. Licensed validation,
strategy reevaluation and performance generation remain outside this phase.
