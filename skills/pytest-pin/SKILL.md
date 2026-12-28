---
name: pytest-pin
description: Run before committing or whenever a pytest test fails. Enforces pinned regression tests via pytest-pin check so coding agents fix the implementation instead of weakening, skipping, deleting, or renaming pinned tests.
---

# pytest-pin Agent Workflow

Use this skill whenever:
- A test fails while you are implementing a change.
- You are about to edit, skip, rename, or delete any file under `tests/`.
- You are preparing to commit or open a pull request.

## Procedure

1. Run the deterministic check from the repository root:
   ```bash
   pytest-pin check --manifest-ref origin/main
   ```
   (If working locally before a remote exists, run `pytest-pin check`.)

2. **If `pytest-pin check` exits 0:**
   - Pinned contract tests are untouched. Proceed normally (adding new unpinned tests and formatting changes are allowed).

3. **If `pytest-pin check` exits nonzero:**
   - **Do NOT** edit, skip (`@pytest.mark.skip` / `xfail`), delete, or rename the pinned test to make pytest green.
   - **Do NOT** edit `.pytest-pin.json` to silence a failure unless the user explicitly requested a contract change.
   - First, fix the production implementation so the pinned test passes as written.
   - If the product contract genuinely changed and the pinned test is now outdated:
     1. Stop and explain to the user *which* pinned test failed, *what* behavior changed, and *why* the contract should be updated.
     2. Prepare a separate, reviewable manifest update (`pytest-pin pin <target>`) for a `CODEOWNERS` maintainer to review and merge on `main`.

4. Report the exact `pytest-pin check` output in your final summary.
