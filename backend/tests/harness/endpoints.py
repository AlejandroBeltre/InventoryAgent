"""The production registry and allowlist. Later tasks add their endpoints here.

Example (S2-03 would add something like):

    REGISTRY.register(
        Endpoint(
            url_name="item-list",
            kind="list",
            model=Item,
            seed=lambda t: Item.objects.create(sku=f"S-{t.slug}", name=f"secret-{t.slug}",
                                               unit_of_measure="ea"),
            marker=lambda o: o.name,
            payload=lambda victim_obj: {"sku": "X1", "name": "x", "unit_of_measure": "ea"},
        )
    )
    REGISTRY.register(Endpoint(url_name="item-detail", kind="detail", ...))
"""

from __future__ import annotations

from accounts import mfa_views
from accounts import views as auth_views

from core.health import health

from .registry import Allowlist, Registry

REGISTRY = Registry()
ALLOWLIST = Allowlist()

ALLOWLIST.allow(
    "health",
    "Liveness/readiness probe for the platform. Returns only dependency up/down, "
    "touches no tenant data, and must work without authentication.",
    view=health,
)

# S2-01: the authentication endpoints. None of them reads or writes a tenant-owned model, so
# the generic scenarios (which seed and compare rows of a tenant-owned model) do not apply.
# They are covered instead by tests/test_auth_api.py, which includes the cross-tenant checks
# that make sense here: /me shows the caller's own tenant only and honours no selector,
# tokens never choose a tenant, and a tenantless caller reaches exactly three views.
_NO_TENANT_DATA = "Touches no tenant-owned model; covered by tests/test_auth_api.py. "
ALLOWLIST.allow(
    "accounts:login",
    _NO_TENANT_DATA + "Public by design: email and password in, tokens out; rate limited.",
    view=auth_views.LoginView,
)
ALLOWLIST.allow(
    "accounts:token-refresh",
    _NO_TENANT_DATA + "Public by design: authenticated by the refresh cookie, not a header.",
    view=auth_views.TokenRefreshView,
)
ALLOWLIST.allow(
    "accounts:logout",
    _NO_TENANT_DATA + "Revokes the caller's own token family; tenant-optional by design.",
    view=auth_views.LogoutView,
)
ALLOWLIST.allow(
    "accounts:me",
    _NO_TENANT_DATA
    + "Returns only the caller's own user, tenant and role, resolved from the database; "
    "tenant-optional by design. No tenant selector is honoured.",
    view=auth_views.MeView,
)
ALLOWLIST.allow(
    "accounts:password-change",
    _NO_TENANT_DATA + "Changes the caller's own password; tenant-optional by design.",
    view=auth_views.PasswordChangeView,
)
ALLOWLIST.allow(
    "accounts:password-reset",
    _NO_TENANT_DATA + "Public by design; same answer for every email.",
    view=auth_views.PasswordResetRequestView,
)
ALLOWLIST.allow(
    "accounts:password-reset-confirm",
    _NO_TENANT_DATA + "Public by design; authorised by a single-use emailed token.",
    view=auth_views.PasswordResetConfirmView,
)

# S2-02: the MFA endpoints. Like the S2-01 views they read and write no tenant-owned model (the
# credential, recovery codes and challenges belong to the user, not to a tenant), so the generic
# scenarios do not apply. They are covered by tests/test_mfa_api.py, which includes the
# cross-tenant checks that make sense here: every endpoint acts on the caller's own user only
# (no user or tenant id is accepted), a tenant admin or another tenant's user cannot read or
# change someone else's MFA state, and the challenge token reaches no ordinary endpoint.
_MFA = (
    _NO_TENANT_DATA + "Acts only on the caller's own MFA state; covered by tests/test_mfa_api.py. "
)
ALLOWLIST.allow(
    "accounts:mfa-verify",
    _MFA + "Public by design: authorised by a single-use challenge plus a code; rate limited.",
    view=mfa_views.MfaVerifyView,
)
ALLOWLIST.allow(
    "accounts:mfa-enroll-begin",
    _MFA + "Access token or enrolment challenge; the secret is sealed at rest.",
    view=mfa_views.MfaEnrolBeginView,
)
ALLOWLIST.allow(
    "accounts:mfa-enroll-confirm",
    _MFA + "Access token or enrolment challenge; activates the caller's own MFA.",
    view=mfa_views.MfaEnrolConfirmView,
)
ALLOWLIST.allow(
    "accounts:mfa-status",
    _MFA + "Read-only; returns the caller's own MFA state.",
    view=mfa_views.MfaStatusView,
)
ALLOWLIST.allow(
    "accounts:mfa-step-up",
    _MFA + "Stamps the caller's own login with a fresh MFA proof.",
    view=mfa_views.MfaStepUpView,
)
ALLOWLIST.allow(
    "accounts:mfa-recovery-regenerate",
    _MFA + "Replaces the caller's own recovery codes; needs a fresh MFA proof.",
    view=mfa_views.MfaRecoveryCodesRegenerateView,
)
ALLOWLIST.allow(
    "accounts:mfa-disable",
    _MFA + "Turns off the caller's own MFA; needs a fresh MFA proof; refused where required.",
    view=mfa_views.MfaDisableView,
)
