"""The database seam — the one module that owns database access.

Engine and collectors are both just callers. Responsibilities:

- DSN resolution at CALL time, loudly (no import-time freezing, ever).
- Connection creation (plain connect-per-call — no pooling by design).
- County-scoped property reads/writes on the (county_id, parcel_id)
  composite key (ADR-0003).
- One checkpoint format (JSON under .checkpoints/, atomic writes).
- The dry-run commit guard shared by every collector.

Callers pass ``conn`` into query/update helpers — the interface is the
test surface; nothing here caches global state beyond env reads.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

import psycopg2
import psycopg2.extras

__all__ = [
    "DatabaseNotConfigured",
    "db_dsn",
    "get_conn",
    "select_missing",
    "batch_update",
    "commit_unless",
    "load_checkpoint",
    "save_checkpoint",
]

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


class DatabaseNotConfigured(RuntimeError):
    """Raised when no DSN is available — operators must be explicit."""


def db_dsn() -> str:
    """Resolve the target DSN at call time — never a hardcoded default.

    Reads DB_DSN, then DATABASE_URL (the repo .env convention). Raises
    loudly instead of guessing a target (e.g. localhost sample stack).
    """
    dsn = os.getenv("DB_DSN") or os.getenv("DATABASE_URL")
    if not dsn:
        raise DatabaseNotConfigured(
            "No database configured: set DATABASE_URL (or DB_DSN) before running — "
            "export it from the repo .env rather than hardcoding a target"
        )
    return dsn


def get_conn(dsn: Optional[str] = None) -> psycopg2.extensions.connection:
    """Open a connection; DSN resolved at call time when not given."""
    return psycopg2.connect(dsn or db_dsn())


def _check_column(column: str) -> str:
    if not _IDENTIFIER.match(column):
        raise ValueError(f"Invalid column identifier: {column!r}")
    return column


def select_missing(
    conn: psycopg2.extensions.connection,
    column: str,
    county_id: str,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Parcels of one county where ``column`` is still NULL (ADR-0003 scoped).

    Returns [{'id': ..., 'parcel_id': ...}, ...] in RealDictRow form.
    """
    _check_column(column)
    sql = (
        f"SELECT id, parcel_id FROM properties "
        f"WHERE county_id = %s AND {column} IS NULL"
    )
    params: List[Any] = [county_id]
    if limit is not None:
        sql += " LIMIT %s"
        params.append(limit)
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]


def batch_update(
    conn: psycopg2.extensions.connection,
    updates: Sequence[Dict[str, Any]],
    columns: Iterable[str],
    county_id: Optional[str] = None,
) -> int:
    """Batched county-scoped UPDATE of properties rows.

    ``updates`` is a sequence of dicts, each containing every column in
    ``columns`` plus an ``id`` key (the properties.id primary key). When
    ``county_id`` is given the WHERE clause is additionally scoped to that
    county so a stale id can never touch another county's row. Does NOT
    commit — pair with :func:`commit_unless`.
    """
    columns = list(columns)
    for c in columns:
        _check_column(c)
    if not updates:
        return 0
    set_sql = ", ".join(f"{c} = %s" for c in columns)
    where_sql = "id = %s"
    if county_id is not None:
        where_sql += " AND county_id = %s"
    sql = f"UPDATE properties SET {set_sql} WHERE {where_sql}"
    rows = []
    for u in updates:
        params = [u[c] for c in columns] + [u["id"]]
        if county_id is not None:
            params.append(county_id)
        rows.append(tuple(params))
    with conn.cursor() as cur:
        psycopg2.extras.execute_batch(cur, sql, rows)
        return cur.rowcount


def commit_unless(conn: psycopg2.extensions.connection, dry_run: bool) -> bool:
    """The collector dry-run ritual: commit, or roll everything back."""
    if dry_run:
        conn.rollback()
        return False
    conn.commit()
    return True


def _checkpoint_dir() -> Path:
    override = os.getenv("PROPTOIT_CHECKPOINT_DIR")
    if override:
        return Path(override)
    # Repo root when run from a checkout; package dir's parent when installed.
    return Path(__file__).resolve().parents[1] / ".checkpoints"


def checkpoint_path(name: str) -> Path:
    """One format, one place: .checkpoints/<name>.json at the repo root."""
    if not _IDENTIFIER.match(name):
        raise ValueError(f"Invalid checkpoint name: {name!r}")
    return _checkpoint_dir() / f"{name}.json"


def load_checkpoint(name: str) -> Dict[str, Any]:
    path = checkpoint_path(name)
    if not path.exists():
        return {}
    return json.loads(path.read_text())


def save_checkpoint(name: str, data: Dict[str, Any]) -> Path:
    path = checkpoint_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True, default=str))
    tmp.replace(path)
    return path
