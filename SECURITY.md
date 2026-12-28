# Security & Guardrail Scope

`pytest-pin` is a **cooperative policy guardrail**, not an adversarial security boundary.

## What counts as a bug / bypass report

Please open a GitHub issue (or private security advisory for CI workflow injection issues) if you find:
- A direct edit, decorator addition (e.g., `@pytest.mark.skip` / `xfail`), deletion, or rename (`git mv`) of a pinned pytest function that exits `0` under `pytest-pin check --manifest-ref origin/main`.
- Command injection, path traversal, or untrusted code execution in the CLI or GitHub Action (the checker must parse via `ast` only and never import or execute test files).
- A malformed `.pytest-pin.json` manifest or Python `SyntaxError` that passes silently instead of exiting nonzero.

## Explicitly out of scope (known non-goals for v0.1)

These are documented limitations of function-level AST pinning, not security vulnerabilities in `pytest-pin`:
- Hardcoding expected outputs in production code to satisfy a pinned test.
- Writing weak or vacuous *new* unpinned tests.
- Altering behavior via shared fixtures (including autouse fixtures, `setup_*` functions, and unittest `setUp`/`setUpClass`/`setUpModule` in the same file), helpers, base-class contents, `conftest.py`, pytest plugins, or `pyproject.toml` / `pytest.ini`.
- Changing imports in the test file, such as importing a stub instead of the real function or replacing the import with a local one.
- Changing module-level variables referenced by a pinned test, such as an existing `@pytest.mark.skipif(FLAG)` or `parametrize("x", CASES)` decorator (not traced in v0.1).
- Dynamic dispatch such as `getattr(pytest, "skip")(..., **kwargs)`, computed keyword arguments, or code executed indirectly at import time.
- Repositories that do not protect `.pytest-pin.json`, `.github/workflows/`, `.github/CODEOWNERS`, or required status checks via `CODEOWNERS` and branch protection rulesets.
