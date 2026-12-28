"""S2-35 (NFR-1): imports get their own worker with a memory limit, the sweep a schedule."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from celery import current_app
from celery.schedules import crontab
from django.conf import settings
from forecasts.tasks import run_forecasts
from imports import tasks

BACKEND = Path(__file__).resolve().parent.parent
COMPOSE = BACKEND.parent / "docker-compose.yml"


def queue_of(task_name: str) -> str:
    route: Any = current_app.amqp.router.route({}, task_name)
    return str(route["queue"].name if "queue" in route else current_app.conf.task_default_queue)


def project_tasks() -> set[str]:
    current_app.loader.import_default_modules()
    return {name for name in current_app.tasks if not name.startswith("celery.")}


def test_only_the_work_on_a_file_goes_to_the_import_queue() -> None:
    queues = {name: queue_of(name) for name in project_tasks()}
    assert {name for name, queue in queues.items() if queue == "imports"} == {
        tasks.check_import.name,
        tasks.commit_import.name,
    }
    assert {name for name, queue in queues.items() if queue == "forecasts"} == {run_forecasts.name}
    assert set(queues.values()) == {"celery", "imports", "forecasts"}
    # The sweeps too: they must run when the other workers are stuck.
    default = {name for name, queue in queues.items() if queue == "celery"}
    assert default >= {
        "accounts.send_password_reset_email",
        "accounts.flush_login_failures",
        "imports.sweep",
        "forecasts.sweep",
        "proposals.expire",
    }


def test_the_sweep_runs_every_hour_and_every_scheduled_task_exists() -> None:
    schedule: dict[str, Any] = settings.CELERY_BEAT_SCHEDULE
    assert {entry["task"] for entry in schedule.values()} <= project_tasks()
    hourly = {"proposals.expire": "7", "imports.sweep": "17", "forecasts.sweep": "47"}
    for name, minute in hourly.items():
        assert schedule[name]["schedule"] == crontab(minute=minute)  # once an hour, every hour
        assert schedule[name]["options"]["expires"] < 60 * 60


def test_the_failed_logins_are_summarised_every_five_minutes() -> None:
    """Otherwise the last window of a quiet system never reaches the audit log (S2-27 review I1)."""
    schedule: dict[str, Any] = settings.CELERY_BEAT_SCHEDULE
    flush = schedule["accounts.flush_login_failures"]
    assert flush["schedule"] == crontab(minute="*/5")
    assert flush["options"]["expires"] < 5 * 60


def test_a_lost_task_is_not_run_again() -> None:
    """Acknowledged late, a file or a run that kills its worker would kill the next one too."""
    for task in (tasks.check_import, tasks.commit_import, run_forecasts):
        assert not task.acks_late and not task.reject_on_worker_lost


# ---- Docker Compose -----------------------------------------------------------------------------


@pytest.fixture
def services() -> dict[str, Any]:
    if not COMPOSE.exists():
        pytest.skip("docker-compose.yml is not part of the backend image")
    loaded: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    return loaded


def test_compose_reads_every_queue_once_and_runs_one_scheduler(services: dict[str, Any]) -> None:
    commands = {name: str(service.get("command", "")).split() for name, service in services.items()}
    workers = {name: words for name, words in commands.items() if "worker" in words}
    read = [q for words in workers.values() for q in words[words.index("-Q") + 1].split(",")]
    assert sorted(read) == ["celery", "forecasts", "imports"]
    assert [name for name, words in commands.items() if "beat" in words] == ["beat"]
    for name in (*workers, "beat"):  # NFR-4: never the owner role
        assert services[name]["restart"] == "unless-stopped"
        assert services[name]["environment"]["DATABASE_URL"].startswith("postgres://inventory_app:")


def test_compose_gives_the_import_worker_room_for_its_processes(services: dict[str, Any]) -> None:
    service = services["worker-imports"]
    words = service["command"].split()
    children = int(next(w for w in words if w.startswith("--concurrency=")).split("=")[1])
    child = int(service["environment"]["WORKER_CHILD_MEMORY_MB"])
    container = int(service["mem_limit"].removesuffix("m"))
    assert service["memswap_limit"] == service["mem_limit"]  # no swap instead of a limit
    assert children * child + 200 <= container


# ---- the limit of one process -------------------------------------------------------------------


def run(code: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", code, *args],
        cwd=BACKEND,
        env={**os.environ, "DJANGO_DEBUG": "1", **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_DATA counts all memory only on Linux")
@pytest.mark.parametrize(("limit", "expected"), [("256", "MemoryError"), ("0", "allocated")])
def test_a_worker_process_cannot_allocate_past_its_limit(limit: str, expected: str) -> None:
    result = run(
        "from celery.signals import worker_process_init\n"
        "import config\n"
        "worker_process_init.send(sender=None)\n"
        "try:\n"
        "    block = bytearray(400 * 1024 * 1024)\n"
        "    print('allocated')\n"
        "except MemoryError:\n"
        "    print('MemoryError')\n",
        DJANGO_SETTINGS_MODULE="config.settings",
        WORKER_CHILD_MEMORY_MB=limit,
    )
    assert result.stdout.strip() == expected, result.stderr


@pytest.mark.parametrize("value", ["lots", "-1", "100", "9999999"])
def test_a_wrong_limit_stops_the_start(value: str) -> None:
    result = run("import config.settings", WORKER_CHILD_MEMORY_MB=value)
    assert result.returncode != 0 and "WORKER_CHILD_MEMORY_MB must be" in result.stderr


def test_a_worker_process_without_its_limit_does_not_start() -> None:
    result = run(
        "from celery.signals import worker_process_init\n"
        "import config.celery as c\n"
        "def broken(megabytes): raise OSError\n"
        "c.limit_memory = broken\n"
        "worker_process_init.send(sender=None)\n"
        "print('went on')\n",
        DJANGO_SETTINGS_MODULE="config.settings",
        WORKER_CHILD_MEMORY_MB="640",
    )
    assert result.returncode == 1 and "went on" not in result.stdout


@pytest.mark.parametrize(
    ("words", "limit", "debug", "problem"),
    [
        ("-Q imports", "0", "0", "WORKER_CHILD_MEMORY_MB is not set"),
        ("-Q celery,imports", "0", "0", "WORKER_CHILD_MEMORY_MB is not set"),
        ("-Q imports -P threads", "640", "0", "only the prefork pool"),
        ("-Q imports", "640", "0", ""),
        ("-Q celery", "0", "0", ""),
        ("-Q imports", "0", "1", ""),  # development: a message, and it goes on
    ],
)
def test_an_import_worker_without_a_working_limit_refuses_to_start(
    words: str, limit: str, debug: str, problem: str
) -> None:
    result = run(
        "import sys\n"
        "from config.celery import app\n"
        "from django.conf import settings\n"
        "settings.DEBUG = sys.argv[3] == '1'\n"
        "app.Worker(queues=sys.argv[1], pool=sys.argv[2], concurrency=1).on_start()\n"
        "sys.__stdout__.write('starts')\n",
        words.split()[1],
        "threads" if "threads" in words else "prefork",
        debug,
        WORKER_CHILD_MEMORY_MB=limit,
    )
    assert (result.returncode, "starts" in result.stdout) == ((1, False) if problem else (0, True))
    assert problem in result.stderr
    assert ("without a memory limit" in result.stderr) == bool(problem or debug == "1")
