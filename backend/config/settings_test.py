import os

# Tests run in debug mode so settings do not demand a production secret key.
os.environ.setdefault("DJANGO_DEBUG", "1")

from .settings import *  # noqa: E402, F403

# Test-only concrete tenant-owned model.
INSTALLED_APPS = [*INSTALLED_APPS, "tests.testapp"]  # noqa: F405

# Fast password hashing for tests only (production uses the Django default).
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Celery tasks run in-process in tests (S2-27); an exception in a task is kept on its result,
# not raised into the caller, exactly as with a real worker. Email goes to the locmem outbox
# (pytest-django sets the locmem backend).
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = False
