PYTHON ?= .venv/bin/python

.PHONY: check
check:
	$(PYTHON) -c 'import sqlite3; print("SQLite", sqlite3.sqlite_version); assert sqlite3.sqlite_version_info >= (3,51,3); sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE probe USING fts5(body)")'
	$(PYTHON) -m pytest -q
	$(PYTHON) -m evals.retrieval --check
