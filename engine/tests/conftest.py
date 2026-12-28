"""Chronos-2 needs a large library and its weights, so its real runs are asked for by name.

CHRONOS2_TESTS=1 runs them, and then missing weights are a failure and not a skip. The workflow
`chronos` sets it. Everything around the model is tested without it in test_chronos2.py.
"""

import os

import pytest
from hypothesis import settings

RUN_CHRONOS2 = os.environ.get("CHRONOS2_TESTS") == "1"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if RUN_CHRONOS2:
        return
    skip = pytest.mark.skip(reason="needs the Chronos-2 weights: set CHRONOS2_TESTS=1")
    for item in items:
        callspec = getattr(item, "callspec", None)
        uses_model = callspec is not None and callspec.params.get("model") == "chronos2"
        if uses_model or item.get_closest_marker("chronos2_weights"):
            item.add_marker(skip)


# Property tests try the same examples in every run, so CI cannot fail by chance.
settings.register_profile("engine", derandomize=True, deadline=None, database=None)
settings.load_profile("engine")
