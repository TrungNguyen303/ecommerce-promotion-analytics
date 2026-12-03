"""SQL Server connection helpers. Credentials come from environment variables (.env, never committed)."""
from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine

from common import ROOT

load_dotenv(ROOT / ".env")

_GO = re.compile(r"^\s*GO\s*;?\s*$", re.IGNORECASE | re.MULTILINE)


def _env(name: str, default: str | None = None) -> str:
    value = os.getenv(name, default)
    if value is None:
        raise RuntimeError(f"Missing environment variable {name}. Copy .env.example to .env and fill it in.")
    return value


def get_engine(database: str | None = None) -> Engine:
    url = URL.create(
        "mssql+pyodbc",
        username=_env("MSSQL_USER"),
        password=_env("MSSQL_PASSWORD"),
        host=_env("MSSQL_SERVER", "localhost"),
        port=int(_env("MSSQL_PORT", "1433")),
        database=database or _env("MSSQL_DATABASE"),
        query={
            "driver": _env("MSSQL_DRIVER", "ODBC Driver 18 for SQL Server"),
            "TrustServerCertificate": _env("MSSQL_TRUST_SERVER_CERTIFICATE", "yes"),
            "Encrypt": "yes",
        },
    )
    # fast_executemany sends parameter arrays in batches instead of one round trip per row.
    return create_engine(url, fast_executemany=True)


def run_sql_file(path: Path, database: str = "master", placeholders: dict[str, str] | None = None) -> int:
    """Execute a T-SQL script split on GO separators, in autocommit mode (CREATE DATABASE cannot run in a transaction).
    `placeholders` replaces {{NAME}} tokens (used for secrets that must not live in the script)."""
    sql = path.read_text(encoding="utf-8")
    for name, value in (placeholders or {}).items():
        sql = sql.replace("{{" + name + "}}", value.replace("'", "''"))   # escape for an N'...' literal
    batches = [b.strip() for b in _GO.split(sql) if b.strip()]
    engine = get_engine(database)
    raw = engine.raw_connection()
    try:
        raw.driver_connection.autocommit = True
        cur = raw.cursor()
        for batch in batches:
            cur.execute(batch)
            while cur.nextset():  # drain result sets so errors in later statements surface
                pass
    finally:
        raw.close()
        engine.dispose()
    return len(batches)
