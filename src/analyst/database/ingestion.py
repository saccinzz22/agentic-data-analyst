"""Profile CSVs before transactional first load. Repeats verify, never replace."""

import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

from sqlalchemy import create_engine, inspect

from analyst.config import PROCESSED, RAW, db_url
from analyst.database.schema import TABLES, filename, metadata


def profile(path: Path, table) -> dict:
    columns = list(table.columns.keys())
    keys = [columns.index(k) for k in table.primary_key.columns.keys()]
    seen = set()
    missing = Counter(dict.fromkeys(columns, 0))
    count = duplicates = 0
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, strict=True)
        if next(rows, []) != columns:
            raise ValueError(f"{table.name}: unexpected column names or order")
        for row in rows:
            count += 1
            if len(row) != len(columns):
                raise ValueError(f"{table.name}: malformed row {count}")
            key = tuple(row[i] for i in keys)
            if not all(key):
                raise ValueError(f"{table.name}: missing key")
            duplicates += key in seen
            seen.add(key)
            missing.update(k for k, v in zip(columns, row, strict=True) if v == "")
    if not count or duplicates:
        raise ValueError(f"{table.name}: {count} rows, {duplicates} duplicate keys")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(rows=count, missing=dict(missing), duplicate_keys=duplicates, sha256=digest)


def ingest():
    profiles = {name: profile(RAW / filename(name), table) for name, table in TABLES.items()}
    engine = create_engine(db_url(admin=True))
    with engine.begin() as conn:
        sql = conn.exec_driver_sql
        sql("SELECT pg_advisory_xact_lock(561004)")
        existing = set(inspect(conn).get_table_names(schema="bi"))
        if existing and existing != set(TABLES):
            raise RuntimeError("Unexpected or partial schema. Refusing to modify it.")
        if not existing:
            metadata.create_all(conn, checkfirst=False)
            sql(
                "CREATE TABLE IF NOT EXISTS public.olist_manifest "
                "(name text PRIMARY KEY, sha256 text NOT NULL)"
            )
        for name, table in TABLES.items():
            info = profiles[name]
            if not existing:
                with conn.connection.driver_connection.cursor() as cursor:
                    with cursor.copy(
                        f"COPY bi.{name} FROM STDIN (FORMAT csv, HEADER true)"
                    ) as copy:
                        with (RAW / filename(name)).open("rb") as src:
                            while chunk := src.read(1 << 20):
                                copy.write(chunk)
                sql(f"ANALYZE bi.{name}")
                sql(f"GRANT SELECT ON bi.{name} TO olist_reader")
                sql("INSERT INTO public.olist_manifest VALUES (%s, %s)", (name, info["sha256"]))
            elif (
                sql("SELECT sha256 FROM public.olist_manifest WHERE name=%s", (name,)).scalar()
                != info["sha256"]
            ):
                raise ValueError(f"{name}: source SHA differs from loaded snapshot")
            checks = ", ".join(f"COUNT(*) - COUNT({c.name})" for c in table.c)
            count, *missing = sql(f"SELECT COUNT(*), {checks} FROM bi.{name}").one()
            if count != info["rows"] or missing != list(info["missing"].values()):
                raise ValueError(f"{name}: database counts differ from raw data")
            print(name, count, "rows verified")
        period = sql(
            "SELECT min(order_purchase_timestamp), max(order_purchase_timestamp) FROM bi.orders"
        ).one()
        statuses = dict(
            sql("SELECT order_status, count(*) FROM bi.orders GROUP BY 1 ORDER BY 1").all()
        )
        untranslated = dict(
            sql("""SELECT product_category_name, count(*) FROM bi.products
            LEFT JOIN bi.product_category_name_translation USING(product_category_name)
            WHERE product_category_name_english IS NULL AND product_category_name IS NOT NULL
            GROUP BY 1 ORDER BY 1""").all()
        )
    report = dict(
        tables=profiles,
        purchases=[str(x) for x in period],
        order_status=statuses,
        untranslated_products=untranslated,
    )
    PROCESSED.mkdir(parents=True, exist_ok=True)
    (PROCESSED / "quality.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        "Existing data verified" if existing else "Committed initial load",
        sum(p["rows"] for p in profiles.values()),
    )
    return report
