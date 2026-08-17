"""Shared redaction and declarative-input safety helpers."""

import json
import re
from typing import Any

SENSITIVE_KEY_PARTS = (
    "authorization",
    "cookie",
    "set-cookie",
    "password",
    "token",
    "secret",
    "api_key",
    "api-key",
    "access_key",
    "refresh_token",
)
FORBIDDEN_EXECUTION_KEYS = {
    "script",
    "python",
    "shell",
    "command",
    "exec",
    "module",
    "module_path",
    "file",
    "file_path",
    "path_to_module",
}
_SECRET_TEXT = re.compile(
    r"(?i)(authorization|cookie|set-cookie|password|token|secret|api[_-]?key)"
    r"(\s*[:=]\s*)([^\s,;]+)"
)


def is_sensitive_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_")
    return any(part in normalized for part in SENSITIVE_KEY_PARTS)


def redact_text(value: str) -> str:
    return _SECRET_TEXT.sub(r"\1\2<redacted>", value)


def redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "<redacted>" if is_sensitive_key(str(key)) else redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_json_bytes(value: Any) -> bytes:
    return json.dumps(redact_value(value), ensure_ascii=False, sort_keys=True).encode()


def contains_forbidden_execution_key(value: Any) -> str | None:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = str(key).lower().replace("-", "_")
            if normalized in FORBIDDEN_EXECUTION_KEYS:
                return str(key)
            nested = contains_forbidden_execution_key(item)
            if nested is not None:
                return nested
    elif isinstance(value, list):
        for item in value:
            nested = contains_forbidden_execution_key(item)
            if nested is not None:
                return nested
    return None
