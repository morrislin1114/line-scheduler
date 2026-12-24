"""line_files / ibon_jobs persistence, TTL cleanup, and dual-DB SQL."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.storage import ShiftStore


def _store(tmp_path: Path) -> ShiftStore:
    return ShiftStore(tmp_path / "ibon.db")


def test_line_files_roundtrip_and_chat_filter(tmp_path: Path):
    store = _store(tmp_path)
    store.save_line_file(
        "m1",
        "G1",
        "file",
        file_name="a.pdf",
        file_size=12,
    )
    found = store.get_line_file("m1", chat_id="G1")
    assert found is not None
    assert found["file_name"] == "a.pdf"
    assert found["file_size"] == 12
    assert store.get_line_file("m1", chat_id="OTHER") is None
    image = store.get_line_file("missing")
    assert image is None
    store.save_line_file("img1", "G1", "image", file_name=None, file_size=None)
    saved = store.get_line_file("img1")
    assert saved is not None
    assert saved["file_name"] is None
    assert saved["message_type"] == "image"


def test_line_files_seven_day_cleanup(tmp_path: Path):
    store = _store(tmp_path)
    store.save_line_file("old", "G1", "file", file_name="old.pdf", file_size=1)
    store.save_line_file("fresh", "G1", "file", file_name="fresh.pdf", file_size=1)
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute(
            "UPDATE line_files SET expires_at = ? WHERE message_id = ?",
            ("2000-01-01T00:00:00.000000+00:00", "old"),
        )
        conn.commit()
    finally:
        conn.close()
    assert store.get_line_file("old") is None
    assert store.get_line_file("fresh") is not None
    conn = sqlite3.connect(store.db_path)
    try:
        ids = {row[0] for row in conn.execute("SELECT message_id FROM line_files")}
    finally:
        conn.close()
    assert "old" not in ids
    assert "fresh" in ids


def test_ibon_jobs_roundtrip_and_media_token_update(tmp_path: Path):
    store = _store(tmp_path)
    store.save_ibon_job(
        "m1",
        "G1",
        "a.pdf",
        "1234567890",
        "2026/12/27 18:00:00",
        "token-a",
    )
    job = store.get_ibon_job("m1")
    assert job is not None
    assert job["pincode"] == "1234567890"
    remaining = job["expires_at"] - datetime.now(timezone.utc)
    assert timedelta(hours=71) < remaining < timedelta(hours=73)
    store.update_ibon_job_media_token("m1", "token-b")
    assert store.get_ibon_job("m1")["media_token"] == "token-b"


def test_ibon_jobs_expired_row_is_removed(tmp_path: Path):
    store = _store(tmp_path)
    store.save_ibon_job("m1", "G1", "a.pdf", "1234567890", "2026/12/20 18:00:00", "tok")
    conn = sqlite3.connect(store.db_path)
    try:
        conn.execute(
            "UPDATE ibon_jobs SET expires_at = ? WHERE quoted_message_id = ?",
            ("2000-01-01T00:00:00.000000+00:00", "m1"),
        )
        conn.commit()
    finally:
        conn.close()
    assert store.get_ibon_job("m1") is None


class _FakeConn:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, sql, params=()):
        self.statements.append(sql)
        return self


def test_postgres_and_sqlite_schema_sql_are_backend_specific():
    sqlite_store = object.__new__(ShiftStore)
    sqlite_store.backend = "sqlite"
    sqlite_conn = _FakeConn()
    sqlite_store._ensure_line_files(sqlite_conn)
    sqlite_store._ensure_ibon_jobs(sqlite_conn)
    sqlite_sql = "\n".join(sqlite_conn.statements)
    assert "created_at TEXT NOT NULL" in sqlite_sql
    assert "expires_at TEXT NOT NULL" in sqlite_sql
    assert "BYTEA" not in sqlite_sql
    assert "TIMESTAMPTZ" not in sqlite_sql

    pg_store = object.__new__(ShiftStore)
    pg_store.backend = "postgres"
    pg_conn = _FakeConn()
    pg_store._ensure_line_files(pg_conn)
    pg_store._ensure_ibon_jobs(pg_conn)
    pg_sql = "\n".join(pg_conn.statements)
    assert "TIMESTAMPTZ NOT NULL" in pg_sql
    assert "file_size INTEGER" in pg_sql
    assert sqlite_store._ph() == "?"
    assert pg_store._ph() == "%s"


def test_postgres_timestamp_helper_keeps_datetime():
    store = object.__new__(ShiftStore)
    store.backend = "postgres"
    now = datetime.now(timezone.utc)
    assert store._media_timestamp(now) == now.astimezone(timezone.utc)
    store.backend = "sqlite"
    stamped = store._media_timestamp(now)
    assert isinstance(stamped, str)
    assert stamped.endswith("+00:00")
