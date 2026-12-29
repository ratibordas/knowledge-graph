PYTHON ?= .venv/bin/python
.DEFAULT_GOAL := check

.PHONY: check install release-check runtime
install:
	test -x .venv/bin/python || python3.14 -m venv .venv
	$(MAKE) runtime
	.venv/bin/python -I -m pip install -e . pytest==9.2.0
	.venv/bin/python -I scripts/install_codex.py

runtime:
	$(PYTHON) -I -c 'import sys, sqlite3; print("Python", sys.version.split()[0], "SQLite", sqlite3.sqlite_version); assert sys.version_info >= (3,14); assert sqlite3.sqlite_version_info >= (3,51,3); sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE probe USING fts5(body)")'

check: runtime
	$(PYTHON) -m pytest -q
	$(PYTHON) -m evals.retrieval --check

release-check: runtime
	$(PYTHON) -I scripts/release_check.py
