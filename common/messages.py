"""Task-message format and validation for the WorkerPool job queue.

A task message is a JSON object describing one unit of work. Phase 1 requires
two fields, ``link`` and ``disk_path``, both non-empty strings. Unknown extra
keys are preserved so later phases can attach optional metadata without
breaking Phase 1 parsing.
"""

from __future__ import annotations

import json

REQUIRED_FIELDS = ("link", "disk_path")


class MessageValidationError(ValueError):
    """Raised when a payload is not a valid task message."""


def validate_message(message: dict) -> dict:
    """Ensure ``link`` and ``disk_path`` are present non-empty strings.

    Unknown extra keys are preserved. Returns the same message on success and
    raises :class:`MessageValidationError` on any problem.
    """
    if not isinstance(message, dict):
        raise MessageValidationError(
            f"message must be a JSON object, got {type(message).__name__}"
        )
    for field in REQUIRED_FIELDS:
        if field not in message:
            raise MessageValidationError(f"missing required field: {field!r}")
        value = message[field]
        if not isinstance(value, str):
            raise MessageValidationError(
                f"field {field!r} must be a string, got {type(value).__name__}"
            )
        if not value:
            raise MessageValidationError(f"field {field!r} must not be empty")
    return message


def build_message(link: str, disk_path: str) -> dict:
    """Return ``{"link": link, "disk_path": disk_path}`` after type checks."""
    return validate_message({"link": link, "disk_path": disk_path})


def serialize(message: dict) -> str:
    """Validate ``message`` then return its JSON string representation."""
    return json.dumps(validate_message(message))


def parse_message(raw: str | bytes) -> dict:
    """Parse ``raw`` JSON and validate it.

    Converts :class:`json.JSONDecodeError` and schema problems into
    :class:`MessageValidationError` so callers catch a single error type.
    """
    try:
        message = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MessageValidationError(f"invalid JSON: {exc}") from exc
    return validate_message(message)
