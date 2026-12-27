import logging
import os
from typing import Any

from celery import Celery
from celery.signals import worker_process_init
from django.conf import settings

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("inventory")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

logger = logging.getLogger(__name__)


def limit_memory(megabytes: int) -> None:
    """Cap the memory this process can allocate. Past it, Python raises MemoryError.

    A task that needs more then fails with a status of its own, instead of the system killing the
    process in the middle of it. Celery's --max-memory-per-child is no such limit: it looks only
    after a task has ended.
    """
    import resource  # not on Windows, where only the tests and the development server run

    limit = megabytes * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))


@worker_process_init.connect
def _limit_worker_memory(**kwargs: Any) -> None:
    if not settings.WORKER_CHILD_MEMORY_MB:
        return
    try:
        limit_memory(settings.WORKER_CHILD_MEMORY_MB)
    except Exception:
        # Celery would log this and go on without the limit.
        logger.critical("The worker memory limit could not be set", exc_info=True)
        os._exit(1)
