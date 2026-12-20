import os
from pathlib import Path

import dj_database_url
from audit.envflag import parse_strict_bool

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"

# No default secret in production: a missing key must fail loudly.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = "insecure-dev-key"  # noqa: S105
    else:
        raise RuntimeError("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is not 1")

ALLOWED_HOSTS = [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if h]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "rest_framework",
    "tenants",
    "accounts",
    "audit",
    "catalog",
    "history",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "tenants.middleware.TenantMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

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

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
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

# User and Membership are looked up before any tenant context exists (the middleware
# reads Membership to find the tenant), so they cannot use the scoped manager.
# See the accounts.models docstring for how their isolation is enforced instead.
TENANT_EXEMPT_MODELS = ["tenants.Tenant", "accounts.User", "accounts.Membership"]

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
