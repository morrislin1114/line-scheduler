"""Webhook recording, 「列印」 flow, allowlist, dedup, and reply/push fallback."""

from __future__ import annotations

import importlib
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.ibon_client import IbonError
from app.ibon_print import (
    MSG_EXPIRED,
    MSG_IBON_FAILED,
    MSG_NEED_QUOTE,
    MSG_NOT_ALLOWED,
    MSG_TOO_LARGE,
    MSG_UNKNOWN_QUOTE,
    MSG_UNSUPPORTED,
    run_print_job,
)
from app.line_client import LineContentError, LineContentTooLarge, LineReplyError

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _load_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    allowed: str = "",
    max_bytes: str | None = None,
    public_base_url: str = "https://bot.example.com",
):
    monkeypatch.setenv("LINE_CHANNEL_SECRET", "test_secret")
    monkeypatch.setenv("LINE_CHANNEL_ACCESS_TOKEN", "test_token")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "ibon-wh.db"))
    monkeypatch.setenv("SKIP_SIGNATURE_VERIFY", "true")
    monkeypatch.setenv("PUBLIC_BASE_URL", public_base_url)
    monkeypatch.setenv("IBON_ALLOWED_GROUP_IDS", allowed)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    if max_bytes is None:
        monkeypatch.delenv("IBON_MAX_FILE_BYTES", raising=False)
    else:
        monkeypatch.setenv("IBON_MAX_FILE_BYTES", max_bytes)

    import app.config as config_mod
    import app.main as main_mod
    import app.storage as storage_mod

    importlib.reload(config_mod)
    importlib.reload(storage_mod)
    importlib.reload(main_mod)
    main_mod.line.lookup_display_name = lambda *args, **kwargs: ""
    return TestClient(main_mod.app), main_mod


def _inline_print(main_mod, monkeypatch):
    monkeypatch.setattr(
        main_mod,
        "_start_ibon_print",
        lambda reply_token, chat_id, quoted_message_id, public_base_url: main_mod.run_print_job(
            store=main_mod.store,
            line=main_mod.line,
            ibon=main_mod.ibon,
            reply_token=reply_token,
            chat_id=chat_id,
            quoted_message_id=quoted_message_id,
            public_base_url=public_base_url,
            allowed_group_ids=main_mod.settings.ibon_allowed_group_ids,
            max_file_bytes=main_mod.settings.ibon_max_file_bytes,
        ),
    )


def _capture_delivery(main_mod, monkeypatch):
    replies: list[tuple[str, list]] = []
    pushes: list[tuple[str, list]] = []

    def fake_reply(token, messages):
        replies.append((token, list(messages)))

    def fake_push(to, messages):
        pushes.append((to, list(messages)))

    monkeypatch.setattr(main_mod.line, "reply_messages", fake_reply)
    monkeypatch.setattr(main_mod.line, "push_messages", fake_push)
    return replies, pushes


def _file_event(
    *,
    message_id="file-1",
    chat="G1",
    source_type="group",
    file_name="report.pdf",
    file_size=12,
    provider="line",
):
    source = {"type": source_type, "userId": "U1"}
    if source_type == "group":
        source["groupId"] = chat
    else:
        source["roomId"] = chat
    message = {
        "type": "file",
        "id": message_id,
        "fileName": file_name,
        "fileSize": file_size,
    }
    if provider is not None:
        message["contentProvider"] = {"type": provider}
    return {
        "type": "message",
        "replyToken": "tok-file",
        "source": source,
        "message": message,
    }


def _image_event(*, message_id="img-1", chat="G1", provider="line"):
    message = {"type": "image", "id": message_id}
    if provider is not None:
        message["contentProvider"] = {"type": provider}
    return {
        "type": "message",
        "replyToken": "tok-img",
        "source": {"type": "group", "groupId": chat, "userId": "U1"},
        "message": message,
    }


def _print_event(*, quoted=None, chat="G1", source_type="group", text="列印"):
    source = {"type": source_type, "userId": "U1"}
    if source_type == "group":
        source["groupId"] = chat
    elif source_type == "room":
        source["roomId"] = chat
    message = {"type": "text", "id": "print-1", "text": text}
    if quoted is not None:
        message["quotedMessageId"] = quoted
    return {
        "type": "message",
        "replyToken": "tok-print",
        "source": source,
        "message": message,
    }


def _line_files(main_mod):
    conn = sqlite3.connect(main_mod.store.db_path)
    try:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM line_files")]
    finally:
        conn.close()


def test_records_file_and_image_and_ignores_external(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    payload = {
        "events": [
            _file_event(),
            _image_event(),
            _file_event(message_id="ext-1", provider="external"),
            _image_event(message_id="ext-img", provider="external"),
            _file_event(message_id="room-1", chat="R1", source_type="room"),
        ]
    }
    response = client.post("/webhook", json=payload)
    assert response.status_code == 200
    rows = {row["message_id"]: row for row in _line_files(main_mod)}
    assert set(rows) == {"file-1", "img-1", "room-1"}
    assert rows["file-1"]["file_name"] == "report.pdf"
    assert rows["file-1"]["file_size"] == 12
    assert rows["img-1"]["message_type"] == "image"
    assert rows["img-1"]["file_name"] is None
    assert rows["room-1"]["chat_id"] == "R1"


def test_print_without_quote_replies_hint(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    replies, pushes = _capture_delivery(main_mod, monkeypatch)
    response = client.post("/webhook", json={"events": [_print_event()]})
    assert response.status_code == 200
    assert pushes == []
    assert replies[0][1][0]["text"] == MSG_NEED_QUOTE


def test_print_unknown_quote_replies_error(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    response = client.post("/webhook", json={"events": [_print_event(quoted="missing")]})
    assert response.status_code == 200
    assert replies[0][1][0]["text"] == MSG_UNKNOWN_QUOTE


def test_unsupported_extension(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    client.post("/webhook", json={"events": [_file_event(file_name="virus.exe")]})
    called = []
    monkeypatch.setattr(
        main_mod.line,
        "download_message_content",
        lambda *a, **k: called.append(1) or (b"x", "application/octet-stream"),
    )
    client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    assert called == []
    assert replies[0][1][0]["text"] == MSG_UNSUPPORTED


def test_metadata_size_limit_skips_download(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    client.post(
        "/webhook",
        json={"events": [_file_event(file_size=10 * 1024 * 1024 + 1)]},
    )
    called = []
    monkeypatch.setattr(
        main_mod.line,
        "download_message_content",
        lambda *a, **k: called.append(1) or (b"x", "application/pdf"),
    )
    client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    assert called == []
    assert replies[0][1][0]["text"] == MSG_TOO_LARGE


def test_streaming_size_limit(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path, max_bytes="16")
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    client.post("/webhook", json={"events": [_file_event(file_size=8)]})

    def boom(message_id, max_bytes):
        raise LineContentTooLarge("file too large")

    monkeypatch.setattr(main_mod.line, "download_message_content", boom)
    client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    assert "超過" in replies[0][1][0]["text"]


@pytest.mark.parametrize("status", [404, 410])
def test_line_content_expired(monkeypatch, tmp_path, status):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    client.post("/webhook", json={"events": [_file_event()]})

    def boom(message_id, max_bytes):
        raise LineContentError(status, "LINE content expired")

    monkeypatch.setattr(main_mod.line, "download_message_content", boom)
    client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    assert replies[0][1][0]["text"] == MSG_EXPIRED


def test_ibon_failure_message(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    client.post("/webhook", json={"events": [_file_event()]})
    monkeypatch.setattr(
        main_mod.line,
        "download_message_content",
        lambda message_id, max_bytes: (b"%PDF-1.4", "application/pdf"),
    )

    def fail(filename, content):
        raise IbonError("ibon upload failed")

    monkeypatch.setattr(main_mod.ibon, "upload", fail)
    client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    text = replies[0][1][0]["text"]
    assert text == MSG_IBON_FAILED
    assert "token" not in text.lower()
    assert "traceback" not in text.lower()


def test_allowlist_deny_and_allow(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path, allowed="G_OK")
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    client.post("/webhook", json={"events": [_print_event(chat="G_NO", quoted="x")]})
    assert replies[0][1][0]["text"] == MSG_NOT_ALLOWED

    replies.clear()
    client.post("/webhook", json={"events": [_file_event(chat="G_OK")]})
    monkeypatch.setattr(
        main_mod.line,
        "download_message_content",
        lambda message_id, max_bytes: (b"%PDF", "application/pdf"),
    )
    monkeypatch.setattr(
        main_mod.ibon,
        "upload",
        lambda filename, content: {
            "pincode": "1234567890",
            "deadline": "2099/01/01 00:00:00",
            "file_name": "report.pdf",
        },
    )
    client.post("/webhook", json={"events": [_print_event(chat="G_OK", quoted="file-1")]})
    assert "1234567890" in replies[0][1][0]["text"]
    assert replies[0][1][1]["type"] == "image"
    url = replies[0][1][1]["originalContentUrl"]
    assert url.startswith("https://bot.example.com/media/")
    assert url.endswith(".png")
    served = client.get(url.removeprefix("https://bot.example.com"))
    assert served.status_code == 200
    assert served.content.startswith(PNG_MAGIC)


def test_success_image_print_and_reply(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    client.post("/webhook", json={"events": [_image_event(message_id="imgABC123")]})
    monkeypatch.setattr(
        main_mod.line,
        "download_message_content",
        lambda message_id, max_bytes: (b"\xff\xd8\xffjpeg", "image/jpeg"),
    )
    uploaded = {}

    def fake_upload(filename, content):
        uploaded["filename"] = filename
        uploaded["content"] = content
        return {
            "pincode": "0987654321",
            "deadline": "2099/01/02 03:04:05",
            "file_name": filename,
        }

    monkeypatch.setattr(main_mod.ibon, "upload", fake_upload)
    client.post("/webhook", json={"events": [_print_event(quoted="imgABC123")]})
    assert uploaded["filename"] == "line_image_ABC123.jpg"
    text = replies[0][1][0]["text"]
    assert "0987654321" in text
    assert "2099/01/02 03:04:05" in text
    assert "請至 7-ELEVEN ibon 掃描下方 QR Code 或輸入取件編號列印" in text


def test_dedup_reuses_pincode_without_reupload(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    client.post("/webhook", json={"events": [_file_event()]})
    monkeypatch.setattr(
        main_mod.line,
        "download_message_content",
        lambda message_id, max_bytes: (b"%PDF", "application/pdf"),
    )
    uploads = []

    def fake_upload(filename, content):
        uploads.append(filename)
        return {
            "pincode": "1111111111",
            "deadline": "2099/01/01 00:00:00",
            "file_name": "report.pdf",
        }

    monkeypatch.setattr(main_mod.ibon, "upload", fake_upload)
    client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    assert uploads == ["report.pdf"]
    assert replies[0][1][0]["text"] == replies[1][1][0]["text"]
    assert "1111111111" in replies[1][1][0]["text"]


def test_expired_deadline_reuploads(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    client.post("/webhook", json={"events": [_file_event()]})
    monkeypatch.setattr(
        main_mod.line,
        "download_message_content",
        lambda message_id, max_bytes: (b"%PDF", "application/pdf"),
    )
    uploads = []

    def fake_upload(filename, content):
        uploads.append(len(uploads) + 1)
        return {
            "pincode": f"000000000{len(uploads)}",
            "deadline": "2099/01/01 00:00:00",
            "file_name": "report.pdf",
        }

    monkeypatch.setattr(main_mod.ibon, "upload", fake_upload)
    client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    conn = sqlite3.connect(main_mod.store.db_path)
    try:
        conn.execute(
            "UPDATE ibon_jobs SET deadline = ? WHERE quoted_message_id = ?",
            ("2000/01/01 00:00:00", "file-1"),
        )
        conn.commit()
    finally:
        conn.close()
    client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    assert uploads == [1, 2]
    assert "0000000002" in replies[1][1][0]["text"]


def test_reply_falls_back_to_push(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    pushes = []

    def fail_reply(token, messages):
        raise LineReplyError("LINE reply failed (400)")

    monkeypatch.setattr(main_mod.line, "reply_messages", fail_reply)
    monkeypatch.setattr(
        main_mod.line,
        "push_messages",
        lambda to, messages: pushes.append((to, list(messages))),
    )
    client.post("/webhook", json={"events": [_print_event()]})
    assert pushes[0][0] == "G1"
    assert pushes[0][1][0]["text"] == MSG_NEED_QUOTE


def test_webhook_returns_before_print_job(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    started = []

    def slow_start(*args, **kwargs):
        started.append(time.time())

    monkeypatch.setattr(main_mod, "_start_ibon_print", slow_start)
    before = time.time()
    response = client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    assert response.status_code == 200
    assert started
    assert started[0] - before < 2


def test_concurrent_print_uploads_once(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    client.post("/webhook", json={"events": [_file_event()]})
    monkeypatch.setattr(
        main_mod.line,
        "download_message_content",
        lambda message_id, max_bytes: (b"%PDF", "application/pdf"),
    )
    monkeypatch.setattr(main_mod.line, "reply_messages", lambda *a, **k: None)
    monkeypatch.setattr(main_mod.line, "push_messages", lambda *a, **k: None)
    uploads = []
    started = threading.Event()
    release = threading.Event()

    def fake_upload(filename, content):
        uploads.append(filename)
        started.set()
        release.wait(timeout=2)
        return {
            "pincode": "2222222222",
            "deadline": "2099/01/01 00:00:00",
            "file_name": "report.pdf",
        }

    monkeypatch.setattr(main_mod.ibon, "upload", fake_upload)

    def worker():
        run_print_job(
            store=main_mod.store,
            line=main_mod.line,
            ibon=main_mod.ibon,
            reply_token="tok",
            chat_id="G1",
            quoted_message_id="file-1",
            public_base_url="https://bot.example.com",
            allowed_group_ids=(),
            max_file_bytes=10 * 1024 * 1024,
        )

    first = threading.Thread(target=worker)
    second = threading.Thread(target=worker)
    first.start()
    assert started.wait(timeout=2)
    second.start()
    time.sleep(0.1)
    release.set()
    first.join(timeout=3)
    second.join(timeout=3)
    assert uploads == ["report.pdf"]
    job = main_mod.store.get_ibon_job("file-1")
    assert job is not None
    assert job["pincode"] == "2222222222"


def test_print_in_one_to_one_is_ignored(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    called = []
    monkeypatch.setattr(main_mod, "_start_ibon_print", lambda *a, **k: called.append(1))
    payload = {
        "events": [
            {
                "type": "message",
                "replyToken": "tok",
                "source": {"type": "user", "userId": "U1"},
                "message": {"type": "text", "text": "列印"},
            }
        ]
    }
    response = client.post("/webhook", json=payload)
    assert response.status_code == 200
    assert called == []


def test_download_stream_enforces_limit(monkeypatch):
    from app.line_client import LineClient

    class StreamResponse:
        status_code = 200
        headers = {"content-type": "application/pdf", "content-length": "8"}

        def iter_bytes(self):
            yield b"1234"
            yield b"5678"
            yield b"9"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url, headers=None):
            return StreamResponse()

    monkeypatch.setattr("app.line_client.httpx.Client", Client)
    with pytest.raises(LineContentTooLarge):
        LineClient("secret", "token").download_message_content("m1", max_bytes=8)


def test_qr_media_ttl_is_72_hours(monkeypatch, tmp_path):
    client, main_mod = _load_app(monkeypatch, tmp_path)
    _inline_print(main_mod, monkeypatch)
    replies, _ = _capture_delivery(main_mod, monkeypatch)
    client.post("/webhook", json={"events": [_file_event()]})
    monkeypatch.setattr(
        main_mod.line,
        "download_message_content",
        lambda message_id, max_bytes: (b"%PDF", "application/pdf"),
    )
    monkeypatch.setattr(
        main_mod.ibon,
        "upload",
        lambda filename, content: {
            "pincode": "1234567890",
            "deadline": "2099/01/01 00:00:00",
            "file_name": "report.pdf",
        },
    )
    client.post("/webhook", json={"events": [_print_event(quoted="file-1")]})
    url = replies[0][1][1]["originalContentUrl"]
    token = url.rsplit("/", 1)[1].removesuffix(".png")
    conn = sqlite3.connect(main_mod.store.db_path)
    try:
        row = conn.execute(
            "SELECT expires_at FROM push_media WHERE token = ?",
            (token,),
        ).fetchone()
    finally:
        conn.close()
    expires = datetime.fromisoformat(row[0])
    remaining = expires - datetime.now(timezone.utc)
    assert timedelta(hours=71) < remaining < timedelta(hours=73)
    taipei_now = datetime.now(ZoneInfo("Asia/Taipei"))
    assert taipei_now.tzinfo is not None
