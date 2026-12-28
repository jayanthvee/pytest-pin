"""Versioned `.pytest-pin.json` manifest loading, validation, and Git ref reading."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pytest_pin.ast_hash import HASH_PREFIX, normalize_relpath

MANIFEST_FILENAME = ".pytest-pin.json"
MANIFEST_VERSION = 1
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_TOP_LEVEL_KEYS = frozenset({"version", "pins"})
_PIN_KEYS = frozenset({"path", "qualname", "hash", "reason"})


class ManifestError(Exception):
    """Raised when a manifest is missing, unreadable, or fails schema validation."""


@dataclass(frozen=True)
class PinEntry:
    path: str
    qualname: str
    hash: str
    reason: str | None = None

    def key(self) -> tuple[str, str]:
        return (self.path, self.qualname)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "path": self.path,
            "qualname": self.qualname,
            "hash": self.hash,
        }
        if self.reason:
            data["reason"] = self.reason
        return data


@dataclass(frozen=True)
class Manifest:
    version: int
    pins: tuple[PinEntry, ...]

    def to_json(self) -> str:
        ordered = sorted(self.pins, key=lambda p: p.key())
        payload = {
            "version": self.version,
            "pins": [p.to_dict() for p in ordered],
        }
        return json.dumps(payload, indent=2) + "\n"


def parse_manifest_text(text: str, source: str = MANIFEST_FILENAME) -> Manifest:
    """Strictly parse and validate manifest JSON text. Fails closed on bad input."""

    def object_pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                raise ManifestError(f"{source}: duplicate JSON key {key!r}")
            obj[key] = value
        return obj

    def reject_constant(token: str) -> Any:
        raise ManifestError(
            f"{source}: invalid JSON constant {token!r} (NaN and Infinity are not allowed)"
        )

    try:
        raw = json.loads(
            text,
            object_pairs_hook=object_pairs_hook,
            parse_constant=reject_constant,
        )
    except json.JSONDecodeError as exc:
        raise ManifestError(f"{source}: invalid JSON ({exc.msg} at line {exc.lineno})") from exc
    except RecursionError as exc:
        raise ManifestError(f"{source}: invalid JSON (nested too deeply)") from exc

    if not isinstance(raw, dict):
        raise ManifestError(f"{source}: top-level value must be a JSON object")
    unknown_top = sorted(set(raw) - _TOP_LEVEL_KEYS)
    if unknown_top:
        raise ManifestError(
            f"{source}: unknown top-level key(s): {', '.join(repr(k) for k in unknown_top)}"
        )

    version = raw.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != MANIFEST_VERSION:
        raise ManifestError(
            f"{source}: unsupported manifest version {version!r} (expected {MANIFEST_VERSION})"
        )

    pins_raw = raw.get("pins")
    if not isinstance(pins_raw, list):
        raise ManifestError(f"{source}: 'pins' must be a list")

    pins: list[PinEntry] = []
    seen: set[tuple[str, str]] = set()
    for idx, item in enumerate(pins_raw):
        if not isinstance(item, dict):
            raise ManifestError(f"{source}: pins[{idx}] must be an object")
        unknown_pin = sorted(set(item) - _PIN_KEYS)
        if unknown_pin:
            raise ManifestError(
                f"{source}: pins[{idx}] has unknown key(s): "
                f"{', '.join(repr(k) for k in unknown_pin)}"
            )
        path_val = item.get("path")
        qual_val = item.get("qualname")
        hash_val = item.get("hash")
        reason_val = item.get("reason")
        if not isinstance(path_val, str) or not path_val.strip():
            raise ManifestError(f"{source}: pins[{idx}].path must be a non-empty string")
        try:
            clean_path = normalize_relpath(path_val)
        except ValueError as exc:
            raise ManifestError(f"{source}: pins[{idx}].path invalid ({exc})") from exc
        if not isinstance(qual_val, str) or not qual_val.strip():
            raise ManifestError(f"{source}: pins[{idx}].qualname must be a non-empty string")
        if (
            not isinstance(hash_val, str)
            or not hash_val.startswith(HASH_PREFIX)
            or not _HEX64.fullmatch(hash_val[len(HASH_PREFIX) :])
        ):
            raise ManifestError(
                f"{source}: pins[{idx}].hash must be '{HASH_PREFIX}<64 lowercase hex chars>'"
            )
        if reason_val is not None and not isinstance(reason_val, str):
            raise ManifestError(f"{source}: pins[{idx}].reason must be a string when present")

        entry = PinEntry(
            path=clean_path,
            qualname=qual_val.strip(),
            hash=hash_val,
            reason=reason_val.strip() if isinstance(reason_val, str) and reason_val.strip() else None,
        )
        if entry.key() in seen:
            raise ManifestError(f"{source}: duplicate pin entry for {entry.path}::{entry.qualname}")
        seen.add(entry.key())
        pins.append(entry)

    return Manifest(version=MANIFEST_VERSION, pins=tuple(sorted(pins, key=lambda p: p.key())))


def load_manifest_file(path: Path) -> Manifest:
    if not path.is_file():
        raise ManifestError(f"manifest not found: {path}")
    return parse_manifest_text(_decode_utf8(path.read_bytes(), str(path)), source=str(path))


def _decode_utf8(data: bytes, source: str) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ManifestError(f"{source}: not valid UTF-8 ({exc.reason})") from exc


def _git_executable() -> str:
    """Return the Git program, never one planted in the current directory.

    Windows searches the current directory before PATH, so a repository could
    ship its own `git.exe`.
    """
    if os.name != "nt":
        return "git"
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        directory = Path(entry.strip('"'))
        if directory.is_absolute() and (directory / "git.exe").is_file():
            return str(directory / "git.exe")
    raise ManifestError("git executable not found on PATH")


def _run_git(root: Path, *args: str) -> tuple[int, bytes, str]:
    proc = subprocess.run(
        [_git_executable(), *args], cwd=str(root), capture_output=True, check=False
    )
    return proc.returncode, proc.stdout, proc.stderr.decode("utf-8", "replace").strip()


def _reject_impersonated_ref(root: Path, git_ref: str) -> None:
    """Fail when `git_ref` could name something other than the ref it looks like.

    Git resolves `origin/main` as `refs/tags/origin/main`, then
    `refs/heads/origin/main`, and only then `refs/remotes/origin/main`. Anyone
    who can push a tag could otherwise substitute their own manifest.
    """
    name = re.split(r"[~^]|@\{", git_ref, maxsplit=1)[0]
    candidates = [name, f"refs/{name}", f"refs/tags/{name}", f"refs/heads/{name}"]
    remote_ref = f"refs/remotes/{name}"
    candidates += [remote_ref, f"{remote_ref}/HEAD"]
    _, output, _ = _run_git(root, "for-each-ref", "--format=%(refname)", *candidates[1:], name)
    existing = [ref for ref in output.decode("utf-8", "replace").split("\n") if ref in candidates]

    if len(existing) > 1:
        raise ManifestError(
            f"ambiguous git ref {git_ref!r}: matches {', '.join(existing)}; delete the "
            "impostor or pass a full ref name"
        )
    _, remotes, _ = _run_git(root, "remote")
    is_remote_name = name.partition("/")[0] in remotes.decode("utf-8", "replace").split()
    if "/" in name and is_remote_name and existing and existing != [remote_ref]:
        raise ManifestError(
            f"git ref {git_ref!r} matches {existing[0]}, not the remote branch {remote_ref}"
        )


def load_manifest_from_git_ref(
    root: Path, git_ref: str, manifest_relpath: str = MANIFEST_FILENAME
) -> Manifest:
    """Load the manifest directly from a trusted Git ref (e.g., `origin/main`)."""
    clean_rel = normalize_relpath(manifest_relpath)
    if not git_ref or git_ref.startswith("-") or ":" in git_ref:
        raise ManifestError(f"invalid git ref: {git_ref!r}")
    _reject_impersonated_ref(root, git_ref)
    label = f"{git_ref}:{clean_rel}"
    # `./` makes Git resolve the path from `root`, which may be a subdirectory.
    returncode, stdout, stderr = _run_git(root, "show", f"{git_ref}:./{clean_rel}")
    if returncode != 0:
        raise ManifestError(f"could not read {label}: {stderr or f'git exited {returncode}'}")
    return parse_manifest_text(_decode_utf8(stdout, label), source=label)


def save_manifest_file(path: Path, manifest: Manifest) -> None:
    path.write_text(manifest.to_json(), encoding="utf-8", newline="\n")
