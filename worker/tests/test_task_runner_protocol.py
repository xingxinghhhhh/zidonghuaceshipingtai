import io
import json
import sys

from worker.app import task_runner


def test_stdin_request_v2_rejects_invalid_protocol(monkeypatch, capsys) -> None:
    monkeypatch.delenv("TASK_PAYLOAD", raising=False)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps({"protocol_version": "bad"}).encode())))
    task_runner.main()
    output = json.loads(capsys.readouterr().out)
    assert output["protocol_version"] == "task-result-v1"
    assert output["error_code"] == "task_protocol_error"
