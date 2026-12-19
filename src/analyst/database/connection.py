"""All generated and reference SQL goes through the same one-query boundary."""

from dataclasses import dataclass
from time import perf_counter

from psycopg import Error as PsycopgError
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import DBAPIError

from analyst.config import db_url
from analyst.database.schema import TABLES
from analyst.guardrails.sql_validator import validate


@dataclass(frozen=True)
class Result:
    columns: tuple[str, ...]
    rows: list[tuple]
    elapsed_ms: float
    truncated: bool
    executed_sql: str


class QueryFailure(RuntimeError):
    def __init__(self, code, duration, position=None):
        self.code = code
        self.position = position
        self.elapsed_ms = duration
        super().__init__(f"PostgreSQL {code}")


class Reader:
    def __init__(self, max_rows=500, timeout_ms=5000):
        if not (1 <= max_rows <= 500 and 1 <= timeout_ms <= 5000):
            raise ValueError("Invalid query limits")
        self.max_rows = int(max_rows)
        self.timeout_ms = int(timeout_ms)
        self.engine = create_engine(db_url(), pool_pre_ping=True, hide_parameters=True)
        with self.engine.connect() as conn:
            ok = conn.exec_driver_sql("""
                SELECT current_user='olist_reader' AND current_setting('transaction_read_only')='on'
                AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
                AND NOT has_database_privilege(current_database(),'CREATE,TEMP')
                AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=r.oid)
                AND NOT EXISTS (SELECT 1 FROM pg_namespace WHERE has_schema_privilege(oid,'CREATE'))
                AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='bi' AND (c.relowner=r.oid OR
                    has_table_privilege(c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES')))
                FROM pg_roles r WHERE rolname=current_user
            """).scalar_one()
            if not ok:
                raise RuntimeError("Reader role is not restricted")

    def available_tables(self) -> list[str]:
        live = set(inspect(self.engine).get_table_names(schema="bi"))
        return [name for name in TABLES if name in live]

    def schema(self, names: tuple[str, ...] | None = None) -> str:
        selected = tuple(TABLES) if names is None else names
        if not selected or set(selected) - TABLES.keys():
            raise ValueError("Select only permitted analytical tables")
        inspector = inspect(self.engine)
        lines = []
        for name in selected:
            table = TABLES[name]
            columns = inspector.get_columns(name, schema="bi")
            if [col["name"] for col in columns] != table.columns.keys():
                raise RuntimeError("Column drift in " + name)
            pk = inspector.get_pk_constraint(name, schema="bi")["constrained_columns"]
            fks = inspector.get_foreign_keys(name, schema="bi")
            actual_keys = {
                (
                    tuple(fk["constrained_columns"]),
                    fk["referred_table"],
                    tuple(fk["referred_columns"]),
                )
                for fk in fks
            }
            expected_keys = {
                ((fk.parent.name,), fk.column.table.name, (fk.column.name,))
                for fk in table.foreign_keys
            }
            if pk != table.primary_key.columns.keys() or actual_keys != expected_keys:
                raise RuntimeError("Key mismatch in " + name)
            fields = ", ".join(f"{c['name']} {c['type']}" for c in columns)
            lines.append(f"{name}({fields}) PK({','.join(pk)})")
        return "\n".join(lines)

    def execute(self, source: str) -> Result:
        safe = validate(source)
        started = perf_counter()
        try:
            with self.engine.connect() as conn:
                sql = conn.exec_driver_sql
                sql("SET TRANSACTION READ ONLY")
                sql("SET LOCAL search_path = pg_catalog, bi")
                sql(f"SET LOCAL statement_timeout = {self.timeout_ms}")
                sql("SET LOCAL lock_timeout = '1s'")
                # No driver placeholders or client-side interpolation of database values.
                with conn.connection.driver_connection.cursor() as cursor:
                    cursor.execute(f"SELECT * FROM ({safe}) AS guarded LIMIT {self.max_rows + 1}")
                    columns = tuple(c.name for c in cursor.description)
                    rows = cursor.fetchall()
        except (DBAPIError, PsycopgError) as exc:
            original = getattr(exc, "orig", exc)
            raise QueryFailure(
                getattr(original, "sqlstate", None) or "connection",
                (perf_counter() - started) * 1000,
                getattr(getattr(original, "diag", None), "statement_position", None),
            ) from None
        return Result(
            columns,
            rows[: self.max_rows],
            (perf_counter() - started) * 1000,
            len(rows) > self.max_rows,
            safe,
        )
