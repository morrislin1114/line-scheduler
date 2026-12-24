"""7-ELEVEN ibon cloud-print HTTP client (pure httpx, cookie-preserving)."""

from __future__ import annotations

import base64
import logging
import random
import re
import string
from datetime import datetime
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

import httpx

from app.config import DEFAULT_IBON_FV, TAIPEI_TZ

logger = logging.getLogger(__name__)

IBON_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
)
IBON_ORIGIN = "https://print.ibon.com.tw"
IBON_REFERER = "https://print.ibon.com.tw/"
GET_ENTRY_URL = "https://print-api.ibon.com.tw/api/BaseEntry/GetEntry"
GET_PINCODE_URL = "https://print-api.ibon.com.tw/api/IbonUpload/GetPincode"
GET_CHUNKSIZE_URL = "https://www.ibon.com.tw/qwsapi2/api/GetChunksize"
UPLOAD_URL = "https://www.ibon.com.tw/qwsapi2/api/Upload"
DEFAULT_CHUNK_SIZE = 2097152
KEY_NOT_MATCH = 20201
SUCCESS_CODE = 20000

_SANITIZE_RE = re.compile(r'[\\/:*?"<>|^`!\s]+')
_ALNUM = string.ascii_letters + string.digits


class IbonError(Exception):
    """ibon upload failed. The message is safe to show or log."""


def lc(value: Any) -> Any:
    """Recursively lower-camel-case JSON dict keys (first character lower)."""
    if isinstance(value, dict):
        converted: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if name:
                name = name[0].lower() + name[1:]
            converted[name] = lc(item)
        return converted
    if isinstance(value, list):
        return [lc(item) for item in value]
    return value


def _ci_get(data: Mapping[str, Any], *names: str) -> Any:
    lowered = {str(key).lower(): value for key, value in data.items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


def _cv(char: str) -> int:
    if char.isdigit():
        return int(char)
    if char.isalpha():
        return ord(char)
    return 0


def make_disposable() -> str:
    """Build a disposableId: UUID-like template plus a checksum suffix."""
    chars: list[str] = []
    for token in "xxxxx-xxxxx-4xxxx-yxxxx-xxxxx":
        if token == "x":
            chars.append(str(random.randint(0, 9)))
        elif token == "y":
            chars.append(str((random.randint(0, 9) & 3) | 8))
        else:
            chars.append(token)
    body = "".join(chars)
    checksum = sum(_cv(body[index]) for index in (1, 6, 8, 10))
    return f"{body}.{checksum}"


def _rnd(length: int) -> str:
    return "".join(random.choice(_ALNUM) for _ in range(length))


def make_key(disposable_id: str) -> tuple[str, str]:
    """Return (key, t1) used by GetEntry."""
    switch = random.choice((1, 2))
    offset = random.randint(0, 9)
    nonce = _rnd(5)
    wrapped = base64.b64encode(f"{disposable_id}-{nonce}".encode("utf-8")).decode("ascii")
    if switch == 1:
        inserted = _rnd(1)
        removed = ""
        payload = wrapped[:offset] + inserted + wrapped[offset:]
    else:
        inserted = ""
        removed = wrapped[offset]
        payload = wrapped[:offset] + wrapped[offset + 1 :]
    key = base64.b64encode(payload.encode("ascii")).decode("ascii")
    t1 = f"{switch}-{offset}-{inserted}-{removed}-{nonce}"
    return key, t1


def sanitize_filename(name: str) -> str:
    """Replace ibon-forbidden filename characters; keep Chinese and the extension."""
    cleaned = _SANITIZE_RE.sub("_", (name or "").strip())
    cleaned = cleaned.strip("._") or "file"
    return cleaned


def taipei_upload_time(now: Optional[datetime] = None) -> str:
    moment = now or datetime.now(ZoneInfo(TAIPEI_TZ))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ZoneInfo(TAIPEI_TZ))
    else:
        moment = moment.astimezone(ZoneInfo(TAIPEI_TZ))
    return moment.strftime("%Y%m%d%H%M%S") + f"{moment.microsecond // 1000:03d}"


def common_headers() -> dict[str, str]:
    return {
        "User-Agent": IBON_USER_AGENT,
        "Origin": IBON_ORIGIN,
        "Referer": IBON_REFERER,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
    }


class IbonClient:
    def __init__(
        self,
        *,
        fv: str = DEFAULT_IBON_FV,
        timeout: float = 60.0,
        client: Optional[httpx.Client] = None,
    ) -> None:
        self.fv = fv or DEFAULT_IBON_FV
        self.timeout = timeout
        self._client = client

    def upload(self, filename: str, content: bytes) -> dict[str, str]:
        """Run the 4-step ibon upload. Returns pincode, deadline, and file_name."""
        if not content:
            raise IbonError("empty file")
        safe_name = sanitize_filename(filename)
        owns_client = self._client is None
        client = self._client or httpx.Client(timeout=self.timeout, headers=common_headers())
        try:
            token, uuid = self._get_entry(client)
            pincode, deadline = self._get_pincode(client, token, uuid)
            chunk_size = self._get_chunk_size(client)
            self._upload_chunks(client, safe_name, content, pincode, chunk_size)
        except IbonError:
            raise
        except Exception as exc:
            logger.warning("ibon upload failed: %s", type(exc).__name__)
            raise IbonError("ibon upload failed") from None
        finally:
            if owns_client:
                client.close()
        return {"pincode": pincode, "deadline": deadline or "", "file_name": safe_name}

    def _json(self, response: httpx.Response) -> Any:
        try:
            payload = response.json()
        except ValueError:
            raise IbonError("ibon returned invalid JSON") from None
        return lc(payload)

    def _get_entry(self, client: httpx.Client) -> tuple[str, str]:
        disposable_id = make_disposable()
        key, t1 = make_key(disposable_id)
        payload = {
            "Data": {
                "t2": "1",
                "fV": self.fv,
                "disposableId": disposable_id,
                "memberToken": "",
                "key": key,
                "t1": t1,
            }
        }
        data = self._post_json(client, GET_ENTRY_URL, payload)
        code = _as_int(_ci_get(data, "code"))
        msg = str(_ci_get(data, "msg") or "")
        if code == KEY_NOT_MATCH and "Error:" in msg:
            new_key = msg.split("Error:", 1)[1].strip()
            retry = {
                "Data": {
                    "t2": "2",
                    "fV": self.fv,
                    "disposableId": disposable_id,
                    "memberToken": "",
                    "key": new_key,
                    "t1": "----",
                }
            }
            data = self._post_json(client, GET_ENTRY_URL, retry)
            code = _as_int(_ci_get(data, "code"))
        if code != SUCCESS_CODE:
            raise IbonError("ibon entry failed")
        result = _ci_get(data, "result") or {}
        if not isinstance(result, dict):
            raise IbonError("ibon entry failed")
        token = str(_ci_get(result, "token") or "")
        uuid = str(_ci_get(result, "uuid") or "")
        if not token:
            raise IbonError("ibon entry failed")
        return token, uuid

    def _get_pincode(
        self, client: httpx.Client, token: str, uuid: str
    ) -> tuple[str, str]:
        headers = {
            **common_headers(),
            "Authorization": token,
            "Key": uuid,
            "FV": self.fv,
            "Content-Type": "application/json",
        }
        payload = {
            "Data": {
                "User": "guest",
                "Email": "guest@qware.com.tw",
                "SelectType": "FNOMAL",
            }
        }
        try:
            response = client.post(GET_PINCODE_URL, headers=headers, json=payload)
        except httpx.HTTPError:
            raise IbonError("ibon pincode request failed") from None
        if response.status_code >= 400:
            raise IbonError("ibon pincode request failed")
        data = self._json(response)
        if not isinstance(data, dict) or _as_int(_ci_get(data, "code")) != SUCCESS_CODE:
            raise IbonError("ibon pincode failed")
        result = _ci_get(data, "result") or {}
        if not isinstance(result, dict):
            raise IbonError("ibon pincode failed")
        pincode = str(_ci_get(result, "pincode") or "").strip()
        deadline = str(_ci_get(result, "deadLine", "deadline") or "").strip()
        if not pincode:
            raise IbonError("ibon pincode failed")
        return pincode, deadline

    def _get_chunk_size(self, client: httpx.Client) -> int:
        try:
            response = client.get(GET_CHUNKSIZE_URL, headers=common_headers())
            payload = response.json()
            raw = None
            if isinstance(payload, dict):
                raw = payload.get("ChunkSize")
                if raw is None:
                    raw = payload.get("chunkSize")
                    if raw is None:
                        converted = lc(payload)
                        if isinstance(converted, dict):
                            raw = converted.get("chunkSize")
            size = int(raw)
            if size > 0:
                return size
        except Exception:
            logger.info("ibon GetChunksize fallback to %d", DEFAULT_CHUNK_SIZE)
        return DEFAULT_CHUNK_SIZE

    def _upload_chunks(
        self,
        client: httpx.Client,
        filename: str,
        content: bytes,
        pincode: str,
        chunk_size: int,
    ) -> None:
        filesize = len(content)
        upload_time = taipei_upload_time()
        offset = 0
        final_status = ""
        headers = {**common_headers(), "Content-Type": "application/json"}
        while offset < filesize:
            chunk = content[offset : offset + chunk_size]
            payload = {
                "ExtParameter": {
                    "useMode": "API",
                    "note1": None,
                    "note2": None,
                    "note3": None,
                    "pincode": pincode,
                    "fileName": filename,
                    "filesize": filesize,
                    "isMultiFile": False,
                    "fileSerial": 1,
                    "uploadTime": upload_time,
                },
                "buffer": base64.b64encode(chunk).decode("ascii"),
                "offset": offset,
            }
            try:
                response = client.post(UPLOAD_URL, headers=headers, json=payload)
            except httpx.HTTPError:
                raise IbonError("ibon upload request failed") from None
            if response.status_code >= 400:
                raise IbonError("ibon upload request failed")
            data = self._json(response)
            if not isinstance(data, dict):
                raise IbonError("ibon upload failed")
            status = str(_ci_get(data, "status") or "").strip().upper()
            if status == "C":
                offset += chunk_size
                continue
            if status == "S":
                final_status = "S"
                break
            raise IbonError("ibon upload failed")
        if final_status != "S":
            raise IbonError("ibon upload incomplete")

    def _post_json(
        self, client: httpx.Client, url: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        headers = {**common_headers(), "Content-Type": "application/json"}
        try:
            response = client.post(url, headers=headers, json=payload)
        except httpx.HTTPError:
            raise IbonError("ibon request failed") from None
        if response.status_code >= 400:
            raise IbonError("ibon request failed")
        data = self._json(response)
        if not isinstance(data, dict):
            raise IbonError("ibon returned invalid JSON")
        return data


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
