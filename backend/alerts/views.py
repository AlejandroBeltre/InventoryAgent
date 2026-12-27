"""GET alerts/: what went wrong in the background, newest first (NFR-1). Read only."""

from __future__ import annotations

from typing import Any

from catalog.filters import QueryFilter
from catalog.views import ListMixin
from history.filters import choice_param

from .models import Alert, Code
from .serializers import AlertSerializer


class AlertViewSet(ListMixin):
    """Problems of background work, such as a forecast run that failed."""

    serializer_class = AlertSerializer
    search_fields = ["code"]
    ordering_map = {"id": "id", "created_at": "created_at", "code": "code"}
    default_ordering = ["-id"]
    query_filters = {"code": QueryFilter("code", choice_param(tuple(Code.values)))}

    def get_queryset(self) -> Any:
        return Alert.objects.all()
