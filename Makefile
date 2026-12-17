# Uses .venv/bin/python when it exists, otherwise python3. Override: make check PYTHON=python
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.PHONY: lint format test sync-bible check-bible check

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .

format:
	$(PYTHON) -m ruff check --fix .
	$(PYTHON) -m ruff format .

test:
	$(PYTHON) -m pytest

sync-bible:
	$(PYTHON) scripts/sync_bible.py

check-bible:
	$(PYTHON) scripts/sync_bible.py --check

check: lint test check-bible
