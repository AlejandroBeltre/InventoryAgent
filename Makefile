.PHONY: test lint up down format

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
