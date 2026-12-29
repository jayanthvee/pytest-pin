# Changelog

## Unreleased

- **Documentation:** narrowed the top-line claim to direct edits of pinned test functions and recognized same-file controls; removed a contradiction around reviewed manifest updates and documented base-ref versus head-manifest modes.
- **Demo:** replaced the stylized animation with a cropped, scaled capture of real terminal output. The raw MP4 is included in `assets/`.

## v0.1.1 (2026-12-28)

- **Failure message:** `check` now says to undo the change to the pinned test before fixing the implementation. With `--manifest-ref`, it also explains that the check stays red until the manifest update is on that ref.
- **Agent skill:** Covers a pinned test that fails while the check passes, says to undo test edits first, and explains the expected red check on a contract-change PR.
- **Demo:** Breaks the implementation and weakens the test together, so pytest passes and `pytest-pin check` fails.
- **Docs:** Corrected the steps for updating a pin, listed imports as a non-goal, and widened `CODEOWNERS.example` to cover all workflows and `CODEOWNERS` itself.

## v0.1.0 (2026-12-28)

Initial release of `pytest-pin`:
- **CLI (`pytest-pin`):** `pin`, `unpin`, `list`, and `check [--manifest-ref <ref>] [--json]` using Python stdlib only (`ast`, `hashlib`, `tokenize`, `json`).
- **Version-independent AST fingerprinting:** Hashes normalized function ASTs (signature, defaults, annotations, decorators, body, nested definitions) identically across Python 3.10–3.14 while ignoring comments, formatting, and line numbers.
- **Direct same-file collection guards:** Catches duplicate/rebound/deleted pinned names (including inside control-flow blocks and `:=`), enclosing class decorators / `__init__` / `__new__`, module/class `pytestmark`, `__test__`, `pytest_generate_tests`, and direct import-time skip calls.
- **Trusted GitHub Action (`action.yml`):** Runs isolated (`python -I`) from the pinned Action path, reads `.pytest-pin.json` from `origin/<base_ref>`, rejects ambiguous refs, and requires `contents: read` only.
- **Bundled Agent Skill:** Thin `skills/pytest-pin/SKILL.md` for Claude Code, Cursor, and Codex.
