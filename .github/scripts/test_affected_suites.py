"""The rules of affected_suites.py. Run: python3 -m unittest discover -s .github/scripts"""

import unittest

from affected_suites import ALL, affected


class AffectedSuites(unittest.TestCase):
    def check(self, paths: list[str], *suites: str) -> None:
        self.assertEqual(affected(paths), frozenset(suites), paths)

    def test_a_change_runs_the_suites_that_depend_on_it(self) -> None:
        self.check(["backend/proposals/decisions.py"], "backend")
        self.check(["engine/src/engine/risk.py"], "engine", "backend")
        self.check(["engine/pyproject.toml"], "engine", "backend")
        self.check(["engine/tests/test_risk.py"], "engine")
        self.check(["frontend/src/App.tsx"], "frontend")
        self.check(["backend/openapi.yaml"], "backend", "frontend")
        self.check([".github/scripts/db-grants.sql"], "backend")

    def test_several_changes_add_up(self) -> None:
        self.check(["README.md", "frontend/index.html", "engine/tests/a.py"], "frontend", "engine")

    def test_documents_alone_run_nothing(self) -> None:
        self.check(["README.md", ".claude/agents/infra.md"])

    def test_the_unknown_runs_everything(self) -> None:
        for paths in (
            [],
            ["new-service/main.py"],
            ["README.md", "package.json"],
            [".github/workflows/ci.yml"],
            [".github/scripts/affected_suites.py"],
            ["docs/backend/a.py"],
        ):
            self.assertEqual(affected(paths), ALL, paths)


if __name__ == "__main__":
    unittest.main()
