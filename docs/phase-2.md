# Phase 2 · EOD portfolio engine

The engine in `src/engine/` simulates listed options on one underlying in one
currency. It has no file reader, network client or dependency on V1 or IvyDB.
Supply a chronological iterable of immutable `Session` objects and a callback
that returns zero or more orders per close.

## Event sequence

1. **Observe.** `market.py` indexes the current chain by option ID. Each listing
   carries its strike, right, expiry, multiplier and exercise and settlement
   terms. `Session.select` requires an exact match and rejects ambiguity. Duplicate
   IDs, future quotes, reversed dates and changed terms on referenced IDs fail.
2. **Execute prior instructions.** `simulation.py` gives each basket one attempt
   at the next supplied EOD observation, in submission order. A missing, stale,
   crossed or nonpositive quote rejects the entire basket. No opening price,
   intraday path, automatic retry or partial basket is inferred.
3. **Resolve expiry.** A held contract due for settlement blocks new exposure
   for that close. Other valid reducing trades can proceed. Expiry cash and
   released collateral become available after execution.
4. **Mark and signal.** `account.py` values longs at bid and shorts at ask.
   The callback receives only this session and its immutable post-event
   statement. An order can reference only current listings. The engine records
   outstanding instructions as unfilled at end of stream and leaves holdings open.

Call `Engine(initial_cash, execution=..., margin=...).run(sessions, signal)`.
The result contains `daily` statements, `decisions` with submission and attempt
dates, fills or rejection reasons, and a chronological `transactions` ledger.
Positive leg quantities buy and negative quantities sell. Specify `"open"` or
`"close"` per leg. A basket may mix effects across distinct IDs.

## Execution and settlement assumptions

- `Execution` charges commission per contract per trade and adverse slippage
  per underlying unit. Buys pay ask plus slippage. Sales receive bid less
  slippage. The model tracks remaining side size across orders. An optional
  `accept(order, quotes)` callback can veto fills even with adequate size.
- **Strict execution is the default.** The Phase 1 schema lacks displayed size.
  To simulate quote-based fills, pass `execution=Execution(assume_unknown_size=True)`
  to `Engine`. These are **assumed fills**. Each affected transaction records
  `assumed_size=True` when the order relies on an unknown ask size for a buy or
  bid size for a sale. The engine assumes enough quantity for that leg. Known
  size limits, quote checks, costs, margin and venue vetoes still apply.
  Even displayed size cannot establish actual execution or queue priority.
- Supply each expected session, including empty sessions for gaps. The engine
  cannot detect omitted calendar dates other than missed expiries. The caller
  must provide trustworthy observation dates, complete terms and causal inputs.
  A quote's observation date differs from the last trade date.
- Only PM expiry is supported. Supply a final underlying level keyed by ID on
  the valuation session. This defaults to contractual expiry for same-day
  terms. [Historical replay](phase-4.md#historical-expiration-calendar) supplies
  the verified session and explicitly maps the underlying close to a proxy
  level. The engine itself requires the final level. Intrinsic value settles
  without fees after order processing. At or out of the money the contract
  expires worthless. Trades must respect the last trading day and precede
  the valuation close.
- Physical contracts require `physical_cash_proxy=True`. In-the-money longs
  exercise and shorts receive assignment at intrinsic value in cash. There is
  no stock delivery, early exercise model or pin-risk model. An early notice,
  skipped expiry or absent level locks the unresolved position for review.
  AM, unknown or adjusted deliverables require separate handling. A multiplier
  alone cannot describe a complex deliverable.

## Accounting and controls

Cash changes by negative signed quantity times execution price times multiplier,
less fees. Opening fees enter signed basis. Partial closes allocate average cost
to cents using half-even rounding, with the remainder on final close. Each
priced statement enforces **equity = cash + signed marks = initial cash +
realized PnL + unrealized PnL**. Missing marks leave equity and unrealized PnL
unknown and block new exposure. The ledger independently reconciles cash and
quantities every day. Exit costs accrue only on execution.

`Margin` reserves a configurable fraction of gross short strike notional
(default 100%). Capital used adds long cost basis. Openings require projected
cash after collateral and reserve to be nonnegative, equity to cover collateral
and capital to stay within the optional cap. Breaches are flagged. Reducing
orders remain possible without forced liquidation. This simplified control
gives no spread offsets and cannot bound naked call losses. It omits broker
rules, portfolio margin, interest, taxes and financing.

## Performance safeguards

`result.performance()` validates every daily equity value and position mark
before producing any metric. A missing valuation raises `ValueError` with its
date, including gaps between two valid closes. No return is filled or skipped.
Supply `expected_sessions=` with the ordered session dates to detect entirely
omitted observations. Without this calendar the engine checks supplied dates only.

Returns are dated close-to-close fractions starting after the first close.
Total return uses initial cash. Maximum drawdown is the most negative fractional
decline from a running equity peak including initial cash. Sharpe uses a zero
risk-free rate, sample standard deviation and 252 sessions per year. It is
undefined (`None`) with fewer than two returns or zero variance. A nonpositive
return denominator stops calculation.

## Validation

Run `python -m pytest -q -rs` with both requirements files installed. **105 passed,
one licensed integration test skipped**. The 68 deterministic engine cases cover
listed selection, streaming order timing, liquidity refusals, spreads, rolls,
costs, multipliers, partial closes, daily marks, margin, expiry and ledger
corruption. For example, a synthetic two-lot vertical pays a $600 entry debit,
receives $800 on exit and pays $8 in fees, leaving $192 realized. Tests also
verify that a later price cannot resolve a missed expiry and same-close expiry
proceeds cannot fund another opening. No licensed replay or strategy run was performed.
