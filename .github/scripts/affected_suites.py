"""Choose the CI suites that a pull request can affect.

Reads the changed paths from standard input, separated by NUL (`git diff -z --name-only`), and
prints one `suite=true` or `suite=false` line per suite. A path that no rule knows runs every suite,
so a new kind of file is tested too much and never too little.

- backend: ruff, mypy, pytest, the database role checks and the approval integrity suite
- engine: ruff, mypy, pytest of the engine
- frontend: eslint, tsc, vitest, the build and the browser test
"""

import sys
from collections.abc import Iterable
from fnmatch import fnmatchcase

SUITES = ("backend", "engine", "frontend")
ALL = frozenset(SUITES)
NONE: frozenset[str] = frozenset()

# The first pattern that matches decides. `*` also matches `/`.
RULES: tuple[tuple[str, frozenset[str]], ...] = (
    # The backend runs the engine's code, but not its tests.
    ("engine/tests/*", frozenset({"engine"})),
    ("engine/benchmarks/*", frozenset({"engine"})),
    ("engine/*", frozenset({"engine", "backend"})),
    # The frontend's types are generated from this file, and a frontend test compares them.
    ("backend/openapi.yaml", frozenset({"backend", "frontend"})),
    ("backend/*", frozenset({"backend"})),
    ("frontend/*", frozenset({"frontend"})),
    ("ruff.toml", frozenset({"backend", "engine"})),
    ("Makefile", frozenset({"backend"})),  # make test-approval
    ("docker-compose.yml", frozenset({"backend"})),  # tests/test_worker_queues.py reads it
    (".github/scripts/*.sql", frozenset({"backend"})),
    (".github/scripts/*.sh", frozenset({"backend"})),
    (".github/workflows/backend.yml", frozenset({"backend", "engine"})),
    (".github/workflows/frontend.yml", frozenset({"frontend"})),
    # These workflows choose their own pull requests, by path.
    (".github/workflows/chronos.yml", NONE),
    (".github/workflows/chronos-benchmark.yml", NONE),
    (".github/workflows/exchange-rates.yml", NONE),
    # No suite reads these.
    ("README.md", NONE),
    ("CLAUDE.md", NONE),
    ("LICENSE", NONE),
    (".claude/*", NONE),
    (".gitignore", NONE),
    (".dockerignore", NONE),
    (".env.example", NONE),
    (".pre-commit-config.yaml", NONE),
)


def suites_for(path: str) -> frozenset[str]:
    for pattern, suites in RULES:
        if fnmatchcase(path, pattern):
            return suites
    return ALL


def affected(paths: Iterable[str]) -> frozenset[str]:
    """The union over the paths. No path at all is unexpected, so it runs everything."""
    known = [suites_for(path) for path in paths]
    return frozenset().union(*known) if known else ALL


def main() -> None:
    chosen = affected(path for path in sys.stdin.read().split("\0") if path)
    for suite in SUITES:
        print(f"{suite}={'true' if suite in chosen else 'false'}")


if __name__ == "__main__":
    main()
