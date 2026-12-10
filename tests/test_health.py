"""Tests for health and registered decision endpoint."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_returns_200_and_ok() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_decide_is_registered_and_validates_json() -> None:
    response = client.post("/decide")
    assert response.status_code == 400
    assert response.json() == {"error": "MALFORMED_JSON"}
