"""Authenticated LINE push API and client tests."""

import asyncio
import base64
import hmac
import importlib
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.line_client import LINE_API_BASE, LineClient, LinePushError

PUSH_URL = f"{LINE_API_BASE}/message/push"
TOKEN = "line-channel-token-secret"
API_KEY = "push-api-key-secret"


class _Response:
    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


class Recorder:
    def __init__(self, *, status_code: int = 200, text: str = "", error: Exception | None = None):
        self.status_code = status_code
        self.text = text
        self.error = error
        self.calls: list[dict] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "Recorder":
        recorder = self

        class Client:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> bool:
                return False

            def post(self, url, headers=None, json=None):
                recorder.calls.append({"url": url, "headers": headers, "json": json})
                if recorder.error is not None:
                    raise recorder.error
                return _Response(recorder.status_code, recorder.text)

        monkeypatch.setattr("app.line_client.httpx.Client", Client)
        return self


PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
JPEG_BYTES = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
)
MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _load_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    api_key: str = API_KEY,
    token: str = TOKEN,
    allowed: str = "",
    public_base_url: str | None = None,
    media_ttl: str | None = None,
):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "channel-secret")
    monkeypatch.setenv("LINE_CHANNEL_ACCESS_TOKEN", token)
    monkeypatch.setenv("PUSH_API_KEY", api_key)
    monkeypatch.setenv("PUSH_ALLOWED_TO", allowed)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "push.db"))
    monkeypatch.setenv("SKIP_SIGNATURE_VERIFY", "true")
    monkeypatch.setenv("XAI_API_KEY", "")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    if public_base_url is None:
        monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    else:
        monkeypatch.setenv("PUBLIC_BASE_URL", public_base_url)
    if media_ttl is None:
        monkeypatch.delenv("MEDIA_TTL_SECONDS", raising=False)
    else:
        monkeypatch.setenv("MEDIA_TTL_SECONDS", media_ttl)

    import app.config as config_mod
    import app.main as main_mod
    import app.storage as storage_mod

    importlib.reload(config_mod)
    importlib.reload(storage_mod)
    importlib.reload(main_mod)
    return TestClient(main_mod.app), main_mod


def _bearer(key: str = API_KEY) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _api_key(key: str = API_KEY) -> dict[str, str]:
    return {"X-API-Key": key}


def test_push_text_helper_sends_one_message(monkeypatch: pytest.MonkeyPatch):
    recorder = Recorder().install(monkeypatch)
    LineClient("channel-secret", TOKEN).push_text("U77", "hello")
    assert recorder.calls == [
        {
            "url": PUSH_URL,
            "headers": {
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
            },
            "json": {"to": "U77", "messages": [{"type": "text", "text": "hello"}]},
        }
    ]


def test_push_messages_error_hides_token(monkeypatch: pytest.MonkeyPatch):
    Recorder(
        status_code=500,
        text=f"upstream {TOKEN} Authorization: Bearer {TOKEN}",
    ).install(monkeypatch)
    with pytest.raises(LinePushError) as caught:
        LineClient("channel-secret", TOKEN).push_messages("U1", ["hi"])
    message = str(caught.value)
    assert TOKEN not in message
    assert "Authorization" not in message
    assert "Bearer" not in message


def test_push_messages_timeout_hides_token(monkeypatch: pytest.MonkeyPatch):
    Recorder(
        error=httpx.TimeoutException(
            f"timed out {TOKEN} Authorization: Bearer {TOKEN}"
        )
    ).install(monkeypatch)
    with pytest.raises(LinePushError) as caught:
        LineClient("channel-secret", TOKEN).push_text("U1", "hi")
    message = str(caught.value)
    assert message == "LINE push request failed"
    assert TOKEN not in message
    assert "Authorization" not in message


@pytest.mark.parametrize("api_key", ["", "   "])
def test_push_503_when_api_key_missing(monkeypatch, tmp_path, api_key):
    client, _ = _load_app(monkeypatch, tmp_path, api_key=api_key)
    recorder = Recorder().install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U1", "text": "hi"},
        headers=_bearer("anything"),
    )
    assert response.status_code == 503
    assert recorder.calls == []
    assert TOKEN not in response.text
    assert "anything" not in response.text


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-key"},
        {"Authorization": "Bearer"},
        {"Authorization": "Basic push-api-key-secret"},
        {"X-API-Key": "wrong-key"},
        {"X-API-Key": " "},
        {"Authorization": "bearer wrong", "X-API-Key": "also-wrong"},
    ],
)
def test_push_401_when_key_missing_or_wrong(monkeypatch, tmp_path, headers):
    client, _ = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U1", "text": "hi"},
        headers=headers,
    )
    assert response.status_code == 401
    assert recorder.calls == []
    assert API_KEY not in response.text
    assert TOKEN not in response.text


def test_push_bearer_ignores_case_and_extra_space(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    compared: list[tuple] = []
    real = hmac.compare_digest

    def spy(left, right):
        compared.append((left, right))
        return real(left, right)

    monkeypatch.setattr(main_mod.hmac, "compare_digest", spy)
    response = client.post(
        "/api/push",
        json={"to": "  U123  ", "text": "  排班提醒  "},
        headers={"Authorization": "  bEaReR    push-api-key-secret  "},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "to": "U123", "message_count": 1}
    assert compared == [(API_KEY.encode(), API_KEY.encode())]
    assert recorder.calls[0]["url"] == PUSH_URL
    assert recorder.calls[0]["json"] == {
        "to": "U123",
        "messages": [{"type": "text", "text": "  排班提醒  "}],
    }
    assert recorder.calls[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in response.text
    assert API_KEY not in response.text


def test_push_x_api_key_succeeds(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U55", "text": "hello"},
        headers={"X-API-Key": f"  {API_KEY}  "},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "to": "U55", "message_count": 1}
    assert recorder.calls[0]["url"] == PUSH_URL
    assert recorder.calls[0]["json"] == {
        "to": "U55",
        "messages": [{"type": "text", "text": "hello"}],
    }
    assert API_KEY not in response.text
    assert TOKEN not in response.text


def test_push_503_when_line_token_missing(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path, token="   ")
    recorder = Recorder().install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U1", "text": "hi"},
        headers=_bearer(),
    )
    assert response.status_code == 503
    assert recorder.calls == []
    assert API_KEY not in response.text


def test_allowed_to_permits_listed_ids_and_blocks_others(monkeypatch, tmp_path):
    client, _ = _load_app(
        monkeypatch,
        tmp_path,
        allowed=" U_ok , , U_two , ",
    )
    recorder = Recorder().install(monkeypatch)

    allowed = client.post(
        "/api/push",
        json={"to": "  U_ok  ", "text": "hi"},
        headers=_bearer(),
    )
    assert allowed.status_code == 200
    assert allowed.json() == {"ok": True, "to": "U_ok", "message_count": 1}
    assert recorder.calls[0]["json"]["to"] == "U_ok"

    blocked = client.post(
        "/api/push",
        json={"to": "U_no", "text": "hi"},
        headers=_api_key(),
    )
    assert blocked.status_code == 403
    assert len(recorder.calls) == 1
    assert TOKEN not in blocked.text

    second = client.post(
        "/api/push",
        json={"to": "U_two", "messages": ["one"]},
        headers=_api_key(),
    )
    assert second.status_code == 200
    assert second.json()["message_count"] == 1
    assert recorder.calls[1]["json"] == {
        "to": "U_two",
        "messages": [{"type": "text", "text": "one"}],
    }


def test_blank_allowlist_does_not_restrict(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path, allowed=" , , ")
    recorder = Recorder().install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U-anyone", "text": "hi"},
        headers=_bearer(),
    )
    assert response.status_code == 200
    assert recorder.calls[0]["url"] == PUSH_URL
    assert recorder.calls[0]["json"]["to"] == "U-anyone"


@pytest.mark.parametrize("count", [1, 5])
def test_push_messages_array(monkeypatch, tmp_path, count):
    client, _ = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    messages = [f"第{i}則" for i in range(1, count + 1)]
    response = client.post(
        "/api/push",
        json={"to": "C999", "messages": messages},
        headers=_bearer(),
    )
    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "to": "C999",
        "message_count": count,
    }
    assert recorder.calls[0]["url"] == PUSH_URL
    assert recorder.calls[0]["json"] == {
        "to": "C999",
        "messages": [{"type": "text", "text": text} for text in messages],
    }


def test_push_accepts_5000_characters(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    text = "字" * 5000
    response = client.post(
        "/api/push",
        json={"to": "U1", "text": text},
        headers=_api_key(),
    )
    assert response.status_code == 200
    assert recorder.calls[0]["json"]["messages"] == [{"type": "text", "text": text}]


def test_null_text_with_messages_is_not_both(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U1", "text": None, "messages": ["only"]},
        headers=_bearer(),
    )
    assert response.status_code == 200
    assert recorder.calls[0]["json"]["messages"] == [{"type": "text", "text": "only"}]


@pytest.mark.parametrize(
    "payload",
    [
        {"text": "hi"},
        {"to": "   ", "text": "hi"},
        {"to": " \n ", "text": "hi"},
        {"to": 123, "text": "hi"},
        {"to": "U1", "text": ""},
        {"to": "U1", "text": "   "},
        {"to": "U1", "text": "\n\t"},
        {"to": "U1", "messages": [""]},
        {"to": "U1", "messages": ["ok", "  "]},
        {"to": "U1", "messages": []},
        {"to": "U1", "messages": ["1", "2", "3", "4", "5", "6"]},
        {"to": "U1", "messages": "hello"},
        {"to": "U1", "messages": ["ok", 1]},
        {"to": "U1", "text": "x" * 5001},
        {"to": "U1", "messages": ["ok", "字" * 5001]},
        {"to": "U1", "messages": [{"type": "text", "text": ""}]},
        {"to": "U1", "messages": [{"type": "text", "text": "   "}]},
        {"to": "U1", "messages": [{"type": "text", "text": "\n\t"}]},
        {"to": "U1", "messages": [{"type": "text", "text": "字" * 5001}]},
        {"to": "U1", "messages": [{"type": "text", "text": 1}]},
        {"to": "U1", "messages": [{"type": "text"}]},
        {"to": "U1", "messages": [{"type": "sticker"}]},
        {"to": "U1", "text": "hi", "messages": ["yo"]},
        {"to": "U1"},
        {"to": "U1", "text": None},
        {"to": "U1", "text": None, "messages": None},
    ],
)
def test_push_422_for_invalid_body(monkeypatch, tmp_path, payload):
    client, _ = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    response = client.post("/api/push", json=payload, headers=_bearer())
    assert response.status_code == 422
    assert recorder.calls == []
    assert TOKEN not in response.text
    assert API_KEY not in response.text


def test_line_http_error_is_502_without_secrets(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    Recorder(
        status_code=400,
        text=f"nope {TOKEN} Authorization: Bearer {TOKEN} key={API_KEY}",
    ).install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U1", "text": "hi"},
        headers=_bearer(),
    )
    assert response.status_code == 502
    assert TOKEN not in response.text
    assert API_KEY not in response.text
    assert "Authorization" not in response.text
    assert "Bearer" not in response.text
    assert "channel-secret" not in response.text


def test_line_timeout_is_502_without_secrets(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    Recorder(
        error=httpx.ConnectError(
            f"connection failed {TOKEN} Authorization: Bearer {TOKEN}"
        )
    ).install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U1", "messages": ["hi", "there"]},
        headers=_api_key(),
    )
    assert response.status_code == 502
    body = response.json()
    assert body["detail"] == "LINE push request failed"
    assert TOKEN not in response.text
    assert API_KEY not in response.text
    assert "Authorization" not in response.text


def test_health_has_push_api_key_false(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path, api_key="")
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["has_push_api_key"] is False


def test_health_has_push_api_key_true(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path, api_key=API_KEY)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["has_push_api_key"] is True
    assert API_KEY not in response.text
    assert isinstance(body["has_push_api_key"], bool)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _patch_tokens(monkeypatch: pytest.MonkeyPatch, main_mod, tokens: list[str]) -> None:
    pending = iter(tokens)

    def fake(nbytes: int = 32) -> str:
        assert nbytes == 32
        return next(pending)

    monkeypatch.setattr(main_mod.secrets, "token_urlsafe", fake)


def _media_table(main_mod) -> list[tuple]:
    conn = sqlite3.connect(main_mod.store.db_path)
    try:
        return list(
            conn.execute(
                """
                SELECT token, content_type, expires_at, length(data)
                FROM push_media
                ORDER BY token
                """
            )
        )
    finally:
        conn.close()


def _raw_http(app, method: str, path: str) -> tuple[int, dict[str, str], bytes]:
    """Call the ASGI app directly so a HEAD response keeps its body bytes."""
    messages: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("testserver", 80),
        "root_path": "",
    }
    asyncio.run(app(scope, receive, send))
    start = next(item for item in messages if item["type"] == "http.response.start")
    headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in start["headers"]
    }
    body = b"".join(
        item.get("body", b"")
        for item in messages
        if item["type"] == "http.response.body"
    )
    return start["status"], headers, body


def test_push_messages_sends_text_and_image_objects(monkeypatch: pytest.MonkeyPatch):
    recorder = Recorder().install(monkeypatch)
    LineClient("channel-secret", TOKEN).push_messages(
        "U1",
        [
            "hello",
            {"type": "text", "text": "world"},
            {
                "type": "image",
                "originalContentUrl": "https://cdn.example.com/a.png",
                "previewImageUrl": "https://cdn.example.com/a-small.png",
            },
        ],
    )
    assert recorder.calls == [
        {
            "url": PUSH_URL,
            "headers": {
                "Authorization": f"Bearer {TOKEN}",
                "Content-Type": "application/json",
            },
            "json": {
                "to": "U1",
                "messages": [
                    {"type": "text", "text": "hello"},
                    {"type": "text", "text": "world"},
                    {
                        "type": "image",
                        "originalContentUrl": "https://cdn.example.com/a.png",
                        "previewImageUrl": "https://cdn.example.com/a-small.png",
                    },
                ],
            },
        }
    ]


def test_push_mixed_strings_text_objects_and_images(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    token = "a" * 43
    _patch_tokens(monkeypatch, main_mod, [token])
    preview = "https://cdn.example.com/a-small.png"
    original = "https://cdn.example.com/a.png"
    response = client.post(
        "/api/push",
        json={
            "to": "U1",
            "messages": [
                "純字串",
                {"type": "text", "text": "文字物件"},
                {
                    "type": "image",
                    "originalContentUrl": original,
                    "previewImageUrl": preview,
                },
                {"type": "image", "originalContentUrl": "https://cdn.example.com/b.png?x=1"},
                {"type": "image", "imageBase64": _b64(PNG_BYTES)},
            ],
        },
        headers=_bearer(),
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "to": "U1", "message_count": 5}
    media_url = f"http://testserver/media/{token}.png"
    assert recorder.calls[0]["json"] == {
        "to": "U1",
        "messages": [
            {"type": "text", "text": "純字串"},
            {"type": "text", "text": "文字物件"},
            {
                "type": "image",
                "originalContentUrl": original,
                "previewImageUrl": preview,
            },
            {
                "type": "image",
                "originalContentUrl": "https://cdn.example.com/b.png?x=1",
                "previewImageUrl": "https://cdn.example.com/b.png?x=1",
            },
            {
                "type": "image",
                "originalContentUrl": media_url,
                "previewImageUrl": media_url,
            },
        ],
    }
    assert "imageBase64" not in response.text
    served = client.get(f"/media/{token}.png")
    assert served.status_code == 200
    assert served.content == PNG_BYTES


def test_text_object_accepts_5000_characters(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    text = "字" * 5000
    response = client.post(
        "/api/push",
        json={"to": "U1", "text": None, "messages": [{"type": "text", "text": text}]},
        headers=_api_key(),
    )
    assert response.status_code == 200
    assert recorder.calls[0]["json"]["messages"] == [{"type": "text", "text": text}]


def test_external_image_without_preview_uses_original(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    original = "https://cdn.example.com/full.png"
    response = client.post(
        "/api/push",
        json={
            "to": "U1",
            "messages": [{"type": "image", "originalContentUrl": original}],
        },
        headers=_bearer(),
    )
    assert response.status_code == 200
    assert recorder.calls[0]["json"]["messages"] == [
        {
            "type": "image",
            "originalContentUrl": original,
            "previewImageUrl": original,
        }
    ]


@pytest.mark.parametrize(
    "image",
    [
        {"type": "image", "originalContentUrl": "http://example.com/a.png"},
        {"type": "image", "originalContentUrl": "https://"},
        {"type": "image", "originalContentUrl": ""},
        {"type": "image", "originalContentUrl": "   "},
        {"type": "image", "originalContentUrl": "ftp://example.com/a.png"},
        {"type": "image", "originalContentUrl": "https://example.com/a b.png"},
        {
            "type": "image",
            "originalContentUrl": "https://example.com/a.png",
            "previewImageUrl": "http://example.com/p.png",
        },
        {
            "type": "image",
            "originalContentUrl": "https://example.com/a.png",
            "previewImageUrl": "",
        },
        {
            "type": "image",
            "originalContentUrl": "https://example.com/a.png",
            "previewImageUrl": "   ",
        },
        {
            "type": "image",
            "originalContentUrl": "https://example.com/a.png",
            "imageBase64": "aaaa",
        },
        {"type": "image"},
        {
            "type": "image",
            "originalContentUrl": None,
            "previewImageUrl": "https://example.com/a.png",
        },
    ],
)
def test_external_image_rejects_illegal_urls(monkeypatch, tmp_path, image):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U1", "messages": [image]},
        headers=_bearer(),
    )
    assert response.status_code == 422
    assert recorder.calls == []
    assert _media_table(main_mod) == []
    assert TOKEN not in response.text
    assert API_KEY not in response.text


@pytest.mark.parametrize(
    ("encoded", "content_type", "ext", "payload"),
    [
        (_b64(PNG_BYTES), "image/png", "png", PNG_BYTES),
        ("data:image/png;base64," + _b64(PNG_BYTES), "image/png", "png", PNG_BYTES),
        ("DATA:IMAGE/PNG;BASE64," + _b64(PNG_BYTES), "image/png", "png", PNG_BYTES),
        (_b64(JPEG_BYTES), "image/jpeg", "jpg", JPEG_BYTES),
        ("data:image/jpeg;base64," + _b64(JPEG_BYTES), "image/jpeg", "jpg", JPEG_BYTES),
        ("data:image/jpg;base64," + _b64(JPEG_BYTES), "image/jpeg", "jpg", JPEG_BYTES),
    ],
)
def test_image_base64_png_and_jpeg(monkeypatch, tmp_path, encoded, content_type, ext, payload):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    token = "b" * 43
    _patch_tokens(monkeypatch, main_mod, [token])
    response = client.post(
        "/api/push",
        json={"to": "U9", "messages": [{"type": "image", "imageBase64": encoded}]},
        headers={
            **_bearer(),
            "X-Forwarded-Proto": "https",
            "Host": "line-scheduler.example.com",
        },
    )
    assert response.status_code == 200
    url = f"https://line-scheduler.example.com/media/{token}.{ext}"
    assert recorder.calls[0]["json"]["messages"] == [
        {"type": "image", "originalContentUrl": url, "previewImageUrl": url}
    ]
    served = client.get(f"/media/{token}.{ext}")
    assert served.status_code == 200
    assert served.content == payload
    assert served.headers["content-type"] == content_type


def test_base_url_prefers_forwarded_host_and_public_base_url(monkeypatch, tmp_path):
    client, main_mod = _load_app(
        monkeypatch,
        tmp_path,
        public_base_url="https://cdn.example.com/",
    )
    recorder = Recorder().install(monkeypatch)
    token = "c" * 43
    _patch_tokens(monkeypatch, main_mod, [token])
    response = client.post(
        "/api/push",
        json={"to": "U1", "messages": [{"type": "image", "imageBase64": _b64(JPEG_BYTES)}]},
        headers={
            **_api_key(),
            "X-Forwarded-Proto": "http",
            "X-Forwarded-Host": "ignored.example.com",
            "Host": "also-ignored.example.com",
        },
    )
    assert response.status_code == 200
    url = f"https://cdn.example.com/media/{token}.jpg"
    assert recorder.calls[0]["json"]["messages"] == [
        {"type": "image", "originalContentUrl": url, "previewImageUrl": url}
    ]


def test_base_url_uses_x_forwarded_host_before_host(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    token = "d" * 43
    _patch_tokens(monkeypatch, main_mod, [token])
    response = client.post(
        "/api/push",
        json={"to": "U1", "messages": [{"type": "image", "imageBase64": _b64(PNG_BYTES)}]},
        headers={
            **_bearer(),
            "X-Forwarded-Proto": "https, http",
            "X-Forwarded-Host": "forwarded.example.com, internal",
            "Host": "host.example.com",
        },
    )
    assert response.status_code == 200
    url = f"https://forwarded.example.com/media/{token}.png"
    assert recorder.calls[0]["json"]["messages"][0]["originalContentUrl"] == url


def test_base_url_falls_back_to_request_base_url(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    token = "e" * 43
    _patch_tokens(monkeypatch, main_mod, [token])
    response = client.post(
        "/api/push",
        json={"to": "U1", "messages": [{"type": "image", "imageBase64": _b64(PNG_BYTES)}]},
        headers=_bearer(),
    )
    assert response.status_code == 200
    url = f"http://testserver/media/{token}.png"
    assert recorder.calls[0]["json"]["messages"][0]["originalContentUrl"] == url
    assert recorder.calls[0]["json"]["messages"][0]["previewImageUrl"] == url


def test_media_get_and_head_return_bytes_without_redirect(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    Recorder().install(monkeypatch)
    token = "f" * 43
    _patch_tokens(monkeypatch, main_mod, [token])
    created = client.post(
        "/api/push",
        json={"to": "U1", "messages": [{"type": "image", "imageBase64": _b64(PNG_BYTES)}]},
        headers=_bearer(),
    )
    assert created.status_code == 200
    path = f"/media/{token}.png"

    fetched = client.get(path, follow_redirects=False)
    assert fetched.status_code == 200
    assert fetched.history == []
    assert fetched.is_redirect is False
    assert "location" not in fetched.headers
    assert fetched.content == PNG_BYTES
    assert fetched.headers["content-type"] == "image/png"
    assert fetched.headers["cache-control"] == "public, max-age=86400"
    assert fetched.headers["content-length"] == str(len(PNG_BYTES))

    headed = client.head(path, follow_redirects=False)
    assert headed.status_code == 200
    assert headed.history == []
    assert headed.is_redirect is False
    assert "location" not in headed.headers
    assert headed.headers["content-type"] == "image/png"
    assert headed.headers["cache-control"] == "public, max-age=86400"
    assert headed.headers["content-length"] == str(len(PNG_BYTES))

    for method in ("GET", "HEAD"):
        status, headers, body = _raw_http(main_mod.app, method, path)
        assert status == 200
        assert body == PNG_BYTES
        assert headers["content-type"] == "image/png"
        assert headers["cache-control"] == "public, max-age=86400"
        assert headers["content-length"] == str(len(PNG_BYTES))
        assert "location" not in headers


def test_media_404_for_bad_name_missing_wrong_ext_and_expired(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    Recorder().install(monkeypatch)
    token = "g" * 43
    _patch_tokens(monkeypatch, main_mod, [token])
    created = client.post(
        "/api/push",
        json={"to": "U1", "messages": [{"type": "image", "imageBase64": _b64(JPEG_BYTES)}]},
        headers=_bearer(),
    )
    assert created.status_code == 200
    live = client.get(f"/media/{token}.jpg")
    assert live.status_code == 200
    assert live.content == JPEG_BYTES

    missing_or_invalid = [
        "/media/nope",
        "/media/abc.png",
        f"/media/{'h' * 42}.png",
        f"/media/{'h' * 43}.gif",
        f"/media/{'h' * 43}.jpeg",
        f"/media/{'h' * 43}.PNG",
        f"/media/{'z' * 43}.jpg",
        f"/media/{token}.png",
    ]
    for path in missing_or_invalid:
        for method in (client.get, client.head):
            response = method(path, follow_redirects=False)
            assert response.status_code == 404, path
            assert response.is_redirect is False
            assert JPEG_BYTES not in response.content

    conn = sqlite3.connect(main_mod.store.db_path)
    try:
        conn.execute(
            "UPDATE push_media SET expires_at = ? WHERE token = ?",
            ("2000-01-01T00:00:00.000000+00:00", token),
        )
        conn.commit()
    finally:
        conn.close()
    for method in (client.get, client.head):
        expired = method(f"/media/{token}.jpg", follow_redirects=False)
        assert expired.status_code == 404
        assert expired.is_redirect is False


def test_saving_media_deletes_expired_rows(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path, media_ttl="120")
    Recorder().install(monkeypatch)
    fresh = "i" * 43
    expired = "j" * 43
    kept = "k" * 43
    _patch_tokens(monkeypatch, main_mod, [fresh])
    conn = sqlite3.connect(main_mod.store.db_path)
    try:
        conn.executemany(
            """
            INSERT INTO push_media (token, content_type, data, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            [
                (
                    expired,
                    "image/png",
                    PNG_BYTES,
                    "2000-01-01T00:00:00.000000+00:00",
                ),
                (
                    kept,
                    "image/jpeg",
                    JPEG_BYTES,
                    "2999-01-01T00:00:00.000000+00:00",
                ),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    response = client.post(
        "/api/push",
        json={"to": "U1", "messages": [{"type": "image", "imageBase64": _b64(PNG_BYTES)}]},
        headers=_bearer(),
    )
    assert response.status_code == 200
    rows = {row[0]: row for row in _media_table(main_mod)}
    assert expired not in rows
    assert kept in rows
    assert fresh in rows
    assert rows[fresh][1] == "image/png"
    expires_at = datetime.fromisoformat(rows[fresh][2])
    remaining = expires_at - datetime.now(timezone.utc)
    assert timedelta(seconds=90) < remaining < timedelta(seconds=130)


def test_generated_media_token_is_unguessable(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U1", "messages": [{"type": "image", "imageBase64": _b64(PNG_BYTES)}]},
        headers=_bearer(),
    )
    assert response.status_code == 200
    url = recorder.calls[0]["json"]["messages"][0]["originalContentUrl"]
    assert url.startswith("http://testserver/media/")
    filename = url.rsplit("/", 1)[1]
    assert len(filename) == 43 + len(".png")
    token, ext = filename.split(".")
    assert ext == "png"
    assert len(token) == 43
    served = client.get(f"/media/{filename}")
    assert served.content == PNG_BYTES


@pytest.mark.parametrize(
    "encoded",
    [
        "!!!!",
        "",
        "   ",
        "data:text/plain;base64," + _b64(PNG_BYTES),
        "data:image/png;base64,@@@@",
        "data:image/gif;base64," + _b64(b"GIF89ahello"),
        _b64(b"GIF89ahello"),
        _b64(b"not an image"),
        123,
    ],
)
def test_image_base64_rejects_invalid_payloads(monkeypatch, tmp_path, encoded):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    response = client.post(
        "/api/push",
        json={"to": "U1", "messages": [{"type": "image", "imageBase64": encoded}]},
        headers=_bearer(),
    )
    assert response.status_code == 422
    assert recorder.calls == []
    assert _media_table(main_mod) == []


def test_image_size_limit_is_5mb(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    too_big = b"\xff\xd8\xff" + b"\x00" * (MAX_IMAGE_BYTES - 2)
    assert len(too_big) == MAX_IMAGE_BYTES + 1
    rejected = client.post(
        "/api/push",
        json={"to": "U1", "messages": [{"type": "image", "imageBase64": _b64(too_big)}]},
        headers=_bearer(),
    )
    assert rejected.status_code == 422
    assert recorder.calls == []
    assert _media_table(main_mod) == []

    exact = b"\xff\xd8\xff" + b"\x00" * (MAX_IMAGE_BYTES - 3)
    assert len(exact) == MAX_IMAGE_BYTES
    accepted = client.post(
        "/api/push",
        json={"to": "U1", "messages": [{"type": "image", "imageBase64": _b64(exact)}]},
        headers=_api_key(),
    )
    assert accepted.status_code == 200
    assert len(recorder.calls) == 1
    url = recorder.calls[0]["json"]["messages"][0]["originalContentUrl"]
    served = client.get(url.removeprefix("http://testserver"))
    assert served.status_code == 200
    assert served.content == exact
    assert served.headers["content-type"] == "image/jpeg"


def test_invalid_utf8_body_is_422(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    recorder = Recorder().install(monkeypatch)
    response = client.post(
        "/api/push",
        content=b"\xff",
        headers={**_bearer(), "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert recorder.calls == []
    wrapped = client.post(
        "/api/push",
        content=b'{"to":"U1","text":"' + bytes([0xFF]) + b'"}',
        headers={**_api_key(), "Content-Type": "application/json"},
    )
    assert wrapped.status_code == 422
    assert recorder.calls == []
    assert TOKEN not in wrapped.text
    assert API_KEY not in wrapped.text


def test_push_error_logs_redact_token_and_api_key(monkeypatch, tmp_path, caplog):
    client, _ = _load_app(monkeypatch, tmp_path)
    Recorder(
        status_code=400,
        text=(
            f"nope {TOKEN} secret=channel-secret key={API_KEY} "
            f"Authorization: Bearer {TOKEN}"
        ),
    ).install(monkeypatch)
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        response = client.post(
            "/api/push",
            json={"to": "U1", "text": "hi"},
            headers=_bearer(),
        )
    assert response.status_code == 502
    logged = caplog.text
    assert TOKEN not in logged
    assert API_KEY not in logged
    assert "channel-secret" not in logged
    assert "[redacted]" in logged
    assert TOKEN not in response.text
    assert API_KEY not in response.text


def test_unexpected_push_error_log_redacts_secrets(monkeypatch, tmp_path, caplog):
    client, main_mod = _load_app(monkeypatch, tmp_path)

    def explode(to, texts):
        raise RuntimeError(
            f"boom {TOKEN} {API_KEY} channel-secret Authorization: Bearer {TOKEN}"
        )

    monkeypatch.setattr(main_mod.line, "push_messages", explode)
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        response = client.post(
            "/api/push",
            json={"to": "U1", "messages": ["hi"]},
            headers=_api_key(),
        )
    assert response.status_code == 502
    assert response.json()["detail"] == "LINE push failed"
    assert TOKEN not in caplog.text
    assert API_KEY not in caplog.text
    assert "channel-secret" not in caplog.text
    assert "[redacted]" in caplog.text


def test_image_push_allowlist_does_not_store(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path, allowed="U_ok")
    recorder = Recorder().install(monkeypatch)
    blocked = client.post(
        "/api/push",
        json={"to": "U_no", "messages": [{"type": "image", "imageBase64": _b64(PNG_BYTES)}]},
        headers=_bearer(),
    )
    assert blocked.status_code == 403
    assert recorder.calls == []
    assert _media_table(main_mod) == []
