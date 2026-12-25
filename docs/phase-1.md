# Phase 1 · SPY data quality

**13,195,456 option records across 5,193 sessions, January 10, 2005 through August 29, 2025.**
The first five XNYS sessions of 2005 (January 3–7) are absent. Every subsequent session
has quotes and a SPY close. The two files named for 2021 meet on adjacent sessions
(January 29 and February 1). No duplicate keys were found in any of the four tables.

| Check | Count | Treatment |
| --- | ---: | --- |
| Standard two-sided quotes | 11,083,012 | Positive finite bid, finite offer at least as high, size 100 and standard settlement. Includes 28,149 locked quotes. |
| Above with usable IV | 9,194,859 | IV is optional for quote eligibility. |
| Missing IV | 2,753,204 | Leave null. No additional nonpositive or nonfinite values. |
| Zero bids | 1,711,834 | Keep sides and flag. No midpoint. |
| Crossed quotes | 1,978 | Keep sides and flag. No midpoint. |
| Nonstandard contracts | 622,838 | No midpoint. Sizes 10 (407,275), 1,000 (215,202) and unknown code −99 (361). |
| Missing last trade date | 2,625,554 | Leave null. No missing volume or open interest. |

Flags overlap. A midpoint does not establish an executable fill. The pipeline keeps
475,418 same-day expiries and 407 finite IVs above 300% for review. Four rows with IV
lack a usable delta. It never fills gaps in quotes, prices, IV or Greeks.

**Underlying.** Filtering by SECID 109820 removes 2,524 rows labeled SPY from IDs
100155 and 115101. All 5,450 sessions from January 2, 2004 have positive closes.
On July 8, 2015 the open exceeds the high. The row retains its close with `ohlc_ok=false`.

**Curves.** 215,672 points span 5,449 dates. The XNYS comparison finds gaps on
October 11 and November 11, 2004 and November 12, 2007. Two extra dates fall on
October 29–30, 2012. Each option session has a prior curve bracketing 30 days,
at most five calendar days old. Shorter and longer tenors may lack a bracket.

**Distributions.** Of 90 events, two were cancelled and another had zero cash.
87 positive USD events remain, including one special dividend. The source has
three placeholder declaration dates, two placeholder ex-dates and one placeholder
payment date. Two retained events lack declaration dates. Several quarters share
a declaration date, so this extract cannot establish when each final amount was known.

## Run and verify

Use Python 3.11+ from the repository root. The commands assume an active virtual
environment and the six licensed files under `data/raw/` listed in the
[snapshot manifest](ivydb-manifest.json). The local build already exists on the
original workstation. Run the build command only for a fresh destination.

```powershell
python -m pip install -r requirements.txt -r requirements-ivydb.txt
python -m src.ivydb
python -m src.ivydb --verify
python -m pytest -q
```

Use `--name ivydb-repeat` on both build and verification commands for a separate
rebuild. The CLI checks this specific snapshot, including source hashes, schemas,
coverage and counts. It refuses to overwrite existing datasets. A changed export
requires review against the manifest. Synthetic tests work without WRDS files.
Only an authorized local operator should run the integration check with
`python -m pytest tests/test_ivydb.py --with-wrds`. The default suite skips
that test before it inspects any local dataset.

DuckDB stages the gzip streams by year with two threads, a 768 MB database memory
limit and local spill space. This limit excludes some process overhead. The final
24 Zstandard Parquet files occupy about 439 MiB. The entire `data/` tree is ignored
by Git. Keep it local. The local `data/processed/ivydb/manifest.json` adds SHA-256
checksums for all Parquet files to the repository's aggregate metadata.

| Output under `data/processed/ivydb/` | Key after SECID selection |
| --- | --- |
| `options/YYYY.parquet` | `date, optionid` |
| `underlying.parquet` | `date` |
| `curves.parquet` | `date, days` |
| `dividends.parquet` | `record_date, seq_num` |

Identical typed duplicates collapse across source files. Conflicting records,
bad required keys, expired contracts and schema changes stop publication.
Unknown optional dates (including 1900-01-01) become null. Nonpositive or nonfinite
IV makes the estimate and its Greeks null. The original bid, offer, strike code
and contract size stay available for audit. Use `usable_quote` for the standard
two-sided subset and require `iv IS NOT NULL` separately when needed.

## Units and information timing

The [IvyDB US reference manual](https://www.scribd.com/document/987246753/IvyDB-Database-Structure)
(Distribution, Option_Price and Zero_Curve sections) defines strike thousandths,
settlement flags, event codes and continuously compounded rates. The
[qmoms data conventions](https://github.com/vilkovgr/qmoms) independently document
annual percentage units for OptionMetrics-style `zerocd` files. The manual's curve
field description alone does not specify the numeric scale.

- `strike = strike_price / 1000` in USD per share. Each session must have a standard
  strike within 20% of its observed close. `dte` counts calendar days.
- `rate_decimal = rate_pct / 100`. Retain negative rates. Reject nonpositive tenors,
  nonfinite rates and absolute rates of 99 percentage points or more as a sentinel guard.
- `src.ivydb.asof.zero_rate(dataset, as_of, days)` selects the latest **strictly prior**
  curve, at most seven calendar days old by default. It returns the source date and
  decimal rate, interpolates only inside that curve and returns `None` outside it.
- `src.ivydb.asof.realized_dividends(dataset, as_of)` exposes cash only **after**
  payment, record and any known declaration date. It excludes unknown payment dates.
  Use the helper for historical lookups. The full event table contains future outcomes
  and must never supply forecast amounts by joining on declaration or ex-date.

Both helpers take a dataset directory as a `pathlib.Path` and a `datetime.date`.
The exports have no publication timestamps or revision history. These conservative
cutoffs cannot reconstruct vintage data or support intraday timing.

## Baseline audit

At `87537fb`, `src/main.py` dispatches 12 strategies over adjusted Yahoo Finance
closes for 25 tickers. The original pipeline uses rolling historical volatility,
European model prices and a fixed 5% rate in the core simulator. A 30-row holding
period and a 30/365 model maturity use different clocks. Preserve those assumptions
for comparisons. The original 29 tests passed before edits. Phase 1 leaves the
simulator, strategies, notebooks, analysis and saved performance charts unchanged.
