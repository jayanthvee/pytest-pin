# pytest-pin

Pin selected `pytest` functions by normalized Python AST hash and fail CI when a pinned test is edited, skipped, deleted, or renamed without a reviewed manifest update.

Built for Python repositories using coding agents (Claude Code, Cursor, Codex). Pin the few tests that matter most, and a PR that edits one of them fails CI instead of relying on a reviewer to spot it in a large diff.

## 15-second demo

Run from a fresh checkout of this repository after `pip install -e . pytest`:

```bash
cd examples/demo

# 1. Pin one critical contract test (not your whole tests/ directory)
pytest-pin pin tests/test_billing.py::test_refund_contract --reason "refunds cannot go negative"
# updated: tests/test_billing.py::test_refund_contract (sha256:2fb9501353ba...)
# wrote .pytest-pin.json (1 pin)

# 2. Simulate an agent that charges the fee twice, then edits the test to match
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

# 3. pytest is green, but the pin check is not
pytest-pin check
# pytest-pin: FAIL (1 of 1 pinned test failed against .pytest-pin.json)
#   - [changed] tests/test_billing.py::test_refund_contract: pinned test AST changed (expected sha256:2fb9501353ba..., got sha256:fe0f33c5c729...)
#       protects: refunds cannot go negative
#
# Undo the change to the pinned test, then fix the implementation if the test fails.
# If the contract really changed, update .pytest-pin.json in a PR that a code owner reviews.

# 4. Revert both edits (and feel free to add new unpinned tests or run `ruff format`)
git checkout -- tests/test_billing.py billing.py
pytest-pin check
# pytest-pin: OK (1 pinned test verified against .pytest-pin.json)
```

## Why not just `CODEOWNERS` on `tests/contract/`?

If your critical tests can live in their own directory, do that: it is simpler, and it also covers their imports and same-file fixtures. `pytest-pin` is for critical tests that share files with ordinary ones: it pins individual functions, so adding sibling tests or reformatting the file needs no code-owner review.

## Quickstart

```bash
pip install pytest-pin
```

Pin critical regression/contract tests and commit `.pytest-pin.json` to `main`:

```bash
pytest-pin pin tests/test_billing.py::test_refund_contract
pytest-pin pin tests/test_auth.py::TestTenantIsolation::test_cross_tenant_denied
pytest-pin list
```

For parametrized tests reported by pytest as `tests/test_x.py::test_fn[case1]`, strip the `[case1]` suffix and pin the base function (`tests/test_x.py::test_fn`).

Check locally:

```bash
pytest-pin check
pytest-pin check --manifest-ref origin/main  # once .pytest-pin.json is on origin/main
```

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

**Important:** Protect `.pytest-pin.json`, `.github/workflows/`, and `.github/CODEOWNERS` with `CODEOWNERS` and branch protection rulesets (see `.github/CODEOWNERS.example`). Because CI reads `.pytest-pin.json` from `origin/<base_ref>`, a PR editing `.pytest-pin.json` cannot waive itself. If a tag or branch impersonates that ref (for example a tag named `origin/main`), or the event has no base branch, the check fails instead of falling back to the PR's own manifest.

The Action has no dependencies and no `pip install` step.

### Initial adoption (first-time setup)

1. Pin your first critical tests locally (`pytest-pin pin ...`) and commit `.pytest-pin.json` to `main`.
2. Merge `.github/workflows/pytest-pin.yml` and `.github/CODEOWNERS` to `main` and enable branch protection requiring the `pin-check` check and code-owner review.
3. Future pull requests will automatically verify against `origin/main:.pytest-pin.json` (merging the manifest to `main` first avoids a bootstrap failure on the initial PR).

## How legitimate pin updates work

1. Open one PR with the test change and the updated `.pytest-pin.json` (`pytest-pin pin <target>`).
2. `pin-check` is **red on that PR by design**: it reads the manifest from the base branch, so no PR can approve its own pin change.
3. A code owner reviews the PR, and someone on your ruleset's bypass list merges it past the red check. Later PRs verify against the new baseline.

If you would rather have a check that can go green, set `manifest-ref: HEAD` in the workflow. The check then reads the PR's own manifest, so required code-owner review of `.pytest-pin.json` is the only thing stopping a PR from approving its own pin change.

## Bundled Agent Skill

Drop `skills/pytest-pin/SKILL.md` into your coding agent's skills directory. It runs `pytest-pin check --manifest-ref origin/main` whenever tests fail or change, instructing the agent to fix the implementation or prepare a maintainer-reviewed baseline proposal instead of weakening the test.

## How AST fingerprinting works

`pytest-pin` parses Python source using only the standard library `ast` module — it never imports or executes your test files. It hashes the normalized AST of the full function (signature, defaults, annotations, decorators including `@pytest.mark.skip` / `xfail` / `parametrize`, body, and nested definitions) while ignoring comments, blank lines, code formatting, and line numbers. Whitespace inside docstrings is ignored too, because formatters rewrite it; every other string counts exactly. The serialization is version-independent, so a pin created on Python 3.14 verifies on 3.10 CI and vice versa, as long as the older Python can parse the file. Tested on Python 3.10–3.14.

If a pinned name is defined or rebound more than once in the same module or class — including conditional definitions/assignments inside `if`, loops, `with`, `try`, or `match`, a shadowing `class`, a deletion, or a walrus (`:=`) rebinding — `check` fails with `[duplicate]` and `pin` refuses, instead of silently hashing whichever definition Python keeps. A pin also covers direct, statically recognizable collection controls in the same file:

- decorators, base classes, and keywords of every enclosing class (nested classes included), and an `__init__`/`__new__` that would stop pytest collecting it;
- module/class `pytestmark`, `__test__`, and `pytest_generate_tests`, plus module `pytest_plugins` and `__getattr__`;
- import-time `pytest.skip(...)`, `pytest.importorskip(...)`, `raise`, `sys.exit()`, `exec()`/`eval()`, `globals()`/`locals()`/`vars()`, `sys.modules` lookups of a computed name, and star imports;
- import-time use of the pinned function or its class, such as `pytest.mark.skip(test_x)` or `test_x.__test__ = False`.

Adding, changing, or removing one of these fails `check` with `[changed]`. One that was already there when you pinned the test, such as `pytestmark = pytest.mark.asyncio`, keeps verifying.

The Action parses your tests with Python 3.12 by default. If they use newer syntax, set its `python-version` input.

## What `pytest-pin` does NOT catch (Non-Goals)

`pytest-pin` is a cooperative policy guardrail, not a zero-trust security boundary:
- Cannot detect hardcoded expected outputs in production code.
- Cannot detect weak or vacuous *new* unpinned tests.
- Cannot protect behavior altered through shared fixtures, helpers, `conftest.py`, pytest plugins, or pytest configuration. That includes autouse fixtures, `setup_*` functions, and unittest `setUp`/`setUpClass`/`setUpModule` in the same file, and code run by an imported module or a helper function.
- Imports in the test file are not traced: changing `from billing import calculate_refund` to import a stub, or replacing it with a local function, can make a pinned test pass against fake code without changing its hash.
- Module-level variables referenced by an existing `@pytest.mark.skipif(FLAG)` decorator are not traced in v0.1: changing `FLAG` can skip a pinned test without changing the function's hash. The same goes for any other module-level name a pinned test uses, such as `CASES` in `@pytest.mark.parametrize("x", CASES)`, and for the contents of base classes.
- Dynamic dispatch such as `getattr(pytest, "skip")(..., **kwargs)`, computed keyword arguments, or code executed indirectly at import time is not traced.
- Cannot prove the original pinned test was correct.
- Does not protect repositories without branch protection and `CODEOWNERS` on `.pytest-pin.json`, `.github/workflows/`, and `.github/CODEOWNERS`.

## Relationship to `pytest-pinned`

[`pytest-pinned`](https://pypi.org/project/pytest-pinned/) is a snapshot/characterization tool that pins expected *runtime output values*. `pytest-pin` does not run tests or store outputs — it fingerprints the *test function code itself*, so CI fails when that code changes.

## Roadmap

- **v0.1:** Pin selected `pytest` functions (CLI + trusted-base GitHub Action + thin `SKILL.md`).
- **v0.2:** Optional dependency tracking for shared helpers/fixtures affecting pinned tests.

## Contributing and feedback

Bug reports, bypass cases within scope (see [SECURITY.md](SECURITY.md)), and real-world adoption feedback are welcome via [GitHub Issues](https://github.com/jayanthvee/pytest-pin/issues). Run `ruff check src tests && pytest -v` locally before opening a pull request.

## License

MIT
