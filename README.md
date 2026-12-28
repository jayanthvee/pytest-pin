<div align="center">

# pytest-pin

**Pin selected `pytest` functions by normalized AST hash — fail CI when a coding agent weakens, skips, deletes, or renames them.**

[![CI](https://github.com/jayanthvee/pytest-pin/actions/workflows/ci.yml/badge.svg)](https://github.com/jayanthvee/pytest-pin/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pytest-pin.svg)](https://pypi.org/project/pytest-pin/)
[![Python 3.10–3.14](https://img.shields.io/badge/python-3.10%20%E2%80%93%203.14-blue.svg)](https://www.python.org/)
[![Dependencies: 0](https://img.shields.io/badge/dependencies-0%20(stdlib)-brightgreen.svg)](#how-ast-fingerprinting-works)
[![License: MIT](https://img.shields.io/badge/license-MIT-lightgrey.svg)](LICENSE)

<sub>Works with <b>Claude Code</b> · <b>Cursor</b> · <b>Codex</b> · <b>GitHub Actions</b></sub>

<br>

![pytest-pin verbatim demo](https://raw.githubusercontent.com/jayanthvee/pytest-pin/main/assets/demo.gif)

</div>

---

## Install in 10 seconds

```bash
pip install pytest-pin

# Pin the specific contract tests that matter (not all of tests/)
pytest-pin pin tests/test_billing.py::test_refund_contract --reason "refunds cannot go negative"
pytest-pin pin tests/test_auth.py::TestTenantIsolation::test_cross_tenant_denied

# Verify locally or against origin/main
pytest-pin check
pytest-pin check --manifest-ref origin/main
```

> **Parametrized tests:** strip the `[case]` suffix pytest prints and pin the base function (`tests/test_x.py::test_fn`).

## What it catches vs. what stays green

| Fails CI (`exit 1`) | Stays green (`exit 0`) |
|---|---|
| Editing an assertion, body, signature, or decorator on a pinned test | Adding new unpinned tests in the same file |
| Adding `@pytest.mark.skip`, `@pytest.mark.xfail`, or `pytestmark` skip | Running `ruff format` / `black` or editing comments |
| Deleting, renaming, or `git mv`-moving a pinned test | Editing unpinned tests in the same file |
| Shadowing or rebinding a pinned name (`if True: def test_x`, `del`, `:=`) | Reflowing docstrings or moving lines up/down |
| Editing `.pytest-pin.json` inside a PR (ignored under `--manifest-ref origin/main`) | Updating `.pytest-pin.json` via a `CODEOWNERS`-reviewed PR |

## GitHub Action

Add `.github/workflows/pytest-pin.yml`:

```yaml
name: pytest-pin
on: [pull_request]
permissions:
  contents: read

jobs:
  pin-check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: jayanthvee/pytest-pin@v0.1.1 # pin a full commit SHA in production
        with:
          manifest-ref: origin/${{ github.base_ref }}
```

- **Zero dependencies:** runs isolated (`python -I`) directly from the pinned Action — no `pip install`.
- **Trusted base manifest:** reads `.pytest-pin.json` from `origin/<base_ref>`, so a PR cannot waive itself. Protect `.pytest-pin.json`, `.github/workflows/`, and `.github/CODEOWNERS` with [`CODEOWNERS`](.github/CODEOWNERS.example) + branch protection.

### Updating a pinned test intentionally

1. Open one PR with the test change and updated `.pytest-pin.json` (`pytest-pin pin <target>`).
2. `pin-check` stays **red by design** (it reads `origin/main`, so no PR can approve its own pin change).
3. A code owner reviews and merges via ruleset bypass. *(Or set `manifest-ref: HEAD` to turn green on PRs and rely solely on required `CODEOWNERS` review.)*

<details>
<summary><b>First-time setup checklist</b></summary>

1. Pin your first critical tests locally (`pytest-pin pin ...`) and commit `.pytest-pin.json` to `main`.
2. Merge `.github/workflows/pytest-pin.yml` and `.github/CODEOWNERS` to `main`.
3. Enable branch protection requiring `pin-check` and code-owner review.

</details>

## Why not just `CODEOWNERS` on `tests/contract/`?

If your critical tests can live in their own directory, do that — it is simpler and also protects imports and same-file fixtures. `pytest-pin` is for critical tests that share files with ordinary ones, so adding sibling tests or reformatting needs no code-owner review.

## 15-second demo

<details>
<summary><b>Reproduce the demo locally from a fresh checkout</b></summary>

```bash
pip install -e . pytest
cd examples/demo

# 1. Pin one critical contract test
pytest-pin pin tests/test_billing.py::test_refund_contract --reason "refunds cannot go negative"

# 2. Simulate an agent charging the fee twice, then weakening the test to match
python - <<'PY'
from pathlib import Path

def edit(name, old, new):
    path = Path(name)
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")

edit("billing.py", "paid - fee)", "paid - fee - fee)")
edit("tests/test_billing.py", "90.00", "80.00")
PY
python -m pytest -q
# 2 passed in 0.01s

# 3. pytest is green, but the pin check catches the changed test
pytest-pin check
# pytest-pin: FAIL (1 of 1 pinned test failed against .pytest-pin.json)
#   - [changed] tests/test_billing.py::test_refund_contract: pinned test AST changed (expected sha256:2fb9501353ba..., got sha256:fe0f33c5c729...)
#       protects: refunds cannot go negative
#
# Undo the change to the pinned test, then fix the implementation if the test fails.
# If the contract really changed, update .pytest-pin.json in a PR that a code owner reviews.

# 4. Revert both edits (adding new unpinned tests or running `ruff format` stays green)
git checkout -- tests/test_billing.py billing.py
pytest-pin check
# pytest-pin: OK (1 pinned test verified against .pytest-pin.json)
```

</details>

## Bundled Agent Skill

Drop [`skills/pytest-pin/SKILL.md`](skills/pytest-pin/SKILL.md) into your coding agent's skills directory. It runs `pytest-pin check --manifest-ref origin/main` whenever tests fail or change, telling the agent to revert edits to pinned tests and fix the implementation instead.

## How AST fingerprinting works

Stdlib `ast` only — never imports or executes your tests. Hashes a version-independent canonical AST (tested across **Python 3.10–3.14**) covering signature, defaults, annotations, decorators, body, and nested definitions while ignoring comments, formatting, and line numbers.

<details>
<summary><b>Details: duplicate guards & same-file collection controls</b></summary>

- **Duplicate / rebinding guard (`[duplicate]`):** catches duplicate definitions, conditional rebindings (`if`, loops, `with`, `try`, `match`), shadowing classes, `del`, and walrus (`:=`) rebindings.
- **Same-file collection controls (`[changed]`):** covers enclosing class decorators/bases/`__init__`/`__new__`, module/class `pytestmark`/`__test__`/`pytest_generate_tests`, module `pytest_plugins`/`__getattr__`, import-time `pytest.skip`/`importorskip`/`raise`/`sys.exit`/`exec`/`eval`/`globals`/`locals`/`vars`/`sys.modules`/star imports, and import-time mutations of the pinned test or class.
- Pre-existing controls (e.g. `pytestmark = pytest.mark.asyncio`) continue to verify until changed. Action defaults to Python 3.12 (`python-version` input overrides it).

</details>

## What `pytest-pin` does NOT catch (Non-Goals)

`pytest-pin` is a **cooperative policy guardrail**, not a zero-trust security boundary:

- **Hardcoded production returns** or **weak new unpinned tests**.
- **Fixtures, helpers, `conftest.py`, plugins, or pytest config** (including same-file autouse fixtures / `setup_*` / `setUp*`).
- **Imports in the test file** — swapping `from billing import calculate_refund` for a stub keeps the hash unchanged.
- **Decorator input variables** — `pytest-pin` does not trace module-level variables like `FLAG` in `@pytest.mark.skipif(FLAG)` or `CASES` in `@pytest.mark.parametrize(...)`, nor base-class bodies.
- **Dynamic dispatch** — `getattr(pytest, "skip")(..., **kwargs)` or computed import-time calls are not traced.
- **Unprotected repos** — without branch protection + `CODEOWNERS`, the check is advisory.

---

**Not [`pytest-pinned`](https://pypi.org/project/pytest-pinned/):** `pytest-pinned` snapshots runtime output values; `pytest-pin` fingerprints the test function AST without running it.

**Roadmap:** **v0.1** (now) pins selected `pytest` functions · **v0.2** optional dependency tracking for shared helpers/fixtures.

**Contributing & Security:** Open an issue or PR ([`SECURITY.md`](SECURITY.md) for in-scope bypass reports). Run `ruff check src tests && pytest -v`. Licensed under [MIT](LICENSE).
