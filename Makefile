SHELL := /bin/bash
TEST_DATABASE_URL ?= postgresql+psycopg://cairn:cairn@localhost:5432/cairn_test
UV := env -u VIRTUAL_ENV uv

.PHONY: db-up db-down test check

db-up:
	@if ! python3 -c "import socket; s = socket.create_connection(('localhost', 5432), timeout=1); s.close()" >/dev/null 2>&1; then \
		docker compose -f docker-compose.test.yml up -d --wait; \
	fi

db-down:
	docker compose -f docker-compose.test.yml down -v

test: db-up
	cd server && $(UV) sync --locked
	cd server && TEST_DATABASE_URL="$(TEST_DATABASE_URL)" $(UV) run python -c "import os; from tests.conftest import ensure_database_exists; ensure_database_exists(os.environ['TEST_DATABASE_URL'])"
	cd server && DATABASE_URL="$(TEST_DATABASE_URL)" $(UV) run alembic upgrade head
	cd server && TEST_DATABASE_URL="$(TEST_DATABASE_URL)" $(UV) run pytest -q

check:
	$(MAKE) test
	cd server && $(UV) lock --check
	cd server && $(UV) run ruff check app migrations tests scripts ../eval ../scripts
	cd server && $(UV) run ruff format --check app migrations tests scripts ../eval ../scripts
	cd server && $(UV) run mypy app migrations tests scripts ../eval
