"""Command-line interface for `pytest-pin`."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from pytest_pin import __version__
from pytest_pin.ast_hash import (
    DuplicateFunctionError,
    ParseError,
    TargetNotFoundError,
    format_target,
    hash_function_in_file,
    normalize_relpath,
    parse_target,
)
from pytest_pin.checker import check_manifest
from pytest_pin.manifest import (
    MANIFEST_FILENAME,
    MANIFEST_VERSION,
    Manifest,
    ManifestError,
    PinEntry,
    load_manifest_file,
    load_manifest_from_git_ref,
    save_manifest_file,
)


def _contained_manifest_path(root: Path, manifest: str) -> Path:
    """Resolve a local `--manifest` path and require it to stay under `root`."""
    clean = normalize_relpath(manifest)
    candidate = (root / clean).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(f"manifest path escapes repository root: {manifest!r}") from exc
    return candidate


def _cmd_pin(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifest_path = _contained_manifest_path(root, args.manifest)
    if manifest_path.is_file():
        manifest = load_manifest_file(manifest_path)
        by_key = {p.key(): p for p in manifest.pins}
    else:
        by_key = {}

    messages = []
    for target in args.targets:
        relpath, qualname = parse_target(target)
        digest = hash_function_in_file(root, relpath, qualname)
        key = (relpath, qualname)
        action = "updated" if key in by_key else "pinned"
        reason = args.reason if args.reason is not None else (by_key[key].reason if key in by_key else None)
        by_key[key] = PinEntry(path=relpath, qualname=qualname, hash=digest, reason=reason)
        messages.append(f"{action}: {format_target(relpath, qualname)} ({digest[:19]}...)")

    updated = Manifest(version=MANIFEST_VERSION, pins=tuple(by_key.values()))
    save_manifest_file(manifest_path, updated)
    print("\n".join(messages))
    print(f"wrote {args.manifest} ({len(updated.pins)} pin{'s' if len(updated.pins) != 1 else ''})")
    return 0


def _cmd_unpin(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    manifest_path = _contained_manifest_path(root, args.manifest)
    manifest = load_manifest_file(manifest_path)
    by_key = {p.key(): p for p in manifest.pins}

    messages = []
    for target in args.targets:
        relpath, qualname = parse_target(target)
        key = (relpath, qualname)
        if key not in by_key:
            print(f"error: not pinned: {format_target(relpath, qualname)}", file=sys.stderr)
            return 2
        del by_key[key]
        messages.append(f"unpinned: {format_target(relpath, qualname)}")

    updated = Manifest(version=MANIFEST_VERSION, pins=tuple(by_key.values()))
    save_manifest_file(manifest_path, updated)
    print("\n".join(messages))
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if args.manifest_ref is not None:
        manifest = load_manifest_from_git_ref(root, args.manifest_ref, args.manifest)
    else:
        manifest = load_manifest_file(_contained_manifest_path(root, args.manifest))

    if not manifest.pins:
        print("No pinned tests.")
        return 0
    for pin in manifest.pins:
        suffix = f"  # {pin.reason}" if pin.reason else ""
        print(f"{format_target(pin.path, pin.qualname)}  {pin.hash[:19]}...{suffix}")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    if args.manifest_ref is not None:
        manifest = load_manifest_from_git_ref(root, args.manifest_ref, args.manifest)
        source_label = f"{args.manifest_ref}:{args.manifest}"
    else:
        manifest = load_manifest_file(_contained_manifest_path(root, args.manifest))
        source_label = args.manifest

    report = check_manifest(root, manifest)

    if args.json:
        payload = {
            "ok": report.ok,
            "checked": report.checked,
            "manifest": source_label,
            "failures": [
                {
                    "target": f.target,
                    "kind": f.kind,
                    "detail": f.detail,
                    "expected_hash": f.pin.hash,
                    "actual_hash": f.actual_hash,
                    "reason": f.pin.reason,
                }
                for f in report.failures
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0 if report.ok else 1

    if report.ok:
        print(
            f"pytest-pin: OK ({report.checked} pinned test"
            f"{'' if report.checked == 1 else 's'} verified against {source_label})"
        )
        return 0

    print(
        f"pytest-pin: FAIL ({len(report.failures)} of {report.checked} pinned test"
        f"{'' if report.checked == 1 else 's'} failed against {source_label})",
        file=sys.stderr,
    )
    for f in report.failures:
        print(f"  - [{f.kind}] {f.target}: {f.detail}", file=sys.stderr)
        if f.pin.reason:
            print(f"      protects: {f.pin.reason}", file=sys.stderr)
    print(
        "\nUndo the change to the pinned test, then fix the implementation if the test fails.\n"
        f"If the contract really changed, update {args.manifest} in a PR that a code owner reviews.",
        file=sys.stderr,
    )
    if args.manifest_ref is not None:
        print(
            f"This check reads the manifest from {args.manifest_ref}, so it stays red until that "
            f"update is on {args.manifest_ref}.",
            file=sys.stderr,
        )
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pytest-pin",
        description=(
            "Pin selected pytest functions by normalized AST hash and fail CI when "
            "pinned tests are edited, skipped, deleted, or renamed."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--root",
        default=".",
        help="Repository root directory (default: current working directory).",
    )
    parser.add_argument(
        "--manifest",
        default=MANIFEST_FILENAME,
        help=f"Manifest path relative to root (default: {MANIFEST_FILENAME}).",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_pin = sub.add_parser("pin", help="Pin one or more pytest functions into the manifest.")
    p_pin.add_argument(
        "targets",
        nargs="+",
        help="Target nodeid(s), e.g. tests/test_billing.py::test_refund_contract",
    )
    p_pin.add_argument(
        "--reason",
        default=None,
        help="Optional short note describing what behavior this pinned test protects.",
    )
    p_pin.set_defaults(func=_cmd_pin)

    p_unpin = sub.add_parser("unpin", help="Remove one or more pytest functions from the manifest.")
    p_unpin.add_argument("targets", nargs="+", help="Target nodeid(s) to remove.")
    p_unpin.set_defaults(func=_cmd_unpin)

    p_list = sub.add_parser("list", help="List pinned tests in the manifest.")
    p_list.add_argument(
        "--manifest-ref",
        default=None,
        help="Optional Git ref to read the manifest from (e.g. origin/main).",
    )
    p_list.set_defaults(func=_cmd_list)

    p_check = sub.add_parser("check", help="Verify pinned tests against the manifest.")
    p_check.add_argument(
        "--manifest-ref",
        default=None,
        help="Read the manifest from a trusted Git ref (e.g. origin/main) instead of the working tree.",
    )
    p_check.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    p_check.set_defaults(func=_cmd_check)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        # Test names and reasons may not be encodable on this console.
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        return int(args.func(args))
    except (
        ValueError,
        OSError,
        RuntimeError,
        ManifestError,
        ParseError,
        TargetNotFoundError,
        DuplicateFunctionError,
    ) as exc:
        print(f"pytest-pin: error: {exc}", file=sys.stderr)
        return 2
