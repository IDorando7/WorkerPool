"""Tests for the task-message format and validation (common/messages.py).

Covers build/serialize/parse/validate behavior and the malformed-message
cases required by the Phase 1 spec.

Validates: Requirements 8.1, 8.2, 8.5, 4.4, 4.5
"""

import json

import pytest

from common.messages import (
    MessageValidationError,
    build_message,
    parse_message,
    serialize,
    validate_message,
)


def test_build_message_returns_expected_dict():
    msg = build_message("https://example.com", "downloads/example.com/index.html")
    assert msg == {
        "link": "https://example.com",
        "disk_path": "downloads/example.com/index.html",
    }


def test_build_message_rejects_non_string_link():
    with pytest.raises(MessageValidationError):
        build_message(123, "downloads/x.html")


def test_build_message_rejects_empty_disk_path():
    with pytest.raises(MessageValidationError):
        build_message("https://example.com", "")


def test_serialize_parse_round_trip_is_identity():
    msg = build_message("https://example.com", "downloads/example.com/index.html")
    assert parse_message(serialize(msg)) == msg


def test_round_trip_preserves_unknown_keys():
    msg = {
        "link": "https://example.com",
        "disk_path": "downloads/example.com/index.html",
        "country": "RO",
        "retry_count": 0,
    }
    restored = parse_message(serialize(msg))
    assert restored == msg
    assert restored["country"] == "RO"
    assert restored["retry_count"] == 0


def test_parse_message_accepts_bytes():
    msg = build_message("https://example.com", "downloads/x.html")
    raw = serialize(msg).encode("utf-8")
    assert parse_message(raw) == msg


def test_parse_message_raises_on_invalid_json():
    with pytest.raises(MessageValidationError):
        parse_message("{not valid json")


def test_parse_message_raises_on_missing_link():
    raw = json.dumps({"disk_path": "downloads/x.html"})
    with pytest.raises(MessageValidationError):
        parse_message(raw)


def test_parse_message_raises_on_missing_disk_path():
    raw = json.dumps({"link": "https://example.com"})
    with pytest.raises(MessageValidationError):
        parse_message(raw)


def test_parse_message_raises_on_non_string_field():
    raw = json.dumps({"link": "https://example.com", "disk_path": 42})
    with pytest.raises(MessageValidationError):
        parse_message(raw)


def test_parse_message_raises_on_empty_string_field():
    raw = json.dumps({"link": "", "disk_path": "downloads/x.html"})
    with pytest.raises(MessageValidationError):
        parse_message(raw)


def test_parse_message_raises_on_non_object_json():
    with pytest.raises(MessageValidationError):
        parse_message("[1, 2, 3]")


def test_validate_message_returns_same_message():
    msg = {"link": "https://example.com", "disk_path": "downloads/x.html"}
    assert validate_message(msg) is msg
