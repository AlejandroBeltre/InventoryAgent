"""Shared fixtures.

PHASE 1 of S1-12: accounts.services._audit is not wired to the audit app yet and
raises NotImplementedError. Every test gets a recorder instead; the one test that
checks the real hook uses `real_audit_hook`. Phase 2 deletes this fixture.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from accounts import services


@pytest.fixture(autouse=True)
def audit_calls(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    calls: list[services.MembershipChange] = []
    if "real_audit_hook" not in request.fixturenames:
        monkeypatch.setattr(services, "_audit", calls.append)
    yield calls


@pytest.fixture
def real_audit_hook() -> None:
    """Marker: keep the real (unwired) hook for this test."""
