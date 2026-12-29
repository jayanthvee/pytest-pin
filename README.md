<div align="center">

# pytest-pin

### Stop coding agents from editing tests to make CI pass.

Pin the contract tests that matter. CI fails when a PR edits, skips, deletes, or renames a pinned test function — or directly changes a recognized same-file collection control. New unpinned tests and formatting stay green.

[![CI](https://github.com/jayanthvee/pytest-pin/actions/workflows/ci.yml/badge.svg)](https://github.com/jayanthvee/pytest-pin/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pytest-pin)](https://pypi.org/project/pytest-pin/)
[![Python 3.10–3.14](https://img.shields.io/badge/python-3.10%20%E2%80%93%203.14-blue.svg)](https://www.python.org/)
[![Dependencies: 0](https://img.shields.io/badge/dependencies-0%20(stdlib)-brightgreen.svg)](#how-it-works)
[![License: MIT](https://img.shields.io/badge/license-MIT-lightgrey.svg)](LICENSE)

<sub>Built for <b>Claude Code</b> · <b>Cursor</b> · <b>Codex</b> · <b>GitHub Actions</b></sub>

<br>

![pytest-pin catches a weakened pinned test in a real terminal](https://raw.githubusercontent.com/jayanthvee/pytest-pin/main/assets/demo.gif)

<sub>Real terminal recording, cropped and scaled to GIF. <a href="https://raw.githubusercontent.com/jayanthvee/pytest-pin/main/assets/demo-raw.mp4">Raw recording (MP4, 11.5 s)</a>.</sub>

</div>

---

## Fails CI vs. stays green

| Fails CI (`exit 1`) | Stays green (`exit 0`) |
|---|---|
| Weakening an assertion, body, signature, or decorator on a pinned test | Adding new unpinned tests in the same file |
| Adding `@pytest.mark.skip`, `@pytest.mark.xfail`, or `pytestmark` skip | Running `ruff format` / `black` or editing comments |
| Deleting, renaming, or `git mv`-moving a pinned test | Editing unpinned tests in the same file |
| Shadowing or rebinding a pinned name (`if True: def test_x`, `del`, `:=`) | Moving lines up/down or reflowing docstrings |

## Quickstart

```bash
pip install pytest-pin
pytest-pin pin tests/test_billing.py::test_refund_contract --reason "refunds cannot go negative"
pytest-pin check
```

<sub>Parametrized tests: strip the `[case]` suffix pytest prints and pin the base function (`tests/test_x.py::test_fn`). Commit `.pytest-pin.json` to `main`.</sub>

## GitHub Action

Drop `.github/workflows/pytest-pin.yml` in your repo:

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

Runs isolated (`python -I`) with **zero dependencies** and, in the default mode, reads `.pytest-pin.json` from `origin/<base_ref>`. A PR cannot make that check green by editing `.pytest-pin.json` alone. Protect `.pytest-pin.json`, `.github/workflows/`, and `.github/CODEOWNERS` with [`CODEOWNERS`](.github/CODEOWNERS.example) + branch protection.

**Updating a pinned test intentionally:** open one PR with the test edit and `pytest-pin pin <target>`. In the default base-ref mode, `pin-check` stays red by design because it reads the old manifest; it clears on later PRs once the update is on `origin/main`. A code owner reviews the update, and someone permitted to bypass required checks merges it (usually through a ruleset bypass role).

If your rules forbid bypassing required checks, set `manifest-ref: HEAD`. The check then reads the manifest in that PR and can pass before approval, so branch protection and required `CODEOWNERS` review are the actual gate. Do not use that mode without those protections.

<details>
<summary><b>First-time setup checklist</b></summary>

1. Pin your critical tests locally (`pytest-pin pin ...`) and commit `.pytest-pin.json` to `main`.
2. Merge `.github/workflows/pytest-pin.yml` and `.github/CODEOWNERS` to `main`.
3. Enable branch protection requiring `pin-check` and code-owner review.

</details>

## Why not just `CODEOWNERS`?

If critical tests live in their own directory (`tests/contract/`), `CODEOWNERS` alone is simpler and also covers imports and fixtures. `pytest-pin` is for critical tests mixed into normal test files — letting agents add sibling tests and reformat files without blocking on code-owner review.

## Agent Skill

Copy [`skills/pytest-pin/SKILL.md`](skills/pytest-pin/SKILL.md) into your coding agent's skills directory. It runs `pytest-pin check --manifest-ref origin/main` before commits and tells the agent to undo edits to pinned tests and fix the code instead.

## Terminal demo (11.5 seconds)

<details>
<summary><b>Run the reproducible demo locally from this repo</b></summary>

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

## How it works

Uses Python's stdlib `ast` only — never imports or executes your tests. Fingerprints a version-independent canonical AST across **Python 3.10–3.14** (signature, defaults, annotations, decorators, body, nested defs) while ignoring comments, formatting, and line numbers.

<details>
<summary><b>Details: duplicate guards & same-file collection controls</b></summary>

- **Duplicate / rebinding guard (`[duplicate]`):** catches duplicate definitions, conditional rebindings (`if`, loops, `with`, `try`, `match`), shadowing classes, `del`, and walrus (`:=`) rebindings.
- **Same-file collection controls (`[changed]`):** covers enclosing class decorators/bases/`__init__`/`__new__`, module/class `pytestmark`/`__test__`/`pytest_generate_tests`, module `pytest_plugins`/`__getattr__`, import-time `pytest.skip`/`importorskip`/`raise`/`sys.exit`/`exec`/`eval`/`globals`/`locals`/`vars`/`sys.modules`/star imports, and import-time mutations of the pinned test or class.
- Pre-existing controls (e.g. `pytestmark = pytest.mark.asyncio`) keep verifying until changed. Action parses with Python 3.12 by default (`python-version` overrides it).

</details>

## What `pytest-pin` does NOT catch (Non-Goals)

`pytest-pin` is a **cooperative guardrail**, not a zero-trust security boundary:

- **Hardcoded production returns** or **weak new unpinned tests**.
- **Fixtures, helpers, `conftest.py`, plugins, or pytest config** (including same-file autouse fixtures / `setup_*` / `setUp*`).
- **Imports in the test file** — swapping `from billing import calculate_refund` for a stub keeps the hash unchanged.
- **Decorator input variables** — `pytest-pin` does not trace module-level variables like `FLAG` in `@pytest.mark.skipif(FLAG)` or `CASES` in `@pytest.mark.parametrize(...)`, nor base-class bodies.
- **Dynamic dispatch** — `getattr(pytest, "skip")(..., **kwargs)` or computed import-time calls are not traced.
- **Unprotected repos** — without branch protection + `CODEOWNERS`, the check is advisory.

---

**Not [`pytest-pinned`](https://pypi.org/project/pytest-pinned/):** `pytest-pinned` snapshots runtime outputs; `pytest-pin` fingerprints test function ASTs without running them.

**Roadmap:** **v0.1** (now) pin selected `pytest` functions · **v0.2** optional helper/fixture dependency tracking.

**Contributing & Security:** Open an issue or PR ([`SECURITY.md`](SECURITY.md) for bypass reports). Run `ruff check src tests && pytest -v`. [MIT](LICENSE).
