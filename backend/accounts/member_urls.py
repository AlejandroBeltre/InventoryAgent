"""Administrator actions on a member of the tenant, under /api/members/ (S2-26)."""

from django.urls import path

from . import member_views

app_name = "members"

urlpatterns = [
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
