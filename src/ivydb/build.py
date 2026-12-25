"""Stream the WRDS extracts into a validated, yearly Parquet dataset."""

import hashlib
import json
import tempfile
from datetime import date
from pathlib import Path

import duckdb
import exchange_calendars as xc

from . import schema
from .schema import SECID, literal

TABLES = {
    "underlying": ("spy_underlying.csv.gz", "date", schema.UNDERLYING),
    "curves": ("zero_curve.csv.gz", "date, days", schema.CURVES),
    "dividends": ("distributions.csv.gz", "record_date, seq_num", schema.DIVIDENDS),
}
OPTION_KEY = "date, optionid"
START = date(2005, 1, 1)
END = date(2025, 8, 29)


def fingerprint(path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"bytes": path.stat().st_size, "sha256": digest}


def record(db, query):
    result = db.execute(query)
    return dict(zip([col[0] for col in result.description], result.fetchone()))


def summary(db, table, field="date"):
    return record(db, f"""SELECT count(*) AS rows, min({field}) AS first_date,
                        max({field}) AS last_date FROM {table}""")


def prepare(db, table, key, kind):
    """One security per table. Never pick an arbitrary winner on a key conflict."""
    where = "" if kind == "curves" else f"WHERE secid = {SECID}"
    db.execute(f"CREATE OR REPLACE TEMP VIEW selected AS SELECT * FROM {table} {where}")
    invalid = " OR ".join(f"{name} IS NULL" for name in key.split(", "))
    invalid += f" OR {schema.clean_date(key.split(',')[0])} IS NULL"
    if kind == "options":
        invalid += f""" OR optionid <= 0 OR cp_flag IS NULL OR cp_flag NOT IN ('C', 'P')
                    OR strike_price IS NULL OR strike_price <= 0
                    OR {schema.clean_date('exdate')} IS NULL OR exdate < date"""
    if db.execute(f"SELECT 1 FROM selected WHERE {invalid} LIMIT 1").fetchone():
        raise ValueError(f"{kind}: invalid identity, date or contract terms")

    duplicate_keys = f"SELECT {key} FROM selected GROUP BY {key} HAVING count(*) > 1"
    copies = 0
    if db.execute(duplicate_keys + " LIMIT 1").fetchone():
        db.execute("CREATE OR REPLACE TEMP TABLE dedup AS SELECT DISTINCT * FROM selected")
        conflict = db.execute(f"""SELECT {key} FROM dedup GROUP BY {key}
                                   HAVING count(*) > 1 LIMIT 1""").fetchone()
        if conflict:
            raise ValueError(f"{kind}: conflicting duplicate key {conflict}")
        copies = db.execute("SELECT count(*) - (SELECT count(*) FROM dedup) FROM selected").fetchone()[0]
    rows = "dedup" if copies else "selected"
    db.execute(f"CREATE OR REPLACE TEMP VIEW unique_rows AS SELECT * FROM {rows}")
    return copies


def write_table(db, path, query, key):
    db.execute(f"""COPY ({query} ORDER BY {key}) TO {literal(path)}
                   (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 65536)""")
    return f"read_parquet({literal(path)})"


def reference_tables(db, raw, out, manifest):
    for kind, (name, key, query) in TABLES.items():
        path = raw / name
        db.execute(f"CREATE OR REPLACE TEMP TABLE input AS SELECT * FROM {schema.source(path, kind)}")
        field = key.split(",")[0]
        source_info = fingerprint(path) | summary(db, "input", field)
        manifest["sources"][name] = source_info
        copies = prepare(db, "input", key, kind)
        selected = summary(db, "unique_rows", field)["rows"]
        info = {"duplicates": copies, "other_secid": source_info["rows"] - selected - copies}
        if kind == "dividends":
            info.update(record(db, """SELECT countif(cancel_flag='1') AS cancelled,
                countif(amount <= 0 AND cancel_flag='0') AS nonpositive_active,
                countif(declare_date=DATE '1900-01-01') AS placeholder_declare,
                countif(ex_date=DATE '1900-01-01') AS placeholder_ex,
                countif(payment_date=DATE '1900-01-01') AS placeholder_payment FROM unique_rows"""))
        data = write_table(db, out / f"{kind}.parquet", query, key)
        db.execute(f"CREATE TEMP VIEW {kind} AS SELECT * FROM {data}")
        info.update(summary(db, kind, field))
        info["excluded"] = selected - info["rows"]
        if not info["rows"]:
            raise ValueError(f"No usable {kind}")
        manifest[kind] = info
    manifest["underlying"].update(record(db, """SELECT countif(NOT ohlc_ok) AS inconsistent_ohlc,
        countif(close IS NULL) AS missing_close FROM underlying"""))
    manifest["curves"].update(record(db, """SELECT count(DISTINCT date) AS dates,
        min(days) AS min_days, max(days) AS max_days, min(rate_pct) AS min_pct,
        max(rate_pct) AS max_pct FROM curves"""))
    manifest["dividends"].update(record(db, """SELECT countif(declare_date IS NULL) AS missing_declare,
        countif(realized_on IS NULL) AS unavailable, countif(distr_type='5') AS special
        FROM dividends"""))


def stage_options(db, raw, work, manifest):
    # A gzip stream is expensive to rewind. Partition once, then check keys
    # across *all* source files for each year (including boundary overlaps).
    paths = sorted((raw / "options").glob("*.csv.gz"))
    if not paths:
        raise ValueError("No option files")
    for number, path in enumerate(paths):
        name = path.relative_to(raw).as_posix()
        print(f"Reading {name}", flush=True)
        target = work / str(number)
        db.execute(f"""COPY (SELECT *, year(date) AS yr FROM {schema.source(path, 'options')})
                       TO {literal(target)} (FORMAT parquet, PARTITION_BY (yr))""")
        files = literal(target / "*" / "*.parquet")
        info = summary(db, f"read_parquet({files})")
        if not info["rows"] or (target / "yr=NULL").exists():
            raise ValueError(f"Empty file or missing quote date in {name}")
        manifest["sources"][name] = fingerprint(path) | info
    return sorted({p.name for p in work.glob("*/yr=*")})


def option_tables(db, raw, work, out, manifest):
    destination = out / "options"
    destination.mkdir()
    years = stage_options(db, raw, work, manifest)
    info = {"duplicates": 0, "other_secid": 0, "by_year": {}}
    for partition in years:
        files = literal(work / "*" / partition / "*.parquet")
        table = f"read_parquet({files}, hive_partitioning=false)"
        info["other_secid"] += db.execute(
            f"SELECT count(*) FROM {table} WHERE secid IS DISTINCT FROM {SECID}"
        ).fetchone()[0]
        copies = prepare(db, table, OPTION_KEY, "options")
        info["duplicates"] += copies
        year = int(partition.split("=")[1])
        count = summary(db, "unique_rows")["rows"]
        if count:
            data = write_table(db, destination / f"{year}.parquet", schema.OPTIONS, OPTION_KEY)
            info["by_year"][str(year)] = summary(db, data)["rows"]
            if info["by_year"][str(year)] != count:
                raise ValueError(f"Option count mismatch for {year}")
    db.execute(f"CREATE TEMP VIEW options AS SELECT * FROM read_parquet({literal(destination / '*.parquet')})")
    info.update(summary(db, "options"))
    info.update(record(db, """SELECT count(DISTINCT date) AS dates,
        countif(iv_missing) AS missing_iv, countif(iv_invalid) AS invalid_iv,
        countif(iv > 3) AS iv_above_three,
        countif(iv IS NOT NULL AND delta IS NULL) AS iv_without_delta,
        countif(usable_quote AND best_bid = best_offer) AS locked_quotes,
        countif(crossed) AS crossed, countif(zero_bid) AS zero_bid,
        countif(NOT valid_sides) AS invalid_sides,
        countif(NOT standard_contract) AS nonstandard,
        countif(usable_quote) AS usable_quotes,
        countif(usable_quote AND iv IS NOT NULL) AS usable_with_iv,
        countif(last_date IS NULL) AS missing_last_trade,
        countif(volume IS NULL) AS missing_volume,
        countif(open_interest IS NULL) AS missing_open_interest,
        countif(dte=0) AS same_day_expiry
        FROM options"""))
    info["multipliers"] = {str(size): n for size, n in db.execute(
        "SELECT contract_size, count(*) FROM options GROUP BY contract_size"
    ).fetchall()}
    raw_count = sum(v["rows"] for k, v in manifest["sources"].items() if k.startswith("options/"))
    if raw_count != info["rows"] + info["duplicates"] + info["other_secid"]:
        raise ValueError("Unreconciled option rows")
    manifest["options"] = info


def coverage(db, start, end):
    def dates(table):
        return {r[0] for r in db.execute(f"SELECT DISTINCT date FROM {table}").fetchall()}

    spot = dates("underlying WHERE close IS NOT NULL")
    quotes = dates("options")
    curves = dates("curves")
    first = min(start, min(spot), min(curves))
    sessions = set(xc.get_calendar("XNYS", start=first, end=end).sessions.date)
    requested = {d for d in sessions if d >= start}
    gaps = {
        "missing_options": requested - quotes, "unexpected_options": quotes - requested,
        "missing_spot": sessions - spot, "unexpected_spot": spot - sessions,
        "missing_curves": sessions - curves, "extra_curves": curves - sessions,
        "options_without_spot": quotes - spot, "options_without_same_day_curve": quotes - curves,
    }
    # Daily sanity check independent of unit conversion. A 1000x scaling
    # error should fail even if every record is internally consistent.
    far = db.execute("""SELECT o.date FROM options o JOIN underlying u USING (date)
        WHERE standard_contract AND u.close IS NOT NULL GROUP BY o.date
        HAVING min(abs(o.strike / u.close - 1)) > 0.20""").fetchall()
    if far:
        raise ValueError(f"No standard strike near spot on {len(far)} days. Check units")
    return {"start": start, "end": end, "expected_sessions": len(requested),
            **{key: sorted(values) for key, values in gaps.items()}}


def check_snapshot(manifest, expected):
    """Compare the metadata contract, independent of Parquet binary encoding."""
    # Exact observed rate extrema stay in the private local manifest only.
    if "curves" in manifest and "min_pct" not in expected.get("curves", {}):
        public = {k: v for k, v in manifest["curves"].items() if k not in {"min_pct", "max_pct"}}
        manifest = dict(manifest, curves=public)
    mismatches = sorted(k for k in expected if manifest.get(k) != expected[k])
    if mismatches:
        raise ValueError(f"Phase 1 manifest mismatch in {', '.join(mismatches)}")


def verify(raw: Path, dataset: Path, expected):
    manifest = json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))
    check_snapshot(manifest, expected)
    for root, pattern, section in [(raw, "*.csv.gz", "sources"), (dataset, "*.parquet", "outputs")]:
        actual = {p.relative_to(root).as_posix() for p in root.rglob(pattern)}
        if actual != set(manifest[section]):
            raise ValueError(f"Unexpected file inventory in {root}")
        for name in sorted(actual):
            meta = manifest[section][name]
            if fingerprint(root / name) != {k: meta[k] for k in ("bytes", "sha256")}:
                raise ValueError(f"Checksum mismatch in {name}")
    return manifest


def build(raw: Path, destination: Path, start=START, end=END, expected=None):
    """Only publish complete builds. Never edit an input or an existing dataset."""
    if destination.resolve().is_relative_to(raw.resolve()):
        raise ValueError("Output cannot be inside raw/")
    if destination.exists():
        raise FileExistsError(destination)
    if expected is not None:
        names = {p.relative_to(raw).as_posix() for p in raw.rglob("*.csv.gz")}
        if names != set(expected["sources"]):
            raise ValueError("Expected the six Phase 1 WRDS extracts. Check the raw inventory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    manifest = {"source": "OptionMetrics IvyDB US via Cornell WRDS", "secid": SECID,
                "duckdb": duckdb.__version__, "exchange_calendars": xc.__version__,
                "sources": {}, "headers": schema.HEADERS}
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        work = Path(temporary)
        out = work / "dataset"
        out.mkdir()
        with duckdb.connect() as db:
            db.execute(f"SET temp_directory={literal(work / 'spill')}")
            db.execute("SET threads=2; SET memory_limit='768MB'; SET preserve_insertion_order=false")
            reference_tables(db, raw, out, manifest)
            option_tables(db, raw, work, out, manifest)
            manifest["coverage"] = coverage(db, start, end)
            manifest["schemas"] = {
                kind: {r[0]: r[1] for r in db.execute(f"DESCRIBE {kind}").fetchall()}
                for kind in schema.HEADERS
            }
        manifest["outputs"] = {p.relative_to(out).as_posix(): fingerprint(p)
                               for p in sorted(out.rglob("*.parquet"))}
        payload = json.dumps(manifest, default=str, sort_keys=True, indent=2) + "\n"
        if expected is not None:
            check_snapshot(json.loads(payload), expected)
        (out / "manifest.json").write_text(payload, encoding="utf-8")
        out.rename(destination)
    return json.loads(payload)
