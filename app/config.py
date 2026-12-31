"""Application configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

TAIPEI_TZ = "Asia/Taipei"
# Embedded push images stay fetchable for 7 days unless MEDIA_TTL_SECONDS is set.
DEFAULT_MEDIA_TTL_SECONDS = 604800
DEFAULT_MESSAGE_HISTORY_TTL_SECONDS = 604800
DEFAULT_IBON_FV = "4.2.6"
DEFAULT_IBON_MAX_FILE_BYTES = 10 * 1024 * 1024


def _csv_items(raw: str) -> tuple[str, ...]:
    """Split a comma-separated list, trimming items and dropping blanks."""
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _non_negative_int(raw: str, default: int) -> int:
    """Parse a zero-or-positive integer. Blank or invalid values use the default."""
    text = raw.strip()
    if not text:
        return default
    try:
        value = int(text)
    except ValueError:
        return default
    if value < 0:
        return default
    return value


def _positive_int(raw: str, default: int) -> int:
    """Parse a positive integer. Blank, invalid, or non-positive values use the default."""
    value = _non_negative_int(raw, default)
    if value <= 0:
        return default
    return value


@dataclass(frozen=True)
class Settings:
    line_channel_secret: str
    line_channel_access_token: str
    database_url: Optional[str]  # Postgres (Neon etc.); preferred when set
    database_path: Path  # SQLite fallback for local
    skip_signature_verify: bool = False
    xai_api_key: str = ""
    xai_model: str = "grok-4.7"
    push_api_key: str = ""
    # Empty means push recipients are not restricted.
    push_allowed_to: tuple[str, ...] = ()
    # Empty means derive the public base URL from the incoming request.
    public_base_url: str = ""
    media_ttl_seconds: int = DEFAULT_MEDIA_TTL_SECONDS
    message_history_ttl_seconds: int = DEFAULT_MESSAGE_HISTORY_TTL_SECONDS
    # Empty means fall back to push_allowed_to for GET /api/messages.
    messages_allowed_to: tuple[str, ...] = ()
    # Empty means every group/room may use ibon printing.
    ibon_allowed_group_ids: tuple[str, ...] = ()
    ibon_fv: str = DEFAULT_IBON_FV
    ibon_max_file_bytes: int = DEFAULT_IBON_MAX_FILE_BYTES

    @property
    def db_backend(self) -> str:
        return "postgres" if self.database_url else "sqlite"


def get_settings() -> Settings:
    secret = os.getenv("LINE_CHANNEL_SECRET", "").strip()
    token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
    # Prefer DATABASE_URL (Postgres). Fall back to SQLite path.
    database_url = (
        os.getenv("DATABASE_URL", "").strip()
        or os.getenv("POSTGRES_URL", "").strip()
        or None
    )
    db_path = os.getenv("DATABASE_PATH", "./data/shifts.db").strip()
    skip = os.getenv("SKIP_SIGNATURE_VERIFY", "").lower() in {"1", "true", "yes"}
    xai_api_key = os.getenv("XAI_API_KEY", "").strip()
    xai_model = os.getenv("XAI_MODEL", "grok-4.7").strip() or "grok-4.7"
    push_api_key = os.getenv("PUSH_API_KEY", "").strip()
    push_allowed_to = _csv_items(os.getenv("PUSH_ALLOWED_TO", ""))
    public_base_url = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    media_ttl_seconds = _non_negative_int(
        os.getenv("MEDIA_TTL_SECONDS", ""),
        DEFAULT_MEDIA_TTL_SECONDS,
    )
    message_history_ttl_seconds = _positive_int(
        os.getenv("MESSAGE_HISTORY_TTL_SECONDS", ""),
        DEFAULT_MESSAGE_HISTORY_TTL_SECONDS,
    )
    messages_allowed_to = _csv_items(os.getenv("MESSAGES_ALLOWED_TO", ""))
    ibon_allowed_group_ids = _csv_items(os.getenv("IBON_ALLOWED_GROUP_IDS", ""))
    ibon_fv = os.getenv("IBON_FV", "").strip() or DEFAULT_IBON_FV
    ibon_max_file_bytes = _positive_int(
        os.getenv("IBON_MAX_FILE_BYTES", ""),
        DEFAULT_IBON_MAX_FILE_BYTES,
    )
    return Settings(
        line_channel_secret=secret,
        line_channel_access_token=token,
        database_url=database_url,
        database_path=Path(db_path),
        skip_signature_verify=skip,
        xai_api_key=xai_api_key,
        xai_model=xai_model,
        push_api_key=push_api_key,
        push_allowed_to=push_allowed_to,
        public_base_url=public_base_url,
        media_ttl_seconds=media_ttl_seconds,
        message_history_ttl_seconds=message_history_ttl_seconds,
        messages_allowed_to=messages_allowed_to,
        ibon_allowed_group_ids=ibon_allowed_group_ids,
        ibon_fv=ibon_fv,
        ibon_max_file_bytes=ibon_max_file_bytes,
    )
