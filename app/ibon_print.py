"""Group/room 「列印」 flow: record LINE files, upload to ibon, reply with QR."""

from __future__ import annotations

import logging
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional
from zoneinfo import ZoneInfo

from app.config import TAIPEI_TZ
from app.ibon_card import render_ibon_card
from app.ibon_client import IbonClient, IbonError, sanitize_filename
from app.line_client import (
    LineClient,
    LineContentError,
    LineContentTooLarge,
    LinePushError,
    LineReplyError,
)
from app.storage import ShiftStore

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = frozenset(
    {
        "pdf",
        "doc",
        "docx",
        "ppt",
        "pptx",
        "xls",
        "xlsx",
        "jpg",
        "jpeg",
        "png",
        "gif",
        "bmp",
        "txt",
        "ini",
    }
)
LINE_FILE_TTL_SECONDS = 7 * 24 * 3600
IBON_JOB_TTL_SECONDS = 72 * 3600
QR_MEDIA_TTL_SECONDS = 259200

MSG_NOT_ALLOWED = "這個群組尚未開放 ibon 列印功能。"
MSG_NEED_QUOTE = "請對群組內的檔案或圖片訊息按「回覆」並輸入「列印」。"
MSG_UNKNOWN_QUOTE = (
    "只支援最近上傳到這個群組的檔案或圖片。"
    "請重新上傳檔案或圖片後，再對該訊息按「回覆」並輸入「列印」。"
)
MSG_UNSUPPORTED = "這個檔案格式目前無法用 ibon 列印。請改傳 PDF、Office 文件、圖片或 TXT。"
MSG_TOO_LARGE = "檔案超過 10 MB，無法上傳 ibon 列印。請改傳較小的檔案。"
MSG_EXPIRED = "這個檔案已過期或無法下載。請重新上傳後，再回覆「列印」。"
MSG_EMPTY = "這個檔案是空的，無法上傳 ibon 列印。"
MSG_IBON_FAILED = "上傳 ibon 失敗，請稍後再試一次。"
MSG_GENERIC = "列印處理失敗，請稍後再試一次。"

_IMAGE_EXT_BY_TYPE = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/bmp": "bmp",
    "image/x-ms-bmp": "bmp",
}

_lock_guard = threading.Lock()
_job_locks: dict[str, "_RefLock"] = {}


class _RefLock:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.refs = 0


@contextmanager
def quoted_message_lock(quoted_message_id: str) -> Iterator[None]:
    """Serialize ibon work per quoted message and drop idle locks afterwards."""
    with _lock_guard:
        entry = _job_locks.get(quoted_message_id)
        if entry is None:
            entry = _RefLock()
            _job_locks[quoted_message_id] = entry
        entry.refs += 1
    entry.lock.acquire()
    try:
        yield
    finally:
        entry.lock.release()
        with _lock_guard:
            entry.refs -= 1
            if entry.refs <= 0:
                _job_locks.pop(quoted_message_id, None)


def content_provider_is_line(message: Mapping[str, Any]) -> bool:
    provider = (message.get("contentProvider") or {}).get("type") or "line"
    return provider == "line"


def file_extension(filename: str) -> str:
    suffix = Path(filename or "").suffix.lower().lstrip(".")
    return suffix


def is_supported_filename(filename: str) -> bool:
    return file_extension(filename) in SUPPORTED_EXTENSIONS


def image_filename(message_id: str, content_type: str) -> str:
    mime = (content_type or "").split(";")[0].strip().lower()
    ext = _IMAGE_EXT_BY_TYPE.get(mime, "jpg")
    tail = (message_id or "image")[-6:]
    return f"line_image_{tail}.{ext}"


def parse_deadline(deadline: str) -> Optional[datetime]:
    text = (deadline or "").strip()
    if not text:
        return None
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M"):
        try:
            naive = datetime.strptime(text, fmt)
            return naive.replace(tzinfo=ZoneInfo(TAIPEI_TZ))
        except ValueError:
            continue
    return None


def deadline_still_valid(deadline: str, now: Optional[datetime] = None) -> bool:
    parsed = parse_deadline(deadline)
    if parsed is None:
        return True
    moment = now or datetime.now(ZoneInfo(TAIPEI_TZ))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(TAIPEI_TZ))
    return parsed > moment.astimezone(ZoneInfo(TAIPEI_TZ))


def group_is_allowed(chat_id: str, allowed: tuple[str, ...]) -> bool:
    if not allowed:
        return True
    return chat_id in allowed


def record_line_media(
    store: ShiftStore,
    *,
    chat_id: str,
    message: Mapping[str, Any],
) -> None:
    message_type = message.get("type")
    if message_type not in {"file", "image"}:
        return
    if not content_provider_is_line(message):
        return
    message_id = str(message.get("id") or "")
    if not message_id or not chat_id:
        return
    file_name = None
    file_size = None
    if message_type == "file":
        raw_name = message.get("fileName")
        file_name = str(raw_name) if raw_name else None
        raw_size = message.get("fileSize")
        if isinstance(raw_size, int):
            file_size = raw_size
        elif isinstance(raw_size, str) and raw_size.isdigit():
            file_size = int(raw_size)
    store.save_line_file(
        message_id,
        chat_id,
        str(message_type),
        file_name=file_name,
        file_size=file_size,
        ttl_seconds=LINE_FILE_TTL_SECONDS,
    )


def success_text(filename: str, pincode: str, deadline: str) -> str:
    deadline_text = deadline or "請見 ibon 畫面"
    return (
        "ibon 雲端列印已完成\n"
        f"檔名：{filename}\n"
        f"取件編號：{pincode}\n"
        f"列印期限：{deadline_text}（台北時間）\n"
        "請至 7-ELEVEN ibon 掃描下方 QR Code 或輸入取件編號列印"
    )


def deliver_messages(
    line: LineClient,
    reply_token: str,
    chat_id: str,
    messages: list[dict[str, Any]],
) -> None:
    try:
        line.reply_messages(reply_token, messages)
        return
    except (LineReplyError, Exception) as exc:
        logger.warning("LINE reply_messages failed (%s); falling back to push", type(exc).__name__)
    try:
        line.push_messages(chat_id, messages)
    except (LinePushError, Exception):
        logger.exception("LINE push fallback failed")


def _text_message(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def _too_large_limit_label(max_bytes: int) -> str:
    if max_bytes == 10 * 1024 * 1024:
        return MSG_TOO_LARGE
    mb = max_bytes / (1024 * 1024)
    if mb >= 1 and abs(mb - round(mb)) < 1e-9:
        return f"檔案超過 {int(round(mb))} MB，無法上傳 ibon 列印。請改傳較小的檔案。"
    return "檔案超過大小上限，無法上傳 ibon 列印。請改傳較小的檔案。"


def _save_qr_media(store: ShiftStore, png: bytes) -> str:
    token = secrets.token_urlsafe(32)
    store.save_push_media(
        token,
        "image/png",
        png,
        ttl_seconds=QR_MEDIA_TTL_SECONDS,
    )
    return token


def _media_url(base_url: str, token: str) -> str:
    return f"{base_url.rstrip('/')}/media/{token}.png"


def _reuse_or_refresh_card(
    store: ShiftStore,
    job: dict[str, Any],
    public_base_url: str,
) -> tuple[str, str]:
    token = str(job.get("media_token") or "")
    if token and store.get_push_media(token) is not None:
        return token, _media_url(public_base_url, token)
    png = render_ibon_card(job["pincode"], job["deadline"], job["file_name"])
    token = _save_qr_media(store, png)
    store.update_ibon_job_media_token(job["quoted_message_id"], token)
    return token, _media_url(public_base_url, token)


def run_print_job(
    *,
    store: ShiftStore,
    line: LineClient,
    ibon: IbonClient,
    reply_token: str,
    chat_id: str,
    quoted_message_id: Optional[str],
    public_base_url: str,
    allowed_group_ids: tuple[str, ...],
    max_file_bytes: int,
) -> None:
    try:
        _run_print_job(
            store=store,
            line=line,
            ibon=ibon,
            reply_token=reply_token,
            chat_id=chat_id,
            quoted_message_id=quoted_message_id,
            public_base_url=public_base_url,
            allowed_group_ids=allowed_group_ids,
            max_file_bytes=max_file_bytes,
        )
    except Exception:
        logger.exception("ibon print job failed")
        deliver_messages(
            line,
            reply_token,
            chat_id,
            [_text_message(MSG_GENERIC)],
        )


def _run_print_job(
    *,
    store: ShiftStore,
    line: LineClient,
    ibon: IbonClient,
    reply_token: str,
    chat_id: str,
    quoted_message_id: Optional[str],
    public_base_url: str,
    allowed_group_ids: tuple[str, ...],
    max_file_bytes: int,
) -> None:
    if not group_is_allowed(chat_id, allowed_group_ids):
        deliver_messages(line, reply_token, chat_id, [_text_message(MSG_NOT_ALLOWED)])
        return
    if not quoted_message_id:
        deliver_messages(line, reply_token, chat_id, [_text_message(MSG_NEED_QUOTE)])
        return

    with quoted_message_lock(quoted_message_id):
        cached = store.get_ibon_job(quoted_message_id)
        if (
            cached is not None
            and cached.get("chat_id") == chat_id
            and deadline_still_valid(str(cached.get("deadline") or ""))
        ):
            _, url = _reuse_or_refresh_card(store, cached, public_base_url)
            deliver_messages(
                line,
                reply_token,
                chat_id,
                [
                    _text_message(
                        success_text(cached["file_name"], cached["pincode"], cached["deadline"])
                    ),
                    {
                        "type": "image",
                        "originalContentUrl": url,
                        "previewImageUrl": url,
                    },
                ],
            )
            return

        meta = store.get_line_file(quoted_message_id, chat_id=chat_id)
        if meta is None:
            deliver_messages(line, reply_token, chat_id, [_text_message(MSG_UNKNOWN_QUOTE)])
            return

        filename = str(meta.get("file_name") or "")
        if meta["message_type"] == "file":
            if not filename or not is_supported_filename(filename):
                deliver_messages(line, reply_token, chat_id, [_text_message(MSG_UNSUPPORTED)])
                return
            declared = meta.get("file_size")
            if isinstance(declared, int) and declared > max_file_bytes:
                deliver_messages(
                    line,
                    reply_token,
                    chat_id,
                    [_text_message(_too_large_limit_label(max_file_bytes))],
                )
                return

        content = b""
        content_type = ""
        try:
            content, content_type = line.download_message_content(
                quoted_message_id,
                max_bytes=max_file_bytes,
            )
        except LineContentTooLarge:
            deliver_messages(
                line,
                reply_token,
                chat_id,
                [_text_message(_too_large_limit_label(max_file_bytes))],
            )
            return
        except LineContentError as exc:
            if exc.status_code in {404, 410}:
                deliver_messages(line, reply_token, chat_id, [_text_message(MSG_EXPIRED)])
            else:
                deliver_messages(line, reply_token, chat_id, [_text_message(MSG_EXPIRED)])
            return

        try:
            if meta["message_type"] == "image":
                filename = image_filename(quoted_message_id, content_type)
            if not content:
                deliver_messages(line, reply_token, chat_id, [_text_message(MSG_EMPTY)])
                return
            if len(content) > max_file_bytes:
                deliver_messages(
                    line,
                    reply_token,
                    chat_id,
                    [_text_message(_too_large_limit_label(max_file_bytes))],
                )
                return
            if not is_supported_filename(filename):
                deliver_messages(line, reply_token, chat_id, [_text_message(MSG_UNSUPPORTED)])
                return

            try:
                uploaded = ibon.upload(filename, content)
            except IbonError:
                deliver_messages(line, reply_token, chat_id, [_text_message(MSG_IBON_FAILED)])
                return
        finally:
            content = b""

        pincode = uploaded["pincode"]
        deadline = uploaded["deadline"]
        stored_name = uploaded.get("file_name") or sanitize_filename(filename)
        png = render_ibon_card(pincode, deadline, stored_name)
        token = _save_qr_media(store, png)
        store.save_ibon_job(
            quoted_message_id,
            chat_id,
            stored_name,
            pincode,
            deadline,
            token,
            ttl_seconds=IBON_JOB_TTL_SECONDS,
        )
        url = _media_url(public_base_url, token)
        deliver_messages(
            line,
            reply_token,
            chat_id,
            [
                _text_message(success_text(stored_name, pincode, deadline)),
                {
                    "type": "image",
                    "originalContentUrl": url,
                    "previewImageUrl": url,
                },
            ],
        )
