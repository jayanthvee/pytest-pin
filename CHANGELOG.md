# Changelog

## v0.1.0 (2026-12-28)

Initial release of `pytest-pin`:
- **CLI (`pytest-pin`):** `pin`, `unpin`, `list`, and `check [--manifest-ref <ref>] [--json]` using Python stdlib only (`ast`, `hashlib`, `tokenize`, `json`).
- **Version-independent AST fingerprinting:** Hashes normalized function ASTs (signature, defaults, annotations, decorators, body, nested definitions) identically across Python 3.10–3.14 while ignoring comments, formatting, and line numbers.
- **Direct same-file collection guards:** Catches duplicate/rebound/deleted pinned names (including inside control-flow blocks and `:=`), enclosing class decorators / `__init__` / `__new__`, module/class `pytestmark`, `__test__`, `pytest_generate_tests`, and direct import-time skip calls.
- **Trusted GitHub Action (`action.yml`):** Runs isolated (`python -I`) from the pinned Action path, reads `.pytest-pin.json` from `origin/<base_ref>`, rejects ambiguous refs, requires `contents: read` only, and completes cold runs in ~5–8s.
- **Bundled Agent Skill:** Thin `skills/pytest-pin/SKILL.md` for Claude Code, Cursor, and Codex.
