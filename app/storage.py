"""Shift persistence: PostgreSQL (DATABASE_URL) or SQLite fallback."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, List, Optional, Sequence, Union

from app.models import NewShift, Shift

logger = logging.getLogger(__name__)


class ShiftStore:
    """
    Unified store.

    - If database_url is set → PostgreSQL (Neon / Supabase / Render Postgres)
    - Else → SQLite at database_path (local / simple deploy)
    """

    def __init__(
        self,
        database_path: Optional[Union[Path, str]] = None,
        *,
        database_url: Optional[str] = None,
    ) -> None:
        self.database_url = (database_url or "").strip() or None
        self.db_path = Path(database_path) if database_path else Path("./data/shifts.db")
        self.backend = "postgres" if self.database_url else "sqlite"
        if self.backend == "sqlite":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        logger.info("ShiftStore backend=%s", self.backend)

    def _ph(self) -> str:
        """SQL placeholder for current backend."""
        return "%s" if self.backend == "postgres" else "?"

    @contextmanager
    def _conn(self) -> Iterator[Any]:
        if self.backend == "postgres":
            import psycopg
            from psycopg.rows import dict_row

            conn = psycopg.connect(self.database_url, row_factory=dict_row)
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        else:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            if self.backend == "postgres":
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS shifts (
                        id BIGSERIAL PRIMARY KEY,
                        group_id TEXT NOT NULL,
                        shift_date DATE NOT NULL,
                        start_hour INTEGER NOT NULL,
                        end_hour INTEGER NOT NULL,
                        person_name TEXT NOT NULL,
                        created_by_user_id TEXT NOT NULL,
                        created_by_name TEXT NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_shifts_group_date
                    ON shifts (group_id, shift_date)
                    """
                )
            else:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS shifts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        group_id TEXT NOT NULL,
                        shift_date TEXT NOT NULL,
                        start_hour INTEGER NOT NULL,
                        end_hour INTEGER NOT NULL,
                        person_name TEXT NOT NULL,
                        created_by_user_id TEXT NOT NULL,
                        created_by_name TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_shifts_group_date
                    ON shifts (group_id, shift_date)
                    """
                )
            self._ensure_push_media(conn)
            self._ensure_line_files(conn)
            self._ensure_ibon_jobs(conn)
            self._ensure_group_messages(conn)

    def _ensure_push_media(self, conn: Any) -> None:
        """Temporary images for POST /api/push. Created on startup for both backends."""
        if self.backend == "postgres":
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS push_media (
                    token TEXT PRIMARY KEY,
                    content_type TEXT NOT NULL,
                    data BYTEA NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL
                )
                """
            )
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS push_media (
                    token TEXT PRIMARY KEY,
                    content_type TEXT NOT NULL,
                    data BLOB NOT NULL,
                    expires_at TEXT NOT NULL
                )
                """
            )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_push_media_expires_at
            ON push_media (expires_at)
            """
        )

    def _ensure_line_files(self, conn: Any) -> None:
        """Metadata for recent LINE file/image messages. File bytes are never stored."""
        if self.backend == "postgres":
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS line_files (
                    message_id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    message_type TEXT NOT NULL,
                    file_name TEXT,
                    file_size INTEGER,
                    created_at TIMESTAMPTZ NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL
                )
                """
            )
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS line_files (
                    message_id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    message_type TEXT NOT NULL,
                    file_name TEXT,
                    file_size INTEGER,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                )
                """
            )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_line_files_expires_at
            ON line_files (expires_at)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_line_files_chat_id
            ON line_files (chat_id)
            """
        )

    def _ensure_ibon_jobs(self, conn: Any) -> None:
        """Cached ibon pickup codes for 72-hour reprint deduplication."""
        if self.backend == "postgres":
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ibon_jobs (
                    quoted_message_id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    pincode TEXT NOT NULL,
                    deadline TEXT NOT NULL,
                    media_token TEXT NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                )
                """
            )
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ibon_jobs (
                    quoted_message_id TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    pincode TEXT NOT NULL,
                    deadline TEXT NOT NULL,
                    media_token TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_ibon_jobs_expires_at
            ON ibon_jobs (expires_at)
            """
        )

    def _ensure_group_messages(self, conn: Any) -> None:
        """Recent inbound LINE messages for GET /api/messages. TTL-cleaned."""
        if self.backend == "postgres":
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS group_messages (
                    id BIGSERIAL PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    user_id TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    message_id TEXT UNIQUE,
                    message_type TEXT NOT NULL,
                    text TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMPTZ NOT NULL
                )
                """
            )
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS group_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    user_id TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    message_id TEXT UNIQUE,
                    message_type TEXT NOT NULL,
                    text TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_group_messages_source_created
            ON group_messages (source_id, created_at)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_group_messages_created_at
            ON group_messages (created_at)
            """
        )

    def _row_to_shift(self, row: Any) -> Shift:
        if self.backend == "postgres":
            data = dict(row)
            shift_date = data["shift_date"]
            if isinstance(shift_date, str):
                shift_date = date.fromisoformat(shift_date)
            created_at = data["created_at"]
            if isinstance(created_at, str):
                created_at = datetime.fromisoformat(created_at)
        else:
            data = dict(row)
            shift_date = date.fromisoformat(data["shift_date"])
            created_at = datetime.fromisoformat(data["created_at"])

        return Shift(
            id=int(data["id"]),
            group_id=data["group_id"],
            shift_date=shift_date,
            start_hour=int(data["start_hour"]),
            end_hour=int(data["end_hour"]),
            person_name=data["person_name"],
            created_by_user_id=data["created_by_user_id"],
            created_by_name=data["created_by_name"],
            created_at=created_at,
        )

    def _execute(self, conn: Any, sql: str, params: Sequence[Any] = ()) -> Any:
        if self.backend == "postgres":
            return conn.execute(sql, params)
        return conn.execute(sql, params)

    def add_shift(self, shift: NewShift) -> Shift:
        created_at = datetime.now(timezone.utc)
        ph = self._ph()
        cols = (
            "group_id, shift_date, start_hour, end_hour, "
            "person_name, created_by_user_id, created_by_name, created_at"
        )
        placeholders = ", ".join([ph] * 8)
        date_val: Any = (
            shift.shift_date if self.backend == "postgres" else shift.shift_date.isoformat()
        )
        created_val: Any = (
            created_at if self.backend == "postgres" else created_at.isoformat()
        )
        params = (
            shift.group_id,
            date_val,
            shift.start_hour,
            shift.end_hour,
            shift.person_name,
            shift.created_by_user_id,
            shift.created_by_name,
            created_val,
        )

        with self._conn() as conn:
            if self.backend == "postgres":
                row = self._execute(
                    conn,
                    f"""
                    INSERT INTO shifts ({cols})
                    VALUES ({placeholders})
                    RETURNING *
                    """,
                    params,
                ).fetchone()
                return self._row_to_shift(row)

            cur = self._execute(
                conn,
                f"INSERT INTO shifts ({cols}) VALUES ({placeholders})",
                params,
            )
            shift_id = int(cur.lastrowid)
            row = self._execute(
                conn, f"SELECT * FROM shifts WHERE id = {ph}", (shift_id,)
            ).fetchone()
            return self._row_to_shift(row)

    def list_from_date(
        self,
        group_id: str,
        from_date: date,
        to_date: Optional[date] = None,
        *,
        person_name: Optional[str] = None,
    ) -> List[Shift]:
        """List shifts with shift_date in [from_date, to_date] (inclusive).

        If to_date is None, only lower bound is applied (all future).
        If person_name is set, filter case-insensitively (exact match).
        """
        ph = self._ph()
        from_val: Any = from_date if self.backend == "postgres" else from_date.isoformat()
        clauses = [f"group_id = {ph}", f"shift_date >= {ph}"]
        params: list[Any] = [group_id, from_val]

        if to_date is not None:
            to_val: Any = (
                to_date if self.backend == "postgres" else to_date.isoformat()
            )
            clauses.append(f"shift_date <= {ph}")
            params.append(to_val)

        if person_name is not None:
            clauses.append(f"LOWER(person_name) = LOWER({ph})")
            params.append(person_name)

        where = " AND ".join(clauses)
        sql = f"""
            SELECT * FROM shifts
            WHERE {where}
            ORDER BY shift_date ASC, start_hour ASC, end_hour ASC,
                     person_name ASC, id ASC
        """
        with self._conn() as conn:
            rows = self._execute(conn, sql, tuple(params)).fetchall()
        return [self._row_to_shift(r) for r in rows]

    def delete_latest(
        self,
        group_id: str,
        shift_date: date,
        start_hour: int,
        end_hour: int,
        *,
        person_name: Optional[str] = None,
        created_by_user_id: Optional[str] = None,
    ) -> Optional[Shift]:
        """Delete the latest matching shift."""
        ph = self._ph()
        date_val: Any = (
            shift_date if self.backend == "postgres" else shift_date.isoformat()
        )

        with self._conn() as conn:
            if person_name is not None:
                row = self._execute(
                    conn,
                    f"""
                    SELECT * FROM shifts
                    WHERE group_id = {ph}
                      AND shift_date = {ph}
                      AND start_hour = {ph}
                      AND end_hour = {ph}
                      AND LOWER(person_name) = LOWER({ph})
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (group_id, date_val, start_hour, end_hour, person_name),
                ).fetchone()
            elif created_by_user_id is not None:
                row = self._execute(
                    conn,
                    f"""
                    SELECT * FROM shifts
                    WHERE group_id = {ph}
                      AND shift_date = {ph}
                      AND start_hour = {ph}
                      AND end_hour = {ph}
                      AND created_by_user_id = {ph}
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (group_id, date_val, start_hour, end_hour, created_by_user_id),
                ).fetchone()
            else:
                # Any person on that date/slot (latest one)
                row = self._execute(
                    conn,
                    f"""
                    SELECT * FROM shifts
                    WHERE group_id = {ph}
                      AND shift_date = {ph}
                      AND start_hour = {ph}
                      AND end_hour = {ph}
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (group_id, date_val, start_hour, end_hour),
                ).fetchone()

            if row is None:
                return None

            shift = self._row_to_shift(row)
            self._execute(
                conn, f"DELETE FROM shifts WHERE id = {ph}", (shift.id,)
            )
            return shift

    def _media_timestamp(self, value: datetime) -> Any:
        """UTC timestamp in the backend's native form. SQLite uses a fixed-width ISO string."""
        moment = value.astimezone(timezone.utc)
        if self.backend == "postgres":
            return moment
        return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond:06d}+00:00"

    def _as_utc(self, value: Any) -> datetime:
        if isinstance(value, datetime):
            moment = value
        else:
            moment = datetime.fromisoformat(str(value))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)

    def _as_bytes(self, value: Any) -> bytes:
        if isinstance(value, memoryview):
            return value.tobytes()
        if isinstance(value, bytes):
            return value
        return bytes(value)

    def save_push_media(
        self,
        token: str,
        content_type: str,
        data: bytes,
        *,
        ttl_seconds: int,
    ) -> None:
        """Store an image and delete rows that have already expired."""
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=ttl_seconds)
        ph = self._ph()
        with self._conn() as conn:
            self._execute(
                conn,
                f"DELETE FROM push_media WHERE expires_at <= {ph}",
                (self._media_timestamp(now),),
            )
            self._execute(
                conn,
                f"""
                INSERT INTO push_media (token, content_type, data, expires_at)
                VALUES ({ph}, {ph}, {ph}, {ph})
                """,
                (
                    token,
                    content_type,
                    data,
                    self._media_timestamp(expires_at),
                ),
            )

    def get_push_media(self, token: str) -> Optional[tuple[str, bytes]]:
        """Return (content_type, bytes) for a live image, or None if missing or expired."""
        ph = self._ph()
        now = datetime.now(timezone.utc)
        with self._conn() as conn:
            row = self._execute(
                conn,
                f"""
                SELECT content_type, data, expires_at
                FROM push_media
                WHERE token = {ph}
                """,
                (token,),
            ).fetchone()
        if row is None:
            return None
        record = dict(row)
        if self._as_utc(record["expires_at"]) <= now:
            return None
        return str(record["content_type"]), self._as_bytes(record["data"])

    def cleanup_expired_print_rows(self) -> None:
        """Delete expired line_files and ibon_jobs rows."""
        now = datetime.now(timezone.utc)
        ph = self._ph()
        stamp = self._media_timestamp(now)
        with self._conn() as conn:
            self._execute(
                conn, f"DELETE FROM line_files WHERE expires_at <= {ph}", (stamp,)
            )
            self._execute(
                conn, f"DELETE FROM ibon_jobs WHERE expires_at <= {ph}", (stamp,)
            )

    def save_line_file(
        self,
        message_id: str,
        chat_id: str,
        message_type: str,
        *,
        file_name: Optional[str] = None,
        file_size: Optional[int] = None,
        ttl_seconds: int = 7 * 24 * 3600,
    ) -> None:
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=ttl_seconds)
        ph = self._ph()
        with self._conn() as conn:
            self._execute(
                conn,
                f"DELETE FROM line_files WHERE expires_at <= {ph}",
                (self._media_timestamp(now),),
            )
            self._execute(
                conn,
                f"""
                INSERT INTO line_files (
                    message_id, chat_id, message_type, file_name, file_size,
                    created_at, expires_at
                )
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                ON CONFLICT (message_id) DO UPDATE SET
                    chat_id = excluded.chat_id,
                    message_type = excluded.message_type,
                    file_name = excluded.file_name,
                    file_size = excluded.file_size,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (
                    message_id,
                    chat_id,
                    message_type,
                    file_name,
                    file_size,
                    self._media_timestamp(now),
                    self._media_timestamp(expires_at),
                ),
            )

    def get_line_file(
        self, message_id: str, chat_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        ph = self._ph()
        now = datetime.now(timezone.utc)
        with self._conn() as conn:
            self._execute(
                conn,
                f"DELETE FROM line_files WHERE expires_at <= {ph}",
                (self._media_timestamp(now),),
            )
            row = self._execute(
                conn,
                f"SELECT * FROM line_files WHERE message_id = {ph}",
                (message_id,),
            ).fetchone()
        if row is None:
            return None
        record = dict(row)
        if self._as_utc(record["expires_at"]) <= now:
            return None
        if chat_id is not None and str(record["chat_id"]) != chat_id:
            return None
        file_size = record.get("file_size")
        return {
            "message_id": str(record["message_id"]),
            "chat_id": str(record["chat_id"]),
            "message_type": str(record["message_type"]),
            "file_name": record.get("file_name"),
            "file_size": int(file_size) if file_size is not None else None,
            "created_at": self._as_utc(record["created_at"]),
            "expires_at": self._as_utc(record["expires_at"]),
        }

    def save_ibon_job(
        self,
        quoted_message_id: str,
        chat_id: str,
        file_name: str,
        pincode: str,
        deadline: str,
        media_token: str,
        *,
        ttl_seconds: int = 72 * 3600,
    ) -> None:
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=ttl_seconds)
        ph = self._ph()
        with self._conn() as conn:
            self._execute(
                conn,
                f"DELETE FROM ibon_jobs WHERE expires_at <= {ph}",
                (self._media_timestamp(now),),
            )
            self._execute(
                conn,
                f"""
                INSERT INTO ibon_jobs (
                    quoted_message_id, chat_id, file_name, pincode, deadline,
                    media_token, expires_at, created_at
                )
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                ON CONFLICT (quoted_message_id) DO UPDATE SET
                    chat_id = excluded.chat_id,
                    file_name = excluded.file_name,
                    pincode = excluded.pincode,
                    deadline = excluded.deadline,
                    media_token = excluded.media_token,
                    expires_at = excluded.expires_at,
                    created_at = excluded.created_at
                """,
                (
                    quoted_message_id,
                    chat_id,
                    file_name,
                    pincode,
                    deadline,
                    media_token,
                    self._media_timestamp(expires_at),
                    self._media_timestamp(now),
                ),
            )

    def get_ibon_job(self, quoted_message_id: str) -> Optional[dict[str, Any]]:
        ph = self._ph()
        now = datetime.now(timezone.utc)
        with self._conn() as conn:
            self._execute(
                conn,
                f"DELETE FROM ibon_jobs WHERE expires_at <= {ph}",
                (self._media_timestamp(now),),
            )
            row = self._execute(
                conn,
                f"SELECT * FROM ibon_jobs WHERE quoted_message_id = {ph}",
                (quoted_message_id,),
            ).fetchone()
        if row is None:
            return None
        record = dict(row)
        if self._as_utc(record["expires_at"]) <= now:
            return None
        return {
            "quoted_message_id": str(record["quoted_message_id"]),
            "chat_id": str(record["chat_id"]),
            "file_name": str(record["file_name"]),
            "pincode": str(record["pincode"]),
            "deadline": str(record["deadline"]),
            "media_token": str(record["media_token"]),
            "expires_at": self._as_utc(record["expires_at"]),
            "created_at": self._as_utc(record["created_at"]),
        }

    def update_ibon_job_media_token(self, quoted_message_id: str, media_token: str) -> None:
        ph = self._ph()
        with self._conn() as conn:
            self._execute(
                conn,
                f"""
                UPDATE ibon_jobs
                SET media_token = {ph}
                WHERE quoted_message_id = {ph}
                """,
                (media_token, quoted_message_id),
            )

    def _purge_expired_group_messages(
        self,
        conn: Any,
        *,
        ttl_seconds: int,
        now: Optional[datetime] = None,
    ) -> datetime:
        moment = now or datetime.now(timezone.utc)
        cutoff = moment - timedelta(seconds=ttl_seconds)
        ph = self._ph()
        self._execute(
            conn,
            f"DELETE FROM group_messages WHERE created_at < {ph}",
            (self._media_timestamp(cutoff),),
        )
        return cutoff

    def save_group_message(
        self,
        *,
        source_id: str,
        source_type: str,
        user_id: str = "",
        display_name: str = "",
        message_id: Optional[str] = None,
        message_type: str,
        text: str = "",
        created_at: Optional[datetime] = None,
        ttl_seconds: int = 7 * 24 * 3600,
    ) -> Optional[int]:
        """Insert one inbound message. Duplicate message_id is ignored.

        Returns the new row id, or None when the insert was skipped.
        """
        now = datetime.now(timezone.utc)
        stamp = created_at or now
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        else:
            stamp = stamp.astimezone(timezone.utc)
        stamp = stamp.replace(microsecond=(stamp.microsecond // 1000) * 1000)
        stored_id = (message_id or "").strip() or None
        ph = self._ph()
        with self._conn() as conn:
            self._purge_expired_group_messages(
                conn, ttl_seconds=ttl_seconds, now=now
            )
            if self.backend == "postgres":
                row = self._execute(
                    conn,
                    f"""
                    INSERT INTO group_messages (
                        source_id, source_type, user_id, display_name,
                        message_id, message_type, text, created_at
                    )
                    VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                    ON CONFLICT (message_id) DO NOTHING
                    RETURNING id
                    """,
                    (
                        source_id,
                        source_type,
                        user_id or "",
                        display_name or "",
                        stored_id,
                        message_type,
                        text or "",
                        self._media_timestamp(stamp),
                    ),
                ).fetchone()
                if row is None:
                    return None
                return int(dict(row)["id"])

            cur = self._execute(
                conn,
                f"""
                INSERT INTO group_messages (
                    source_id, source_type, user_id, display_name,
                    message_id, message_type, text, created_at
                )
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                ON CONFLICT (message_id) DO NOTHING
                """,
                (
                    source_id,
                    source_type,
                    user_id or "",
                    display_name or "",
                    stored_id,
                    message_type,
                    text or "",
                    self._media_timestamp(stamp),
                ),
            )
            if cur.rowcount == 0:
                return None
            return int(cur.lastrowid)

    def update_group_message_display_name(
        self,
        display_name: str,
        *,
        message_id: Optional[str] = None,
        row_id: Optional[int] = None,
    ) -> None:
        """Backfill display_name when it is still empty."""
        name = (display_name or "").strip()
        if not name:
            return
        ph = self._ph()
        with self._conn() as conn:
            if message_id:
                self._execute(
                    conn,
                    f"""
                    UPDATE group_messages
                    SET display_name = {ph}
                    WHERE message_id = {ph}
                      AND (display_name = '' OR display_name IS NULL)
                    """,
                    (name, message_id),
                )
                return
            if row_id is None:
                return
            self._execute(
                conn,
                f"""
                UPDATE group_messages
                SET display_name = {ph}
                WHERE id = {ph}
                  AND (display_name = '' OR display_name IS NULL)
                """,
                (name, row_id),
            )

    def list_group_messages(
        self,
        source_id: str,
        *,
        since: Optional[datetime] = None,
        limit: int = 20,
        ttl_seconds: int = 7 * 24 * 3600,
    ) -> List[dict[str, Any]]:
        """Latest ``limit`` live messages for source_id, oldest-to-newest."""
        now = datetime.now(timezone.utc)
        ph = self._ph()
        clauses = [f"source_id = {ph}", f"created_at >= {ph}"]
        with self._conn() as conn:
            cutoff = self._purge_expired_group_messages(
                conn, ttl_seconds=ttl_seconds, now=now
            )
            params: list[Any] = [source_id, self._media_timestamp(cutoff)]
            if since is not None:
                moment = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
                moment = moment.astimezone(timezone.utc)
                moment = moment.replace(microsecond=(moment.microsecond // 1000) * 1000)
                clauses.append(f"created_at > {ph}")
                params.append(self._media_timestamp(moment))
            params.append(limit)
            where = " AND ".join(clauses)
            rows = self._execute(
                conn,
                f"""
                SELECT id, message_id, user_id, display_name, message_type,
                       text, created_at
                FROM group_messages
                WHERE {where}
                ORDER BY created_at DESC, id DESC
                LIMIT {ph}
                """,
                tuple(params),
            ).fetchall()
        messages: List[dict[str, Any]] = []
        for row in reversed(list(rows)):
            record = dict(row)
            raw_id = record.get("message_id")
            messages.append(
                {
                    "id": int(record["id"]),
                    "message_id": str(raw_id) if raw_id else "",
                    "user_id": str(record.get("user_id") or ""),
                    "display_name": str(record.get("display_name") or ""),
                    "message_type": str(record.get("message_type") or ""),
                    "text": str(record.get("text") or ""),
                    "created_at": self._as_utc(record["created_at"]),
                }
            )
        return messages

    def ping(self) -> bool:
        """Return True if DB is reachable."""
        try:
            with self._conn() as conn:
                if self.backend == "postgres":
                    conn.execute("SELECT 1")
                else:
                    conn.execute("SELECT 1")
            return True
        except Exception:
            logger.exception("DB ping failed")
            return False
