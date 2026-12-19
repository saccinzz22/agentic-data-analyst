"""Provision a separate private PostgreSQL cluster. Never repurpose an existing server."""

import argparse
import os
import secrets
import subprocess
from pathlib import Path

from dotenv import set_key
from psycopg import sql
from sqlalchemy import create_engine

from analyst.config import LOCAL, ROOT, db_url

BIN = Path(os.environ.get("PG_BIN", LOCAL / "pg/bin"))
DATA = LOCAL / "pgdata"
OWNER = LOCAL / "owner.password"


def run(binary, *args, check=True):
    return subprocess.run([BIN / binary, "-D", DATA, *args], check=check).returncode


def initialize():
    env = ROOT / ".env"
    if not env.exists():
        env.write_bytes((ROOT / ".env.example").read_bytes())
    env.chmod(0o600)
    if not os.getenv("ANALYST_PASSWORD"):
        if DATA.exists():
            raise RuntimeError("Existing cluster needs its original .env reader password.")
        os.environ["ANALYST_PASSWORD"] = secrets.token_urlsafe(32)
        set_key(env, "ANALYST_PASSWORD", os.environ["ANALYST_PASSWORD"])
    if not DATA.exists():
        if not OWNER.exists():
            OWNER.write_text(secrets.token_urlsafe(32) + "\n")
        run(
            "initdb",
            "-U",
            "olist_owner",
            "--encoding=UTF8",
            "--locale=C",
            "--auth=scram-sha-256",
            f"--pwfile={OWNER}",
        )
    if not OWNER.exists():
        raise RuntimeError("Missing local owner credentials. Refusing to change the cluster.")


def provision():
    server = create_engine(db_url(admin=True, db="postgres"), isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        query = conn.exec_driver_sql
        if Path(query("SHOW data_directory").scalar_one()).resolve() != DATA.resolve():
            raise RuntimeError("Wrong cluster")
        if not query("SELECT 1 FROM pg_database WHERE datname='olist'").scalar():
            query("CREATE DATABASE olist")
        if not query("SELECT 1 FROM pg_roles WHERE rolname='olist_reader'").scalar():
            # Compose a quoted literal on the driver connection, never in a command line.
            with conn.connection.driver_connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL(
                        "CREATE ROLE olist_reader LOGIN NOSUPERUSER NOCREATEDB "
                        "NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD {}"
                    ).format(sql.Literal(os.environ["ANALYST_PASSWORD"]))
                )
        query("ALTER ROLE olist_reader SET default_transaction_read_only = on")
        query("ALTER ROLE olist_reader SET statement_timeout = '5s'")
        query("ALTER ROLE olist_reader SET temp_file_limit = '64MB'")
        query("ALTER ROLE olist_reader SET search_path = pg_catalog, bi")
        for database in ("postgres", "template1", "olist"):
            query(f"REVOKE ALL ON DATABASE {database} FROM PUBLIC")
        query("GRANT CONNECT ON DATABASE olist TO olist_reader")
    with create_engine(db_url(admin=True)).begin() as conn:
        conn.exec_driver_sql("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS bi AUTHORIZATION olist_owner")
        conn.exec_driver_sql("GRANT USAGE ON SCHEMA bi TO olist_reader")
    with create_engine(db_url()).connect() as conn:
        print(
            "Connected as",
            conn.exec_driver_sql("SELECT current_user").scalar_one(),
            "read-only:",
            conn.exec_driver_sql("SHOW transaction_read_only").scalar_one(),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "stop", "status"])
    action = parser.parse_args().action
    os.umask(0o077)
    LOCAL.mkdir(exist_ok=True)
    if action != "start":
        run("pg_ctl", action)
        return
    initialize()
    if run("pg_ctl", "status", check=False) != 0:
        options = (
            f"-p {db_url().port} -h 127.0.0.1 -c unix_socket_directories='' -c max_connections=20"
        )
        run("pg_ctl", "-l", LOCAL / "postgres.log", "-o", options, "-w", "start")
    provision()


if __name__ == "__main__":
    main()
