import pytest
from pydantic import ValidationError

from backend.app.schemas import ApiCaseV1, Assertion


def test_api_case_v1_is_declarative() -> None:
    case = ApiCaseV1(method="GET", url="/health", assertions=[Assertion(type="status_code", expected=200)])
    assert case.model_dump()["url"] == "/health"


def test_inline_sensitive_header_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ApiCaseV1(method="GET", url="/health", headers={"Authorization": "secret"})


@pytest.mark.parametrize("field", ["script", "python", "shell", "command", "exec", "file_path", "module_path"])
def test_arbitrary_execution_fields_are_rejected(field: str) -> None:
    with pytest.raises(ValidationError):
        ApiCaseV1(method="POST", url="/health", body={field: "do something"})


@pytest.mark.parametrize("url", ["https://example.com/health", "file:///tmp/secret", "/../secret", r"\\server\\share"])
def test_case_url_cannot_escape_selected_environment(url: str) -> None:
    with pytest.raises(ValidationError):
        ApiCaseV1(method="GET", url=url)
