import logging
import os
from typing import Any

from celery import Celery
from celery.signals import celeryd_after_setup, worker_process_init
from django.conf import settings

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

app = Celery("inventory")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

logger = logging.getLogger(__name__)

# The pools that send `worker_process_init`, where the limit is set.
LIMITED_POOLS = ("celery.concurrency.prefork", "celery.concurrency.solo")


def limit_memory(megabytes: int) -> None:
    """Cap the memory this process can allocate. Past it, Python raises MemoryError.

    A task that needs more then fails with a status of its own, instead of the system killing the
    process in the middle of it. Celery's --max-memory-per-child is no such limit: it looks only
    after a task has ended.
    """
    import resource  # not on Windows, where only the tests and the development server run

    limit = megabytes * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))


@celeryd_after_setup.connect
def _require_memory_limit(instance: Any, **kwargs: Any) -> None:
    """A worker that reads uploaded files needs a limit that is really applied: refuse to start
    without one. In development, say so and go on."""
    if settings.IMPORT_QUEUE not in instance.app.amqp.queues.consume_from:
        return
    pool = instance.pool_cls.__module__
    if pool not in LIMITED_POOLS:
        problem = "only the prefork pool applies the memory limit"
    elif not settings.WORKER_CHILD_MEMORY_MB:
        problem = "WORKER_CHILD_MEMORY_MB is not set"
    else:
        return
    message = f"This worker reads the '{settings.IMPORT_QUEUE}' queue without a memory limit"
    logger.critical("%s: %s", message, problem)
    if not settings.DEBUG:
        raise SystemExit(1)  # Celery logs any other exception and goes on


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
