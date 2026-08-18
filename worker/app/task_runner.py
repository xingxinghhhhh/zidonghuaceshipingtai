"""Fixed, declaration-only API runner executed inside a short-lived container."""

import json
import os
import sys
from urllib.parse import urlparse

import httpx

from backend.app.redaction import redact_value
from backend.app.schemas import ApiCaseV1, ApiCaseV2


def _result(status: str, error_code: str | None, response: dict[str, object]) -> None:
    print(json.dumps({"protocol_version": "task-result-v1", "status": status, "error_code": error_code, "response": response}, separators=(",", ":")))


def main() -> None:
    try:
        case: ApiCaseV1 | ApiCaseV2
        if os.environ.get("TASK_PAYLOAD"):
            payload = json.loads(os.environ["TASK_PAYLOAD"])
            case = ApiCaseV1.model_validate(payload["case"])
            secret_values: tuple[str, ...] = ()
        else:
            # The worker sends one newline-terminated request through an exec
            # TTY, so do not wait for stdin EOF.
            payload = json.loads(sys.stdin.buffer.readline(16 * 1024 * 1024))
            if payload.get("protocol_version") != "task-request-v2":
                _result("infra_error", "task_protocol_error", {"error": "unsupported task request protocol"})
                return
            case = ApiCaseV2.model_validate(payload["case"])
            secret_values = tuple(str(item) for item in payload.get("secret_values", []) if item)
        request_url = str(payload["request_url"])
        allowed_hosts = {host.strip().lower() for host in os.environ.get("TASK_ALLOWED_HOSTS", "").split(",") if host.strip()}
        host = (urlparse(request_url).hostname or "").lower()
        if not host or host not in allowed_hosts:
            _result("infra_error", "task_url_not_allowed", {"error": "target host is not allowlisted"})
            return
        timeout_seconds = min(case.timeout_seconds, int(payload["timeout_seconds"]))
        with httpx.Client(timeout=timeout_seconds) as client:
            response = client.request(case.method, request_url, params=case.query, headers=case.headers, json=case.body)
        response_body: object = response.text[:10000]
        try:
            response_body = response.json()
        except ValueError:
            pass
        response_record = redact_value({"status_code": response.status_code, "headers": dict(response.headers), "body": response_body}, secret_values)
        for assertion in case.assertions:
            if assertion.type == "status_code" and response.status_code != assertion.expected:
                _result("failed", "assertion_failed", response_record)
                return
        _result("passed", None, response_record)
    except httpx.TimeoutException:
        _result("timeout", "request_timeout", {"error": "request timeout"})
    except httpx.HTTPError as exc:
        _result("infra_error", "environment_error", {"error": type(exc).__name__})
    except (KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
        _result("infra_error", "task_protocol_error", {"error": type(exc).__name__})


if __name__ == "__main__":
    main()
