"""Application configuration from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

TAIPEI_TZ = "Asia/Taipei"


def _csv_items(raw: str) -> tuple[str, ...]:
    """Split a comma-separated list, trimming items and dropping blanks."""
    return tuple(item.strip() for item in raw.split(",") if item.strip())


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
    )
