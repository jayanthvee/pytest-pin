# pytest-pin

Pin selected `pytest` functions by normalized Python AST hash and fail CI when a pinned test is edited, skipped, deleted, or renamed without a reviewed manifest update.

Built for Python repositories using coding agents (Claude Code, Cursor, Codex) where you want to merge agent PRs faster without hand-auditing every line of `tests/` to make sure an agent didn't weaken a failing test.

## 15-second demo

![pytest-pin demo: pin a contract test, catch an agent weakening it, revert and add an unpinned test](https://raw.githubusercontent.com/jayanthvee/pytest-pin/main/assets/demo.gif)

Run from a fresh checkout of this repository after `pip install -e .`:

```bash
cd examples/demo

# 1. Pin one critical contract test (not your whole tests/ directory)
pytest-pin pin tests/test_billing.py::test_refund_contract --reason "refunds cannot go negative"
# updated: tests/test_billing.py::test_refund_contract (sha256:2fb9501353ba...)
# wrote .pytest-pin.json (1 pin)

# 2. Simulate an agent weakening the assertion
python - <<'PY'
from pathlib import Path

path = Path("tests/test_billing.py")
path.write_text(path.read_text(encoding="utf-8").replace("90.00", "0.00"), encoding="utf-8")
PY

# 3. Check against the local manifest that step 1 wrote
pytest-pin check
# pytest-pin: FAIL (1 of 1 pinned test failed against .pytest-pin.json)
#   - [changed] tests/test_billing.py::test_refund_contract: pinned test AST changed (expected sha256:2fb9501353ba..., got sha256:df37e8e1bc9a...)
#       protects: refunds cannot go negative
#
# Fix the implementation so the pinned test passes, or open a CODEOWNERS-reviewed PR updating .pytest-pin.json.

# 4. Revert the test edit (and feel free to add new unpinned tests or reformat with ruff)
git checkout -- tests/test_billing.py
pytest-pin check
# pytest-pin: OK (1 pinned test verified against .pytest-pin.json)
```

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
      - uses: jayanthvee/pytest-pin@v0.1.0 # pin full commit SHA in production
        with:
          manifest-ref: origin/${{ github.base_ref }}
```

**Important:** Protect `.pytest-pin.json` and `.github/workflows/pytest-pin.yml` with `CODEOWNERS` and branch protection rulesets (see `.github/CODEOWNERS.example`). Because CI reads `.pytest-pin.json` from `origin/<base_ref>`, a PR editing `.pytest-pin.json` cannot waive itself. If a tag or branch impersonates that ref (for example a tag named `origin/main`), or the event has no base branch, the check fails instead of falling back to the PR's own manifest.

**Cold runner speed:** Zero dependencies and no `pip install` step — on a cold `ubuntu-latest` GitHub-hosted runner, the full `pin-check` job completes in **~5–8s** (0–2s for the `pytest-pin` action step itself).

### Initial adoption (first-time setup)

1. Pin your first critical tests locally (`pytest-pin pin ...`) and commit `.pytest-pin.json` to `main`.
2. Merge `.github/workflows/pytest-pin.yml` and `.github/CODEOWNERS` to `main` and enable branch protection requiring the `pin-check` check and code-owner review.
3. Future pull requests will automatically verify against `origin/main:.pytest-pin.json` (merging the manifest to `main` first avoids a bootstrap failure on the initial PR).

## How legitimate pin updates work

1. Open a PR updating the test and `.pytest-pin.json` (`pytest-pin pin <target>`).
2. A code owner reviews and merges the manifest update to `main`.
3. Future PRs are verified against the updated baseline.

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
- Module-level variables referenced by an existing `@pytest.mark.skipif(FLAG)` decorator are not traced in v0.1: changing `FLAG` can skip a pinned test without changing the function's hash. The same goes for any other module-level name a pinned test uses, such as `CASES` in `@pytest.mark.parametrize("x", CASES)`, and for the contents of base classes.
- Dynamic dispatch such as `getattr(pytest, "skip")(..., **kwargs)`, computed keyword arguments, or code executed indirectly at import time is not traced.
- Cannot prove the original pinned test was correct.
- Does not protect repositories without branch protection and `CODEOWNERS` on `.pytest-pin.json` and `.github/workflows/`.

## Relationship to `pytest-pinned`

[`pytest-pinned`](https://pypi.org/project/pytest-pinned/) is a snapshot/characterization tool that pins expected *runtime output values*. `pytest-pin` does not run tests or store outputs — it fingerprints the *test function code itself* so pinned tests cannot silently change.

## Roadmap

- **v0.1:** Pin selected `pytest` functions (CLI + trusted-base GitHub Action + thin `SKILL.md`).
- **v0.2:** Optional dependency tracking for shared helpers/fixtures affecting pinned tests.
- **v0.3:** Additional language adapters (Jest/Vitest, Go, Rust) behind a shared manifest interface.
- **v0.4:** Optional policy rule packs (e.g., Alembic/Postgres migration guards).
- **v0.5:** Optional best-effort cross-model diff audit companion.

## Contributing and feedback

Bug reports, bypass cases within scope (see [SECURITY.md](SECURITY.md)), and real-world adoption feedback are welcome via [GitHub Issues](https://github.com/jayanthvee/pytest-pin/issues). Run `ruff check src tests && pytest -v` locally before opening a pull request.

## License

MIT
