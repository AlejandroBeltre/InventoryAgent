"""GET /api/members/: who is in the tenant and the state of their MFA (S2-30).

Read only, administrators only (Action.MANAGE_USERS): it is what an administrator picks from to
issue an enrolment link or reset a member (accounts.member_views). It shows WHETHER a link is
live and until when, never the link, and nothing about a secret, a code or a password. Changing
members and roles is a later task (S6-03).
"""

from __future__ import annotations

from typing import Any

from catalog.filters import QueryFilter, parse_bool_param
from catalog.views import ListMixin
from django.db.models import F
from history.filters import ChoiceParser
from rest_framework import serializers
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from . import mfa
from .mfa_views import no_store
from .models import Membership
from .permissions import require
from .roles import Action, Role

_ROLES = tuple(str(r.value) for r in Role)
CAN_MANAGE_USERS = require(Action.MANAGE_USERS)


class MemberSerializer(serializers.Serializer[Any]):
    """One member of the organisation. `id` is the membership id the member actions take."""

    id = serializers.IntegerField(min_value=1, read_only=True)
    email = serializers.EmailField(source="email_address", read_only=True)
    role = serializers.ChoiceField(choices=[(r, r) for r in _ROLES], read_only=True)
    is_active = serializers.BooleanField(
        source="active", read_only=True, help_text="False: this person cannot sign in here."
    )
    is_self = serializers.SerializerMethodField(help_text="True on the caller's own row.")
    two_step = serializers.ChoiceField(
        source="mfa_state",
        choices=[(s, s) for s in mfa.STATES],
        read_only=True,
        help_text="pending: setup was started and not confirmed.",
    )
    two_step_required = serializers.BooleanField(source="mfa_required", read_only=True)
    link_expires_at = serializers.DateTimeField(
        read_only=True, allow_null=True, help_text="Set while a one-time setup link is unused."
    )

    def get_is_self(self, member: Membership) -> bool:
        return bool(member.user_id == self.context["request"].user.pk)


class MemberViewSet(ListMixin):
    """Members of the caller's organisation, for administrators. Read only."""

    serializer_class = MemberSerializer
    permission_classes = [CAN_MANAGE_USERS]
    search_fields = ["user__email"]
    # two_step sorts by urgency: required and not on, pending, off, on, inactive members.
    ordering_map = {"id": "id", "email": "user__email", "role": "role", "two_step": "mfa_rank"}
    default_ordering = ["email"]
    query_filters = {
        "role": QueryFilter("role", ChoiceParser(_ROLES)),
        "is_active": QueryFilter("active", parse_bool_param),
        "two_step": QueryFilter("mfa_state", ChoiceParser(mfa.STATES)),
        "two_step_missing": QueryFilter("mfa_missing", parse_bool_param),
    }

    def get_permissions(self) -> list[BasePermission]:
        # The base class lets every member read; this list is for administrators, all methods.
        return [CAN_MANAGE_USERS()]

    def get_queryset(self) -> Any:
        return mfa.annotate_members(Membership.objects.all()).annotate(
            email_address=F("user__email")
        )

    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return no_store(super().list(request, *args, **kwargs))
