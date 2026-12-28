<div align="center">

# pytest-pin

**Pin selected `pytest` functions by normalized Python AST hash — fail CI when a coding agent weakens, skips, deletes, or renames them.**

[![CI](https://github.com/jayanthvee/pytest-pin/actions/workflows/ci.yml/badge.svg)](https://github.com/jayanthvee/pytest-pin/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/pytest-pin.svg)](https://pypi.org/project/pytest-pin/)
[![Python 3.10–3.14](https://img.shields.io/badge/python-3.10%20%E2%80%93%203.14-blue.svg)](https://www.python.org/)
[![Dependencies: 0](https://img.shields.io/badge/dependencies-0%20(stdlib)-brightgreen.svg)](#how-ast-fingerprinting-works)
[![License: MIT](https://img.shields.io/badge/license-MIT-lightgrey.svg)](LICENSE)

<br>

![pytest-pin verbatim demo](https://raw.githubusercontent.com/jayanthvee/pytest-pin/main/assets/demo.gif)

</div>

Built for Python repositories using coding agents (Claude Code, Cursor, Codex). Pin the few contract or regression tests that matter most: any PR that edits, skips, deletes, or renames a pinned test fails CI against `origin/main`, while adding new sibling tests or reformatting the file stays green.

---

## At a glance

| Fails CI (`exit 1`) | Stays green (`exit 0`) |
|---|---|
| Editing an assertion, body, signature, or decorator on a pinned test | Adding new unpinned tests in the same file |
| Adding `@pytest.mark.skip`, `@pytest.mark.xfail`, or `pytestmark` skip | Reformatting with `ruff format` / `black` or editing comments |
| Deleting, renaming, or `git mv`-moving a pinned test file | Editing unpinned tests in the same file |
| Shadowing or rebinding a pinned name (`if True: def test_x`, `del`, `:=`) | Reflowing docstring whitespace or moving lines up/down |
| Tampering with `.pytest-pin.json` inside the PR (ignored under `--manifest-ref origin/main`) | Updating `.pytest-pin.json` in a `CODEOWNERS`-reviewed PR |

---

## Quickstart

```bash
pip install pytest-pin
```

Pin critical tests and commit `.pytest-pin.json` to `main`:

```bash
pytest-pin pin tests/test_billing.py::test_refund_contract --reason "refunds cannot go negative"
pytest-pin pin tests/test_auth.py::TestTenantIsolation::test_cross_tenant_denied
pytest-pin list
```

> **Parametrized tests:** pytest reports cases as `tests/test_x.py::test_fn[case1]`. Strip the `[case1]` suffix and pin the base function (`tests/test_x.py::test_fn`).

Verify locally:

```bash
pytest-pin check
pytest-pin check --manifest-ref origin/main  # once .pytest-pin.json is on origin/main
```

<details>
<summary><b>Try the full reproducible demo from this repo</b></summary>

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

---

## Why not just `CODEOWNERS` on `tests/contract/`?

If your critical tests can live in their own directory, do that: it is simpler, and it also covers their imports and same-file fixtures. `pytest-pin` is for critical tests that share files with ordinary ones — it pins individual functions so adding sibling tests or reformatting the file needs no code-owner review.

---

## GitHub Action (trusted base manifest)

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
      - uses: jayanthvee/pytest-pin@v0.1.1 # pin full commit SHA in production
        with:
          manifest-ref: origin/${{ github.base_ref }}
```

- **Zero dependencies, no `pip install` step:** runs isolated (`python -I`) directly from the pinned Action checkout.
- **Protect the trust boundary:** Protect `.pytest-pin.json`, `.github/workflows/`, and `.github/CODEOWNERS` with `CODEOWNERS` and branch protection rulesets (see [`.github/CODEOWNERS.example`](.github/CODEOWNERS.example)). Because CI reads `.pytest-pin.json` from `origin/<base_ref>`, a PR editing `.pytest-pin.json` cannot waive itself. Ambiguous refs (such as a tag impersonating `origin/main`) fail closed.

### Initial adoption (first-time setup)

1. Pin your first critical tests locally (`pytest-pin pin ...`) and commit `.pytest-pin.json` to `main`.
2. Merge `.github/workflows/pytest-pin.yml` and `.github/CODEOWNERS` to `main`, then enable branch protection requiring `pin-check` and code-owner review.
3. Future PRs automatically verify against `origin/main:.pytest-pin.json`.

### How legitimate pin updates work

1. Open one PR with the test change and the updated `.pytest-pin.json` (`pytest-pin pin <target>`).
2. `pin-check` is **red on that PR by design**: it reads the manifest from `origin/main`, so no PR can approve its own pin change.
3. A code owner reviews the PR, and someone on your ruleset's bypass list merges it past the red check. Later PRs verify against the new baseline.

*(Alternatively, setting `manifest-ref: HEAD` lets the check turn green when `.pytest-pin.json` is updated in the PR, relying solely on required `CODEOWNERS` review of `.pytest-pin.json`.)*

---

## Bundled Agent Skill

Drop [`skills/pytest-pin/SKILL.md`](skills/pytest-pin/SKILL.md) into your coding agent's skills directory. It runs `pytest-pin check --manifest-ref origin/main` whenever tests fail or change, instructing the agent to undo edits to pinned tests and fix the implementation instead.

---

## How AST fingerprinting works

`pytest-pin` parses Python source using only the standard library `ast` module — it never imports or executes your test files. It hashes a version-independent canonical representation of the full function (signature, defaults, annotations, decorators, body, nested definitions) while ignoring comments, blank lines, code formatting, docstring whitespace, and line numbers. Tested across all **Python 3.10–3.14** combinations.

<details>
<summary><b>Details: duplicate guards and same-file collection controls covered by a pin</b></summary>

If a pinned name is defined or rebound more than once in the same module or class — including conditional definitions/assignments inside `if`, loops, `with`, `try`, or `match`, a shadowing `class`, a deletion (`del`), or a walrus (`:=`) rebinding — `check` fails with `[duplicate]` and `pin` refuses. A pin also covers direct, statically recognizable collection controls in the same file:

- Decorators, base classes, and keywords of every enclosing class (nested classes included), plus an `__init__`/`__new__` that would stop pytest collecting it.
- Module/class `pytestmark`, `__test__`, and `pytest_generate_tests`, plus module `pytest_plugins` and `__getattr__`.
- Import-time `pytest.skip(...)`, `pytest.importorskip(...)`, `raise`, `sys.exit()`, `exec()`/`eval()`, `globals()`/`locals()`/`vars()`, `sys.modules` lookups of a computed name, and star imports.
- Import-time use of the pinned function or its class, such as `pytest.mark.skip(test_x)` or `test_x.__test__ = False`.

Adding, changing, or removing one of these fails `check` with `[changed]`. One that was already present when you pinned the test (such as `pytestmark = pytest.mark.asyncio`) continues to verify. The Action parses tests with Python 3.12 by default; set `python-version` if your tests use newer syntax.

</details>

---

## What `pytest-pin` does NOT catch (Non-Goals)

`pytest-pin` is a **cooperative policy guardrail**, not a zero-trust security boundary:

- **Hardcoded production returns** or **weak/vacuous new unpinned tests**.
- **Shared fixtures, helpers, `conftest.py`, plugins, or pytest config** — including autouse fixtures, `setup_*` functions, unittest `setUp*` methods in the same file, or imported helper code.
- **Imports in the test file** — changing `from billing import calculate_refund` to import a stub (or defining a local stub) can make a pinned test pass against fake code without changing its hash.
- **Module-level variables referenced by existing decorators** — e.g. changing `FLAG` used by `@pytest.mark.skipif(FLAG)` or `CASES` in `@pytest.mark.parametrize("x", CASES)`, or changing base-class bodies.
- **Dynamic dispatch** — `getattr(pytest, "skip")(..., **kwargs)`, computed keyword arguments, or code executed indirectly at import time.
- **Unprotected repositories** — without branch protection and `CODEOWNERS` on `.pytest-pin.json`, `.github/workflows/`, and `.github/CODEOWNERS`, the guard is advisory.

---

## Relationship to `pytest-pinned`

[`pytest-pinned`](https://pypi.org/project/pytest-pinned/) is a snapshot/characterization tool that pins expected *runtime output values*. `pytest-pin` never executes your tests — it fingerprints the *test function code itself*, so CI fails when that code changes.

## Roadmap

- **v0.1:** Pin selected `pytest` functions (stdlib CLI + trusted-base GitHub Action + thin `SKILL.md`).
- **v0.2:** Optional dependency tracking for shared helpers/fixtures affecting pinned tests.

## Contributing & Security

Bug reports, in-scope bypass reports (see [SECURITY.md](SECURITY.md)), and adoption feedback are welcome via [GitHub Issues](https://github.com/jayanthvee/pytest-pin/issues). Run `ruff check src tests && pytest -v` locally before opening a pull request.

## License

MIT
