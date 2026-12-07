PY ?= python

.PHONY: hooks lint test-scripts verify security-surface

hooks:
	$(PY) -m pre_commit install --hook-type pre-commit --hook-type pre-push

lint:
	$(PY) scripts/check_rules.py --all

test-scripts:
	$(PY) -m pytest -q scripts/tests

verify:
	$(PY) scripts/verify_local.py

security-surface:
	$(PY) scripts/security_surface.py --diff
