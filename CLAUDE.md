# Agent guidance

Pushes from clud sessions are gated by `pr_checks` (talos-hq/clud#2720): run `clud pr-check` (or `python3 scripts/lint.py`) before pushing; it runs `soldr lint python --check` with content-based Ruff reuse and mandatory locked Pyrighter, matching CI without running the test suite.
