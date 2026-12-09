import os

# Tests run in debug mode so settings do not demand a production secret key.
os.environ.setdefault("DJANGO_DEBUG", "1")

from .settings import *  # noqa: E402, F403
