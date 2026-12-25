"""WRDS export contracts. Unused identifier/description fields stay strings."""

import csv
import gzip

SECID = 109820
SECURITY = "cusip ticker sic index_flag exchange_d class issue_type industry_group"
HEADERS = {
    "underlying": f"secid date {SECURITY} low high open close volume return cfadj shrout cfret",
    "curves": "date days rate",
    "dividends": (
        f"secid record_date {SECURITY} seq_num ex_date amount adj_factor declare_date "
        "payment_date link_secid distr_type frequency currency approx_flag cancel_flag liquid_flag"
    ),
    "options": (
        "secid date symbol symbol_flag exdate last_date cp_flag strike_price best_bid best_offer "
        "volume open_interest impl_volatility delta gamma vega theta optionid cfadj am_settlement "
        f"contract_size ss_flag forward_price expiry_indicator root suffix {SECURITY} issuer "
        "div_convention exercise_style am_set_flag"
    ),
}
TYPES = {
    name: dtype
    for dtype, names in {
        "DATE": "date exdate last_date record_date ex_date declare_date payment_date",
        "INTEGER": "secid strike_price contract_size days seq_num",
        "BIGINT": "optionid volume open_interest",
        "DOUBLE": (
            "open high low close return cfadj cfret rate amount best_bid best_offer "
            "impl_volatility delta gamma vega theta forward_price"
        ),
    }.items()
    for name in names.split()
}


def literal(path):
    return "'" + path.as_posix().replace("'", "''") + "'"


def source(path, kind):
    fields = HEADERS[kind].split()
    with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as stream:
        if next(csv.reader(stream), []) != fields:
            raise ValueError(f"WRDS header mismatch in {path.name}. Expected {fields}")
    columns = {name: TYPES.get(name, "VARCHAR") for name in fields}
    return f"""read_csv({literal(path)}, columns={columns}, header=true,
        auto_detect=false, delim=',', quote='"', escape='"', dateformat='%Y-%m-%d',
        nullstr=['', '.', 'NA', 'NULL'], strict_mode=true)"""


def clean_date(field):
    # Unknown dates in these extracts use 1900-01-01. Reject out-of-era sentinels too.
    return f"CASE WHEN year({field}) BETWEEN 1996 AND 2099 THEN {field} END"


def positive(field):
    return f"CASE WHEN isfinite({field}) AND {field} > 0 THEN {field} END"


UNDERLYING = f"""
WITH prices AS (
    SELECT secid, date, {positive('open')} AS open, {positive('high')} AS high,
           {positive('low')} AS low, {positive('close')} AS close,
           CASE WHEN volume >= 0 THEN volume END AS volume,
           return AS daily_return, cfadj, cfret
    FROM unique_rows
)
SELECT *, coalesce(low <= open AND open <= high AND low <= close AND close <= high,
                   false) AS ohlc_ok
FROM prices
"""

CURVES = """
SELECT date, days, rate AS rate_pct, rate / 100.0 AS rate_decimal
FROM unique_rows WHERE days > 0 AND isfinite(rate) AND abs(rate) < 99
"""

DIVIDENDS = f"""
WITH events AS (
    SELECT secid, record_date, seq_num, {clean_date('declare_date')} AS declare_date,
           {clean_date('ex_date')} AS ex_date, {clean_date('payment_date')} AS payment_date,
           amount, currency, distr_type
    FROM unique_rows
    WHERE cancel_flag = '0' AND approx_flag = '0' AND liquid_flag = '0'
      AND distr_type IN ('1', '5') AND currency = 'USD' AND amount > 0 AND isfinite(amount)
)
SELECT *, CASE WHEN payment_date >= ex_date THEN
    greatest(payment_date, record_date, declare_date) END AS realized_on
FROM events WHERE ex_date IS NOT NULL AND ex_date <= record_date
"""

# Keep raw quote sides and contract size for audit. A usable two-sided price
# does not imply a usable model estimate, and vice versa.
OPTIONS = f"""
WITH cleaned AS (
    SELECT secid, date, optionid, symbol, exdate, cp_flag, strike_price,
           strike_price / 1000.0 AS strike, exdate - date AS dte,
           CASE WHEN last_date <= date THEN {clean_date('last_date')} END AS last_date,
           contract_size, ss_flag, coalesce(contract_size = 100 AND ss_flag = '0', false)
               AS standard_contract,
           exercise_style, am_settlement, expiry_indicator, cfadj,
           CASE WHEN volume >= 0 THEN volume END AS volume,
           CASE WHEN open_interest >= 0 THEN open_interest END AS open_interest,
           {positive('forward_price')} AS forward_price,
           best_bid, best_offer,
           coalesce(isfinite(best_bid) AND isfinite(best_offer)
                    AND best_bid >= 0 AND best_offer > 0, false) AS valid_sides,
           coalesce(best_bid > best_offer, false) AS crossed,
           coalesce(best_bid = 0, false) AS zero_bid,
           impl_volatility IS NULL AS iv_missing,
           {positive('impl_volatility')} AS iv,
           delta, gamma, vega, theta
    FROM unique_rows
), flagged AS (
    SELECT * EXCLUDE (delta, gamma, vega, theta),
           iv IS NULL AND NOT iv_missing AS iv_invalid,
           CASE WHEN iv IS NOT NULL AND abs(delta) <= 1 THEN delta END AS delta,
           CASE WHEN iv IS NOT NULL AND isfinite(gamma) AND gamma >= 0 THEN gamma END AS gamma,
           CASE WHEN iv IS NOT NULL AND isfinite(vega) AND vega >= 0 THEN vega END AS vega,
           CASE WHEN iv IS NOT NULL AND isfinite(theta) AND theta != -99.99 THEN theta END AS theta,
           standard_contract AND valid_sides AND NOT crossed AND NOT zero_bid AS usable_quote
    FROM cleaned
)
SELECT *, CASE WHEN usable_quote THEN (best_bid + best_offer) / 2 END AS mid
FROM flagged
"""
