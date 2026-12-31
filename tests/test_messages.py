"""Webhook message history, TTL cleanup, and GET /api/messages."""

from __future__ import annotations

import importlib
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.line_client import LINE_API_BASE, LineClient
from app.message_history import parse_limit, parse_since, summarize_message
from app.storage import ShiftStore

API_KEY = "push-api-key-secret"
TOKEN = "line-channel-token-secret"
GROUP_ID = "C73d5e611b5d7bff84f06554cb014488f"


def _load_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    api_key: str = API_KEY,
    token: str = TOKEN,
    push_allowed: str = "",
    messages_allowed: str | None = None,
    history_ttl: str | None = None,
):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "channel-secret")
    monkeypatch.setenv("LINE_CHANNEL_ACCESS_TOKEN", token)
    monkeypatch.setenv("PUSH_API_KEY", api_key)
    monkeypatch.setenv("PUSH_ALLOWED_TO", push_allowed)
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "messages.db"))
    monkeypatch.setenv("SKIP_SIGNATURE_VERIFY", "true")
    monkeypatch.setenv("XAI_API_KEY", "")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    if messages_allowed is None:
        monkeypatch.setenv(
            "MESSAGES_ALLOWED_TO",
            f"{GROUP_ID},Rroom1,Uuser1,G1",
        )
    else:
        monkeypatch.setenv("MESSAGES_ALLOWED_TO", messages_allowed)
    if history_ttl is None:
        monkeypatch.delenv("MESSAGE_HISTORY_TTL_SECONDS", raising=False)
    else:
        monkeypatch.setenv("MESSAGE_HISTORY_TTL_SECONDS", history_ttl)

    import app.config as config_mod
    import app.main as main_mod
    import app.storage as storage_mod

    importlib.reload(config_mod)
    importlib.reload(storage_mod)
    importlib.reload(main_mod)
    monkeypatch.setattr(
        main_mod.line,
        "peek_cached_display_name",
        lambda source_id, user_id: "柔柔" if user_id else "",
    )
    monkeypatch.setattr(
        main_mod.line,
        "fetch_display_name",
        lambda user_id, source_type="", source_id="", **kwargs: "柔柔" if user_id else "",
    )
    return TestClient(main_mod.app), main_mod


def _bearer(key: str = API_KEY) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _event(
    *,
    source: dict,
    message: dict,
    timestamp_ms: int | None = None,
    mode: str = "active",
) -> dict:
    payload = {
        "type": "message",
        "mode": mode,
        "replyToken": "tok",
        "source": source,
        "message": message,
    }
    if timestamp_ms is not None:
        payload["timestamp"] = timestamp_ms
    return payload


def _rows(main_mod) -> list[dict]:
    conn = sqlite3.connect(main_mod.store.db_path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM group_messages ORDER BY id")]
    finally:
        conn.close()


def test_summarize_text_and_non_text_messages():
    assert summarize_message({"type": "text", "text": "好，路上小心！"}) == "好，路上小心！"
    assert summarize_message({"type": "image"}) == "[圖片]"
    assert summarize_message({"type": "file", "fileName": "xxx.pdf"}) == "[檔案: xxx.pdf]"
    assert summarize_message({"type": "file"}) == "[檔案]"
    assert summarize_message({"type": "sticker"}) == "[貼圖]"
    assert summarize_message({"type": "audio"}) == "[語音]"
    assert summarize_message({"type": "video"}) == "[影片]"
    assert summarize_message({"type": "location"}) == "[位置]"


@pytest.mark.parametrize(
    ("source", "source_id", "source_type"),
    [
        ({"type": "group", "groupId": GROUP_ID, "userId": "U1"}, GROUP_ID, "group"),
        ({"type": "room", "roomId": "Rroom1", "userId": "U1"}, "Rroom1", "room"),
        ({"type": "user", "userId": "Uuser1"}, "Uuser1", "user"),
    ],
)
def test_webhook_records_text_for_group_room_user(
    monkeypatch, tmp_path, source, source_id, source_type
):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main_mod.line, "reply_text", lambda *a, **k: None)
    response = client.post(
        "/webhook",
        json={
            "events": [
                _event(
                    source=source,
                    message={"type": "text", "id": f"m-{source_type}", "text": "哈囉"},
                    timestamp_ms=1_767_171_900_000,
                )
            ]
        },
    )
    assert response.status_code == 200
    rows = _rows(main_mod)
    assert len(rows) == 1
    assert rows[0]["source_id"] == source_id
    assert rows[0]["source_type"] == source_type
    assert rows[0]["user_id"] == source.get("userId")
    assert rows[0]["display_name"] == "柔柔"
    assert rows[0]["message_id"] == f"m-{source_type}"
    assert rows[0]["message_type"] == "text"
    assert rows[0]["text"] == "哈囉"


@pytest.mark.parametrize(
    ("message", "expected_type", "expected_text"),
    [
        ({"type": "image", "id": "img-1"}, "image", "[圖片]"),
        (
            {"type": "file", "id": "file-1", "fileName": "xxx.pdf"},
            "file",
            "[檔案: xxx.pdf]",
        ),
        ({"type": "sticker", "id": "st-1"}, "sticker", "[貼圖]"),
        ({"type": "audio", "id": "au-1"}, "audio", "[語音]"),
        ({"type": "video", "id": "vi-1"}, "video", "[影片]"),
        ({"type": "location", "id": "loc-1"}, "location", "[位置]"),
    ],
)
def test_webhook_records_non_text_summaries(
    monkeypatch, tmp_path, message, expected_type, expected_text
):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main_mod.line, "reply_text", lambda *a, **k: None)
    monkeypatch.setattr(main_mod, "_start_audio", lambda *a, **k: None)
    response = client.post(
        "/webhook",
        json={
            "events": [
                _event(
                    source={"type": "group", "groupId": GROUP_ID, "userId": "U1"},
                    message=message,
                )
            ]
        },
    )
    assert response.status_code == 200
    rows = _rows(main_mod)
    assert len(rows) == 1
    assert rows[0]["message_type"] == expected_type
    assert rows[0]["text"] == expected_text


def test_webhook_redelivery_is_idempotent(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main_mod.line, "reply_text", lambda *a, **k: None)
    payload = {
        "events": [
            _event(
                source={"type": "group", "groupId": GROUP_ID, "userId": "U1"},
                message={"type": "text", "id": "dup-1", "text": "第一次"},
            )
        ]
    }
    assert client.post("/webhook", json=payload).status_code == 200
    payload["events"][0]["message"]["text"] = "重送不該覆寫"
    assert client.post("/webhook", json=payload).status_code == 200
    rows = _rows(main_mod)
    assert len(rows) == 1
    assert rows[0]["text"] == "第一次"


def test_webhook_missing_message_id_still_records(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main_mod.line, "reply_text", lambda *a, **k: None)
    for text in ("一", "二"):
        response = client.post(
            "/webhook",
            json={
                "events": [
                    _event(
                        source={"type": "group", "groupId": GROUP_ID, "userId": "U1"},
                        message={"type": "text", "text": text},
                    )
                ]
            },
        )
        assert response.status_code == 200
    rows = _rows(main_mod)
    assert [row["text"] for row in rows] == ["一", "二"]
    assert all(row["message_id"] is None for row in rows)


def test_profile_lookup_cache_and_graceful_degradation(monkeypatch):
    calls: list[str] = []

    class _Resp:
        def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
            self.status_code = status_code
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

    class Client:
        def __init__(self, *args, **kwargs):
            self.timeout = kwargs.get("timeout")

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def get(self, url, headers=None):
            calls.append(url)
            if "timeout-user" in url:
                raise httpx.TimeoutException("timed out")
            if "boom-user" in url:
                raise httpx.ConnectError("network down")
            if "bad-user" in url:
                return _Resp(404, text="not found")
            return _Resp(200, {"displayName": "Kelly"})

    monkeypatch.setattr("app.line_client.httpx.Client", Client)
    client = LineClient("secret", TOKEN)

    assert (
        client.lookup_display_name("Uok", source_type="group", source_id=GROUP_ID)
        == "Kelly"
    )
    assert (
        client.lookup_display_name("Uok", source_type="group", source_id=GROUP_ID)
        == "Kelly"
    )
    assert calls == [f"{LINE_API_BASE}/group/{GROUP_ID}/member/Uok"]

    assert client.lookup_display_name("Uok", source_type="room", source_id="R1") == "Kelly"
    assert calls[-1] == f"{LINE_API_BASE}/room/R1/member/Uok"
    assert client.lookup_display_name("Uok", source_type="user", source_id="Uok") == "Kelly"
    assert calls[-1] == f"{LINE_API_BASE}/profile/Uok"

    assert (
        client.lookup_display_name("timeout-user", source_type="group", source_id=GROUP_ID)
        == ""
    )
    assert (
        client.lookup_display_name("boom-user", source_type="group", source_id=GROUP_ID)
        == ""
    )
    assert (
        client.lookup_display_name("bad-user", source_type="group", source_id=GROUP_ID)
        == ""
    )
    failed_calls = len(calls)
    assert (
        client.lookup_display_name("bad-user", source_type="group", source_id=GROUP_ID)
        == ""
    )
    assert len(calls) == failed_calls
    assert LineClient("secret", "").lookup_display_name(
        "Uok", source_type="group", source_id=GROUP_ID
    ) == ""


def test_profile_urls_are_percent_encoded(monkeypatch):
    calls: list[str] = []

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"displayName": "A B"}

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def get(self, url, headers=None):
            calls.append(url)
            return _Resp()

    monkeypatch.setattr("app.line_client.httpx.Client", Client)
    client = LineClient("secret", TOKEN)
    client.lookup_display_name("U/1", source_type="group", source_id="C id")
    assert calls == [f"{LINE_API_BASE}/group/C%20id/member/U%2F1"]


def test_webhook_succeeds_when_profile_lookup_fails(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main_mod.line, "reply_text", lambda *a, **k: None)

    def boom(*args, **kwargs):
        raise RuntimeError("profile exploded")

    monkeypatch.setattr(
        main_mod.line, "peek_cached_display_name", lambda *a, **k: None
    )
    monkeypatch.setattr(main_mod.line, "fetch_display_name", boom)
    response = client.post(
        "/webhook",
        json={
            "events": [
                _event(
                    source={"type": "group", "groupId": GROUP_ID, "userId": "U1"},
                    message={"type": "text", "id": "keep-going", "text": "仍要處理"},
                )
            ]
        },
    )
    assert response.status_code == 200
    # Recording is best-effort; a lookup crash must not 500 the webhook.
    # The message may be missing if the whole record helper aborted, which is
    # acceptable as long as existing handlers still ran and the webhook is 200.
    assert response.text == "OK"


def test_webhook_records_empty_name_when_profile_returns_blank(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main_mod.line, "reply_text", lambda *a, **k: None)
    monkeypatch.setattr(
        main_mod.line, "peek_cached_display_name", lambda *a, **k: None
    )
    monkeypatch.setattr(main_mod.line, "fetch_display_name", lambda *a, **k: "")
    response = client.post(
        "/webhook",
        json={
            "events": [
                _event(
                    source={"type": "group", "groupId": GROUP_ID, "userId": "U1"},
                    message={"type": "text", "id": "blank-name", "text": "嗨"},
                )
            ]
        },
    )
    assert response.status_code == 200
    rows = _rows(main_mod)
    assert rows[0]["text"] == "嗨"
    # Background fetch may finish immediately in tests; empty stays empty.
    assert rows[0]["display_name"] == ""


def test_ttl_expired_rows_are_purged_and_never_returned(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path, history_ttl="60")
    store = main_mod.store
    now = datetime.now(timezone.utc)
    store.save_group_message(
        source_id=GROUP_ID,
        source_type="group",
        user_id="U1",
        display_name="A",
        message_id="old",
        message_type="text",
        text="過期",
        created_at=now - timedelta(seconds=120),
        ttl_seconds=60,
    )
    store.save_group_message(
        source_id=GROUP_ID,
        source_type="group",
        user_id="U1",
        display_name="A",
        message_id="fresh",
        message_type="text",
        text="還在",
        created_at=now,
        ttl_seconds=60,
    )
    listed = store.list_group_messages(GROUP_ID, ttl_seconds=60)
    assert [item["message_id"] for item in listed] == ["fresh"]
    remaining = {row["message_id"] for row in _rows(main_mod)}
    assert remaining == {"fresh"}

    response = client.get(
        "/api/messages",
        params={"to": GROUP_ID},
        headers=_bearer(),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["messages"][0]["text"] == "還在"


@pytest.mark.parametrize("api_key", ["", "   "])
def test_messages_503_when_api_key_missing(monkeypatch, tmp_path, api_key):
    client, _ = _load_app(monkeypatch, tmp_path, api_key=api_key)
    response = client.get(
        "/api/messages",
        params={"to": GROUP_ID},
        headers=_bearer("anything"),
    )
    assert response.status_code == 503
    assert API_KEY not in response.text


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-key"},
        {"X-API-Key": "wrong-key"},
        {"Authorization": "Basic push-api-key-secret"},
    ],
)
def test_messages_401_when_key_missing_or_wrong(monkeypatch, tmp_path, headers):
    client, _ = _load_app(monkeypatch, tmp_path)
    response = client.get("/api/messages", params={"to": GROUP_ID}, headers=headers)
    assert response.status_code == 401


def test_messages_auth_accepts_bearer_and_x_api_key(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    main_mod.store.save_group_message(
        source_id=GROUP_ID,
        source_type="group",
        user_id="U1",
        display_name="柔柔",
        message_id="m1",
        message_type="text",
        text="好，路上小心！",
        created_at=datetime(2026, 12, 31, 9, 5, tzinfo=timezone.utc),
    )
    for headers in (_bearer(), {"X-API-Key": API_KEY}):
        response = client.get("/api/messages", params={"to": GROUP_ID}, headers=headers)
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["to"] == GROUP_ID
        assert body["count"] == 1
        assert body["messages"][0]["text"] == "好，路上小心！"
        assert body["messages"][0]["created_at"] == "2026-12-31T09:05:00.000Z"
        assert response.headers["cache-control"] == "no-store"
        assert body["messages"][0]["display_name"] == "柔柔"


def test_messages_allowlist_prefers_messages_allowed_to(monkeypatch, tmp_path):
    client, main_mod = _load_app(
        monkeypatch,
        tmp_path,
        push_allowed="Cpush",
        messages_allowed=f" {GROUP_ID} , , ",
    )
    main_mod.store.save_group_message(
        source_id=GROUP_ID,
        source_type="group",
        message_id="m1",
        message_type="text",
        text="ok",
    )
    allowed = client.get("/api/messages", params={"to": GROUP_ID}, headers=_bearer())
    assert allowed.status_code == 200
    blocked = client.get("/api/messages", params={"to": "Cpush"}, headers=_bearer())
    assert blocked.status_code == 403


def test_messages_allowlist_does_not_fall_back_to_push_allowed_to(monkeypatch, tmp_path):
    client, _ = _load_app(
        monkeypatch,
        tmp_path,
        push_allowed=GROUP_ID,
        messages_allowed="",
    )
    response = client.get("/api/messages", params={"to": GROUP_ID}, headers=_bearer())
    assert response.status_code == 503
    assert "Message history is not configured" in response.json()["detail"]
    assert response.headers["cache-control"] == "no-store"


def test_messages_unset_allowlist_is_503(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path, messages_allowed="")
    response = client.get("/api/messages", params={"to": GROUP_ID}, headers=_bearer())
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"


def test_webhook_does_not_record_when_allowlist_unset_or_source_missing(
    monkeypatch, tmp_path
):
    client, main_mod = _load_app(monkeypatch, tmp_path, messages_allowed="")
    monkeypatch.setattr(main_mod.line, "reply_text", lambda *a, **k: None)
    payload = {
        "events": [
            _event(
                source={"type": "group", "groupId": GROUP_ID, "userId": "U1"},
                message={"type": "text", "id": "no-allow", "text": "不該寫入"},
            )
        ]
    }
    assert client.post("/webhook", json=payload).status_code == 200
    assert _rows(main_mod) == []

    client, main_mod = _load_app(
        monkeypatch, tmp_path, messages_allowed="Cother"
    )
    monkeypatch.setattr(main_mod.line, "reply_text", lambda *a, **k: None)
    assert client.post("/webhook", json=payload).status_code == 200
    assert _rows(main_mod) == []


def test_messages_missing_to_is_400(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    for params in ({}, {"to": ""}, {"to": "   "}):
        response = client.get("/api/messages", params=params, headers=_bearer())
        assert response.status_code == 400
        assert "to" in response.json()["detail"]


def test_messages_invalid_since_is_400(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    for since in ("", "yesterday", "not-a-time", "2026-13-40"):
        response = client.get(
            "/api/messages",
            params={"to": GROUP_ID, "since": since},
            headers=_bearer(),
        )
        assert response.status_code == 400
        assert "since" in response.json()["detail"]


def test_messages_invalid_limit_is_400_and_over_max_is_clamped(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    for limit in ("0", "-1", "abc", "1.5", ""):
        response = client.get(
            "/api/messages",
            params={"to": GROUP_ID, "limit": limit},
            headers=_bearer(),
        )
        assert response.status_code == 400

    now = datetime.now(timezone.utc)
    for index in range(5):
        main_mod.store.save_group_message(
            source_id=GROUP_ID,
            source_type="group",
            message_id=f"m{index}",
            message_type="text",
            text=str(index),
            created_at=now + timedelta(seconds=index),
        )
    clamped = client.get(
        "/api/messages",
        params={"to": GROUP_ID, "limit": "1000"},
        headers=_bearer(),
    )
    assert clamped.status_code == 200
    assert clamped.json()["count"] == 5


def test_since_iso_and_epoch_are_strictly_greater(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    first = datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc)
    second = datetime(2026, 12, 31, 9, 5, tzinfo=timezone.utc)
    main_mod.store.save_group_message(
        source_id=GROUP_ID,
        source_type="group",
        message_id="a",
        message_type="text",
        text="earlier",
        created_at=first,
    )
    main_mod.store.save_group_message(
        source_id=GROUP_ID,
        source_type="group",
        message_id="b",
        message_type="text",
        text="later",
        created_at=second,
    )

    iso = client.get(
        "/api/messages",
        params={"to": GROUP_ID, "since": "2026-12-31T09:00:00Z"},
        headers=_bearer(),
    )
    assert iso.status_code == 200
    assert [item["text"] for item in iso.json()["messages"]] == ["later"]

    offset = client.get(
        "/api/messages",
        params={"to": GROUP_ID, "since": "2026-12-31T17:00:00+08:00"},
        headers=_bearer(),
    )
    assert [item["text"] for item in offset.json()["messages"]] == ["later"]

    naive = client.get(
        "/api/messages",
        params={"to": GROUP_ID, "since": "2026-12-31T09:00:00"},
        headers=_bearer(),
    )
    assert [item["text"] for item in naive.json()["messages"]] == ["later"]

    epoch = client.get(
        "/api/messages",
        params={"to": GROUP_ID, "since": str(int(first.timestamp()))},
        headers=_bearer(),
    )
    assert [item["text"] for item in epoch.json()["messages"]] == ["later"]

    epoch_float = client.get(
        "/api/messages",
        params={"to": GROUP_ID, "since": str(first.timestamp())},
        headers=_bearer(),
    )
    assert [item["text"] for item in epoch_float.json()["messages"]] == ["later"]


def test_limit_returns_latest_n_sorted_oldest_to_newest(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    base = datetime(2026, 12, 31, 8, 0, tzinfo=timezone.utc)
    for index in range(5):
        main_mod.store.save_group_message(
            source_id=GROUP_ID,
            source_type="group",
            user_id="U1",
            display_name="柔柔",
            message_id=f"m{index}",
            message_type="text",
            text=f"msg-{index}",
            created_at=base + timedelta(minutes=index),
        )
    response = client.get(
        "/api/messages",
        params={"to": GROUP_ID, "limit": "3"},
        headers=_bearer(),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 3
    assert [item["text"] for item in body["messages"]] == ["msg-2", "msg-3", "msg-4"]
    assert [item["created_at"] for item in body["messages"]] == [
        "2026-12-31T08:02:00.000Z",
        "2026-12-31T08:03:00.000Z",
        "2026-12-31T08:04:00.000Z",
    ]


def test_empty_result(monkeypatch, tmp_path):
    client, _ = _load_app(monkeypatch, tmp_path)
    response = client.get(
        "/api/messages",
        params={"to": GROUP_ID},
        headers=_bearer(),
    )
    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "to": GROUP_ID,
        "count": 0,
        "messages": [],
    }


def test_invalid_history_ttl_falls_back_to_default(monkeypatch, tmp_path):
    for raw in ("", "abc", "0", "-5"):
        client, main_mod = _load_app(monkeypatch, tmp_path, history_ttl=raw)
        assert main_mod.settings.message_history_ttl_seconds == 604800


def test_parse_since_and_limit_helpers():
    assert parse_since("2026-12-31T09:05:00Z") == datetime(
        2026, 12, 31, 9, 5, tzinfo=timezone.utc
    )
    assert parse_since("2026-12-31T09:05:02.250Z") == datetime(
        2026, 12, 31, 9, 5, 2, 250000, tzinfo=timezone.utc
    )
    assert parse_limit(None) == 20
    assert parse_limit("100") == 100
    assert parse_limit("101") == 100
    with pytest.raises(ValueError):
        parse_limit("0")
    with pytest.raises(ValueError):
        parse_since("nope")


class _FakeConn:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, sql, params=()):
        self.statements.append(sql)
        return self


def test_postgres_group_messages_queries_use_percent_placeholders():
    captured: list[tuple[str, tuple]] = []

    class _Result:
        def fetchall(self):
            return []

        def fetchone(self):
            return {"id": 1}

    class _Conn:
        def execute(self, sql, params=()):
            captured.append((sql, tuple(params) if params is not None else ()))
            return _Result()

        def commit(self):
            return None

        def rollback(self):
            return None

        def close(self):
            return None

    class _Ctx:
        def __enter__(self):
            return _Conn()

        def __exit__(self, exc_type, exc, tb):
            return False

    store = object.__new__(ShiftStore)
    store.backend = "postgres"
    store._conn = lambda: _Ctx()  # type: ignore[method-assign]
    store.save_group_message(
        source_id=GROUP_ID,
        source_type="group",
        user_id="U1",
        display_name="柔柔",
        message_id="pg-1",
        message_type="text",
        text="hello",
        created_at=datetime(2026, 12, 31, 9, 5, tzinfo=timezone.utc),
    )
    store.list_group_messages(
        GROUP_ID,
        since=datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc),
        limit=20,
    )
    sql = "\n".join(item[0] for item in captured)
    assert "%s" in sql
    assert "?" not in sql
    assert "ON CONFLICT (message_id) DO NOTHING" in sql
    assert "created_at > %s" in sql
    assert "ORDER BY created_at DESC, id DESC" in sql


def test_postgres_and_sqlite_group_messages_schema_parity():
    sqlite_store = object.__new__(ShiftStore)
    sqlite_store.backend = "sqlite"
    sqlite_conn = _FakeConn()
    sqlite_store._ensure_group_messages(sqlite_conn)
    sqlite_sql = "\n".join(sqlite_conn.statements)
    assert "INTEGER PRIMARY KEY AUTOINCREMENT" in sqlite_sql
    assert "created_at TEXT NOT NULL" in sqlite_sql
    assert "message_id TEXT UNIQUE" in sqlite_sql
    assert "idx_group_messages_source_created" in sqlite_sql
    assert "idx_group_messages_created_at" in sqlite_sql
    assert "TIMESTAMPTZ" not in sqlite_sql
    assert "BIGSERIAL" not in sqlite_sql

    pg_store = object.__new__(ShiftStore)
    pg_store.backend = "postgres"
    pg_conn = _FakeConn()
    pg_store._ensure_group_messages(pg_conn)
    pg_sql = "\n".join(pg_conn.statements)
    assert "BIGSERIAL PRIMARY KEY" in pg_sql
    assert "created_at TIMESTAMPTZ NOT NULL" in pg_sql
    assert "message_id TEXT UNIQUE" in pg_sql
    assert "idx_group_messages_source_created" in pg_sql
    assert "idx_group_messages_created_at" in pg_sql
    assert "AUTOINCREMENT" not in pg_sql
    assert sqlite_store._ph() == "?"
    assert pg_store._ph() == "%s"


def test_sqlite_store_roundtrip_and_on_conflict(tmp_path: Path):
    store = ShiftStore(tmp_path / "history.db")
    store.save_group_message(
        source_id=GROUP_ID,
        source_type="group",
        user_id="U1",
        display_name="柔柔",
        message_id="same",
        message_type="text",
        text="原文",
        created_at=datetime(2026, 12, 31, 9, 5, tzinfo=timezone.utc),
    )
    store.save_group_message(
        source_id=GROUP_ID,
        source_type="group",
        user_id="U1",
        display_name="別人",
        message_id="same",
        message_type="text",
        text="不該寫入",
        created_at=datetime(2026, 12, 31, 9, 6, tzinfo=timezone.utc),
    )
    rows = store.list_group_messages(GROUP_ID)
    assert len(rows) == 1
    assert rows[0]["text"] == "原文"
    assert rows[0]["created_at"] == datetime(2026, 12, 31, 9, 5, tzinfo=timezone.utc)


def _wait_for_display_name(main_mod, expected: str, timeout: float = 2.0) -> str:
    deadline = time.time() + timeout
    name = ""
    while time.time() < deadline:
        rows = _rows(main_mod)
        if rows:
            name = rows[0]["display_name"]
            if name == expected:
                return name
        time.sleep(0.02)
    return name


def test_slow_profile_lookup_does_not_block_webhook(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main_mod.line, "reply_text", lambda *a, **k: None)
    monkeypatch.setattr(
        main_mod.line, "peek_cached_display_name", lambda *a, **k: None
    )

    def slow_fetch(*args, **kwargs):
        time.sleep(1.5)
        return "晚到的名字"

    monkeypatch.setattr(main_mod.line, "fetch_display_name", slow_fetch)
    started = time.monotonic()
    response = client.post(
        "/webhook",
        json={
            "events": [
                _event(
                    source={"type": "group", "groupId": GROUP_ID, "userId": "U1"},
                    message={"type": "text", "id": "slow-1", "text": "先寫入"},
                )
            ]
        },
    )
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert elapsed < 1.0
    rows = _rows(main_mod)
    assert len(rows) == 1
    assert rows[0]["text"] == "先寫入"
    assert rows[0]["display_name"] == ""
    assert _wait_for_display_name(main_mod, "晚到的名字") == "晚到的名字"


def test_since_roundtrip_with_millisecond_created_at(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    stamp = datetime(2026, 12, 31, 9, 5, 2, 250000, tzinfo=timezone.utc)
    main_mod.store.save_group_message(
        source_id=GROUP_ID,
        source_type="group",
        message_id="ms-1",
        message_type="text",
        text="毫秒",
        created_at=stamp,
    )
    first = client.get("/api/messages", params={"to": GROUP_ID}, headers=_bearer())
    assert first.status_code == 200
    created_at = first.json()["messages"][0]["created_at"]
    assert created_at == "2026-12-31T09:05:02.250Z"
    second = client.get(
        "/api/messages",
        params={"to": GROUP_ID, "since": created_at},
        headers=_bearer(),
    )
    assert second.status_code == 200
    assert second.json()["count"] == 0
    assert second.json()["messages"] == []


def test_existing_webhook_command_still_replies(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    replies: list[str] = []
    monkeypatch.setattr(main_mod.line, "reply_text", lambda token, text: replies.append(text))
    monkeypatch.setattr(main_mod.line, "get_display_name", lambda *a, **k: "Morris")
    response = client.post(
        "/webhook",
        json={
            "events": [
                _event(
                    source={"type": "group", "groupId": "G1", "userId": "U1"},
                    message={"type": "text", "id": "cmd-1", "text": "7/25 9-13"},
                )
            ]
        },
    )
    assert response.status_code == 200
    assert any("已新增" in text for text in replies)
    assert _rows(main_mod)[0]["text"] == "7/25 9-13"
