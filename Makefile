PYTHON ?= .venv/bin/python
.DEFAULT_GOAL := check

.PHONY: check install
install:
	test -x .venv/bin/python || python3.14 -m venv .venv
	.venv/bin/python -I -m pip install -e . pytest==9.2.0
	.venv/bin/python -I scripts/install_codex.py

check:
	$(PYTHON) -c 'import sqlite3; print("SQLite", sqlite3.sqlite_version); assert sqlite3.sqlite_version_info >= (3,51,3); sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE probe USING fts5(body)")'
	$(PYTHON) -m pytest -q
	$(PYTHON) -m evals.retrieval --check
