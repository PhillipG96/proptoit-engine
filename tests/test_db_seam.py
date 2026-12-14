"""Tests for the database seam (proptoit.db).

Pure unit tests for DSN policy and SQL construction, plus a live round-trip
against the sample stack (auto-skipped when it is unreachable) that always
rolls back — no persisted mutations.
"""
import json
import os

import psycopg2
import pytest

from proptoit import db


# ─── DSN policy: call-time, loud ───────────────────────────────────────────

def test_db_dsn_raises_loudly_when_unset(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DB_DSN", raising=False)
    with pytest.raises(db.DatabaseNotConfigured):
        db.db_dsn()


def test_db_dsn_prefers_db_dsn_over_database_url(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://from-database-url")
    monkeypatch.setenv("DB_DSN", "postgres://from-db-dsn")
    assert db.db_dsn() == "postgres://from-db-dsn"


def test_db_dsn_resolves_at_call_time(monkeypatch):
    """The old bug: DSN frozen at import. Now env changes are seen."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DB_DSN", raising=False)
    with pytest.raises(db.DatabaseNotConfigured):
        db.db_dsn()
    monkeypatch.setenv("DATABASE_URL", "postgres://late-binding")
    assert db.db_dsn() == "postgres://late-binding"


# ─── SQL construction guards ───────────────────────────────────────────────

def test_select_missing_rejects_non_identifier_column():
    with pytest.raises(ValueError):
        db._check_column("id; DROP TABLE properties")


def test_batch_update_rejects_bad_column():
    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class FakeConn:
        def cursor(self):
            return FakeCursor()

    with pytest.raises(ValueError):
        db.batch_update(FakeConn(), [{"id": 1}], ["parcel_id; DROP"], county_id="hamilton")


# ─── Checkpoints: one format, atomic writes ───────────────────────────────

def test_checkpoint_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("PROPTOIT_CHECKPOINT_DIR", str(tmp_path))
    assert db.load_checkpoint("test_ckpt") == {}
    db.save_checkpoint("test_ckpt", {"done": ["010A 001"], "count": 2})
    assert json.loads((tmp_path / "test_ckpt.json").read_text())["count"] == 2
    assert db.load_checkpoint("test_ckpt")["done"] == ["010A 001"]
    # atomic write leaves no .tmp litter
    assert not list(tmp_path.glob("*.tmp"))


def test_checkpoint_name_is_identifier_only(tmp_path, monkeypatch):
    monkeypatch.setenv("PROPTOIT_CHECKPOINT_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        db.save_checkpoint("../escape", {})


# ─── Live round-trip against the sample stack (rolls back) ────────────────

def _dsn() -> str | None:
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {}
    envfile = os.path.join(repo, ".env")
    if os.path.exists(envfile):
        for line in open(envfile):
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, _, v = line.partition("=")
                env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env.get("POSTGRES_PASSWORD")


def _sample_dsn() -> str | None:
    pw = _dsn()
    if not pw:
        return None
    return f"postgresql://proptoit:{pw}@localhost:5437/proptoit"


def _skip_unreachable() -> bool:
    dsn = _sample_dsn()
    if not dsn:
        return True
    try:
        conn = psycopg2.connect(dsn, connect_timeout=3)
        conn.close()
        return False
    except Exception:
        return True


@pytest.mark.skipif(_skip_unreachable(), reason="sample stack unreachable")
def test_select_missing_and_batch_update_round_trip():
    """select_missing finds a NULL column, batch_update fills it, rollback
    reverts — proving the county-scoped write path end to end."""
    conn = db.get_conn(_sample_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, parcel_id FROM properties "
                "WHERE county_id = 'hamilton' AND year_built IS NULL LIMIT 1"
            )
            row = cur.fetchone()
        if row is None:
            pytest.skip("no hamilton row with NULL year_built to exercise")
        pid, parcel = row
        rows = db.select_missing(conn, "year_built", "hamilton", limit=1)
        assert rows and rows[0]["parcel_id"] == parcel
        n = db.batch_update(
            conn,
            [{"id": pid, "year_built": 1974, "parcel_id": parcel}],
            ["year_built"],
            county_id="hamilton",
        )
        assert n == 1
        with conn.cursor() as cur:
            cur.execute("SELECT year_built FROM properties WHERE id = %s", (pid,))
            assert cur.fetchone()[0] == 1974
    finally:
        db.commit_unless(conn, dry_run=True)  # always roll back
        conn.close()
