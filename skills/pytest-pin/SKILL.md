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

Unless the user has confirmed a contract change (step 5), never edit, skip (`@pytest.mark.skip` / `xfail`), delete, or rename a pinned test, and never edit `.pytest-pin.json`, whatever `pytest-pin check` says. `pytest-pin list` shows which tests are pinned.

1. Run the deterministic check from the repository root:
   ```bash
   pytest-pin check --manifest-ref origin/main
   ```
   (If working locally before a remote exists, run `pytest-pin check`.)

2. **Exit 0: no pinned test was edited.** This does not mean they pass. If a pinned test fails in pytest, fix the production code and leave the test as written. Adding unpinned tests and reformatting are fine.

3. **Exit 1, and the user has not confirmed a contract change:** a pinned test changed, or something in its file that controls whether it runs.
   1. Undo that change first. Keep unrelated edits in the same file.
   2. Rerun the check until it exits 0.
   3. Run pytest. If the pinned test fails, fix the production code.

4. **Exit 2: the check could not run** (for example, `origin/main` is not fetched or has no manifest). Report the error to the user.

5. **If you think the product contract itself changed,** stop and tell the user which pinned test is affected, what behavior changed, and why the contract should be updated. If you are running unattended, stop and leave that explanation in the PR description — do not modify the pinned test or `.pytest-pin.json` without approval. Once the user confirms:
   1. Update the test, run `pytest-pin pin <target>`, and put both changes in the same pull request.
   2. Expect `pytest-pin check --manifest-ref origin/main` to stay red on that pull request. It reads the old manifest until the update is merged, so do not try to turn it green.
   3. Tell the user that a code owner must review and merge it.

6. Report the exact `pytest-pin check` output in your final summary.
