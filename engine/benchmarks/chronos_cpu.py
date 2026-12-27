"""How long Chronos takes on a CPU, and how much memory (S3-09).

    pip install --extra-index-url https://download.pytorch.org/whl/cpu -e "engine[chronos]"
    python engine/benchmarks/chronos_cpu.py --download
    python engine/benchmarks/chronos_cpu.py --output results.json

This is a measurement, not a test: it checks no numbers and runs in no normal check. The workflow
`chronos-benchmark` runs it when these files change or on request. To measure a server, run the
commands above on it, with `--suite client` for the cases that decide (`--cpus` sets their sizes).

* Every case runs in a process of its own, so its peak memory is its own.
* A case is held to `cpus` CPUs by affinity, and torch gets `threads` threads. CPUs are taken in
  the order that the system numbers them, so two of them can be one physical core, as with the
  vCPUs of a hosting provider.
* Times are the median of `REPEATS` calls, after one call that is not counted. A case with a full
  client is timed once.
* The series are weekly sums of `engine.synthetic`: a third each steady, intermittent and seasonal,
  with some stockout weeks. The time depends on the number and length of the series, hardly on their
  values.
* A case that fails or takes too long is reported as such, and the exit status is then 1.

Chronos-3 is only measured here. The engine has no adapter for it.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from engine.forecasting import Covariate, ForecastRequest, ForecastStatus
from engine.forecasting.models import chronos2
from engine.stockouts import SeriesKey, Status
from engine.synthetic import Archetype, SeriesSpec, simulate
from engine.weekly import WeekBucket, WeeklySeries, WeekState

CHRONOS_2 = "chronos-2"
WEIGHTS = {
    CHRONOS_2: (chronos2.WEIGHTS_REPOSITORY, chronos2.WEIGHTS_REVISION),
    # Apache-2.0
    "chronos-3-mini": ("amazon/chronos-3-mini", "beab35ff4ac40b6a0c1c814cc2911c87af64cc2f"),
    "chronos-3-small": ("amazon/chronos-3-small", "807c03969daac1d7048aa2af2b7dadcee11d4747"),
}
# How Chronos-3 is called.
SETTINGS: dict[str, dict[str, bool]] = {
    # Each series on its own, as the engine runs Chronos-2.
    "independent": {"cross_learning": False},
    # As the library does it: the series of a batch influence each other.
    "library": {},
    # Without the two steps that cost time to gain accuracy.
    "lean": {"cross_learning": False, "symmetric_averaging": False, "context_upsampling": False},
}
FULL_CLIENT = 5000
REPEATS = 3
CASE_TIMEOUT_SECONDS = 1800
_MONDAY = date(2023, 1, 2)
_DISTINCT = 60  # simulated histories; more series repeat them


@dataclass(frozen=True)
class Case:
    group: str
    model: str
    cpus: int
    threads: int
    series: tuple[int, ...]
    batch_rows: int = chronos2.BATCH_ROWS
    history_weeks: int = 104
    horizon_weeks: int = 12
    covariates: int = 0
    setting: str = "independent"  # of Chronos-3; Chronos-2 has only this one
    adapter: bool = False  # through the engine's adapter, as a real run


def size_suite(cpu_counts: Sequence[int]) -> list[Case]:
    """Every model by number of series and CPUs, and a full client on Chronos-2."""
    cases = [
        # Fewer series for the small Chronos-3: it is several times slower than the others.
        Case("size", model, cpus, cpus, (1, 50, 200 if model == "chronos-3-small" else 500))
        for cpus in cpu_counts
        for model in WEIGHTS
    ]
    return cases + [case for case in client_suite(cpu_counts) if case.model == CHRONOS_2]


def options_suite(cpu_counts: Sequence[int]) -> list[Case]:
    """What else the time and memory depend on."""
    most = max(cpu_counts)
    cases = []
    for model in WEIGHTS:
        small = model == "chronos-3-small"
        case = Case("", model, most, most, (200 if small else 500,))
        if model != CHRONOS_2:
            cases.append(replace(case, group="settings", setting="library", batch_rows=128))
            cases.append(replace(case, group="settings", setting="lean"))
        if small:
            continue  # the rest follows the mini one
        cases += [
            replace(case, group="batch", series=(1024,), batch_rows=rows)
            for rows in (64, 128, 256, 512)
        ]
        cases.append(replace(case, group="covariates", covariates=3))
        cases += [replace(case, group="history", history_weeks=weeks) for weeks in (52, 156)]
        cases += [replace(case, group="horizon", horizon_weeks=weeks) for weeks in (4, 26)]
    return cases


def client_suite(cpu_counts: Sequence[int]) -> list[Case]:
    """One full client per model and CPU count: the suite for choosing the size of a server."""
    return [
        Case("client", model, cpus, cpus, (FULL_CLIENT,), adapter=model == CHRONOS_2)
        for cpus in cpu_counts
        for model in WEIGHTS
    ]


def threads_suite(cpu_counts: Sequence[int]) -> list[Case]:
    """More threads than CPUs, as when torch counts the processors of the host machine.

    Each case runs three times, in processes of its own, because a slow run can last for the whole
    process. Run it under a CPU quota to see what a container with a limit does.
    """
    return [
        Case("threads", CHRONOS_2, cpus, threads, (200,))
        for cpus in cpu_counts
        for _ in range(3)
        for threads in (1, 2, 4, 8)
    ]


SUITES = {
    "size": size_suite,
    "options": options_suite,
    "client": client_suite,
    "threads": threads_suite,
}


def histories(count: int, weeks: int) -> list[tuple[WeekBucket, ...]]:
    """The last `weeks` weeks of simulated items."""
    result = []
    for index in range(min(count, _DISTINCT)):
        spec = SeriesSpec(
            archetype=list(Archetype)[index % 3],
            daily_mean=(0.5, 3.0, 12.0, 60.0)[index % 4],
            lead_time_days=7,
            moq=Decimal(1),
            pack_size=Decimal(1),
            inject_stockouts=index % 5 == 0,
        )
        days = max(weeks, 156) * 7
        history = simulate(spec, start=_MONDAY, days=days, seed=f"benchmark-{index}")
        buckets = []
        for first in range(days - weeks * 7, days, 7):
            empty = any(level == 0 for level in history.on_hand[first : first + 7])
            buckets.append(
                WeekBucket(
                    _MONDAY + timedelta(days=first),
                    sum(history.sales[first : first + 7], Decimal(0)),
                    WeekState.STOCKOUT if empty else WeekState.OBSERVED,
                )
            )
        result.append(tuple(buckets))
    return [result[index % len(result)] for index in range(count)]


def build_requests(case: Case, count: int) -> list[ForecastRequest]:
    total = case.history_weeks + case.horizon_weeks
    covariates = tuple(
        Covariate(
            f"covariate_{n}",
            tuple(float((week + n) % 13 == 0) for week in range(case.history_weeks)),
            tuple(float((week + n) % 13 == 0) for week in range(case.history_weeks, total)),
        )
        for n in range(case.covariates)
    )
    return [
        ForecastRequest(
            WeeklySeries(
                SeriesKey(f"sku-{index}", "main"),
                Status.OK,
                Status.OK,
                weeks[-1].week_start + timedelta(days=6),
                weeks,
            ),
            case.horizon_weeks,
            covariates=covariates,
        )
        for index, weeks in enumerate(histories(count, case.history_weeks))
    ]


def _chronos3(case: Case) -> Callable[[Sequence[chronos2.ModelInput], int], int]:
    import numpy as np
    from chronos import Chronos3Pipeline
    from huggingface_hub import snapshot_download

    repository, revision = WEIGHTS[case.model]
    path = snapshot_download(repository, revision=revision, local_files_only=True)
    pipeline = Chronos3Pipeline.from_pretrained(path, local_files_only=True)

    def predict(inputs: Sequence[chronos2.ModelInput], horizon: int) -> int:
        def arrays(values: Any) -> dict[str, Any]:
            return {name: np.asarray(v, dtype=np.float32) for name, v in values.items()}

        answers = pipeline.predict(
            [
                {
                    "target": np.asarray(i.demand, dtype=np.float32),
                    "past_covariates": arrays(i.past),
                    "future_covariates": arrays(i.future),
                }
                for i in inputs
            ],
            prediction_length=horizon,
            batch_size=case.batch_rows,
            limit_prediction_length=True,
            **SETTINGS[case.setting],
        )
        return len([answer[0].T.tolist() for answer in answers])

    return predict


def _loaded(case: Case) -> Callable[[list[ForecastRequest]], int]:
    """Loads the model. The returned function forecasts and gives the number of answers."""
    if case.model == CHRONOS_2:
        chronos2.BATCH_ROWS = case.batch_rows
        pipeline = chronos2.load_pipeline(chronos2.WEIGHTS_REVISION)
        if case.adapter:
            model = chronos2.Chronos2()
            return lambda requests: sum(
                r.status is ForecastStatus.OK for r in model.forecast(requests)
            )
        return lambda requests: len(
            pipeline.predict([chronos2._model_input(r) for r in requests], case.horizon_weeks)
        )
    if case.adapter:
        raise ValueError(f"the engine has no adapter for {case.model}")
    predict = _chronos3(case)
    return lambda requests: predict(
        [chronos2._model_input(r) for r in requests], case.horizon_weeks
    )


def _peak_mb() -> float:
    # Kilobytes on Linux, bytes on macOS.
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024 if sys.platform == "darwin" else 1024)


def run_case(case: Case) -> dict[str, Any]:
    if hasattr(os, "sched_setaffinity"):
        available = sorted(os.sched_getaffinity(0))
        if len(available) < case.cpus:
            raise ValueError(f"{case.cpus} CPUs asked for, {len(available)} available")
        os.sched_setaffinity(0, available[: case.cpus])
    started = time.perf_counter()
    import torch

    torch.set_num_threads(case.threads)
    forecast = _loaded(case)
    load_seconds = time.perf_counter() - started
    loaded_mb = _peak_mb()
    timings = []
    forecast(build_requests(case, 8))
    for count in case.series:
        requests = build_requests(case, count)
        seconds = []
        for _ in range(REPEATS if count < FULL_CLIENT else 1):
            begin = time.perf_counter()
            answers = forecast(requests)
            seconds.append(time.perf_counter() - begin)
            if answers != count:
                raise RuntimeError(f"{answers} forecasts for {count} series")
        timings.append(
            {
                "series": count,
                "seconds": statistics.median(seconds),
                "fastest": min(seconds),
                "slowest": max(seconds),
                "peak_mb": _peak_mb(),
            }
        )
    return {"load_seconds": load_seconds, "loaded_mb": loaded_mb, "timings": timings}


def run_isolated(case: Case) -> dict[str, Any]:
    command = [sys.executable, __file__, "--case", json.dumps(asdict(case))]
    try:
        done = subprocess.run(  # noqa: S603 (this file, with a case built above)
            command, capture_output=True, text=True, timeout=CASE_TIMEOUT_SECONDS, check=False
        )
    except subprocess.TimeoutExpired:
        return {"error": f"stopped after {CASE_TIMEOUT_SECONDS} s"}
    if done.returncode:
        return {"error": f"exit status {done.returncode}: {done.stderr.strip()[-1500:]}"}
    result: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return result


def machine() -> dict[str, Any]:
    from importlib import metadata

    cpu = platform.processor() or platform.machine()
    siblings = "unknown"
    if Path("/proc/cpuinfo").exists():
        lines = Path("/proc/cpuinfo").read_text().splitlines()
        cpu = next((x.split(":", 1)[1].strip() for x in lines if x.startswith("model name")), cpu)
        first = Path("/sys/devices/system/cpu/cpu0/topology/thread_siblings_list")
        siblings = first.read_text().strip() if first.exists() else siblings
    return {
        "cpu": cpu,
        "cpus": os.cpu_count(),
        "cpus_sharing_the_first_core": siblings,
        "python": platform.python_version(),
        **{name: metadata.version(name) for name in chronos2.Chronos2.libraries},
    }


HEADER = (
    "| group | model | setting | CPUs | threads | rows per batch | history | horizon | covariates "
    "| series | seconds | slowest | ms per series | series per second | peak MB | load s |"
)


def rows(case: Case, result: dict[str, Any]) -> list[str]:
    start = (
        f"| {case.group} | {case.model} | {'-' if case.model == CHRONOS_2 else case.setting} "
        f"| {case.cpus} | {case.threads} | {case.batch_rows} | {case.history_weeks} "
        f"| {case.horizon_weeks} | {case.covariates} "
    )
    if "error" in result:
        return [start + f"| FAILED: {' '.join(result['error'].split())[-300:]} |" + " |" * 6]
    return [
        start + f"| {t['series']} | {t['seconds']:.3f} | {t['slowest']:.3f} "
        f"| {1000 * t['seconds'] / t['series']:.1f} | {t['series'] / t['seconds']:.0f} "
        f"| {t['peak_mb']:.0f} | {result['load_seconds']:.1f} |"
        for t in result["timings"]
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Times Chronos on this machine's CPU.")
    parser.add_argument("--suite", choices=tuple(SUITES), default="size")
    parser.add_argument("--cpus", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument("--output", type=Path, help="where to write every result as JSON")
    parser.add_argument("--download", action="store_true", help="only fetch the pinned weights")
    parser.add_argument("--case", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.download:
        from huggingface_hub import snapshot_download

        for repository, revision in WEIGHTS.values():
            snapshot_download(repository, revision=revision)
        return 0
    if options.case:
        fields = json.loads(options.case)
        fields["series"] = tuple(fields["series"])
        print(json.dumps(run_case(Case(**fields))))
        return 0

    about = machine()
    print("\n".join(f"- {name}: {value}" for name, value in about.items()))
    print(f"\n{HEADER}\n|{'---|' * (HEADER.count('|') - 1)}", flush=True)
    results = []
    for case in SUITES[options.suite](options.cpus):
        result = run_isolated(case)
        results.append({"case": asdict(case), **result})
        print("\n".join(rows(case, result)), flush=True)
        if options.output:
            options.output.write_text(json.dumps({"machine": about, "results": results}, indent=1))
    return int(any("error" in result for result in results))


if __name__ == "__main__":
    sys.exit(main())
