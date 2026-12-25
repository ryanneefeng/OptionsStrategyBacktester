"""Generated fixtures only. No WRDS account or repository data required."""

import csv
import gzip
import json
from datetime import date
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("exchange_calendars")

from ivydb.asof import realized_dividends, zero_rate
from ivydb.build import build, fingerprint, verify
from ivydb.schema import HEADERS, SECID


DAY = date(2024, 1, 3)
NEXT = date(2024, 1, 4)
QUOTE = dict(secid=SECID, date=DAY, exdate="2024-02-02", cp_flag="C", optionid=1,
             strike_price=100500, best_bid=2, best_offer=3, impl_volatility=0.25,
             delta=0.5, contract_size=100, ss_flag=0, last_date="1900-01-01")


def write(path, kind, rows):
    with gzip.open(path, "wt", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=HEADERS[kind].split())
        writer.writeheader()
        writer.writerows(rows)


@pytest.fixture
def inputs(tmp_path):
    raw = tmp_path / "raw"
    (raw / "options").mkdir(parents=True)
    spot = dict(secid=SECID, ticker="SPY", date=DAY, open=99, high=101, low=98, close=100)
    write(raw / "spy_underlying.csv.gz", "underlying",
          [spot, spot, dict(spot, secid=100155), dict(spot, date=NEXT, open=0)])
    write(raw / "zero_curve.csv.gz", "curves", [
        dict(date="2024-01-02", days=10, rate=-0.5),
        dict(date="2024-01-02", days=30, rate=4.5),
        dict(date="2024-01-02", days=30, rate=4.5),
        dict(date=DAY, days=10, rate=9),
        dict(date=DAY, days=30, rate=-99.99),
        dict(date=NEXT, days=20, rate=15),
    ])
    event = dict(secid=SECID, seq_num=1, record_date=NEXT, ex_date=DAY, payment_date="2024-01-05",
                 declare_date="1900-01-01", amount=1, currency="USD", distr_type=1,
                 cancel_flag=0, approx_flag=0, liquid_flag=0)
    write(raw / "distributions.csv.gz", "dividends", [
        event, event, dict(event, seq_num=2, cancel_flag=1),
        dict(event, seq_num=3, amount=0), dict(event, seq_num=4, ex_date="1900-01-01"),
        dict(event, seq_num=5, distr_type="%"), dict(event, seq_num=6, approx_flag=1),
        dict(event, seq_num=7, payment_date="1900-01-01"),
        dict(event, seq_num=8, declare_date="2023-12-10", payment_date="2024-02-02", amount=2),
    ])
    write(raw / "options/a.csv.gz", "options", [QUOTE, dict(QUOTE, secid=115101)])
    write(raw / "options/b.csv.gz", "options", [QUOTE])
    return raw, tmp_path / "dataset"


def test_flags_and_preservation(inputs):
    raw, out = inputs
    variants = [dict(best_bid=0), dict(best_offer=1), dict(best_bid=""),
                dict(contract_size=10), dict(contract_size=1000), dict(contract_size=-99),
                dict(ss_flag=1), dict(impl_volatility=-99.99), dict(impl_volatility=""),
                dict(impl_volatility=0), dict(impl_volatility="NaN"), dict(impl_volatility="inf"),
                dict(exdate=DAY, last_date=NEXT, best_offer=2)]
    write(raw / "options/c.csv.gz", "options",
          [dict(QUOTE, optionid=i, **v) for i, v in enumerate(variants, 2)])
    before = {p: fingerprint(p) for p in raw.rglob("*.gz")}
    m = build(raw, out, DAY, NEXT)
    assert before == {p: fingerprint(p) for p in raw.rglob("*.gz")}
    assert m["options"]["rows"] == 14
    assert m["options"]["other_secid"] == 1
    assert m["options"]["nonstandard"] == 4
    assert m["options"]["invalid_iv"] == 4
    assert m["options"]["missing_iv"] == 1
    assert m["coverage"]["missing_options"] == [NEXT.isoformat()]
    assert m["underlying"]["inconsistent_ohlc"] == 1
    assert m["underlying"]["rows"] == 2
    for kind in HEADERS:
        assert m[kind]["duplicates"] == 1
    with duckdb.connect() as db:
        rows = db.execute("""SELECT strike, mid, iv, delta, last_date, dte, crossed, zero_bid
                             FROM read_parquet(?) ORDER BY optionid""",
                          [str(out / "options/2024.parquet")]).fetchall()
    assert rows[0][:6] == (100.5, 2.5, 0.25, 0.5, None, 30)
    assert rows[1][-1] and rows[2][-2]
    assert all(row[1] is None for row in rows[1:8])
    assert all(row[1:4] == (2.5, None, None) for row in rows[8:13])
    assert rows[-1][1] == 2 and rows[-1][4:6] == (None, 0)


def test_asof_does_not_look_ahead(inputs):
    raw, out = inputs
    m = build(raw, out, DAY, NEXT)
    assert m["curves"]["excluded"] == 1
    assert zero_rate(out, date(2024, 1, 2), 10) is None
    assert zero_rate(out, DAY, 10).decimal == pytest.approx(-0.005)
    assert zero_rate(out, DAY, 20).decimal == pytest.approx(0.02)
    assert zero_rate(out, DAY, 20).curve_date == date(2024, 1, 2)
    assert zero_rate(out, NEXT, 20) is None  # no mixing tenors from other dates
    assert zero_rate(out, date(2024, 1, 15), 20) is None
    assert m["dividends"]["rows"] == 3
    assert m["dividends"]["missing_declare"] == 2
    assert realized_dividends(out, date(2024, 1, 5)) == []
    assert realized_dividends(out, date(2024, 1, 6)) == [(DAY, date(2024, 1, 5), 1.0)]
    assert len(realized_dividends(out, date(2024, 2, 3))) == 2


@pytest.mark.parametrize("changes, message", [
    (dict(best_bid=1), "conflicting duplicate"),
    (dict(exdate="1900-01-01"), "invalid identity"),
    (dict(date=""), "missing quote date|invalid identity"),
    (dict(optionid=None), "invalid identity"),
])
def test_refuse_ambiguous_inputs(inputs, changes, message):
    raw, out = inputs
    write(raw / "options/b.csv.gz", "options", [dict(QUOTE, **changes)])
    with pytest.raises(ValueError, match=message):
        build(raw, out, DAY, NEXT)
    assert not out.exists()


def test_drift_and_integrity(inputs):
    raw, out = inputs
    with pytest.raises(ValueError, match="inside raw"):
        build(raw, raw / "bad", DAY, NEXT)
    m = build(raw, out, DAY, NEXT)
    assert verify(raw, out, m) == m
    with pytest.raises(FileExistsError):
        build(raw, out, DAY, NEXT)
    with pytest.raises(ValueError, match="manifest mismatch"):
        verify(raw, out, dict(m, secid=0))
    (out / "curves.parquet").write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="Checksum"):
        verify(raw, out, m)
    with gzip.open(raw / "options/a.csv.gz", "wt") as stream:
        stream.write("date,unexpected\n")
    with pytest.raises(ValueError, match="header mismatch"):
        build(raw, out.parent / "other", DAY, NEXT)


def test_scale_check(inputs):
    raw, out = inputs
    for path in (raw / "options").glob("*.gz"):
        write(path, "options", [dict(QUOTE, strike_price=100)])
    with pytest.raises(ValueError, match="Check units"):
        build(raw, out, DAY, NEXT)
    assert not out.exists()


def test_local_phase_one_snapshot(request):
    """Only the local operator should opt into reading licensed files."""
    if not request.config.getoption("--with-wrds"):
        pytest.skip("Licensed snapshot requires explicit --with-wrds")
    root = Path(__file__).resolve().parents[1]
    out = root / "data/processed/ivydb"
    expected = json.loads((root / "docs/ivydb-manifest.json").read_text())
    m = verify(root / "data/raw", out, expected)
    with duckdb.connect() as db:
        db.execute("SET threads=2; SET memory_limit='512MB'")
        total = 0
        sessions = set()
        for year, n in m["options"]["by_year"].items():
            path = str(out / f"options/{year}.parquet")
            rows, keys, errors = db.execute("""
                SELECT count(*), count(DISTINCT (date, optionid)),
                       countif(secid != 109820 OR year(date) != ?
                           OR abs(strike * 1000 - strike_price) > 1e-7
                           OR dte < 0 OR last_date > date
                           OR iv <= 0 OR NOT isfinite(iv)
                           OR usable_quote IS DISTINCT FROM (mid IS NOT NULL)
                           OR (usable_quote AND (best_offer < best_bid OR best_bid <= 0
                               OR contract_size != 100 OR ss_flag != '0')))
                FROM read_parquet(?)
            """, [int(year), path]).fetchone()
            assert rows == keys == n
            assert errors == 0
            total += rows
            sessions.update(d for d, in db.execute(
                "SELECT DISTINCT date FROM read_parquet(?)", [path]
            ).fetchall())
        assert total == 13_195_456 and len(sessions) == 5193
        assert min(sessions) == date(2005, 1, 10) and max(sessions) == date(2025, 8, 29)
        closes = db.execute("""SELECT date FROM read_parquet(?)
                               WHERE secid=109820 AND close > 0""",
                            [str(out / "underlying.parquet")]).fetchall()
        assert sessions <= {d for d, in closes}
        curves = db.execute("""SELECT date, min(days), max(days),
                               max(abs(rate_decimal * 100 - rate_pct))
                               FROM read_parquet(?) GROUP BY date ORDER BY date""",
                            [str(out / "curves.parquet")]).fetchall()
        assert all(error < 1e-10 for _, _, _, error in curves)
        # Confirm every session has a recent, strictly prior 30-day bracket.
        index = -1
        for session in sorted(sessions):
            while index + 1 < len(curves) and curves[index + 1][0] < session:
                index += 1
            obs, low, high, _ = curves[index]
            assert 0 < (session - obs).days <= 7 and low <= 30 <= high
        assert zero_rate(out, date(2007, 11, 13), 30).curve_date == date(2007, 11, 9)
        assert len(realized_dividends(out, date(2025, 8, 29))) == 87
