"""Pure-stdlib Python AST extraction and normalized SHA-256 hashing.

`pytest-pin` parses source files with `ast.parse` and NEVER imports or executes
test code. Normalization drops comments, whitespace/formatting, and source
location attributes (`lineno`, `col_offset`, etc.) while keeping the full
function signature, defaults, annotations, decorators (such as
`@pytest.mark.skip`, `xfail`, `parametrize`), body, and nested definitions.

Pins also carry the context that decides whether pytest runs them: decorators,
bases, and keywords of every enclosing class, plus import-time "collection
controls" in the same file (`pytestmark`, `__test__`, module-level
`pytest.skip(...)`, in-place marks such as `pytest.mark.skip(test_x)`, ...).
Adding, changing, or removing one changes the hash; an unchanged one that was
present when the test was pinned keeps verifying.
"""

from __future__ import annotations

import ast
import hashlib
import io
import re
import tokenize
import warnings
from collections.abc import Container, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath

HASH_PREFIX = "sha256:"

# Names pytest reads from a module or class while collecting it.
_CONTROL_NAMES = frozenset(
    {"pytestmark", "__test__", "pytest_generate_tests", "__unittest_skip__"}
)
# Names pytest reads only from a module.
_MODULE_CONTROL_NAMES = frozenset({"pytest_plugins", "__getattr__"})
# pytest refuses to collect a test class that defines either of these.
_CLASS_CONTROL_NAMES = frozenset({"__init__", "__new__"})
# Calls that, at import time, skip the module, end the run, or rebind names invisibly.
_CONTROL_CALLS = frozenset(
    {
        "pytest.skip",
        "pytest.importorskip",
        "pytest.xfail",
        "pytest.exit",
        "sys.exit",
        "os._exit",
        "os.abort",
        "builtins.exit",
        "builtins.quit",
        "builtins.exec",
        "builtins.eval",
        "builtins.globals",
        "builtins.locals",
        "builtins.vars",
    }
)
_TRY_NODES: tuple[type[ast.AST], ...] = (ast.Try,)
if hasattr(ast, "TryStar"):  # Python 3.11+
    _TRY_NODES += (ast.TryStar,)
_TYPE_ALIAS = getattr(ast, "TypeAlias", None)  # Python 3.12+


class ParseError(Exception):
    """Raised when a Python source file cannot be parsed or decoded."""


class TargetNotFoundError(Exception):
    """Raised when a requested test function or file does not exist."""


class DuplicateFunctionError(Exception):
    """Raised when a requested test name is bound more than once in the same scope."""


def normalize_relpath(path: str | Path) -> str:
    """Return a clean POSIX relative path without leading `./`."""
    raw = str(path).replace("\\", "/").strip()
    drive = PureWindowsPath(raw).drive
    if not raw or raw.startswith("/") or drive or ".." in PurePosixPath(raw).parts:
        raise ValueError(f"invalid repository-relative path: {path!r}")
    return PurePosixPath(raw).as_posix()


def parse_target(target: str) -> tuple[str, str]:
    """Parse a pytest-style nodeid into `(posix_path, qualname)`.

    Examples:
        `tests/test_billing.py::test_refund_contract`
            -> `("tests/test_billing.py", "test_refund_contract")`
        `tests/test_billing.py::TestRefunds::test_partial`
            -> `("tests/test_billing.py", "TestRefunds.test_partial")`
    """
    parts = [p.strip() for p in target.split("::")]
    if len(parts) < 2 or any(not p for p in parts):
        raise ValueError(
            f"invalid target {target!r}: expected 'path/to/test_file.py::test_name' "
            "or 'path/to/test_file.py::TestClass::test_name'"
        )
    relpath = normalize_relpath(parts[0])
    qualname = ".".join(parts[1:])
    return relpath, qualname


def format_target(path: str, qualname: str) -> str:
    """Format `(path, qualname)` as a pytest-style nodeid."""
    return f"{path}::{qualname.replace('.', '::')}"


def _canonical_dump(value: object) -> str:
    """Serialize an AST deterministically and identically on Python 3.10+.

    `ast.dump` output is NOT stable across Python versions: 3.12 added
    `type_params=[]` to every function, and 3.13 started omitting fields that
    are `None` or `[]`. A pin created on Python 3.13 would therefore never
    match on 3.12 CI. This serializer always omits `None`/empty-list fields,
    sorts fields by name, and drops source locations, so the same source code
    hashes the same on every supported interpreter.

    Strings are hex-encoded as UTF-8 instead of using `repr()`: `repr()`'s
    escaping depends on the interpreter's Unicode database, so a character
    such as "🫠" is printed literally on newer Pythons and escaped on older
    ones. Hex encoding removes that cross-version drift.

    `Constant.kind` only records a legacy `u"..."` prefix, which formatters
    remove, so it is not part of the hash. Formatters also re-indent and trim
    docstrings, so whitespace runs in a docstring count as one space.
    """
    if isinstance(value, ast.AST):
        parts = []
        for name in sorted(value._fields):
            child = getattr(value, name, None)
            if child is None or (isinstance(child, list) and not child):
                continue
            if name == "kind" and isinstance(value, ast.Constant):
                continue
            if name == "body" and isinstance(value, _DOCSTRING_NODES):
                child = _normalize_docstring(child)
            parts.append(f"{name}={_canonical_dump(child)}")
        return f"{type(value).__name__}({', '.join(parts)})"
    if isinstance(value, list):
        return "[" + ", ".join(_canonical_dump(item) for item in value) + "]"
    if isinstance(value, str):
        return "str:" + value.encode("utf-8", "surrogatepass").hex()
    if type(value) is int and value.bit_length() > 1024:
        return hex(value)  # repr() raises for ints above the interpreter's digit limit
    return repr(value)


_DOCSTRING_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _normalize_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    first = body[0]
    if not isinstance(first, ast.Expr) or not isinstance(first.value, ast.Constant):
        return body
    text = first.value.value
    if not isinstance(text, str):
        return body
    collapsed = re.sub(r"[ \t\n\r\f\v]+", " ", text).strip(" ")
    return [ast.Expr(value=ast.Constant(value=collapsed)), *body[1:]]


def _hash_dump(dumped: str) -> str:
    return f"{HASH_PREFIX}{hashlib.sha256(dumped.encode('utf-8')).hexdigest()}"


def hash_ast_node(
    node: ast.FunctionDef | ast.AsyncFunctionDef, *, context: Sequence[str] = ()
) -> str:
    """Return a versioned SHA-256 hash of a normalized function AST node.

    `context` holds serialized class headers and collection controls that
    affect the function. Functions without any hash exactly like the bare node.
    """
    return _hash_dump("\n".join([*context, _canonical_dump(node)]))


@dataclass(frozen=True)
class FunctionIndex:
    """Hashes of module functions and (nested) class methods, plus ambiguity details.

    `hashes` maps `qualname -> sha256 hash` of the LAST definition in each
    scope (mirroring Python's runtime binding). `duplicates` maps every name
    bound more than once in the same scope (`"test_x"`, `"TestCls"`, or
    `"TestCls.test_m"`) to the line numbers of each binding. The other maps
    record bindings that are unsafe for the same reason: conditional or
    deleted definitions and walrus rebindings. `controls` lists the collection
    controls folded into each hash, for error messages.
    """

    hashes: dict[str, str] = field(default_factory=dict)
    duplicates: dict[str, tuple[int, ...]] = field(default_factory=dict)
    conditional: dict[str, tuple[int, ...]] = field(default_factory=dict)
    deletions: dict[str, tuple[int, ...]] = field(default_factory=dict)
    walrus: dict[str, tuple[int, ...]] = field(default_factory=dict)
    controls: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def ambiguity(self, qualname: str) -> str | None:
        """Describe why `qualname` is ambiguous in this file, or return `None`."""
        parts = qualname.split(".")
        for i in range(1, len(parts) + 1):
            name = ".".join(parts[:i])
            kind = "class" if i < len(parts) else "name"
            walrus_lines = self.walrus.get(name)
            if walrus_lines:
                where = ", ".join(str(n) for n in walrus_lines)
                return (
                    f"{kind} '{name}' is rebound by a walrus expression (line(s) {where}) "
                    "in the same scope; pytest-pin refuses to guess which definition is pinned"
                )
            delete_lines = self.deletions.get(name)
            if delete_lines:
                where = ", ".join(str(n) for n in delete_lines)
                return (
                    f"{kind} '{name}' is deleted in the same scope (line(s) {where}); "
                    "pytest-pin refuses to hash a definition that is removed at runtime"
                )
            lines = self.duplicates.get(name)
            if lines:
                where = ", ".join(str(n) for n in lines)
                return (
                    f"{kind} '{name}' is bound {len(lines)} times in the same scope "
                    f"(lines {where}); Python keeps only the last binding, so pytest-pin "
                    "refuses to guess which definition is pinned"
                )
            conditional_lines = self.conditional.get(name)
            if conditional_lines:
                where = ", ".join(str(n) for n in conditional_lines)
                return (
                    f"{kind} '{name}' is bound conditionally in the same scope "
                    f"(line(s) {where}); pytest-pin requires pinned names to be bound "
                    "unconditionally at the top level of their scope"
                )
        return None


@dataclass
class _BindingEvent:
    lineno: int
    kind: str
    conditional: bool


@dataclass(frozen=True)
class _Control:
    """An import-time statement that can stop pytest from running a pinned test.

    `target` is the dotted name it touches. Without one, it affects every test
    in `scope` (a class qualname, or `""` for the whole module). `anchor` is the
    syntax folded into the hash of each affected pin.
    """

    label: str
    anchor: ast.AST | list[ast.AST]
    scope: str = ""
    target: str | None = None

    def affects(self, qualname: str, known: Container[str]) -> bool:
        if self.target is None:
            return not self.scope or qualname.startswith(self.scope + ".")
        parts = qualname.split(".")
        for i in range(1, len(parts) + 1):
            prefix = ".".join(parts[:i])
            if self.target == prefix:
                return True
            if self.target.startswith(prefix + "."):
                member = self.target[len(prefix) + 1 :].split(".")[0]
                sibling = f"{prefix}.{member}"
                is_control = member.startswith("__") or member in _CONTROL_NAMES
                if is_control or sibling not in known:
                    return True
        return False


@dataclass
class _BindingCollector:
    events: dict[str, list[_BindingEvent]] = field(default_factory=dict)
    controls: list[_Control] = field(default_factory=list)
    imports: dict[str, set[str]] = field(default_factory=dict)
    anchor: ast.AST | list[ast.AST] = field(default_factory=list)
    unreachable: bool = False

    def add(self, qualname: str, lineno: int, kind: str, conditional: bool) -> None:
        self.events.setdefault(qualname, []).append(_BindingEvent(lineno, kind, conditional))
        scope, _, leaf = qualname.rpartition(".")
        if leaf in _CONTROL_NAMES or leaf in (
            _CLASS_CONTROL_NAMES if scope else _MODULE_CONTROL_NAMES
        ):
            label = f"{qualname} at line {lineno}"
            self.controls.append(_Control(label, self.anchor, scope=scope))

    def add_control(self, what: str, lineno: int) -> None:
        if not self.unreachable:
            self.controls.append(_Control(f"{what} at line {lineno}", self.anchor))

    def add_reference(self, prefix: str, dotted: str, lineno: int) -> None:
        if self.unreachable:
            return
        # A class body sees its own names once they are bound, then the module's.
        root = dotted.split(".")[0]
        target = prefix + dotted if prefix + root in self.events else dotted
        label = f"import-time use of '{dotted}' at line {lineno}"
        if target.split(".")[0] in _CONTROL_NAMES:  # e.g. pytestmark.append(...)
            self.controls.append(_Control(label, self.anchor))
        else:
            self.controls.append(_Control(label, self.anchor, target=target))

    def is_control_call(self, dotted: str) -> bool:
        return any(name in _CONTROL_CALLS for name in self._import_names(dotted))

    def is_sys_modules(self, dotted: str) -> bool:
        return any(f"{name}.".startswith("sys.modules.") for name in self._import_names(dotted))

    def is_other_module_access(self, node: ast.AST) -> bool:
        """Whether `node` stubs or reads another module, e.g. `sys.modules["lib"]`."""
        if isinstance(node, ast.Subscript):
            container, keys = node.value, [node.slice]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            container, keys = node.func.value, node.args[:1]
        else:
            return False
        dotted = _dotted_name(container)
        return (
            dotted is not None
            and self.is_sys_modules(dotted)
            and any(isinstance(key, ast.Constant) and isinstance(key.value, str) for key in keys)
        )

    def _import_names(self, dotted: str) -> list[str]:
        """Resolve `s` to `pytest.skip` after `from pytest import skip as s`, and so on."""
        root, dot, rest = dotted.partition(".")
        names = [origin + dot + rest for origin in self.imports.get(root, {f"builtins.{root}"})]
        return [name.replace("_pytest.outcomes.", "pytest.") for name in names]


def _dotted_name(node: ast.AST) -> str | None:
    """Return `a.b.c` for a Name or an attribute chain rooted at one, else `None`."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _is_main_guard(node: ast.expr) -> bool:
    """Whether `node` requires `__name__ == "__main__"`, which pytest never satisfies."""
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
        return any(_is_main_guard(value) for value in node.values)
    if not isinstance(node, ast.Compare) or len(node.ops) != 1:
        return False
    sides = (node.left, node.comparators[0])
    return (
        isinstance(node.ops[0], ast.Eq)
        and any(isinstance(side, ast.Name) and side.id == "__name__" for side in sides)
        and any(isinstance(side, ast.Constant) and side.value == "__main__" for side in sides)
    )


def _scan_expression(
    node: ast.AST | None,
    prefix: str,
    conditional: bool,
    collector: _BindingCollector,
) -> None:
    """Record walrus bindings, control calls, and names used, except in lambda bodies."""
    if node is None:
        return
    if isinstance(node, ast.Call):
        callee = _dotted_name(node.func)
        reads_object = callee == "vars" and node.args  # vars(obj), not this module
        if callee is not None and collector.is_control_call(callee) and not reads_object:
            collector.add_control(f"{callee}()", node.lineno)
        patches_dict = callee is not None and callee.endswith("patch.dict")
        target = _dotted_name(node.args[0]) if patches_dict and node.args else None
        if target is not None and collector.is_sys_modules(target):
            for child in (*node.args[1:], *node.keywords):
                _scan_expression(child, prefix, conditional, collector)
            return
    if collector.is_other_module_access(node):
        for child in [*node.args, *node.keywords] if isinstance(node, ast.Call) else []:
            _scan_expression(child, prefix, conditional, collector)
        return
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        # Only the first iterable is evaluated in a class body's own scope.
        first = node.generators[0]
        _scan_expression(first.iter, prefix, conditional, collector)
        inner = [child for child in ast.iter_child_nodes(node) if child is not first]
        for child in (first.target, *first.ifs, *inner):
            _scan_expression(child, "", conditional, collector)
        return
    if isinstance(node, (ast.Name, ast.Attribute)):
        dotted = _dotted_name(node)
        if dotted is not None:
            if collector.is_sys_modules(dotted):
                collector.add_control(dotted, node.lineno)
            collector.add_reference(prefix, dotted, node.lineno)
            return
    if isinstance(node, ast.NamedExpr):
        if isinstance(node.target, ast.Name):
            # A walrus can be short-circuited, so treat it as conditional too.
            collector.add(prefix + node.target.id, node.lineno, "walrus", True)
        _scan_expression(node.value, prefix, conditional, collector)
        return
    if isinstance(node, ast.Lambda):
        # Defaults are evaluated in the enclosing scope; the body is not.
        for default in node.args.defaults:
            _scan_expression(default, prefix, conditional, collector)
        for default in node.args.kw_defaults:
            _scan_expression(default, prefix, conditional, collector)
        return
    for child in ast.iter_child_nodes(node):
        _scan_expression(child, prefix, conditional, collector)


def _scan_annotation(
    node: ast.expr | None,
    prefix: str,
    conditional: bool,
    collector: _BindingCollector,
) -> None:
    if node is not None and _dotted_name(node) is None:  # `-> TestA` does not alter TestA
        _scan_expression(node, prefix, conditional, collector)


def _scan_arguments(
    args: ast.arguments,
    prefix: str,
    conditional: bool,
    collector: _BindingCollector,
) -> None:
    for default in args.defaults:
        _scan_expression(default, prefix, conditional, collector)
    for default in args.kw_defaults:
        _scan_expression(default, prefix, conditional, collector)
    for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
        if arg is not None:
            _scan_annotation(arg.annotation, prefix, conditional, collector)


def _scan_type_params(
    node: ast.AST,
    prefix: str,
    conditional: bool,
    collector: _BindingCollector,
) -> None:
    for param in getattr(node, "type_params", ()):
        for attr in ("bound", "default_value"):
            expression = getattr(param, attr, None)
            if isinstance(expression, ast.AST):
                _scan_expression(expression, prefix, conditional, collector)


def _scan_function_header(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    prefix: str,
    conditional: bool,
    collector: _BindingCollector,
) -> None:
    for decorator in node.decorator_list:
        _scan_expression(decorator, prefix, conditional, collector)
    _scan_arguments(node.args, prefix, conditional, collector)
    _scan_annotation(node.returns, prefix, conditional, collector)
    _scan_type_params(node, prefix, conditional, collector)


def _scan_class_header(
    node: ast.ClassDef,
    prefix: str,
    conditional: bool,
    collector: _BindingCollector,
) -> None:
    for decorator in node.decorator_list:
        _scan_expression(decorator, prefix, conditional, collector)
    for base in node.bases:
        if _dotted_name(base) is None:  # subclassing a pinned class does not alter it
            _scan_expression(base, prefix, conditional, collector)
    for keyword in node.keywords:
        _scan_expression(keyword.value, prefix, conditional, collector)
    _scan_type_params(node, prefix, conditional, collector)


def _bind_target(
    target: ast.expr,
    prefix: str,
    lineno: int,
    kind: str,
    conditional: bool,
    collector: _BindingCollector,
) -> None:
    if isinstance(target, ast.Name):
        collector.add(prefix + target.id, lineno, kind, conditional)
    elif isinstance(target, ast.Starred):
        _bind_target(target.value, prefix, lineno, kind, conditional, collector)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for element in target.elts:
            _bind_target(element, prefix, lineno, kind, conditional, collector)
    elif isinstance(target, ast.Attribute):
        path = _dotted_name(target)
        if path is not None:
            collector.add_reference(prefix, path, lineno)
        else:
            _scan_expression(target.value, prefix, conditional, collector)
    else:
        # Subscript targets do not bind a same-scope name, but their
        # subexpressions can still use one or contain a walrus rebinding.
        _scan_expression(target, prefix, conditional, collector)


def _pattern_names(pattern: ast.AST) -> list[tuple[str, int]]:
    names: list[tuple[str, int]] = []
    for node in ast.walk(pattern):
        if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            names.append((node.name, node.lineno))
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.append((node.rest, node.lineno))
    return names


def _scan_scope(
    body: Sequence[ast.stmt],
    prefix: str,
    conditional: bool,
    collector: _BindingCollector,
) -> None:
    for statement in body:
        _scan_statement(statement, prefix, conditional, collector)


def _scan_anchored_scope(
    body: Sequence[ast.stmt],
    prefix: str,
    conditional: bool,
    collector: _BindingCollector,
) -> None:
    """Scan a module or class body; each direct child anchors the controls inside it."""
    outer = collector.anchor
    for statement in body:
        collector.anchor = statement
        _scan_statement(statement, prefix, conditional, collector)
    collector.anchor = outer


def _scan_statement(
    stmt: ast.stmt,
    prefix: str,
    conditional: bool,
    collector: _BindingCollector,
) -> None:
    """Walk one same-scope statement, descending into control flow only.

    Nested `def`/`async def`/`lambda` bodies are separate scopes and are not
    walked. Compound-statement bindings count as conditional because they only
    execute when the branch/iteration/handler runs.
    """
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        outer = collector.anchor
        # The body does not run here, and the name is bound after the header runs.
        returns = [stmt.returns] if stmt.returns else []
        collector.anchor = [*stmt.decorator_list, stmt.args, *returns]
        _scan_function_header(stmt, prefix, conditional, collector)
        collector.anchor = outer
        collector.add(prefix + stmt.name, stmt.lineno, "def", conditional)
        return

    if isinstance(stmt, ast.ClassDef):
        collector.add(prefix + stmt.name, stmt.lineno, "class", conditional)
        outer = collector.anchor
        collector.anchor = [*stmt.decorator_list, *stmt.bases, *stmt.keywords]
        _scan_class_header(stmt, prefix, conditional, collector)
        collector.anchor = outer
        _scan_anchored_scope(stmt.body, f"{prefix}{stmt.name}.", conditional, collector)
        return

    if isinstance(stmt, ast.If):
        _scan_expression(stmt.test, prefix, True, collector)
        outer_unreachable = collector.unreachable
        spoofed = {"__name__", f"{prefix}__name__"} & collector.events.keys()
        if _is_main_guard(stmt.test) and not spoofed:
            collector.unreachable = True
        _scan_scope(stmt.body, prefix, True, collector)
        collector.unreachable = outer_unreachable
        _scan_scope(stmt.orelse, prefix, True, collector)
        return

    if isinstance(stmt, (ast.For, ast.AsyncFor)):
        _scan_expression(stmt.iter, prefix, True, collector)
        _bind_target(stmt.target, prefix, stmt.lineno, "for", True, collector)
        _scan_scope(stmt.body, prefix, True, collector)
        _scan_scope(stmt.orelse, prefix, True, collector)
        return

    if isinstance(stmt, ast.While):
        _scan_expression(stmt.test, prefix, True, collector)
        _scan_scope(stmt.body, prefix, True, collector)
        _scan_scope(stmt.orelse, prefix, True, collector)
        return

    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        for item in stmt.items:
            _scan_expression(item.context_expr, prefix, True, collector)
            if item.optional_vars is not None:
                _bind_target(item.optional_vars, prefix, stmt.lineno, "with", True, collector)
        _scan_scope(stmt.body, prefix, True, collector)
        return

    if isinstance(stmt, _TRY_NODES):
        _scan_scope(stmt.body, prefix, True, collector)
        for handler in stmt.handlers:
            _scan_expression(handler.type, prefix, True, collector)
            if handler.name:
                collector.add(prefix + handler.name, handler.lineno, "except", True)
            _scan_scope(handler.body, prefix, True, collector)
        _scan_scope(stmt.orelse, prefix, True, collector)
        _scan_scope(stmt.finalbody, prefix, True, collector)
        return

    if isinstance(stmt, ast.Match):
        _scan_expression(stmt.subject, prefix, True, collector)
        for case in stmt.cases:
            for name, lineno in _pattern_names(case.pattern):
                collector.add(prefix + name, lineno, "pattern", True)
            _scan_expression(case.guard, prefix, True, collector)
            _scan_scope(case.body, prefix, True, collector)
        return

    if _TYPE_ALIAS is not None and isinstance(stmt, _TYPE_ALIAS):
        name = stmt.name
        if isinstance(name, ast.Name):
            collector.add(prefix + name.id, stmt.lineno, "typealias", conditional)
        _scan_expression(stmt.value, prefix, conditional, collector)
        _scan_type_params(stmt, prefix, conditional, collector)
        return

    if isinstance(stmt, ast.Assign):
        _scan_expression(stmt.value, prefix, conditional, collector)
        for target in stmt.targets:
            _bind_target(target, prefix, stmt.lineno, "assign", conditional, collector)
        return

    if isinstance(stmt, ast.AnnAssign):
        _scan_expression(stmt.annotation, prefix, conditional, collector)
        _scan_expression(stmt.value, prefix, conditional, collector)
        _bind_target(stmt.target, prefix, stmt.lineno, "annassign", conditional, collector)
        return

    if isinstance(stmt, ast.AugAssign):
        _scan_expression(stmt.value, prefix, conditional, collector)
        _bind_target(stmt.target, prefix, stmt.lineno, "augassign", conditional, collector)
        return

    if isinstance(stmt, ast.Delete):
        for target in stmt.targets:
            _bind_target(target, prefix, stmt.lineno, "delete", conditional, collector)
        return

    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        for alias in stmt.names:
            bound = alias.asname or alias.name
            if bound == "*":
                collector.add_control("star import", stmt.lineno)
                continue
            collector.add(prefix + bound.split(".")[0], stmt.lineno, "import", conditional)
        return

    if isinstance(stmt, ast.Expr):
        _scan_expression(stmt.value, prefix, conditional, collector)
        return

    if isinstance(stmt, ast.Return):
        _scan_expression(stmt.value, prefix, conditional, collector)
        return

    if isinstance(stmt, ast.Raise):
        collector.add_control("raise", stmt.lineno)
        _scan_expression(stmt.exc, prefix, conditional, collector)
        _scan_expression(stmt.cause, prefix, conditional, collector)
        return

    if isinstance(stmt, ast.Assert):
        _scan_expression(stmt.test, prefix, conditional, collector)
        _scan_expression(stmt.msg, prefix, conditional, collector)
        return

    # Pass, Break, Continue, Global, Nonlocal: no same-scope value binding.


def _index_bindings(collector: _BindingCollector, index: FunctionIndex) -> None:
    for name, events in collector.events.items():
        if len(events) > 1:
            index.duplicates[name] = tuple(event.lineno for event in events)
        for lines, matching in (
            (index.conditional, [event for event in events if event.conditional]),
            (index.deletions, [event for event in events if event.kind == "delete"]),
            (index.walrus, [event for event in events if event.kind == "walrus"]),
        ):
            if matching:
                lines[name] = tuple(event.lineno for event in matching)


_FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


def _collect_functions(
    body: Sequence[ast.stmt], prefix: str = "", class_context: tuple[str, ...] = ()
) -> dict[str, tuple[_FunctionNode, tuple[str, ...]]]:
    """Map each qualname to its node and the serialized headers of its classes."""
    found: dict[str, tuple[_FunctionNode, tuple[str, ...]]] = {}
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found[prefix + node.name] = (node, class_context)
        elif isinstance(node, ast.ClassDef):
            qualname = prefix + node.name
            header = tuple(
                f"class {qualname} {name}={_canonical_dump(getattr(node, name))}"
                for name in ("decorator_list", "bases", "keywords")
                if getattr(node, name)
            )
            found.update(_collect_functions(node.body, qualname + ".", class_context + header))
    return found


def _parse(source: str | bytes, filename: str) -> ast.Module:
    try:
        with warnings.catch_warnings():
            # e.g. SyntaxWarning for "\\d": about the tests, not about pins.
            warnings.simplefilter("ignore")
            return ast.parse(source, filename=filename)
    except SyntaxError as exc:
        where = f"{filename}:{exc.lineno}" if exc.lineno else filename
        raise ParseError(f"{where}: {exc.msg}") from exc
    except ValueError as exc:  # null bytes before Python 3.12
        raise ParseError(f"{filename}: {exc}") from exc


def index_functions(source: str | bytes, filename: str = "<string>") -> FunctionIndex:
    """Parse `source` and index module functions and (nested) class methods.

    Any name bound more than once in the same module or class scope (a second
    `def` with the same name, a shadowing `class`, a rebinding such as
    `test_x = pytest.mark.skip(test_x)`, or an assignment/deletion/walrus
    inside `if`/`for`/`while`/`with`/`try`/`match`) is recorded so callers can
    fail clearly instead of silently hashing whichever definition wins.
    """
    try:
        return _index_tree(_parse(source, filename))
    except (RecursionError, MemoryError) as exc:
        raise ParseError(f"{filename}: source is nested too deeply to analyze") from exc


def _index_tree(tree: ast.Module) -> FunctionIndex:
    collector = _BindingCollector()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                origin = alias.name if alias.asname else alias.name.split(".")[0]
                collector.imports.setdefault(alias.asname or origin, set()).add(origin)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                collector.imports.setdefault(alias.asname or alias.name, set()).add(
                    f"{node.module}.{alias.name}"
                )
        elif isinstance(node, ast.keyword) and node.arg == "allow_module_level":
            if isinstance(node.value, ast.Constant) and not node.value.value:
                continue
            # Only meaningful at import time, even inside a helper function.
            collector.anchor = node
            collector.add_control("allow_module_level", node.value.lineno)
        elif isinstance(node, ast.Global):
            # A function or class body can rebind a module-level name this way.
            collector.anchor = node
            for name in node.names:
                collector.add(name, node.lineno, "global", True)
    _scan_anchored_scope(tree.body, "", False, collector)

    index = FunctionIndex()
    _index_bindings(collector, index)
    functions = _collect_functions(tree.body)
    known = functions.keys() | collector.events.keys()
    for qualname, (node, class_context) in functions.items():
        active = [c for c in collector.controls if c.affects(qualname, known)]
        anchors = {id(control.anchor): control.anchor for control in active}
        context = [*class_context, *(f"control={_canonical_dump(a)}" for a in anchors.values())]
        index.hashes[qualname] = hash_ast_node(node, context=context)
        if active:
            index.controls[qualname] = tuple(dict.fromkeys(control.label for control in active))
    return index


def extract_functions(source: str, filename: str = "<string>") -> dict[str, str]:
    """Extract `{qualname: sha256_hash}` for module functions and class methods.

    Duplicate names resolve to the last definition. Use `index_functions` to
    detect ambiguous (duplicated or rebound) names.
    """
    return index_functions(source, filename=filename).hashes


def read_python_source(path: Path, display_name: str | None = None) -> bytes:
    """Read Python source as bytes so `ast.parse` applies PEP 263 + BOM like pytest does.

    Codecs such as `unicode_escape` and `utf-7` can decode to a bare carriage
    return. Python versions disagree on whether that ends a line, so the
    checker could see different code than the interpreter running the tests.
    """
    label = display_name or str(path)
    try:
        source = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
        decoded = source.decode(encoding)
    except (OSError, SyntaxError, ValueError, LookupError) as exc:
        raise ParseError(f"{label}: could not read Python source: {exc}") from exc
    if "\r" in decoded:
        raise ParseError(f"{label}: encoding {encoding!r} hides carriage returns in the source")
    return source


def resolve_in_root(root: Path, relpath: str) -> Path | None:
    """Return the regular file at `root / relpath`, or `None` if missing or outside `root`."""
    try:
        full_path = (root / relpath).resolve()
        full_path.relative_to(root.resolve())
        return full_path if full_path.is_file() else None
    except (OSError, ValueError, RuntimeError):  # RuntimeError: symlink loop before 3.13
        return None


def hash_function_in_file(root: Path, relpath: str, qualname: str) -> str:
    """Read `root / relpath`, parse it, and return the hash of `qualname`."""
    clean = normalize_relpath(relpath)
    full_path = resolve_in_root(root, clean)
    if full_path is None:
        raise TargetNotFoundError(f"file not found inside repository root: {clean}")
    source = read_python_source(full_path, display_name=clean)
    index = index_functions(source, filename=clean)
    if qualname not in index.hashes:
        raise TargetNotFoundError(f"function not found: {format_target(clean, qualname)}")
    problem = index.ambiguity(qualname)
    if problem:
        raise DuplicateFunctionError(f"cannot pin {format_target(clean, qualname)}: {problem}")
    return index.hashes[qualname]
