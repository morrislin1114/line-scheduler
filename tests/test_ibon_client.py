"""ibon HTTP client: 4-step flow, retries, chunking, and filename sanitizing."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.ibon_client import (
    DEFAULT_CHUNK_SIZE,
    GET_CHUNKSIZE_URL,
    GET_ENTRY_URL,
    GET_PINCODE_URL,
    UPLOAD_URL,
    IbonClient,
    IbonError,
    lc,
    make_disposable,
    make_key,
    sanitize_filename,
)


def test_lc_lowercases_first_character_recursively():
    payload = {
        "Code": 20000,
        "Result": {"Token": "abc", "DeadLine": "2026/12/27 12:00:00", "UUID": "u1"},
        "Items": [{"Pincode": "1234567890"}],
    }
    converted = lc(payload)
    assert converted["code"] == 20000
    assert converted["result"]["token"] == "abc"
    assert converted["result"]["deadLine"] == "2026/12/27 12:00:00"
    assert converted["result"]["uUID"] == "u1"
    assert converted["items"][0]["pincode"] == "1234567890"


def test_make_disposable_checksum_and_shape():
    value = make_disposable()
    body, checksum = value.rsplit(".", 1)
    assert checksum.isdigit()
    parts = body.split("-")
    assert len(parts) == 5
    assert parts[2].startswith("4")
    total = 0
    for index in (1, 6, 8, 10):
        char = body[index]
        if char.isdigit():
            total += int(char)
        elif char.isalpha():
            total += ord(char)
    assert int(checksum) == total


def test_make_key_returns_base64_and_t1():
    key, t1 = make_key("12345-67890-41234-81234-12345.99")
    decoded = base64.b64decode(key.encode("ascii"))
    assert decoded
    switch, offset, inserted, removed, nonce = t1.split("-")
    assert switch in {"1", "2"}
    assert offset.isdigit()
    assert len(nonce) == 5
    if switch == "1":
        assert len(inserted) == 1
        assert removed == ""
    else:
        assert inserted == ""
        assert len(removed) == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("報告 最終.pdf", "報告_最終.pdf"),
        (r'a\b/c:d*e?f"g<h>i|j^k`l!m.txt', "a_b_c_d_e_f_g_h_i_j_k_l_m.txt"),
        ("already_ok.docx", "already_ok.docx"),
        ("   ", "file"),
    ],
)
def test_sanitize_filename(raw, expected):
    assert sanitize_filename(raw) == expected


class _IbonScript:
    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.entry_responses: list[dict] = [
            {
                "code": 20000,
                "msg": "success",
                "result": {"token": "entry-token", "uuid": "entry-uuid"},
            }
        ]
        self.pincode_response = {
            "Code": 20000,
            "Msg": "success",
            "Result": {
                "Pincode": "1234567890",
                "DeadLine": "2026/12/27 18:00:00",
            },
        }
        self.chunk_response: object = {"ChunkSize": 2097152}
        self.chunk_status = 200
        self.upload_statuses = ["S"]
        self.upload_http = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = str(request.url)
        if url == GET_ENTRY_URL:
            payload = self.entry_responses.pop(0)
            return httpx.Response(200, json=payload)
        if url == GET_PINCODE_URL:
            assert request.headers["Authorization"] == "entry-token"
            assert not request.headers["Authorization"].lower().startswith("bearer ")
            assert request.headers["Key"] == "entry-uuid"
            assert request.headers["FV"] == "4.2.6"
            body = json.loads(request.content.decode("utf-8"))
            assert body["Data"]["SelectType"] == "FNOMAL"
            return httpx.Response(200, json=self.pincode_response)
        if url == GET_CHUNKSIZE_URL:
            if self.chunk_status != 200:
                return httpx.Response(self.chunk_status, json={"error": "nope"})
            if isinstance(self.chunk_response, dict):
                return httpx.Response(200, json=self.chunk_response)
            return httpx.Response(200, text=str(self.chunk_response))
        if url == UPLOAD_URL:
            if self.upload_http != 200:
                return httpx.Response(self.upload_http, json={"Status": "F"})
            status = self.upload_statuses.pop(0)
            body = json.loads(request.content.decode("utf-8"))
            assert body["ExtParameter"]["pincode"] == "1234567890"
            assert body["ExtParameter"]["fileName"] == "報告_最終.pdf"
            raw = base64.b64decode(body["buffer"])
            assert raw
            return httpx.Response(200, json={"Status": status})
        return httpx.Response(404, json={"error": url})


def _client(script: _IbonScript) -> IbonClient:
    transport = httpx.MockTransport(script.handler)
    http = httpx.Client(transport=transport)
    return IbonClient(fv="4.2.6", client=http)


def test_four_step_upload_success():
    script = _IbonScript()
    result = _client(script).upload("報告 最終.pdf", b"abcdef")
    assert result["pincode"] == "1234567890"
    assert result["deadline"] == "2026/12/27 18:00:00"
    assert result["file_name"] == "報告_最終.pdf"
    urls = [str(call.url) for call in script.calls]
    assert urls == [GET_ENTRY_URL, GET_PINCODE_URL, GET_CHUNKSIZE_URL, UPLOAD_URL]


def test_multi_chunk_continue_then_success():
    script = _IbonScript()
    script.chunk_response = {"ChunkSize": 3}
    script.upload_statuses = ["C", "S"]
    result = _client(script).upload("報告 最終.pdf", b"abcdef")
    assert result["pincode"] == "1234567890"
    uploads = [call for call in script.calls if str(call.url) == UPLOAD_URL]
    assert len(uploads) == 2
    first = json.loads(uploads[0].content.decode("utf-8"))
    second = json.loads(uploads[1].content.decode("utf-8"))
    assert first["offset"] == 0
    assert second["offset"] == 3
    assert first["ExtParameter"]["filesize"] == 6


def test_key_not_match_retries_once():
    script = _IbonScript()
    script.entry_responses = [
        {"code": 20201, "msg": "KEY_NOT_MATCH Error:server-key"},
        {
            "code": 20000,
            "msg": "success",
            "result": {"token": "entry-token", "uuid": "entry-uuid"},
        },
    ]
    script.chunk_response = {"ChunkSize": 2097152}
    script.upload_statuses = ["S"]
    result = _client(script).upload("報告 最終.pdf", b"pdf")
    assert result["pincode"] == "1234567890"
    entries = [call for call in script.calls if str(call.url) == GET_ENTRY_URL]
    assert len(entries) == 2
    retry = json.loads(entries[1].content.decode("utf-8"))
    assert retry["Data"]["t2"] == "2"
    assert retry["Data"]["key"] == "server-key"
    assert retry["Data"]["t1"] == "----"


def test_upload_status_f_raises():
    script = _IbonScript()
    script.chunk_response = {"ChunkSize": 2097152}
    script.upload_statuses = ["F"]
    with pytest.raises(IbonError):
        _client(script).upload("報告 最終.pdf", b"pdf")


def test_bad_entry_code_raises():
    script = _IbonScript()
    script.entry_responses = [{"code": 50000, "msg": "nope"}]
    with pytest.raises(IbonError):
        _client(script).upload("報告 最終.pdf", b"pdf")


def test_incomplete_upload_without_final_s_raises():
    script = _IbonScript()
    script.chunk_response = {"ChunkSize": 3}
    script.upload_statuses = ["C", "C"]
    with pytest.raises(IbonError, match="incomplete"):
        _client(script).upload("報告 最終.pdf", b"abcdef")


@pytest.mark.parametrize(
    "chunk_response,chunk_status",
    [
        ({"ChunkSize": 0}, 200),
        ({"ChunkSize": -1}, 200),
        ({"nope": 1}, 200),
        ("not-json", 200),
        ({"ChunkSize": 123}, 500),
    ],
)
def test_get_chunksize_fallback(chunk_response, chunk_status):
    script = _IbonScript()
    script.chunk_response = chunk_response
    script.chunk_status = chunk_status
    script.upload_statuses = ["S"]
    client = _client(script)
    assert client._get_chunk_size(client._client) == DEFAULT_CHUNK_SIZE


def test_empty_content_rejected():
    with pytest.raises(IbonError):
        IbonClient().upload("a.pdf", b"")
