import os

# Tests run in debug mode so settings do not demand a production secret key.
os.environ.setdefault("DJANGO_DEBUG", "1")

from .settings import *  # noqa: E402, F403

# Test-only concrete tenant-owned model.
INSTALLED_APPS = [*INSTALLED_APPS, "tests.testapp"]  # noqa: F405

# Fast password hashing for tests only (production uses the Django default).
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
