unexport OPENROUTER_API_KEY
unexport TASK_MANAGER_GITHUB_USER_TOKEN TASK_MANAGER_GITHUB_INSTALLATION_TOKEN TASK_MANAGER_OWNER_TOKEN
IMAGE := python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
NODE_IMAGE := node@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8
PG_IMAGE := postgres@sha256:b60e90042aa6b8dbecd58e224b3e36114dbf8ad754465264c2476ad58a86e45c
.PHONY: quality
quality: web-packages
	docker image inspect $(NODE_IMAGE) >/dev/null 2>&1 || docker pull $(NODE_IMAGE)
	docker image inspect $(PG_IMAGE) >/dev/null 2>&1 || docker pull $(PG_IMAGE)
	cd backend && uv sync --locked
	docker image inspect $(IMAGE) >/dev/null 2>&1 || docker pull $(IMAGE)
	cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check .
	cd backend && .venv/bin/mypy src tests migrations
	cd backend && CI=true UV_OFFLINE=1 uv run --locked pytest -q

.local/pg-password:
	mkdir -p .local
	umask 077; set -C; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > $@

.PHONY: db-up db-migrate db-down
db-up: .local/pg-password
	docker compose up -d --wait db

db-migrate:
	cd backend && uv run --locked alembic upgrade head

db-down:
	docker compose down

# Keep network-dependent installation separate from the repeatable offline run.
.PHONY: e2e-setup e2e
e2e-setup:
	docker image inspect $(PG_IMAGE) >/dev/null 2>&1 || docker pull $(PG_IMAGE)
	docker image inspect $(IMAGE) >/dev/null 2>&1 || docker pull $(IMAGE)
	cd backend && uv sync --locked
	cd frontend && npm ci
	command -v google-chrome >/dev/null || backend/.venv/bin/playwright install --only-shell chromium

e2e:
	cd frontend && npm run build
	cd backend && CI=true UV_OFFLINE=1 uv run --locked --no-sync pytest -q tests/offline_e2e.py --tb=short
	cd backend && CI=true UV_OFFLINE=1 uv run --locked --no-sync pytest -q tests/offline_e2e.py --tb=short

.PHONY: web-packages
web-packages:
	python3 backend/src/task_manager/adapters/runner/packages.py
