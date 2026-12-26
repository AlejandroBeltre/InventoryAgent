"""The tenant's members, under /api/members/: the list (S2-30) and administrator actions on one
member (S2-26)."""

from django.urls import path

from . import member_list, member_views

app_name = "members"

urlpatterns = [
    path("members/", member_list.MemberViewSet.as_view({"get": "list"}), name="member-list"),
    path(
        "members/<int:membership_id>/mfa/enrolment-link/",
        member_views.MemberMfaLinkView.as_view(),
        name="mfa-enrolment-link",
    ),
    path(
        "members/<int:membership_id>/mfa/reset/",
        member_views.MemberMfaResetView.as_view(),
        name="mfa-reset",
    ),
]
