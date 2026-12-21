"""LINE Messaging API helpers: signature, reply, push, profile."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
from typing import Any, Dict, Mapping, Optional, Sequence, Union

import httpx

logger = logging.getLogger(__name__)

LINE_API_BASE = "https://api.line.me/v2/bot"
LINE_DATA_API_BASE = "https://api-data.line.me/v2/bot"


class LinePushError(Exception):
    """LINE push failed. The message never includes credentials."""


class LineClient:
    def __init__(self, channel_secret: str, channel_access_token: str) -> None:
        self.channel_secret = channel_secret
        self.channel_access_token = channel_access_token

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
        if group_id:
            url = f"{LINE_API_BASE}/group/{group_id}/member/{user_id}"
        elif room_id:
            url = f"{LINE_API_BASE}/room/{room_id}/member/{user_id}"
        else:
            url = f"{LINE_API_BASE}/profile/{user_id}"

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
