PYTHON ?= uv run python
PYTEST ?= uv run pytest
RUFF ?= uv run ruff
MYPY ?= uv run mypy
PYLINT ?= uv run pylint

.DEFAULT_GOAL := help

.PHONY: help sync demo demo-asciinema demo-asciicast-agent docs-drift openapi-check test lint pylint format typecheck examples check release-tag

help:
	@printf "Targets:\n"
	@printf "  make sync       - install/update dependencies (uv sync --extra dev)\n"
	@printf "  make demo       - run the short governed-agent demo (examples/governed_agent_demo.py)\n"
	@printf "  make demo-asciinema - run sync demo and print persisted SQLite data for terminal recording\n"
	@printf "  make demo-asciicast-agent - create a Python agent file live, run it, and show persisted SQLite data\n"
	@printf "  make docs-drift - verify AGENTS.md / CLAUDE.md / GEMINI.md stay aligned\n"
	@printf "  make openapi-check - validate OpenAPI contract files\n"
	@printf "  make test       - run test suite\n"
	@printf "  make lint       - run ruff checks\n"
	@printf "  make pylint     - run pylint (tracked separately until all findings are resolved)\n"
	@printf "  make format     - run ruff formatter\n"
	@printf "  make typecheck  - run mypy\n"
	@printf "  make check      - run lint + typecheck + test\n"
	@printf "  make release-tag VERSION=x.y.z - verify + tag + push release\n"

sync:
	uv sync --extra dev

demo:
	uv run python examples/governed_agent_demo.py

demo-asciinema:
	./scripts/run_asciinema_demo.sh

demo-asciicast-agent:
	./scripts/run_asciicast_agent_story.sh

docs-drift:
	bash scripts/docs_drift_check.sh

openapi-check:
	uv run --extra dev python scripts/validate_openapi.py

test:
	$(PYTEST) -q

lint:
	$(RUFF) check src tests examples
	$(PYLINT) src
	uv run lint-imports

pylint:
	$(PYLINT) src

format:
	$(RUFF) format src tests examples

typecheck:
	$(MYPY) src

examples:
	uv run python scripts/run_examples.py

check: docs-drift openapi-check lint typecheck test examples

release-tag:
	@if [ -z "$(VERSION)" ]; then \
		echo "VERSION is required. Example: make release-tag VERSION=0.9.4"; \
		exit 1; \
	fi
	$(PYTHON) scripts/release_tag.py --version "$(VERSION)"
