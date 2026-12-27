.PHONY: test check clean

test:
	./run_tests.sh

check:
	python3 scripts/check_clean.py

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf var
