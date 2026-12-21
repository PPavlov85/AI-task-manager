unexport OPENROUTER_API_KEY
IMAGE := python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
.PHONY: quality
quality:
	cd backend && uv sync --locked
	docker image inspect $(IMAGE) >/dev/null 2>&1 || docker pull $(IMAGE)
	cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check .
	cd backend && .venv/bin/mypy src tests
	cd backend && CI=true UV_OFFLINE=1 uv run --locked pytest -q
