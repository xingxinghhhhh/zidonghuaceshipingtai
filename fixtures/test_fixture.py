from fastapi.testclient import TestClient

from fixtures.api_target.main import app


def test_fixture_health() -> None:
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
