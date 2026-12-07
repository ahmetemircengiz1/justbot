PY ?= python

.PHONY: hooks lint test-scripts verify security-surface

hooks:
	$(PY) scripts/install_hooks.py

lint:
	$(PY) scripts/check_rules.py --all

test-scripts:
	$(PY) -m pytest -q scripts/tests

verify:
	$(PY) scripts/verify_local.py

security-surface:
	$(PY) scripts/security_surface.py --diff
