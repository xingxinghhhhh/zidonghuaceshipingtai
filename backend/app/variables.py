"""Environment variable storage, safe references, and in-memory v2 resolution."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .crypto import SecretKeyUnavailable, decrypt_secret
from .models import Environment, EnvironmentSecret, EnvironmentVariable, TestAttempt, TestRun
from .redaction import is_sensitive_key
from .schemas import ApiCaseV1, ApiCaseV2

VARIABLE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,99}$")
REFERENCE_RE = re.compile(r"^\{\{(var|secret)\.([A-Za-z_][A-Za-z0-9_.-]{0,99})\}\}$")
REFERENCE_MARKER_RE = re.compile(r"\{\{.*?\}\}")


class VariableResolutionError(RuntimeError):
    """A declared variable could not be resolved safely."""

    def __init__(self, error_code: str, message: str = "variable resolution failed") -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass(frozen=True)
class ResolvedCase:
    case: ApiCaseV1 | ApiCaseV2
    secret_values: tuple[str, ...] = ()


def validate_variable_name(name: str) -> str:
    if not VARIABLE_NAME_RE.fullmatch(name) or is_sensitive_key(name):
        raise ValueError("variable name is invalid or must be stored as a secret")
    return name


def validate_secret_name(name: str) -> str:
    if not VARIABLE_NAME_RE.fullmatch(name):
        raise ValueError("secret name is invalid")
    return name


def _legacy_plain_variables(environment: Environment) -> dict[str, str]:
    try:
        raw = json.loads(environment.variables_json or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(key): str(value)
        for key, value in raw.items()
        if isinstance(key, str) and isinstance(value, str) and VARIABLE_NAME_RE.fullmatch(key) and not is_sensitive_key(key)
    }


def plain_variables(db: Session, environment: Environment) -> dict[str, str]:
    rows = db.scalars(select(EnvironmentVariable).where(EnvironmentVariable.environment_id == environment.id).order_by(EnvironmentVariable.name)).all()
    if rows:
        return {row.name: row.value for row in rows if row.value_type == "plain" and not is_sensitive_key(row.name)}
    return _legacy_plain_variables(environment)


def secret_metadata(db: Session, environment_id: str) -> list[EnvironmentSecret]:
    return list(db.scalars(select(EnvironmentSecret).where(EnvironmentSecret.environment_id == environment_id).order_by(EnvironmentSecret.name)).all())


def _resolve_string(value: str, variables: dict[str, str], secrets: dict[str, str], secret_values: list[str]) -> str:
    if not REFERENCE_MARKER_RE.search(value):
        return value
    match = REFERENCE_RE.fullmatch(value)
    if match is None:
        raise VariableResolutionError("configuration_error", "variable references must occupy a complete scalar value")
    namespace, name = match.groups()
    source = variables if namespace == "var" else secrets
    if name not in source:
        raise VariableResolutionError("configuration_error", "declared variable is not configured")
    resolved = source[name]
    if namespace == "secret":
        secret_values.append(resolved)
    return resolved


def _resolve_body(value: Any, variables: dict[str, str], secrets: dict[str, str], secret_values: list[str]) -> Any:
    if isinstance(value, str):
        return _resolve_string(value, variables, secrets, secret_values)
    if isinstance(value, list):
        return [_resolve_body(item, variables, secrets, secret_values) for item in value]
    if isinstance(value, dict):
        resolved: dict[str, Any] = {}
        for key, item in value.items():
            if REFERENCE_MARKER_RE.search(str(key)):
                raise VariableResolutionError("configuration_error", "variables cannot be used as JSON field names")
            resolved[str(key)] = _resolve_body(item, variables, secrets, secret_values)
        return resolved
    return value


def _load_secrets(db: Session, environment_id: str, names: set[str]) -> dict[str, str]:
    if not names:
        return {}
    rows = db.scalars(select(EnvironmentSecret).where(EnvironmentSecret.environment_id == environment_id, EnvironmentSecret.name.in_(names))).all()
    by_name = {row.name: row for row in rows}
    if len(by_name) != len(names):
        raise VariableResolutionError("configuration_error", "declared secret is not configured")
    values: dict[str, str] = {}
    for name in sorted(names):
        row = by_name[name]
        try:
            values[name] = decrypt_secret(environment_id, row.name, row.ciphertext, row.nonce, row.key_version)
        except SecretKeyUnavailable as exc:
            raise VariableResolutionError("secret_resolution_error") from exc
    return values


def _reference_names(value: Any, namespaces: dict[str, set[str]]) -> None:
    if isinstance(value, str):
        marker = REFERENCE_MARKER_RE.search(value)
        if marker:
            match = REFERENCE_RE.fullmatch(value)
            if match is None:
                raise VariableResolutionError("configuration_error", "invalid variable reference")
            namespace, name = match.groups()
            namespaces[namespace].add(name)
        return
    if isinstance(value, list):
        for item in value:
            _reference_names(item, namespaces)
    elif isinstance(value, dict):
        for key, item in value.items():
            if REFERENCE_MARKER_RE.search(str(key)):
                raise VariableResolutionError("configuration_error", "variables cannot be used as JSON field names")
            _reference_names(item, namespaces)


def resolve_case_v2(db: Session, run: TestRun, attempt: TestAttempt, environment: Environment, case: ApiCaseV2) -> ResolvedCase:
    if environment.project_id != run.project_id or attempt.run_id != run.id or attempt.lease_id is None:
        raise VariableResolutionError("configuration_error", "execution binding is invalid")
    if attempt.status not in {"leased", "running", "finalizing"} or run.status not in {"leased", "running", "finalizing"}:
        raise VariableResolutionError("configuration_error", "execution lease is not active")
    namespaces: dict[str, set[str]] = {"var": set(), "secret": set()}
    _reference_names(case.headers, namespaces)
    _reference_names(case.query, namespaces)
    _reference_names(case.body, namespaces)
    variables = plain_variables(db, environment)
    missing = namespaces["var"] - variables.keys()
    if missing:
        raise VariableResolutionError("configuration_error", "declared variable is not configured")
    secrets = _load_secrets(db, environment.id, namespaces["secret"])
    secret_values: list[str] = []
    resolved_headers = {key: _resolve_string(value, variables, secrets, secret_values) for key, value in case.headers.items()}
    resolved_query = {key: _resolve_string(value, variables, secrets, secret_values) for key, value in case.query.items()}
    resolved_body = _resolve_body(case.body, variables, secrets, secret_values)
    resolved = case.model_copy(update={"headers": resolved_headers, "query": resolved_query, "body": resolved_body})
    return ResolvedCase(resolved, tuple(sorted({value for value in secret_values if value})))
