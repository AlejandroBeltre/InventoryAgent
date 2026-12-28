"""REST endpoints of the policy settings (FR-D2).

    GET   policy-settings/        the organisation's settings and those of its categories
    POST  policy-settings/        settings for a category that has none yet
    PATCH policy-settings/<id>/   change them; null goes back to the inherited value

Same rules as the catalog, except that writes need Action.MANAGE_SETTINGS (admin). There is no
delete: set every value to null instead.
"""

from __future__ import annotations

from typing import Any

from accounts.permissions import require
from accounts.roles import Action
from catalog.filters import QueryFilter, parse_id_param
from catalog.views import CreateMixin, ListMixin, RetrieveMixin, UpdateMixin
from rest_framework.permissions import SAFE_METHODS, BasePermission

from .models import PolicySettings
from .serializers import PolicySettingsSerializer
from .services import load_policies

CAN_MANAGE_SETTINGS = require(Action.MANAGE_SETTINGS)


class PolicySettingsViewSet(ListMixin, RetrieveMixin, CreateMixin, UpdateMixin):
    """Service level, monthly budget cap and review period, by organisation and by category, and
    the days a proposal can be approved, for the organisation."""

    serializer_class = PolicySettingsSerializer
    search_fields = ["category__name"]
    ordering_map = {"id": "id", "category_name": "category__name"}
    default_ordering = ["id"]
    query_filters = {"category": QueryFilter("category_id", parse_id_param)}

    def get_permissions(self) -> list[BasePermission]:
        if self.request.method in SAFE_METHODS:
            return super().get_permissions()
        return [CAN_MANAGE_SETTINGS()]

    def get_queryset(self) -> Any:
        return PolicySettings.objects.select_related("category")

    def get_serializer_context(self) -> dict[str, Any]:
        # Read for each serializer, so the answer to a write shows what the write changed.
        return {**super().get_serializer_context(), "policies": load_policies()}
