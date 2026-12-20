"""Authenticated LINE push API and client tests."""

import hmac
import importlib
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


def _load_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    api_key: str = API_KEY,
    token: str = TOKEN,
    allowed: str = "",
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
