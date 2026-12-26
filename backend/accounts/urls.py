from django.urls import path

from . import mfa_views, views

app_name = "accounts"

urlpatterns = [
    path("login/", views.LoginView.as_view(), name="login"),
    # The refresh cookie is scoped to /api/auth/token/, so the two views that touch it live
    # under that path.
    path("token/refresh/", views.TokenRefreshView.as_view(), name="token-refresh"),
    path("token/logout/", views.LogoutView.as_view(), name="logout"),
    path("me/", views.MeView.as_view(), name="me"),
    path("password/change/", views.PasswordChangeView.as_view(), name="password-change"),
    path("password/reset/", views.PasswordResetRequestView.as_view(), name="password-reset"),
    path(
        "password/reset/confirm/",
        views.PasswordResetConfirmView.as_view(),
        name="password-reset-confirm",
    ),
    # S2-02 MFA.
    path("mfa/verify/", mfa_views.MfaVerifyView.as_view(), name="mfa-verify"),
    path("mfa/enroll/begin/", mfa_views.MfaEnrolBeginView.as_view(), name="mfa-enroll-begin"),
    path("mfa/enroll/confirm/", mfa_views.MfaEnrolConfirmView.as_view(), name="mfa-enroll-confirm"),
    # S2-26: move to a new authenticator.
    path("mfa/replace/begin/", mfa_views.MfaReplaceBeginView.as_view(), name="mfa-replace-begin"),
    path(
        "mfa/replace/confirm/",
        mfa_views.MfaReplaceConfirmView.as_view(),
        name="mfa-replace-confirm",
    ),
    path("mfa/status/", mfa_views.MfaStatusView.as_view(), name="mfa-status"),
    path("mfa/step-up/", mfa_views.MfaStepUpView.as_view(), name="mfa-step-up"),
    path(
        "mfa/recovery-codes/regenerate/",
        mfa_views.MfaRecoveryCodesRegenerateView.as_view(),
        name="mfa-recovery-regenerate",
    ),
    path("mfa/disable/", mfa_views.MfaDisableView.as_view(), name="mfa-disable"),
]
