.PHONY: test lint up down format db-check

PY ?= python

test:
	cd engine && $(PY) -m pytest
	cd backend && $(PY) -m pytest
	npm --prefix frontend run test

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
