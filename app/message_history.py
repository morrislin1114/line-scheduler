"""Helpers for recording recent LINE messages and querying them."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

# Concise Traditional Chinese summaries for non-text LINE messages.
_NON_TEXT_SUMMARIES = {
    "image": "[圖片]",
    "sticker": "[貼圖]",
    "audio": "[語音]",
    "video": "[影片]",
    "location": "[位置]",
}


def source_identity(source: Dict[str, Any]) -> Tuple[str, str, str]:
    """Return (source_type, source_id, user_id) from a LINE event source.

    source_id is the raw groupId, roomId, or userId. Unlike shift storage,
    1:1 chats keep the bare userId and do not use a ``user:`` prefix.
    """
    source_type = str(source.get("type") or "")
    user_id = str(source.get("userId") or "")
    if source_type == "group":
        return source_type, str(source.get("groupId") or ""), user_id
    if source_type == "room":
        return source_type, str(source.get("roomId") or ""), user_id
    if source_type == "user":
        return source_type, user_id, user_id
    return source_type, "", user_id


def summarize_message(message: Dict[str, Any]) -> str:
    """Original text for text messages; a short summary for every other type."""
    message_type = str(message.get("type") or "")
    if message_type == "text":
        text = message.get("text")
        return text if isinstance(text, str) else ""
    if message_type == "file":
        name = str(message.get("fileName") or "").strip()
        return f"[檔案: {name}]" if name else "[檔案]"
    if message_type in _NON_TEXT_SUMMARIES:
        return _NON_TEXT_SUMMARIES[message_type]
    if message_type:
        return f"[{message_type}]"
    return "[訊息]"


def truncate_to_milliseconds(value: datetime) -> datetime:
    """Drop sub-millisecond precision so storage, API output, and since agree."""
    moment = value.astimezone(timezone.utc)
    millis = moment.microsecond // 1000
    return moment.replace(microsecond=millis * 1000)


def event_created_at(event: Dict[str, Any]) -> datetime:
    """LINE event timestamp in UTC, or now if the webhook omitted it."""
    raw = event.get("timestamp")
    try:
        millis = int(raw)
    except (TypeError, ValueError):
        millis = 0
    if millis > 0:
        try:
            seconds, remainder = divmod(millis, 1000)
            return datetime.fromtimestamp(seconds, tz=timezone.utc).replace(
                microsecond=remainder * 1000
            )
        except (OSError, OverflowError, ValueError):
            pass
    return truncate_to_milliseconds(datetime.now(timezone.utc))


def normalize_message_id(raw: Any) -> Optional[str]:
    """LINE message.id as a non-empty string, or None when it is absent."""
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def isoformat_utc_z(value: datetime) -> str:
    """ISO-8601 UTC timestamp ending in Z, millisecond precision."""
    moment = truncate_to_milliseconds(value)
    millis = moment.microsecond // 1000
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + f".{millis:03d}Z"


def parse_since(raw: str) -> datetime:
    """Parse ``since`` as Unix epoch seconds or an ISO-8601 timestamp.

    Naive timestamps are treated as UTC. Raises ValueError when the value
    cannot be parsed.
    """
    text = raw.strip()
    if not text:
        raise ValueError("empty since")
    try:
        epoch = float(text)
    except ValueError:
        epoch = None
    if epoch is not None:
        try:
            parsed = datetime.fromtimestamp(epoch, tz=timezone.utc)
        except (OSError, OverflowError, ValueError) as exc:
            raise ValueError("invalid since") from exc
        return truncate_to_milliseconds(parsed)

    iso = text
    if iso.endswith("Z") or iso.endswith("z"):
        iso = iso[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise ValueError("invalid since") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return truncate_to_milliseconds(moment)


def parse_limit(raw: Optional[str], *, default: int = 20, maximum: int = 100) -> int:
    """Parse limit. Missing uses default; > maximum is clamped; otherwise 400-worthy."""
    if raw is None:
        return default
    text = raw.strip()
    if not text:
        raise ValueError("invalid limit")
    if text[0] in {"+", "-"}:
        digits = text[1:]
    else:
        digits = text
    if not digits.isdigit():
        raise ValueError("invalid limit")
    value = int(text)
    if value <= 0:
        raise ValueError("invalid limit")
    if value > maximum:
        return maximum
    return value
