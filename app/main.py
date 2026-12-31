"""FastAPI entrypoint: LINE webhook, health check, push API, and media."""

from __future__ import annotations

import base64
import hmac
import json
import logging
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Request, Response

from app.assistant import Assistant, ask_reply
from app.config import get_settings
from app.formatter import format_group_id_reply
from app.ibon_client import IbonClient
from app.ibon_print import record_line_media, run_print_job
from app.line_client import LineClient, LinePushError
from app.message_history import (
    event_created_at,
    isoformat_utc_z,
    normalize_message_id,
    parse_limit,
    parse_since,
    source_identity,
    summarize_message,
)
from app.models import Command, CommandType
from app.parser import parse_message
from app.service import ScheduleService
from app.storage import ShiftStore
from app.transcriber import (
    MAX_AUDIO_MS,
    TranscribeError,
    Transcriber,
    transcript_reply,
    transcribe_failure_reply,
)
from app.translator import Translator, translation_reply

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

settings = get_settings()

# Prepared push item: LINE object, plus image bytes that still need a public URL.
_Prepared = tuple[Dict[str, Any], Optional[tuple[str, bytes]]]
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
MAX_IMAGE_BYTES = 5 * 1024 * 1024
_EXT_BY_CONTENT_TYPE = {"image/png": "png", "image/jpeg": "jpg"}
_MEDIA_FILENAME_RE = re.compile(r"^([A-Za-z0-9_-]{43})\.(png|jpg)$")
_DATA_URL_RE = re.compile(
    r"^data:image/[A-Za-z0-9.+-]+;base64,(.*)$",
    re.IGNORECASE | re.DOTALL,
)


def _secret_values() -> list[str]:
    values: list[str] = []
    for secret in (
        settings.line_channel_access_token,
        settings.line_channel_secret,
        settings.push_api_key,
    ):
        if secret:
            values.append(secret)
    return values


def _redact_secrets(text: str) -> str:
    redacted = text
    for secret in _secret_values():
        redacted = redacted.replace(secret, "[redacted]")
    return redacted


class _SecretRedactionFilter(logging.Filter):
    """Drop channel tokens and the push API key from log lines and tracebacks."""

    def __init__(self) -> None:
        super().__init__()
        self._is_secret_redaction = True

    def filter(self, record: logging.LogRecord) -> bool:
        secrets_to_hide = _secret_values()
        if not secrets_to_hide:
            return True
        try:
            message = record.getMessage()
        except Exception:
            message = ""
        redacted = message
        for secret in secrets_to_hide:
            redacted = redacted.replace(secret, "[redacted]")
        if redacted != message:
            record.msg = redacted
            record.args = ()
            record.message = redacted
        if record.exc_info:
            try:
                exc_text = logging.Formatter().formatException(record.exc_info)
            except Exception:
                exc_text = ""
            for secret in secrets_to_hide:
                exc_text = exc_text.replace(secret, "[redacted]")
            record.exc_text = exc_text
            record.exc_info = None
        return True


def _install_log_redaction() -> None:
    """Attach the redaction filter to app loggers and the process handlers.

    Logger filters only run for records emitted on that logger, not for
    records that propagate from a child. Caplog and other handlers therefore
    see secrets unless the emitting logger redacts them first.
    """

    def _attach(target: Any) -> None:
        target.filters = [
            item
            for item in target.filters
            if not getattr(item, "_is_secret_redaction", False)
        ]
        target.addFilter(_SecretRedactionFilter())

    for name in (
        "app.main",
        "app.line_client",
        "app.storage",
        "app.ibon_client",
        "app.ibon_print",
        "app.ibon_card",
        "app.message_history",
    ):
        _attach(logging.getLogger(name))
    root = logging.getLogger()
    for handler in root.handlers:
        _attach(handler)


_install_log_redaction()

if not settings.line_channel_secret:
    logger.error("LINE_CHANNEL_SECRET is empty — webhook signature will fail")
if not settings.line_channel_access_token:
    logger.error("LINE_CHANNEL_ACCESS_TOKEN is empty — replies will fail")
if not settings.xai_api_key:
    logger.warning(
        "XAI_API_KEY is empty — 翻譯, 機器人, and voice transcription will be unavailable"
    )
if settings.push_api_key:
    logger.info(
        "Push API enabled (allowlist=%d)",
        len(settings.push_allowed_to),
    )
else:
    logger.info("PUSH_API_KEY is empty — POST /api/push is disabled")

store = ShiftStore(
    settings.database_path,
    database_url=settings.database_url,
)
line = LineClient(
    channel_secret=settings.line_channel_secret,
    channel_access_token=settings.line_channel_access_token,
)
service = ScheduleService(store)
translator = Translator(
    api_key=settings.xai_api_key,
    model=settings.xai_model,
)
assistant = Assistant(
    api_key=settings.xai_api_key,
    model=settings.xai_model,
)
transcriber = Transcriber(api_key=settings.xai_api_key)
ibon = IbonClient(fv=settings.ibon_fv)
_display_name_executor = ThreadPoolExecutor(
    max_workers=4,
    thread_name_prefix="display-name",
)
_display_name_inflight: set[tuple[str, str]] = set()
_display_name_inflight_lock = threading.Lock()

app = FastAPI(title="LINE Shift Scheduler", version="1.3.0")


@app.middleware("http")
async def _messages_no_store(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == "/api/messages":
        response.headers["Cache-Control"] = "no-store"
    return response


@app.api_route("/health", methods=["GET", "HEAD"])
def health() -> Dict[str, Any]:
    db_ok = store.ping()
    return {
        "status": "ok" if db_ok else "degraded",
        "db": settings.db_backend,
        "db_ok": str(db_ok).lower(),
        "has_secret": str(bool(settings.line_channel_secret)).lower(),
        "has_token": str(bool(settings.line_channel_access_token)).lower(),
        "has_xai_key": str(bool(settings.xai_api_key)).lower(),
        "has_push_api_key": bool(settings.push_api_key),
    }


MAX_PUSH_MESSAGES = 5
MAX_PUSH_TEXT_CHARS = 5000


def _bearer_token(authorization: Optional[str]) -> Optional[str]:
    """Return the credential from 'Bearer <key>', ignoring case and extra space."""
    if not authorization:
        return None
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def _key_matches(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _push_authorized(authorization: Optional[str], x_api_key: Optional[str]) -> bool:
    candidates: list[str] = []
    bearer = _bearer_token(authorization)
    if bearer:
        candidates.append(bearer)
    if x_api_key is not None and x_api_key.strip():
        candidates.append(x_api_key.strip())
    if not candidates:
        return False
    matched = False
    for candidate in candidates:
        matched = _key_matches(candidate, settings.push_api_key) or matched
    return matched


def _validate_text(text: str) -> None:
    if not text.strip():
        raise HTTPException(status_code=422, detail="Message text must not be blank")
    if len(text) > MAX_PUSH_TEXT_CHARS:
        raise HTTPException(
            status_code=422,
            detail="Message text exceeds 5000 characters",
        )


def _is_https_url(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if any(char.isspace() for char in value):
        return False
    parsed = urlsplit(value)
    return parsed.scheme == "https" and bool(parsed.hostname)


def _field_given(item: Dict[str, Any], key: str) -> bool:
    return key in item and item[key] is not None


def _decode_image_base64(value: Any) -> tuple[str, bytes]:
    """Return (content_type, bytes) for a PNG or JPEG, or raise 422."""
    if not isinstance(value, str):
        raise HTTPException(
            status_code=422,
            detail="imageBase64 must be a base64 PNG or JPEG",
        )
    raw = value.strip()
    if not raw:
        raise HTTPException(
            status_code=422,
            detail="imageBase64 must be a base64 PNG or JPEG",
        )
    max_chars = 4 * ((MAX_IMAGE_BYTES + 2) // 3)
    # Reject absurd payloads before decoding. The limit leaves room for a
    # data-URL prefix and line wrapping around a 5 MB image.
    if len(raw) > max_chars * 2:
        raise HTTPException(status_code=422, detail="Image exceeds 5 MB")
    if raw.lower().startswith("data:"):
        match = _DATA_URL_RE.match(raw)
        if match is None:
            raise HTTPException(
                status_code=422,
                detail="imageBase64 must be a base64 PNG or JPEG",
            )
        encoded = match.group(1)
    else:
        encoded = raw
    compact = "".join(encoded.split())
    if not compact:
        raise HTTPException(
            status_code=422,
            detail="imageBase64 must be a base64 PNG or JPEG",
        )
    if len(compact) > max_chars:
        raise HTTPException(status_code=422, detail="Image exceeds 5 MB")
    padding = (-len(compact)) % 4
    try:
        data = base64.b64decode(compact + ("=" * padding), validate=True)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail="imageBase64 is not valid base64",
        ) from None
    if not data:
        raise HTTPException(
            status_code=422,
            detail="imageBase64 must be a PNG or JPEG",
        )
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=422, detail="Image exceeds 5 MB")
    if data.startswith(PNG_MAGIC):
        return "image/png", data
    if data.startswith(JPEG_MAGIC):
        return "image/jpeg", data
    raise HTTPException(status_code=422, detail="imageBase64 must be a PNG or JPEG")


def _prepare_image(item: Dict[str, Any]) -> _Prepared:
    has_base64 = _field_given(item, "imageBase64")
    has_url = _field_given(item, "originalContentUrl")
    if has_base64 and has_url:
        raise HTTPException(
            status_code=422,
            detail="Provide either 'imageBase64' or 'originalContentUrl', not both",
        )
    if has_base64:
        content_type, data = _decode_image_base64(item["imageBase64"])
        return {"type": "image"}, (content_type, data)
    if not has_url:
        raise HTTPException(
            status_code=422,
            detail="Image message requires 'originalContentUrl' or 'imageBase64'",
        )
    original = item["originalContentUrl"]
    if not _is_https_url(original):
        raise HTTPException(
            status_code=422,
            detail="originalContentUrl must be an https URL",
        )
    if _field_given(item, "previewImageUrl"):
        preview = item["previewImageUrl"]
        if not _is_https_url(preview):
            raise HTTPException(
                status_code=422,
                detail="previewImageUrl must be an https URL",
            )
    else:
        preview = original
    return (
        {
            "type": "image",
            "originalContentUrl": original,
            "previewImageUrl": preview,
        },
        None,
    )


def _prepare_message(item: Any) -> _Prepared:
    if isinstance(item, str):
        _validate_text(item)
        return {"type": "text", "text": item}, None
    if not isinstance(item, dict):
        raise HTTPException(
            status_code=422,
            detail="Field 'messages' must be an array of text or image items",
        )
    message_type = item.get("type")
    if message_type == "text":
        text = item.get("text")
        if not isinstance(text, str):
            raise HTTPException(
                status_code=422,
                detail="Text message field 'text' must be a string",
            )
        _validate_text(text)
        return {"type": "text", "text": text}, None
    if message_type == "image":
        return _prepare_image(item)
    raise HTTPException(
        status_code=422,
        detail="Message type must be 'text' or 'image'",
    )


def _parse_push_body(body: Any) -> tuple[str, list[_Prepared]]:
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Request body must be a JSON object")

    raw_to = body.get("to")
    if not isinstance(raw_to, str) or not raw_to.strip():
        raise HTTPException(
            status_code=422,
            detail="Field 'to' must be a non-empty string",
        )
    to = raw_to.strip()

    text_given = "text" in body and body["text"] is not None
    messages_given = "messages" in body and body["messages"] is not None
    if text_given and messages_given:
        raise HTTPException(
            status_code=422,
            detail="Provide either 'text' or 'messages', not both",
        )
    if not text_given and not messages_given:
        raise HTTPException(status_code=422, detail="Provide 'text' or 'messages'")

    if text_given:
        text = body["text"]
        if not isinstance(text, str):
            raise HTTPException(status_code=422, detail="Field 'text' must be a string")
        items: list[Any] = [text]
    else:
        messages = body["messages"]
        if not isinstance(messages, list):
            raise HTTPException(
                status_code=422,
                detail="Field 'messages' must be an array of text or image items",
            )
        if not 1 <= len(messages) <= MAX_PUSH_MESSAGES:
            raise HTTPException(
                status_code=422,
                detail="Field 'messages' must contain 1 to 5 items",
            )
        items = list(messages)

    return to, [_prepare_message(item) for item in items]


def _header_first(request: Request, name: str) -> str:
    value = request.headers.get(name)
    if not value:
        return ""
    return value.split(",")[0].strip()


def _forwarded_host_ok(host: str) -> bool:
    if not host or any(char.isspace() for char in host):
        return False
    return not any(char in host for char in "/\\@?")


def _public_base_url(request: Request) -> str:
    """Base URL LINE uses to download an embedded image.

    PUBLIC_BASE_URL wins when it is set. Otherwise use the proxy headers
    Render already sends (X-Forwarded-Proto plus X-Forwarded-Host or Host),
    so the link is https without another environment variable. If those
    headers are missing, use request.base_url.
    """
    configured = settings.public_base_url.strip().rstrip("/")
    if configured:
        return configured
    proto = _header_first(request, "x-forwarded-proto").lower()
    host = _header_first(request, "x-forwarded-host") or _header_first(request, "host")
    if proto in {"http", "https"} and _forwarded_host_ok(host):
        return f"{proto}://{host}"
    return str(request.base_url).rstrip("/")


def _bind_media_urls(prepared: list[_Prepared], request: Request) -> list[Dict[str, Any]]:
    """Persist embedded images and return LINE message objects."""
    base_url = _public_base_url(request)
    messages: list[Dict[str, Any]] = []
    for payload, media in prepared:
        if media is None:
            messages.append(payload)
            continue
        content_type, data = media
        ext = _EXT_BY_CONTENT_TYPE[content_type]
        token = secrets.token_urlsafe(32)
        store.save_push_media(
            token,
            content_type,
            data,
            ttl_seconds=settings.media_ttl_seconds,
        )
        url = f"{base_url}/media/{token}.{ext}"
        messages.append(
            {
                "type": "image",
                "originalContentUrl": url,
                "previewImageUrl": url,
            }
        )
    return messages


def _safe_push_detail(message: str) -> str:
    """Remove credentials so a 502 body cannot leak secrets."""
    redacted = _redact_secrets(message)
    if "authorization" in redacted.lower() or "bearer " in redacted.lower():
        return "LINE push failed"
    redacted = redacted.strip()
    return redacted or "LINE push failed"


@app.post("/api/push")
async def push_api(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
) -> Dict[str, Any]:
    if not settings.push_api_key:
        raise HTTPException(status_code=503, detail="Push API is not configured")
    if not _push_authorized(authorization, x_api_key):
        raise HTTPException(status_code=401, detail="Unauthorized")
    if not settings.line_channel_access_token:
        raise HTTPException(
            status_code=503,
            detail="LINE channel access token is not configured",
        )

    try:
        body = await request.json()
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=422,
            detail="Request body must be valid UTF-8",
        ) from None
    except json.JSONDecodeError:
        raise HTTPException(status_code=422, detail="Invalid JSON") from None

    to, prepared = _parse_push_body(body)
    if settings.push_allowed_to and to not in settings.push_allowed_to:
        raise HTTPException(status_code=403, detail="Recipient is not allowed")

    messages = _bind_media_urls(prepared, request)
    try:
        line.push_messages(to, messages)
    except LinePushError as exc:
        detail = _safe_push_detail(str(exc))
        logger.warning("LINE push failed: %s", detail)
        raise HTTPException(status_code=502, detail=detail) from None
    except Exception as exc:
        logger.error(
            "LINE push failed unexpectedly: %s",
            _redact_secrets(f"{type(exc).__name__}: {exc}"),
        )
        raise HTTPException(status_code=502, detail="LINE push failed") from None

    logger.info("Push ok to=%s count=%d", to, len(messages))
    return {"ok": True, "to": to, "message_count": len(messages)}


def _messages_allowlist() -> tuple[str, ...]:
    """Independent fail-closed allowlist for message history."""
    return settings.messages_allowed_to


def _parse_messages_query(request: Request) -> tuple[str, Optional[datetime], int]:
    raw_to = request.query_params.get("to")
    if raw_to is None or not str(raw_to).strip():
        raise HTTPException(
            status_code=400,
            detail="Query parameter 'to' is required",
        )
    to = str(raw_to).strip()

    since = None
    if "since" in request.query_params:
        raw_since = request.query_params.get("since") or ""
        try:
            since = parse_since(raw_since)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="Query parameter 'since' must be an ISO-8601 timestamp or Unix epoch seconds",
            ) from None

    raw_limit = request.query_params.get("limit") if "limit" in request.query_params else None
    try:
        limit = parse_limit(raw_limit)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Query parameter 'limit' must be a positive integer",
        ) from None
    return to, since, limit


@app.get("/api/messages")
def messages_api(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
) -> Dict[str, Any]:
    if not settings.push_api_key:
        raise HTTPException(status_code=503, detail="Push API is not configured")
    if not _push_authorized(authorization, x_api_key):
        raise HTTPException(status_code=401, detail="Unauthorized")

    allowed = _messages_allowlist()
    if not allowed:
        raise HTTPException(
            status_code=503,
            detail="Message history is not configured",
        )

    to, since, limit = _parse_messages_query(request)
    if to not in allowed:
        raise HTTPException(status_code=403, detail="Recipient is not allowed")

    rows = store.list_group_messages(
        to,
        since=since,
        limit=limit,
        ttl_seconds=settings.message_history_ttl_seconds,
    )
    messages = [
        {
            "id": row["id"],
            "message_id": row["message_id"],
            "user_id": row["user_id"],
            "display_name": row["display_name"],
            "message_type": row["message_type"],
            "text": row["text"],
            "created_at": isoformat_utc_z(row["created_at"]),
        }
        for row in rows
    ]
    return {"ok": True, "to": to, "count": len(messages), "messages": messages}


def _media_response(filename: str) -> Response:
    match = _MEDIA_FILENAME_RE.fullmatch(filename)
    if match is None:
        raise HTTPException(status_code=404, detail="Not found")
    token, ext = match.group(1), match.group(2)
    found = store.get_push_media(token)
    if found is None:
        raise HTTPException(status_code=404, detail="Not found")
    content_type, data = found
    if _EXT_BY_CONTENT_TYPE.get(content_type) != ext:
        raise HTTPException(status_code=404, detail="Not found")
    return Response(
        content=data,
        status_code=200,
        media_type=content_type,
        headers={
            "Cache-Control": "public, max-age=86400",
            "Content-Length": str(len(data)),
        },
    )


@app.api_route("/media/{filename}", methods=["GET", "HEAD"])
def media(filename: str) -> Response:
    """Serve a temporary push image. The unguessable token is the only guard."""
    return _media_response(filename)


@app.post("/webhook")
async def webhook(
    request: Request,
    x_line_signature: Optional[str] = Header(default=None, alias="X-Line-Signature"),
) -> Response:
    body = await request.body()
    logger.info("Webhook hit: %d bytes, signature=%s", len(body), bool(x_line_signature))

    if not settings.skip_signature_verify:
        if not x_line_signature or not line.verify_signature(body, x_line_signature):
            logger.warning("Invalid LINE signature — check LINE_CHANNEL_SECRET")
            raise HTTPException(status_code=400, detail="Invalid signature")
    elif not settings.line_channel_secret:
        logger.warning("SKIP_SIGNATURE_VERIFY enabled; do not use in production")

    try:
        payload: Dict[str, Any] = json.loads(body.decode("utf-8") or "{}")
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON") from exc

    events = payload.get("events") or []
    logger.info("Webhook events: %d", len(events))
    public_base_url = _public_base_url(request)
    for event in events:
        try:
            _handle_event(event, public_base_url=public_base_url)
        except Exception:
            logger.exception("Failed to handle event: %s", event)

    return Response(content="OK", media_type="text/plain")


def _reply_translation(reply_token: str, command: Command) -> None:
    try:
        reply = translation_reply(command, translator)
        logger.info("Replying translation (%d chars)", len(reply))
        line.reply_text(reply_token, reply)
    except Exception:
        logger.exception("Translation reply failed")


def _start_translation(reply_token: str, command: Command) -> None:
    threading.Thread(
        target=_reply_translation,
        args=(reply_token, command),
        daemon=True,
    ).start()


def _reply_ask(reply_token: str, command: Command) -> None:
    try:
        reply = ask_reply(command, assistant)
        logger.info("Replying ask (%d chars)", len(reply))
        line.reply_text(reply_token, reply)
    except Exception:
        logger.exception("Ask reply failed")


def _start_ask(reply_token: str, command: Command) -> None:
    threading.Thread(
        target=_reply_ask,
        args=(reply_token, command),
        daemon=True,
    ).start()


def _reply_audio(
    reply_token: str,
    message_id: str,
    user_id: str,
    group_id: str,
    room_id: Optional[str],
    source_type: str,
) -> None:
    try:
        audio = line.get_message_content(message_id)
        text, language = transcriber.transcribe(audio)
        name = line.get_display_name(
            user_id,
            group_id=group_id if source_type == "group" else None,
            room_id=room_id if source_type == "room" else None,
        )
        reply = transcript_reply(name, text, language)
    except TranscribeError as exc:
        logger.warning("transcribe failed: %s", exc.code)
        reply = transcribe_failure_reply(exc.code)
    except Exception:
        logger.exception("Voice transcription failed")
        reply = transcribe_failure_reply("download")
    line.reply_text(reply_token, reply)


def _start_audio(
    reply_token: str,
    message_id: str,
    user_id: str,
    group_id: str,
    room_id: Optional[str],
    source_type: str,
) -> None:
    threading.Thread(
        target=_reply_audio,
        args=(reply_token, message_id, user_id, group_id, room_id, source_type),
        daemon=True,
    ).start()


def _handle_audio(event: Dict[str, Any]) -> None:
    message = event.get("message") or {}
    reply_token = event.get("replyToken") or ""
    if not reply_token:
        logger.error("Missing replyToken; cannot reply")
        return

    source = event.get("source") or {}
    source_type = source.get("type")
    user_id = source.get("userId") or ""
    if source_type == "group":
        group_id = source.get("groupId") or ""
        room_id = None
    elif source_type == "room":
        group_id = source.get("roomId") or ""
        room_id = source.get("roomId")
    elif source_type == "user":
        group_id = f"user:{user_id}"
        room_id = None
    else:
        logger.warning("Unsupported source type: %s", source_type)
        return
    if not group_id:
        return

    provider = (message.get("contentProvider") or {}).get("type") or "line"
    if provider != "line":
        line.reply_text(reply_token, transcribe_failure_reply("external"))
        return

    duration = message.get("duration")
    if isinstance(duration, int) and duration > MAX_AUDIO_MS:
        line.reply_text(reply_token, transcribe_failure_reply("too_long"))
        return

    message_id = str(message.get("id") or "")
    if not message_id:
        line.reply_text(reply_token, transcribe_failure_reply("download"))
        return

    # Return 200 before download and transcription so LINE does not retry.
    _start_audio(reply_token, message_id, user_id, group_id, room_id, source_type)


def _chat_ids(source: Dict[str, Any]) -> tuple[str, str, Optional[str], str]:
    source_type = source.get("type") or ""
    user_id = source.get("userId") or ""
    if source_type == "group":
        return source_type, source.get("groupId") or "", None, user_id
    if source_type == "room":
        room_id = source.get("roomId") or ""
        return source_type, room_id, room_id, user_id
    if source_type == "user":
        return source_type, f"user:{user_id}", None, user_id
    return source_type, "", None, user_id


def _start_ibon_print(
    reply_token: str,
    chat_id: str,
    quoted_message_id: Optional[str],
    public_base_url: str,
) -> None:
    threading.Thread(
        target=run_print_job,
        kwargs={
            "store": store,
            "line": line,
            "ibon": ibon,
            "reply_token": reply_token,
            "chat_id": chat_id,
            "quoted_message_id": quoted_message_id,
            "public_base_url": public_base_url,
            "allowed_group_ids": settings.ibon_allowed_group_ids,
            "max_file_bytes": settings.ibon_max_file_bytes,
        },
        daemon=True,
    ).start()


def _backfill_display_name(
    *,
    source_type: str,
    source_id: str,
    user_id: str,
    message_id: Optional[str],
    row_id: Optional[int],
) -> None:
    key = (source_id, user_id)
    try:
        name = line.fetch_display_name(
            user_id,
            source_type=source_type,
            source_id=source_id,
        )
        if name:
            store.update_group_message_display_name(
                name,
                message_id=message_id,
                row_id=row_id,
            )
    except Exception:
        logger.exception("Failed to backfill display name")
    finally:
        with _display_name_inflight_lock:
            _display_name_inflight.discard(key)


def _schedule_display_name_backfill(
    *,
    source_type: str,
    source_id: str,
    user_id: str,
    message_id: Optional[str],
    row_id: Optional[int],
) -> None:
    key = (source_id, user_id)
    with _display_name_inflight_lock:
        if key in _display_name_inflight:
            return
        _display_name_inflight.add(key)
    _display_name_executor.submit(
        _backfill_display_name,
        source_type=source_type,
        source_id=source_id,
        user_id=user_id,
        message_id=message_id,
        row_id=row_id,
    )


def _record_incoming_message(event: Dict[str, Any]) -> None:
    """Best-effort persist of a webhook message. Failures never raise."""
    try:
        allowed = settings.messages_allowed_to
        if not allowed:
            return
        message = event.get("message") or {}
        if not isinstance(message, dict):
            return
        source = event.get("source") or {}
        if not isinstance(source, dict):
            return
        source_type, source_id, user_id = source_identity(source)
        if source_type not in {"group", "room", "user"} or not source_id:
            return
        if source_id not in allowed:
            return
        display_name = ""
        cache_miss = False
        if user_id:
            cached = line.peek_cached_display_name(source_id, user_id)
            if cached is None:
                cache_miss = True
            else:
                display_name = cached
        message_id = normalize_message_id(message.get("id"))
        row_id = store.save_group_message(
            source_id=source_id,
            source_type=source_type,
            user_id=user_id,
            display_name=display_name or "",
            message_id=message_id,
            message_type=str(message.get("type") or "unknown"),
            text=summarize_message(message),
            created_at=event_created_at(event),
            ttl_seconds=settings.message_history_ttl_seconds,
        )
        if cache_miss and row_id is not None:
            _schedule_display_name_backfill(
                source_type=source_type,
                source_id=source_id,
                user_id=user_id,
                message_id=message_id,
                row_id=row_id,
            )
    except Exception:
        logger.exception("Failed to record group message")


def _handle_event(event: Dict[str, Any], public_base_url: str = "") -> None:
    event_type = event.get("type")
    mode = event.get("mode")  # "active" can reply; "standby" has no usable reply
    logger.info(
        "Event type=%s mode=%s source=%s",
        event_type,
        mode,
        (event.get("source") or {}).get("type"),
    )

    if event_type == "message":
        _record_incoming_message(event)

    if mode == "standby":
        logger.warning(
            "Event is standby (no reply). In LINE OA Manager: turn off Chat, "
            "use Bot response mode; disable conflicting extensions."
        )
        return

    if event_type != "message":
        return
    message = event.get("message") or {}
    if message.get("type") == "audio":
        _handle_audio(event)
        return

    source = event.get("source") or {}
    source_type, chat_id, room_id, user_id = _chat_ids(source)
    if message.get("type") in {"file", "image"}:
        if source_type in {"group", "room"} and chat_id:
            record_line_media(store, chat_id=chat_id, message=message)
        return
    if message.get("type") != "text":
        return

    text = (message.get("text") or "").strip()
    reply_token = event.get("replyToken") or ""

    if source_type in {"group", "room"} and text == "列印":
        if not chat_id:
            return
        if not reply_token:
            logger.error("Missing replyToken; cannot reply")
            return
        quoted = message.get("quotedMessageId")
        quoted_message_id = str(quoted).strip() if quoted else None
        _start_ibon_print(
            reply_token,
            chat_id,
            quoted_message_id or None,
            public_base_url,
        )
        return

    preview = text.replace("\n", "\\n")[:120]
    logger.info("Text from %s: %r", source_type, preview)

    # group / room / user (1:1 for testing)
    if source_type == "group":
        group_id = source.get("groupId") or ""
        room_id = None
    elif source_type == "room":
        group_id = source.get("roomId") or ""
        room_id = source.get("roomId")
    elif source_type == "user":
        group_id = f"user:{user_id}"
        room_id = None
    else:
        logger.warning("Unsupported source type: %s", source_type)
        return

    if not group_id:
        return

    parsed = parse_message(text)
    if parsed.ignore:
        logger.info("Ignored non-command text")
        return

    if (
        len(parsed.commands) == 1
        and not parsed.line_errors
        and parsed.commands[0].type == CommandType.GROUP_ID
    ):
        if not reply_token:
            logger.error("Missing replyToken; cannot reply")
            return
        # Use the raw webhook ids. 1:1 storage keys are "user:<userId>",
        # but this reply must show the original userId.
        reply = format_group_id_reply(
            source_type or "",
            group_id=source.get("groupId") or "",
            room_id=source.get("roomId") or "",
            user_id=user_id,
        )
        logger.info("Replying group id (%d chars)", len(reply))
        line.reply_text(reply_token, reply)
        return

    if (
        len(parsed.commands) == 1
        and not parsed.line_errors
        and parsed.commands[0].type in {CommandType.TRANSLATE, CommandType.ASK}
    ):
        if not reply_token:
            logger.error("Missing replyToken; cannot reply")
            return
        # Return 200 before the model responds so LINE does not retry the webhook.
        command = parsed.commands[0]
        if command.type == CommandType.TRANSLATE:
            _start_translation(reply_token, command)
        else:
            _start_ask(reply_token, command)
        return

    if not reply_token:
        logger.error("Missing replyToken; cannot reply")
        return

    display_name = line.get_display_name(
        user_id,
        group_id=source.get("groupId") if source_type == "group" else None,
        room_id=room_id if source_type == "room" else None,
    )

    reply = service.handle_message(
        parsed,
        group_id=group_id,
        user_id=user_id,
        display_name=display_name,
    )
    if not reply:
        logger.info("No reply content")
        return

    logger.info("Replying (%d chars)", len(reply))
    line.reply_text(reply_token, reply)
