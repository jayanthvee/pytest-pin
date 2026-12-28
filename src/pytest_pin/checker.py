"""Deterministic checker comparing repository files against a trusted manifest."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pytest_pin.ast_hash import (
    FunctionIndex,
    ParseError,
    format_target,
    index_functions,
    read_python_source,
    resolve_in_root,
)
from pytest_pin.manifest import Manifest, PinEntry

FailureKind = Literal["changed", "missing_test", "missing_file", "syntax_error", "duplicate"]


@dataclass(frozen=True)
class PinFailure:
    pin: PinEntry
    kind: FailureKind
    detail: str
    actual_hash: str | None = None

    @property
    def target(self) -> str:
        return format_target(self.pin.path, self.pin.qualname)


@dataclass(frozen=True)
class CheckReport:
    checked: int
    failures: tuple[PinFailure, ...]

    @property
    def ok(self) -> bool:
        return len(self.failures) == 0


def check_manifest(root: Path, manifest: Manifest) -> CheckReport:
    """Verify every pin in `manifest` against the current files under `root`."""
    file_cache: dict[str, FunctionIndex | ParseError | None] = {}
    failures: list[PinFailure] = []

    for pin in manifest.pins:
        if pin.path not in file_cache:
            full_path = resolve_in_root(root, pin.path)
            if full_path is None:
                file_cache[pin.path] = None
            else:
                try:
                    source = read_python_source(full_path, display_name=pin.path)
                    file_cache[pin.path] = index_functions(source, filename=pin.path)
                except ParseError as exc:
                    file_cache[pin.path] = exc

        cached = file_cache[pin.path]
        if cached is None:
            failures.append(
                PinFailure(
                    pin=pin,
                    kind="missing_file",
                    detail=(
                        f"pinned test file '{pin.path}' not found (deleted or moved via git mv)"
                    ),
                )
            )
            continue
        if isinstance(cached, ParseError):
            failures.append(
                PinFailure(
                    pin=pin,
                    kind="syntax_error",
                    detail=f"could not parse '{pin.path}': {cached}",
                )
            )
            continue

        actual = cached.hashes.get(pin.qualname)
        problem = cached.ambiguity(pin.qualname)
        if problem:
            failures.append(
                PinFailure(
                    pin=pin,
                    kind="duplicate",
                    detail=f"{problem} in '{pin.path}'",
                    actual_hash=actual,
                )
            )
            continue

        if actual is None:
            failures.append(
                PinFailure(
                    pin=pin,
                    kind="missing_test",
                    detail=(
                        f"pinned test '{pin.qualname}' not found in '{pin.path}' "
                        "(deleted or renamed)"
                    ),
                )
            )
            continue

        if actual != pin.hash:
            controls = cached.controls.get(pin.qualname)
            context = f"; collection controls in effect: {', '.join(controls)}" if controls else ""
            failures.append(
                PinFailure(
                    pin=pin,
                    kind="changed",
                    detail=(
                        f"pinned test AST changed (expected {pin.hash[:19]}..., "
                        f"got {actual[:19]}...){context}"
                    ),
                    actual_hash=actual,
                )
            )

    return CheckReport(checked=len(manifest.pins), failures=tuple(failures))
