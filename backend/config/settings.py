import os
import re
from pathlib import Path

import dj_database_url
from audit.envflag import parse_strict_bool
from celery.schedules import crontab

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"

# No default secret in production: a missing key must fail loudly.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = "insecure-dev-key"  # noqa: S105
    else:
        raise RuntimeError("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is not 1")

ALLOWED_HOSTS = [
    *[h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if h.strip()],
    "inventoryagent-production.up.railway.app",
    "inventory-agent-backend.up.railway.app",
]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",  # S2-25: OpenAPI schema generation (BSD-3-Clause)
    "drf_spectacular_sidecar",
    "tenants",
    "accounts",
    "audit",
    "catalog",
    "policies",
    "history",
    "imports",
    "alerts",
    "exchange_rates",
    "forecasts",
    "proposals",
    "support",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.UserLocaleMiddleware",
    "tenants.middleware.TenantMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": []},
    }
]
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
WHITENOISE_USE_FINDERS = True

DATABASES = {
    "default": dj_database_url.config(
        env="DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"
    )
}

LANGUAGE_CODE = "en"
LANGUAGES = [("en", "English"), ("es", "Español")]
USE_I18N = True
USE_TZ = True
TIME_ZONE = "UTC"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
# Tasks run on the worker, never inside the request (S2-27: the reset email must not add the
# mail server's latency to the request). Only the test settings run them eagerly.
CELERY_TASK_ALWAYS_EAGER = False
# S2-35: imports wait in a queue of their own, read by a worker of their own, so that a heavy file
# never delays a password-reset email or the login-failure flush. Every other task, the sweep
# included, stays in the default queue ("celery"). A worker reads only the queues it is started
# with (-Q): docs/runbooks/workers.md.
IMPORT_QUEUE = "imports"
# S3-07: forecast runs too. One can take many minutes, and the forecasting packages stay in the
# memory of every process that has used them.
FORECAST_QUEUE = "forecasts"
CELERY_TASK_ROUTES = {
    "imports.check": {"queue": IMPORT_QUEUE},
    "imports.commit": {"queue": IMPORT_QUEUE},
    "forecasts.run": {"queue": FORECAST_QUEUE},
}
# Sent by the one `celery beat` process. A run that no worker picked up before the next is due is
# dropped, because the next one does the same.
CELERY_BEAT_SCHEDULE = {
    # S2-27: failed logins reach the audit log at most this long after their 15-minute window ended.
    "accounts.flush_login_failures": {
        "task": "accounts.flush_login_failures",
        "schedule": crontab(minute="*/5"),
        "options": {"expires": 4 * 60},
    },
    "imports.sweep": {
        "task": "imports.sweep",
        "schedule": crontab(minute="17"),
        "options": {"expires": 55 * 60},
    },
    "forecasts.sweep": {
        "task": "forecasts.sweep",
        "schedule": crontab(minute="47"),
        "options": {"expires": 55 * 60},
    },
    # S5-04: only the states wait for this. Approving an old proposal is refused without it.
    "proposals.expire": {
        "task": "proposals.expire",
        "schedule": crontab(minute="7"),
        "options": {"expires": 55 * 60},
    },
    # S4-03: the bank publishes once per working day, around 15:00 UTC. The other times retry a
    # fetch that failed, and fill the table after a first deploy.
    "exchange_rates.fetch": {
        "task": "exchange_rates.fetch",
        "schedule": crontab(minute="33", hour="*/6"),
        "options": {"expires": 5 * 60 * 60},
    },
}
# Memory each worker process may allocate, in MB; 0 means no limit. The import worker does not
# start without one, except in debug mode (config/celery.py).
try:
    WORKER_CHILD_MEMORY_MB = int(os.environ.get("WORKER_CHILD_MEMORY_MB", "0"))
except ValueError as _exc:
    raise RuntimeError("WORKER_CHILD_MEMORY_MB must be an integer") from _exc
if WORKER_CHILD_MEMORY_MB and not 256 <= WORKER_CHILD_MEMORY_MB <= 65536:
    raise RuntimeError("WORKER_CHILD_MEMORY_MB must be 0 (no limit) or between 256 and 65536")

LOCALE_PATHS = [BASE_DIR / "locale"]

REST_FRAMEWORK = {
    # JWT bearer tokens only (S2-01, owner decision 2026-12-20). No session or cookie
    # authentication on the API, so there is no CSRF surface on these endpoints.
    "DEFAULT_AUTHENTICATION_CLASSES": ["accounts.authentication.JWTAuthentication"],
    # Option B (owner decision 2026-12-20): the default requires an authenticated user with
    # an active membership in the current tenant. A view that forgets its permission is
    # refused with a 403, also under token authentication.
    "DEFAULT_PERMISSION_CLASSES": ["accounts.permissions.TenantRequired"],
    "EXCEPTION_HANDLER": "accounts.errors.api_exception_handler",
    # JSON only: no form or multipart bodies, so a cross-site HTML form cannot POST to the API
    # without a CORS preflight.
    "DEFAULT_PARSER_CLASSES": ["accounts.parsers.StrictJSONParser"],
    # JSON only here too. DRF's default adds its browsable HTML pages, which describe every view to
    # anyone who opens the address in a browser.
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    # S2-25: OpenAPI 3 schema (drf-spectacular) with the project's error body and parameters.
    "DEFAULT_SCHEMA_CLASS": "core.openapi.ProjectAutoSchema",
}

# ---- OpenAPI schema (S2-25). --------------------------------------------------------------
# The committed backend/openapi.yaml is the contract; tests/test_openapi_schema.py fails when it
# drifts. Regenerate with `python -m core.export_openapi` from backend/.
SPECTACULAR_SETTINGS = {
    "TITLE": "Inventory Decision Engine API",
    "DESCRIPTION": (
        "Multi-tenant API for the Inventory Decision Engine MVP. Every failure body is the Error "
        "schema ({code, detail} plus optional keys). Authentication is a JWT access token in "
        "`Authorization: Bearer <token>`; the refresh token lives in an HttpOnly cookie."
    ),
    "VERSION": "0.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "SWAGGER_UI_SETTINGS": (
        "{ requestInterceptor: (request) => { "
        "if (request.loadSpec) { "
        "const token = window.prompt('Enter your Bearer token to load the schema'); "
        "if (token) request.headers['Authorization'] = 'Bearer ' + token; "
        "} return request; } }"
    ),
    # Separate request and response components, so read-only and write-only fields are exact.
    "COMPONENT_SPLIT_REQUEST": True,
    "SCHEMA_PATH_PREFIX": r"/api/",
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "core.openapi.postprocess_error_responses",
    ],
    "ENUM_NAME_OVERRIDES": {
        "ImportStatusEnum": "imports.models.Status",
        "SourceEnum": "history.models.StockRecord.Source",
        "PolicySourceEnum": "policies.serializers.SOURCES",
        "TierNeedCodeEnum": "engine.tiers.NeedCode",
        # Without these two names, the fields `reason` and `state` of proposals would rename them.
        "ReasonEnum": "history.models.StockAdjustment.Reason",
        "StateEnum": ["active", "no_active_tenant"],
        "PlanReasonEnum": "proposals.models.Reason",
        "PlanSourceEnum": "proposals.models.Source",
        "ProposalStateEnum": "proposals.models.State",
        "ProposalRefusalEnum": "proposals.decisions.REFUSALS",
        "CancelRefusalEnum": "proposals.decisions.CANCEL_REFUSALS",
        "ApprovedStateEnum": "proposals.models.WITH_APPROVAL",
        "RiskKindEnum": "proposals.models.RISK_KINDS",
        "RiskStatusEnum": "proposals.models.RISK_STATUSES",
        "RiskSeverityEnum": "proposals.models.RISK_SEVERITIES",
        "RiskReasonEnum": "proposals.models.RISK_REASONS",
        "ForecastRunStatusEnum": "forecasts.models.RunStatus",
        "ForecastStatusEnum": "engine.forecasting.ForecastStatus",
    },
}
# Who may fetch GET /api/schema/ (see core/schema_view.py). Off unless DJANGO_DEBUG is on; even
# when on, the caller must be an authenticated member of a tenant. Parsed strictly, like every
# flag that guards exposure.
API_SCHEMA_ENABLED = parse_strict_bool(
    "API_SCHEMA_ENABLED", os.environ.get("API_SCHEMA_ENABLED", "1" if DEBUG else "0")
)

# ---- JSON request body hardening (S2-19). Validated at startup, in every environment. ------
# The size cap is checked before the body is read; the depth cap before json.loads runs.
try:
    JSON_BODY_MAX_BYTES = int(os.environ.get("JSON_BODY_MAX_BYTES", str(1024 * 1024)))
    JSON_MAX_DEPTH = int(os.environ.get("JSON_MAX_DEPTH", "32"))
except ValueError as _exc:
    raise RuntimeError("JSON_BODY_MAX_BYTES and JSON_MAX_DEPTH must be integers") from _exc
if not 1 <= JSON_BODY_MAX_BYTES <= 16 * 1024 * 1024:
    raise RuntimeError("JSON_BODY_MAX_BYTES must be an integer between 1 and 16777216")
if not 1 <= JSON_MAX_DEPTH <= 100:
    raise RuntimeError("JSON_MAX_DEPTH must be an integer between 1 and 100")
# Django's own cap (applies to request.body and form parsing) follows the JSON cap, so the two
# can never disagree.
DATA_UPLOAD_MAX_MEMORY_SIZE = JSON_BODY_MAX_BYTES

# ---- File import (S2-05). Every value is a proposed default, not a decision: see the PR. ---
IMPORT_MAX_FILE_BYTES = 10 * 1024 * 1024
IMPORT_MAX_ROWS = 50_000
IMPORT_PREVIEW_ROWS = 20
IMPORT_FILE_RETENTION_HOURS = 24  # how long an uploaded file waits for its commit
IMPORT_MAX_OPEN_JOBS = 10  # uploaded files kept at once per tenant, which bounds the storage
# A job without a sign of life for this long has lost its worker. It must be longer than the hard
# time limit of the import tasks (imports/tasks.py).
IMPORT_STALLED_MINUTES = 30
# A job that no worker has started yet waits for the imports before it, so its limit is longer.
IMPORT_WAITING_MINUTES = 120
# S2-36: at most this many imports of one tenant wait for a worker or run, so that one tenant cannot
# hold the import worker for long while the others wait.
IMPORT_MAX_WORKING_JOBS = 3
IMPORT_MAX_UPLOADS_PER_HOUR = 30  # per tenant
# S2-36: how long the rejected values and the preview of an ended import are kept (owner decision
# 2026-12-27).
try:
    IMPORT_DETAILS_RETENTION_DAYS = int(os.environ.get("IMPORT_DETAILS_RETENTION_DAYS", "30"))
except ValueError as _exc:
    raise RuntimeError("IMPORT_DETAILS_RETENTION_DAYS must be an integer") from _exc
if not 1 <= IMPORT_DETAILS_RETENTION_DAYS <= 3650:
    raise RuntimeError("IMPORT_DETAILS_RETENTION_DAYS must be between 1 and 3650")

# ---- PDFs of approved orders (S5-08, NFR-8). In production this is the volume of the API service,
# the only one that writes and reads them. Without it a PDF is refused with an error, and the
# other services do not need it. A relative path would depend on where the process starts.
ORDER_PDF_DIR = os.environ.get("ORDER_PDF_DIR", str(BASE_DIR / "order-pdfs") if DEBUG else "")
if ORDER_PDF_DIR and not os.path.isabs(ORDER_PDF_DIR):
    raise RuntimeError("ORDER_PDF_DIR must be an absolute path")

# ---- Forecast runs (S3-07). Every value is a proposed default, not a decision: see the PR. ---
FORECAST_RUN_MAX_MINUTES = 120  # a run that takes longer ends as failed (`timed_out`)
# A run saves its progress every few seconds. Silence for this long means that its worker is gone.
FORECAST_STALLED_MINUTES = 30
# One worker takes the runs of all tenants in turn, so a run can wait for some others to end.
FORECAST_WAITING_MINUTES = 6 * 60

# ---- JWT (S2-01). Every value is a proposed default, not a decision: see the PR. ----------
JWT_ACCESS_SECONDS = 10 * 60
JWT_REFRESH_SECONDS = 8 * 60 * 60
# A rotation chain (one login) cannot be extended past this, however often it is refreshed.
JWT_REFRESH_FAMILY_MAX_SECONDS = 7 * 24 * 60 * 60
JWT_LEEWAY_SECONDS = 5
JWT_ISSUER = os.environ.get("JWT_ISSUER", "inventory-engine-api")
JWT_AUDIENCE = os.environ.get("JWT_AUDIENCE", "inventory-engine-web")
JWT_SIGNING_KEY_ID = os.environ.get("JWT_SIGNING_KEY_ID", "k1")
JWT_SIGNING_KEY = os.environ.get("JWT_SIGNING_KEY", "")
# Verify-only keys for rotation: JWT_PREVIOUS_SIGNING_KEYS="k0:oldkey,k_1:olderkey".
JWT_PREVIOUS_SIGNING_KEYS: dict[str, str] = {}
for _pair in os.environ.get("JWT_PREVIOUS_SIGNING_KEYS", "").split(","):
    if not _pair.strip():
        continue
    _kid, _sep, _key = _pair.partition(":")
    if not _sep or not _kid or not _key:
        raise RuntimeError("JWT_PREVIOUS_SIGNING_KEYS must look like 'kid:key,kid:key'")
    JWT_PREVIOUS_SIGNING_KEYS[_kid] = _key
JWT_MIN_KEY_LENGTH = 32


def _weak_signing_key(key: str) -> bool:
    """Too short, too few distinct characters, or one short block repeated (abcdefghij x4)."""
    periodic = (key + key).find(key, 1) < len(key)
    return len(key) < JWT_MIN_KEY_LENGTH or len(set(key)) < 10 or periodic


if DEBUG and not JWT_SIGNING_KEY:
    JWT_SIGNING_KEY = "insecure-dev-only-jwt-signing-key-do-not-use"  # noqa: S105
if not DEBUG:
    if _weak_signing_key(JWT_SIGNING_KEY):
        raise RuntimeError(
            "JWT_SIGNING_KEY must be set (at least 32 characters, random, not repetitive) when "
            "DJANGO_DEBUG is not 1"
        )
    if any(_weak_signing_key(k) for k in JWT_PREVIOUS_SIGNING_KEYS.values()):
        raise RuntimeError("every JWT_PREVIOUS_SIGNING_KEYS key must pass the same strength checks")
    if JWT_SIGNING_KEY == SECRET_KEY:
        raise RuntimeError("JWT_SIGNING_KEY must differ from DJANGO_SECRET_KEY")
    if JWT_SIGNING_KEY_ID in JWT_PREVIOUS_SIGNING_KEYS or JWT_SIGNING_KEY in (
        JWT_PREVIOUS_SIGNING_KEYS.values()
    ):
        raise RuntimeError("JWT_PREVIOUS_SIGNING_KEYS must not repeat the active key or its id")

# Refresh token cookie: HttpOnly, SameSite=Strict, scoped to /api/auth/token/.
AUTH_REFRESH_COOKIE_NAME = "refresh_token"
AUTH_REFRESH_COOKIE_SECURE = not DEBUG
AUTH_REFRESH_HEADER_META = "HTTP_X_AUTH_REFRESH"  # request header X-Auth-Refresh: 1
AUTH_REFRESH_HEADER_VALUE = "1"
AUTH_ALLOWED_ORIGINS = [o for o in os.environ.get("AUTH_ALLOWED_ORIGINS", "").split(",") if o]
FRONTEND_BASE_URL = os.environ.get(
    "FRONTEND_BASE_URL", "http://localhost:5173" if DEBUG else ""
).rstrip("/")
if DEBUG and not AUTH_ALLOWED_ORIGINS:
    AUTH_ALLOWED_ORIGINS = ["http://localhost:5173"]
if not DEBUG and not FRONTEND_BASE_URL.startswith("https://"):
    raise RuntimeError(
        "FRONTEND_BASE_URL must be set and start with https:// when DJANGO_DEBUG is not 1"
    )
if not DEBUG and not AUTH_ALLOWED_ORIGINS:
    raise RuntimeError("AUTH_ALLOWED_ORIGINS must be set when DJANGO_DEBUG is not 1")

# Rate limits and lockout (accounts.throttle; counters live in the database).
# Login lockout (S2-27, owner decision 2026-12-23: "per account plus IPs"; accounts.lockout):
# `login_pair`: N failures of one account from one client network (IPv4 address, IPv6 /64)
#   lock that account for that network for AUTH_LOCKOUT_SECONDS;
# `login_account`: the account-wide ceiling across every network; reaching it locks the
#   account everywhere for AUTH_ACCOUNT_LOCKOUT_SECONDS. Wrong MFA codes count in both.
# Proposed defaults, not decisions (see the PR): 5 per pair, 20 account-wide, 15 minutes.
AUTH_LOCKOUT_SECONDS = 15 * 60  # also the lock of pwchange_account and mfa_password
AUTH_ACCOUNT_LOCKOUT_SECONDS = 15 * 60
AUTH_IPV6_PREFIX = 64  # per-IP limits count an IPv6 client by this network size
AUTH_THROTTLES = {
    "login_ip": {"limit": 20, "window": 15 * 60},
    "login_pair": {"limit": 5, "window": 15 * 60},  # N failures, then AUTH_LOCKOUT_SECONDS
    "login_account": {"limit": 20, "window": 15 * 60},  # then AUTH_ACCOUNT_LOCKOUT_SECONDS
    "pwchange_account": {"limit": 5, "window": 15 * 60},
    # S2-42. Counts every session refresh of one client network, so it is sized for an office
    # behind one address: each page load and each expired access token (JWT_ACCESS_SECONDS) in
    # each tab is one refresh. 600 is 50 people with 12 refreshes each per window. It only caps
    # load: what protects the session is the signed, single-use refresh token, not this limit.
    "refresh_ip": {"limit": 600, "window": 15 * 60},
    "reset_ip": {"limit": 10, "window": 60 * 60},
    "reset_account": {"limit": 3, "window": 60 * 60},
    "confirm_ip": {"limit": 20, "window": 60 * 60},
    # S2-02 / S2-27. Wrong MFA codes ALSO count in `login_pair` and `login_account` (the same
    # per-network lock and account-wide ceiling as passwords); these two are the per-IP cap and
    # the password re-check that starts an enrolment from a logged-in session.
    "mfa_ip": {"limit": 20, "window": 15 * 60},
    "mfa_password": {"limit": 5, "window": 15 * 60},
}
if not (
    0 < AUTH_THROTTLES["login_pair"]["limit"] < AUTH_THROTTLES["login_account"]["limit"]
    and AUTH_LOCKOUT_SECONDS > 0
    and AUTH_ACCOUNT_LOCKOUT_SECONDS > 0
    and 0 < AUTH_IPV6_PREFIX <= 128
):
    raise RuntimeError(
        "login lockout settings: need 0 < login_pair limit < login_account limit, positive "
        "lockout seconds and 0 < AUTH_IPV6_PREFIX <= 128"
    )
# Failed password logins are summarised per fixed window before they reach the audit log
# (S2-27, review F4; accounts.login_failures). One event per account, reason, client network
# (/24 or /48) and window, with the count and the first and last failure times.
AUTH_LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60
AUTH_LOGIN_FAILURE_FLUSH_BATCH = 50  # rows summarised per sweep
# S2-27 review F3: a zero or negative value would divide by zero, or summarise nothing and let
# failures pile up unaudited. Every throttle limit and window must be positive too.
if not (
    isinstance(AUTH_LOGIN_FAILURE_WINDOW_SECONDS, int)
    and AUTH_LOGIN_FAILURE_WINDOW_SECONDS > 0
    and isinstance(AUTH_LOGIN_FAILURE_FLUSH_BATCH, int)
    and AUTH_LOGIN_FAILURE_FLUSH_BATCH > 0
    and all(int(rule["limit"]) > 0 and int(rule["window"]) > 0 for rule in AUTH_THROTTLES.values())
):
    raise RuntimeError(
        "AUTH_LOGIN_FAILURE_WINDOW_SECONDS, AUTH_LOGIN_FAILURE_FLUSH_BATCH and every "
        "AUTH_THROTTLES limit and window must be positive integers"
    )
# How many trusted proxies sit in front of the app (0: use REMOTE_ADDR). REQUIRED when
# DJANGO_DEBUG is off (no default: a wrong value silently breaks every per-IP limit); the human
# sets it for Railway after confirming the hop count. 0 is legal when set on purpose.
_PROXY_COUNT = os.environ.get("AUTH_TRUSTED_PROXY_COUNT")
if _PROXY_COUNT is None:
    if not DEBUG:
        raise RuntimeError("AUTH_TRUSTED_PROXY_COUNT must be set when DJANGO_DEBUG is not 1")
    _PROXY_COUNT = "0"
if not _PROXY_COUNT.isdigit():
    raise RuntimeError("AUTH_TRUSTED_PROXY_COUNT must be a non-negative integer")
AUTH_TRUSTED_PROXY_COUNT = int(_PROXY_COUNT)
# Extension point after the password check: dotted paths of hook(request, user). S2-02 puts
# the MFA decision here; a hook that stops the login raises accounts.errors.AuthApiError.
AUTH_POST_PASSWORD_HOOKS: list[str] = ["accounts.mfa.post_password_hook"]

# ---- MFA (S2-02). Every value is a proposed default, not a decision: see the PR. ----------
MFA_ISSUER = os.environ.get("MFA_ISSUER", "Inventory Engine")  # shown in the authenticator app
MFA_CHALLENGE_SECONDS = 5 * 60  # life of the token issued between password and second factor
MFA_STEP_UP_MAX_AGE_MINUTES = 5  # how recent an MFA proof must be (1 to 60) for step_up_required
MFA_RECOVERY_CODE_COUNT = 10
# S2-26: life of an administrator's one-time enrolment link, and how long a new authenticator may
# wait for its first code while the old one keeps working.
MFA_ENROLMENT_LINK_SECONDS = 24 * 60 * 60
MFA_REPLACEMENT_SECONDS = 15 * 60
MFA_ENROLMENT_URL_TEMPLATE = (
    FRONTEND_BASE_URL + "/mfa-setup#token={token}"  # fragment: never sent to a server
)
MFA_ENCRYPTION_KEY_ID = os.environ.get("MFA_ENCRYPTION_KEY_ID", "m1")
MFA_ENCRYPTION_KEY = os.environ.get("MFA_ENCRYPTION_KEY", "")  # a Fernet key (url-safe base64)
# Decrypt-only keys for rotation: MFA_PREVIOUS_ENCRYPTION_KEYS="m0:<fernet key>,...".
MFA_PREVIOUS_ENCRYPTION_KEYS: dict[str, str] = {}
for _pair in os.environ.get("MFA_PREVIOUS_ENCRYPTION_KEYS", "").split(","):
    if not _pair:
        continue
    _kid, _sep, _key = _pair.partition(":")
    if not _sep or not _kid or not _key:
        raise RuntimeError("MFA_PREVIOUS_ENCRYPTION_KEYS must look like 'kid:key,kid:key'")
    MFA_PREVIOUS_ENCRYPTION_KEYS[_kid] = _key


# Keys that are public (in this repository) and must NEVER be accepted with DEBUG off. The
# development key is derived from one constant; the test keys are listed by name. A test pins
# that every Fernet-shaped literal in tests/ is in this set (review F1).
MFA_DEV_ENCRYPTION_KEY = "BwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyAhIiMkJSY="  # noqa: S105
MFA_PUBLIC_TEST_KEYS = frozenset(
    {
        "fsPmMu9mPc_V7SE_9SknIYIp9z3MWRfiQZUcR-891cM=",
        "qrPXrK1Xv1geG21EKKFoLXBX6yf1oiARBzEz88AnOIg=",
        "_nvVYcwTlXkl-MKkdOkiSc4UYTDPAy1rO58-ylk5XgM=",
    }
)
MFA_PUBLIC_KEYS = MFA_PUBLIC_TEST_KEYS | {MFA_DEV_ENCRYPTION_KEY}
_MFA_KEY_ID_PATTERN = r"[A-Za-z0-9_-]{1,32}"  # the column is 32 characters


def _bad_fernet_key(key: str) -> bool:
    """True unless `key` is url-safe base64 of exactly 32 bytes that look random.

    Refused: any public key of this repository, an arithmetic byte sequence (counting up or
    down, constant), a repeated block, fewer than 12 distinct byte values. A heuristic cannot
    prove randomness: generate the key with the command in the runbook.
    """
    import base64
    import binascii

    if not re.fullmatch(r"[A-Za-z0-9_-]{43}=", key):
        return True
    try:
        raw = base64.urlsafe_b64decode(key.encode("ascii"))
    except (binascii.Error, UnicodeError, ValueError):
        return True
    if key in MFA_PUBLIC_KEYS or len(raw) != 32 or len(set(raw)) < 12:
        return True
    steps = {(raw[i + 1] - raw[i]) % 256 for i in range(31)}
    if len(steps) == 1:  # constant, counting up or counting down
        return True
    return any(raw == raw[:n] * (32 // n) for n in (1, 2, 4, 8, 16))


if not re.fullmatch(_MFA_KEY_ID_PATTERN, MFA_ENCRYPTION_KEY_ID) or not all(
    re.fullmatch(_MFA_KEY_ID_PATTERN, k) for k in MFA_PREVIOUS_ENCRYPTION_KEYS
):
    raise RuntimeError("MFA key ids must be 1 to 32 characters of letters, digits, '_' or '-'")
if not 0 < MFA_STEP_UP_MAX_AGE_MINUTES <= 60:
    raise RuntimeError("MFA_STEP_UP_MAX_AGE_MINUTES must be greater than 0 and at most 60")

if DEBUG and not MFA_ENCRYPTION_KEY:
    # A fixed, public development key: secrets sealed with it protect nothing.
    MFA_ENCRYPTION_KEY = MFA_DEV_ENCRYPTION_KEY
if not DEBUG:
    if _bad_fernet_key(MFA_ENCRYPTION_KEY):
        raise RuntimeError(
            "MFA_ENCRYPTION_KEY must be set to a random Fernet key (32 random bytes, url-safe "
            "base64) when DJANGO_DEBUG is not 1"
        )
    if any(_bad_fernet_key(k) for k in MFA_PREVIOUS_ENCRYPTION_KEYS.values()):
        raise RuntimeError(
            "every MFA_PREVIOUS_ENCRYPTION_KEYS key must be a random Fernet key as well"
        )
    if MFA_ENCRYPTION_KEY in (SECRET_KEY, JWT_SIGNING_KEY):
        raise RuntimeError(
            "MFA_ENCRYPTION_KEY must differ from DJANGO_SECRET_KEY and JWT_SIGNING_KEY"
        )
    if MFA_ENCRYPTION_KEY_ID in MFA_PREVIOUS_ENCRYPTION_KEYS or MFA_ENCRYPTION_KEY in (
        MFA_PREVIOUS_ENCRYPTION_KEYS.values()
    ):
        raise RuntimeError("MFA_PREVIOUS_ENCRYPTION_KEYS must not repeat the active key or its id")

# Password reset: the link works once (Django's token is bound to the password hash) and
# expires after this many seconds. The email goes through Django's EMAIL_BACKEND; the
# provider is the owner's choice and is NOT decided here.
PASSWORD_RESET_TIMEOUT = 60 * 60
PASSWORD_RESET_URL_TEMPLATE = (
    FRONTEND_BASE_URL
    + "/reset-password#uid={uid}&token={token}"  # fragment: never sent to a server
)
EMAIL_BACKEND = os.environ.get(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend"
    if DEBUG
    else "django.core.mail.backends.smtp.EmailBackend",
)
EMAIL_HOST = os.environ.get("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "25"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "0") == "1"
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "no-reply@localhost")

# Views an authenticated user with NO active tenant may still call (S1-07 review F5):
# exact URL names, each pinned to the code behind it. Nothing else is reachable.
TENANT_OPTIONAL_VIEWS = {
    "accounts:logout": "accounts.views.LogoutView",
    "accounts:me": "accounts.views.MeView",
    "accounts:password-change": "accounts.views.PasswordChangeView",
}

# Project-app models that are deliberately not tenant-owned (checked by tenants.E004).
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{n}"}
    for n in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]

AUTH_USER_MODEL = "accounts.User"

# Models that are deliberately not tenant-owned. User is one account per person
# (a user belongs to at most one tenant through Membership); Membership itself is
# tenant-owned (S1-12), so it is no longer listed here.
TENANT_EXEMPT_MODELS = [
    "tenants.Tenant",
    "accounts.User",
    "accounts.AuthThrottle",
    "accounts.LoginFailureWindow",
    "accounts.RefreshTokenRecord",
    "accounts.MfaCredential",
    "accounts.MfaRecoveryCode",
    "accounts.MfaChallenge",
    "audit.PlatformAuditEvent",
    "exchange_rates.ExchangeRate",  # public reference data, the same for every tenant
]

# Named UniqueConstraints that are deliberately global across tenants (tenants.E003
# skips them). Each entry needs a written justification.
# accounts_membership_one_per_user: MVP rule, one tenant per user (owner decision
# 2026-12-09). It must be global, or a user could join several tenants.
TENANT_GLOBAL_UNIQUE_CONSTRAINTS = ["accounts_membership_one_per_user"]

# NFR-4 guard (see audit/checks.py). True makes `check --deploy` fail unless the app's
# database role is unable to UPDATE/DELETE/TRUNCATE the audit table. Defaults to True
# whenever DJANGO_DEBUG is off; setting AUDIT_REQUIRE_RESTRICTED_ROLE=0 in production is
# a named, human-only opt-out for the single-role interim and still warns (audit.W001).
# Parsed strictly: any spelling other than true/yes/on/1 or false/no/off/0 raises
# ImproperlyConfigured, so a typo cannot silently downgrade audit.E001.
AUDIT_REQUIRE_RESTRICTED_ROLE = parse_strict_bool(
    "AUDIT_REQUIRE_RESTRICTED_ROLE",
    os.environ.get("AUDIT_REQUIRE_RESTRICTED_ROLE", "0" if DEBUG else "1"),
)
