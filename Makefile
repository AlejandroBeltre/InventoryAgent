.PHONY: test test-approval lint up down format db-check

PY ?= python

test:
	cd engine && $(PY) -m pytest
	cd backend && $(PY) -m pytest
	npm --prefix frontend run test

# The approval integrity suite (NFR-3, AC-2), a CI check of its own. Naming the files makes a missing
# one an error.
test-approval:
	cd backend && $(PY) -m pytest tests/test_approval_integrity.py tests/test_proposal_states.py \
		tests/test_proposal_approvals.py tests/test_proposal_expiry.py \
		tests/test_proposal_decisions.py tests/test_proposal_cancel.py \
		tests/test_proposal_edit.py

lint:
	$(PY) -m ruff check backend engine
	$(PY) -m ruff format --check backend engine
	cd engine && $(PY) -m mypy src tests
	cd backend && $(PY) -m mypy .
	npm --prefix frontend run lint
	npm --prefix frontend run typecheck

format:
	$(PY) -m ruff check --fix backend engine
	$(PY) -m ruff format backend engine

up:
	docker compose up --build

down:
	docker compose down

# NFR-4 deploy check as the restricted app role (must pass), then as the owner (must fail).
db-check:
	docker compose run --rm api python manage.py check --deploy --fail-level ERROR
	! docker compose run --rm -e DATABASE_URL=postgres://inventory:inventory@db:5432/inventory api python manage.py check --deploy --fail-level ERROR
