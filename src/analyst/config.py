"""Only read the application settings. The administrative password stays separate."""

from os import getenv
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import URL

ROOT = Path(__file__).resolve().parents[2]
LOCAL = ROOT / ".local"
RAW = ROOT / "data/raw"
PROCESSED = ROOT / "data/processed"
load_dotenv(ROOT / ".env")


def db_url(*, admin=False, db="olist") -> URL:
    password = (
        (LOCAL / "owner.password").read_text().strip() if admin else getenv("ANALYST_PASSWORD")
    )
    if not password:
        raise RuntimeError("Run scripts/local_postgres.py start to configure the local database.")
    return URL.create(
        "postgresql+psycopg",
        username="olist_owner" if admin else "olist_reader",
        password=password,
        host="127.0.0.1",
        port=int(getenv("PGPORT", "55432")),
        database=db,
        query={"connect_timeout": "5", "sslmode": "disable"},
    )
