# Agent guidance

Pushes from clud sessions are gated by `pr_checks` (talos-hq/clud#2720): run `clud pr-check` (or `python3 scripts/lint.py`) before pushing; it runs `soldr lint python --check` with client-side `zccache fp` caching, matching CI without running the test suite.
