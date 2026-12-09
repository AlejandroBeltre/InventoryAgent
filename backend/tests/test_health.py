import pytest
from django.test import Client

from core import health as health_module


def _fail() -> None:
    raise ConnectionError("down")


@pytest.mark.django_db
def test_health_ok_when_dependencies_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(health_module.CHECKS, "redis", lambda: None)
    response = Client().get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "redis": "ok"}}


@pytest.mark.django_db
def test_health_fails_loudly_when_a_dependency_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(health_module.CHECKS, "redis", _fail)
    response = Client().get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "error"
    assert body["checks"]["redis"] == "error: ConnectionError"
