"""The only writer of alerts."""

from __future__ import annotations

from typing import Any

from audit.services import record_event

from .models import Alert, Code


def raise_alert(code: Code, **params: Any) -> Alert:
    """Store an alert for the current tenant. Call it inside the transaction of the problem."""
    alert: Alert = Alert.objects.create(code=code, params=params)
    record_event(
        event_type="alert.created",
        actor=None,
        target=alert,
        payload={"code": code.value, "params": params},
    )
    return alert
