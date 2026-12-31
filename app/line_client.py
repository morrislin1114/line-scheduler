"""LINE Messaging API helpers: signature, reply, push, profile."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import threading
import time
from typing import Any, Dict, Mapping, Optional, Sequence, Union
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

LINE_API_BASE = "https://api.line.me/v2/bot"
LINE_DATA_API_BASE = "https://api-data.line.me/v2/bot"
PROFILE_LOOKUP_TIMEOUT_SECONDS = 1.2
DISPLAY_NAME_CACHE_TTL_SECONDS = 3600
DISPLAY_NAME_NEGATIVE_CACHE_TTL_SECONDS = 300
DISPLAY_NAME_CACHE_MAX_SIZE = 1024


class LinePushError(Exception):
    """LINE push failed. The message never includes credentials."""


class LineReplyError(Exception):
    """LINE reply failed. The message never includes credentials."""


class LineContentError(Exception):
    """LINE content download failed. status_code is the HTTP status when known."""

    def __init__(self, status_code: int = 0, message: str = "LINE content failed") -> None:
        super().__init__(message)
        self.status_code = status_code


class LineContentTooLarge(Exception):
    """Downloaded LINE content exceeded the configured size limit."""


class LineClient:
    def __init__(self, channel_secret: str, channel_access_token: str) -> None:
        self.channel_secret = channel_secret
        self.channel_access_token = channel_access_token
        self._display_name_cache: Dict[tuple[str, str], tuple[float, str]] = {}
        self._display_name_lock = threading.Lock()

    def verify_signature(self, body: bytes, signature: str) -> bool:
        if not self.channel_secret or not signature:
            return False
        mac = hmac.new(
            self.channel_secret.encode("utf-8"),
            body,
            hashlib.sha256,
        ).digest()
        expected = base64.b64encode(mac).decode("utf-8")
        return hmac.compare_digest(expected, signature)

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.channel_access_token}",
            "Content-Type": "application/json",
        }

    def reply_text(self, reply_token: str, text: str) -> None:
        if not reply_token:
            logger.warning("Empty reply_token; skip reply")
            return
        payload = {
            "replyToken": reply_token,
            "messages": [{"type": "text", "text": text}],
        }
        self._post_reply(payload)

    def reply_messages(
        self,
        reply_token: str,
        messages: Sequence[Mapping[str, Any]],
    ) -> None:
        """Reply with mixed LINE message objects. Raises LineReplyError on failure."""
        if not reply_token:
            raise LineReplyError("empty reply token")
        payload_messages: list[Dict[str, Any]] = []
        for item in messages:
            if isinstance(item, Mapping):
                payload_messages.append(dict(item))
            else:
                raise LineReplyError("Invalid LINE message")
        if not payload_messages:
            raise LineReplyError("empty messages")
        payload = {"replyToken": reply_token, "messages": payload_messages}
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(
                    f"{LINE_API_BASE}/message/reply",
                    headers=self._headers(),
                    json=payload,
                )
        except httpx.HTTPError as exc:
            logger.error("LINE reply request error: %s", type(exc).__name__)
            raise LineReplyError("LINE reply request failed") from None
        if not 200 <= resp.status_code < 300:
            safe_body = self._redact(resp.text or "")[:300]
            logger.error("LINE reply failed: %s %s", resp.status_code, safe_body)
            raise LineReplyError(f"LINE reply failed ({resp.status_code})")
        logger.info("LINE reply ok")

    def _post_reply(self, payload: Dict[str, Any]) -> None:
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(
                    f"{LINE_API_BASE}/message/reply",
                    headers=self._headers(),
                    json=payload,
                )
                if resp.status_code >= 400:
                    logger.error(
                        "LINE reply failed: %s %s — check CHANNEL_ACCESS_TOKEN "
                        "and replyToken validity",
                        resp.status_code,
                        self._redact(resp.text)[:300],
                    )
                else:
                    logger.info("LINE reply ok")
        except httpx.HTTPError as exc:
            logger.error(
                "LINE reply request error: %s",
                self._redact(f"{type(exc).__name__}: {exc}"),
            )

    def _redact(self, text: str) -> str:
        token = self.channel_access_token
        if token:
            return text.replace(token, "[redacted]")
        return text

    def push_messages(
        self,
        to: str,
        texts: Sequence[Union[str, Mapping[str, Any]]],
    ) -> None:
        """Push text strings or LINE message objects.

        A string is sent as a text message, which keeps push_text and the
        original push_messages calls working. A mapping is sent as a LINE
        message object (text or image). Errors and logs never include the
        channel access token.
        """
        payload_messages: list[Dict[str, Any]] = []
        for item in texts:
            if isinstance(item, str):
                payload_messages.append({"type": "text", "text": item})
            elif isinstance(item, Mapping):
                payload_messages.append(dict(item))
            else:
                raise LinePushError("Invalid LINE message")
        payload = {"to": to, "messages": payload_messages}
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(
                    f"{LINE_API_BASE}/message/push",
                    headers=self._headers(),
                    json=payload,
                )
        except httpx.HTTPError as exc:
            logger.error("LINE push request failed: %s", type(exc).__name__)
            raise LinePushError("LINE push request failed") from None
        if not 200 <= resp.status_code < 300:
            safe_body = self._redact(resp.text or "")[:300]
            logger.error("LINE push failed: %s %s", resp.status_code, safe_body)
            raise LinePushError(f"LINE push failed ({resp.status_code})")

    def push_text(self, to: str, text: str) -> None:
        """Push a single text message."""
        self.push_messages(to, [text])

    def get_display_name(
        self,
        user_id: str,
        *,
        group_id: Optional[str] = None,
        room_id: Optional[str] = None,
    ) -> str:
        """Fetch display name; fall back to short user id on failure."""
        url: Optional[str] = None
        encoded_user = quote(user_id, safe="")
        if group_id:
            url = f"{LINE_API_BASE}/group/{quote(group_id, safe='')}/member/{encoded_user}"
        elif room_id:
            url = f"{LINE_API_BASE}/room/{quote(room_id, safe='')}/member/{encoded_user}"
        else:
            url = f"{LINE_API_BASE}/profile/{encoded_user}"

        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(url, headers=self._headers())
                if resp.status_code == 200:
                    data: Dict[str, Any] = resp.json()
                    name = (data.get("displayName") or "").strip()
                    if name:
                        return name
                else:
                    logger.warning(
                        "get profile failed: %s %s",
                        resp.status_code,
                        self._redact(resp.text)[:300],
                    )
        except httpx.HTTPError as exc:
            logger.error(
                "get profile error: %s",
                self._redact(f"{type(exc).__name__}: {exc}"),
            )

        suffix = user_id[-4:] if user_id else "????"
        return f"User-{suffix}"

    def _cached_display_name(self, source_id: str, user_id: str) -> Optional[str]:
        key = (source_id, user_id)
        now = time.monotonic()
        with self._display_name_lock:
            cached = self._display_name_cache.get(key)
            if cached is None:
                return None
            expires_at, name = cached
            if expires_at <= now:
                self._display_name_cache.pop(key, None)
                return None
            return name

    def _store_display_name(
        self,
        source_id: str,
        user_id: str,
        name: str,
        *,
        ttl_seconds: float = DISPLAY_NAME_CACHE_TTL_SECONDS,
    ) -> None:
        key = (source_id, user_id)
        expires_at = time.monotonic() + ttl_seconds
        with self._display_name_lock:
            if (
                key not in self._display_name_cache
                and len(self._display_name_cache) >= DISPLAY_NAME_CACHE_MAX_SIZE
            ):
                oldest = min(
                    self._display_name_cache.items(),
                    key=lambda item: item[1][0],
                )[0]
                self._display_name_cache.pop(oldest, None)
            self._display_name_cache[key] = (expires_at, name)

    def peek_cached_display_name(self, source_id: str, user_id: str) -> Optional[str]:
        """Return a cached nickname, "" for a negative hit, or None on miss."""
        if not source_id or not user_id:
            return ""
        return self._cached_display_name(source_id, user_id)

    def _history_profile_url(
        self, user_id: str, *, source_type: str, source_id: str
    ) -> str:
        encoded_user = quote(user_id, safe="")
        encoded_source = quote(source_id, safe="")
        if source_type == "group":
            return f"{LINE_API_BASE}/group/{encoded_source}/member/{encoded_user}"
        if source_type == "room":
            return f"{LINE_API_BASE}/room/{encoded_source}/member/{encoded_user}"
        return f"{LINE_API_BASE}/profile/{encoded_user}"

    def fetch_display_name(
        self,
        user_id: str,
        *,
        source_type: str,
        source_id: str,
        timeout: float = PROFILE_LOOKUP_TIMEOUT_SECONDS,
    ) -> str:
        """Call LINE Profile API and update positive or negative cache.

        Returns "" on missing token, failure, timeout, non-200, or empty name.
        Never raises.
        """
        if not user_id or not source_id or not self.channel_access_token:
            return ""
        url = self._history_profile_url(
            user_id, source_type=source_type, source_id=source_id
        )
        name = ""
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.get(url, headers=self._headers())
                if resp.status_code == 200:
                    data: Dict[str, Any] = resp.json()
                    name = (data.get("displayName") or "").strip()
                else:
                    logger.warning(
                        "history profile lookup failed: %s %s",
                        resp.status_code,
                        self._redact(resp.text)[:300],
                    )
        except Exception as exc:
            logger.warning(
                "history profile lookup error: %s",
                self._redact(f"{type(exc).__name__}: {exc}"),
            )
            name = ""

        if name:
            self._store_display_name(source_id, user_id, name)
        else:
            self._store_display_name(
                source_id,
                user_id,
                "",
                ttl_seconds=DISPLAY_NAME_NEGATIVE_CACHE_TTL_SECONDS,
            )
        return name

    def lookup_display_name(
        self,
        user_id: str,
        *,
        source_type: str,
        source_id: str,
        timeout: float = PROFILE_LOOKUP_TIMEOUT_SECONDS,
    ) -> str:
        """Best-effort sender nickname for message history.

        Returns "" when the token is missing, the profile call fails, times
        out, or returns a non-200. Never raises.
        """
        if not user_id or not source_id or not self.channel_access_token:
            return ""
        cached = self.peek_cached_display_name(source_id, user_id)
        if cached is not None:
            return cached
        return self.fetch_display_name(
            user_id,
            source_type=source_type,
            source_id=source_id,
            timeout=timeout,
        )

    def get_message_content(self, message_id: str) -> bytes:
        """Download a message file (voice notes are audio/mp4)."""
        if not message_id:
            raise ValueError("empty message id")
        url = f"{LINE_DATA_API_BASE}/message/{message_id}/content"
        headers = {"Authorization": f"Bearer {self.channel_access_token}"}
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = None
                for attempt in range(3):
                    resp = client.get(url, headers=headers)
                    # 202 means LINE is still preparing the file.
                    if resp.status_code != 202:
                        break
                    if attempt < 2:
                        time.sleep(1)
        except httpx.HTTPError as exc:
            logger.error(
                "LINE content request error: %s",
                self._redact(f"{type(exc).__name__}: {exc}"),
            )
            raise
        if resp is None or resp.status_code != 200:
            code = resp.status_code if resp is not None else 0
            detail = "" if resp is None else self._redact(resp.text)[:200]
            logger.error("LINE content failed: %s %s", code, detail)
            raise RuntimeError(f"LINE content {code}")
        return resp.content

    def download_message_content(
        self,
        message_id: str,
        *,
        max_bytes: int,
    ) -> tuple[bytes, str]:
        """Stream LINE content and abort if it exceeds max_bytes.

        Returns (bytes, content_type). Raises LineContentError or LineContentTooLarge.
        """
        if not message_id:
            raise LineContentError(0, "empty message id")
        url = f"{LINE_DATA_API_BASE}/message/{message_id}/content"
        headers = {"Authorization": f"Bearer {self.channel_access_token}"}
        last_status = 0
        try:
            with httpx.Client(timeout=60.0) as client:
                for attempt in range(3):
                    with client.stream("GET", url, headers=headers) as resp:
                        last_status = resp.status_code
                        if resp.status_code == 202 and attempt < 2:
                            time.sleep(1)
                            continue
                        if resp.status_code in {404, 410}:
                            raise LineContentError(resp.status_code, "LINE content expired")
                        if resp.status_code != 200:
                            logger.error("LINE content failed: %s", resp.status_code)
                            raise LineContentError(resp.status_code)
                        length_header = resp.headers.get("content-length")
                        if length_header:
                            try:
                                declared = int(length_header)
                            except ValueError:
                                declared = 0
                            if declared > max_bytes:
                                raise LineContentTooLarge("file too large")
                        chunks: list[bytes] = []
                        total = 0
                        for chunk in resp.iter_bytes():
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > max_bytes:
                                raise LineContentTooLarge("file too large")
                            chunks.append(chunk)
                        content_type = (resp.headers.get("content-type") or "").split(";")[0].strip()
                        return b"".join(chunks), content_type
        except (LineContentError, LineContentTooLarge):
            raise
        except httpx.HTTPError as exc:
            logger.error("LINE content request error: %s", type(exc).__name__)
            raise LineContentError(0, "LINE content request failed") from None
        raise LineContentError(last_status)
