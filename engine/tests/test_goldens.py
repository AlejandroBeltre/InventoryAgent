"""The engine still behaves as pinned in tests/golden (FR-C6). See the README there."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import goldens
import pytest
from goldens import CHRONOS2, GOLDENS, UPDATE_COMMAND

from engine.backtest import BASELINE_MODEL
from engine.forecasting import registry
from engine.synthetic import Archetype

SOME: dict[str, Any] = {
    "made_with": {"numpy": "1"},
    "status": "OK",
    "weeks": {"2026-01-05": [10.0, 90.0], "2026-01-12": [0.0, 5.0]},
}


def report(name: str, expected: dict[str, Any], actual: dict[str, Any]) -> str:
    changes = goldens.compare(expected, actual)
    versions = goldens.version_changes(expected, actual)
    return "\n".join(
        [
            f"The engine no longer behaves as in golden/{name}.json: {len(changes)} change(s).",
            *(f"  {line}" for line in changes[:40]),
            *(["  ..."] if len(changes) > 40 else []),
            "Library versions that differ from those of the golden file:",
            *(f"  {line}" for line in versions or ["none"]),
            f"If you did not mean to change this, fix the code. If you did, run `{UPDATE_COMMAND}`",
            "in engine/ and explain the change in the pull request (tests/golden/README.md).",
        ]
    )


@pytest.mark.parametrize("name", [name for name in GOLDENS if name != CHRONOS2])
def test_the_engine_behaves_as_pinned(name: str) -> None:
    expected, actual = goldens.load(name), GOLDENS[name]()
    assert not goldens.compare(expected, actual), report(name, expected, actual)


@pytest.mark.chronos2_weights
def test_chronos2_behaves_as_pinned() -> None:
    expected, actual = goldens.load(CHRONOS2), GOLDENS[CHRONOS2]()
    assert not goldens.compare(expected, actual), report(CHRONOS2, expected, actual)


def test_every_golden_file_is_used_and_covers_every_model() -> None:
    assert {path.stem for path in goldens.FOLDER.glob("*.json")} == set(GOLDENS)
    others = set(registry.names()) - {CHRONOS2}
    for name in GOLDENS:
        golden = goldens.load(name)
        parts = [golden[a.value] for a in Archetype] if name == CHRONOS2 else [golden]
        for part in parts:
            expected = {CHRONOS2} if name == CHRONOS2 else others
            assert set(part["forecasts"]) == expected
            assert set(part["backtest"]["models"]) == expected | {BASELINE_MODEL}


# --- the comparison itself ---------------------------------------------------------------------


def changed(**parts: Any) -> dict[str, Any]:
    return {**SOME, **parts}


def test_machine_noise_and_library_versions_are_no_change() -> None:
    noise = {"2026-01-05": [10.001, 90.008], "2026-01-12": [0.001, 5.0]}
    assert goldens.compare(SOME, changed(weeks=noise, made_with={"numpy": "2"})) == []


@pytest.mark.parametrize(
    ("parts", "message"),
    [
        ({"status": "PARTIAL"}, "status: 'OK' is now 'PARTIAL'"),
        (
            {"weeks": {"2026-01-05": [10.0, 90.02], "2026-01-12": [0.0, 5.0]}},
            "weeks > 2026-01-05: [10.0, 90.0] is now [10.0, 90.02]",
        ),
        ({"weeks": {"2026-01-05": [10.0, 90.0]}}, "weeks > 2026-01-12: gone"),
        ({"weeks": {**SOME["weeks"], "2026-01-19": []}}, "weeks > 2026-01-19: new"),
        ({"weeks": None}, f"weeks: {SOME['weeks']} is now None"),
        ({"extra": 1}, "extra: new"),
    ],
)
def test_a_real_change_is_named(parts: dict[str, Any], message: str) -> None:
    assert goldens.compare(SOME, changed(**parts)) == [message]


def test_whole_numbers_and_flags_are_compared_exactly() -> None:
    assert goldens.compare({"n": 100_000}, {"n": 100_001})
    assert goldens.compare({"n": 1}, {"n": True})


def test_an_update_leaves_the_noise_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(goldens, "FOLDER", tmp_path)
    assert goldens.update("item", SOME)
    first = goldens.golden_path("item").read_text(encoding="utf-8")
    assert json.loads(first) == SOME

    noise = changed(weeks={"2026-01-05": [10.001, 90.0], "2026-01-12": [0.0, 5.0]})
    assert not goldens.update("item", noise)
    assert goldens.golden_path("item").read_text(encoding="utf-8") == first

    assert goldens.update("item", {**noise, "status": "PARTIAL"})
    assert goldens.load("item") == changed(status="PARTIAL")
