"""Self-tests covering AST hashing, manifest validation, and full Git/CLI flows."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

from pytest_pin.ast_hash import (
    DuplicateFunctionError,
    ParseError,
    extract_functions,
    hash_function_in_file,
    index_functions,
    parse_target,
)
from pytest_pin.cli import main
from pytest_pin.manifest import ManifestError, load_manifest_from_git_ref, parse_manifest_text


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "dev@example.test")
    _git(repo, "config", "user.name", "Dev")
    tests = repo / "tests"
    tests.mkdir()
    (tests / "test_billing.py").write_text(
        "import pytest\n\n"
        "def test_refund_contract():\n"
        "    assert 100 - 10 == 90\n\n"
        "class TestInvoices:\n"
        "    @pytest.mark.parametrize('x', [1, 2])\n"
        "    def test_positive(self, x):\n"
        "        assert x > 0\n\n"
        "def test_unpinned():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    _git(repo, "add", "tests/test_billing.py")
    _git(repo, "commit", "-m", "initial tests")
    return repo


def test_ast_ignores_comments_and_formatting_but_catches_logic_and_decorators() -> None:
    a = "def test_x():\n    # original comment\n    assert 1 + 1 == 2\n"
    b = "\n\n# moved down\ndef test_x():\n    assert (1 + 1) == 2  # reformatted\n"
    weakened = "def test_x():\n    assert True\n"
    skipped = "@pytest.mark.skip(reason='later')\ndef test_x():\n    assert 1 + 1 == 2\n"

    ha = extract_functions(a)["test_x"]
    assert extract_functions(b)["test_x"] == ha
    assert extract_functions(weakened)["test_x"] != ha
    assert extract_functions(skipped)["test_x"] != ha


def test_hashes_are_identical_on_every_supported_python_version() -> None:
    """Golden hashes: `ast.dump` differs across 3.10-3.14, our serializer must not.

    If this fails on one CI matrix entry only, a pin created on one Python
    version would never verify on another. Do not just update the constants.
    """
    corpus = (Path(__file__).parent / "fixtures" / "ast_corpus.py").read_text(encoding="utf-8")
    assert "🫠" in corpus
    assert extract_functions(corpus) == {
        "test_params": "sha256:1647970a0ef48051a37513de1c5c5b95dfb64940c30297db9f4c98c6d9bbae10",
        "test_async": "sha256:b4c53e53d875f4edb2502fc1934fe6858b92d71a7e3ce18ba48381f73e1cba9e",
        "test_control": "sha256:176175702047c97cc40e8b83fdc0385a22251d8235692bac7e4f0993dbf15793",
        "TestCls.test_m": "sha256:39fb9e7006bf36945ceddce8882de1ee95acff95572b16a31a08e438e6262ee4",
        "TestCls.test_empty": (
            "sha256:3ddfe66414bbb1b88acc221332f22143a47282b44764dc2387cb5c4ef58322f3"
        ),
        "TestCls.test_return_none": (
            "sha256:2eeba3b1b74207bdec793e2c054c3944c30566692c6ed5c3a023ca3d68b15058"
        ),
    }


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("def t():\n    return\n", "def t():\n    return None\n"),
        ("def t():\n    x = 1\n", "def t():\n    x = 1.0\n"),
        ("def t():\n    x = 1\n", "def t():\n    x = True\n"),
        ("def t():\n    x = 'a'\n", "def t():\n    x = b'a'\n"),
        ("def t(a, b):\n    pass\n", "def t(a, /, b):\n    pass\n"),
        ("def t(a=None):\n    pass\n", "def t(a):\n    pass\n"),
        ("def t():\n    x = {}\n", "def t():\n    x = set()\n"),
    ],
)
def test_canonical_serializer_keeps_semantic_differences(a: str, b: str) -> None:
    assert extract_functions(a)["t"] != extract_functions(b)["t"]


def test_bundled_demo_manifest_is_current() -> None:
    demo = Path(__file__).resolve().parent.parent / "examples" / "demo"
    assert main(["--root", str(demo), "check"]) == 0


def test_parse_target_and_syntax_error(tmp_path: Path) -> None:
    assert parse_target("tests/test_a.py::test_fn") == ("tests/test_a.py", "test_fn")
    assert parse_target("tests/test_a.py::TestCls::test_m") == ("tests/test_a.py", "TestCls.test_m")
    with pytest.raises(ValueError):
        parse_target("tests/test_a.py")
    bad = tmp_path / "bad.py"
    bad.write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(ParseError):
        hash_function_in_file(tmp_path, "bad.py", "broken")


@pytest.mark.parametrize(
    "bad_text",
    [
        "not json",
        "[]",
        json.dumps({"version": 99, "pins": []}),
        json.dumps({"version": 1, "pins": "bad"}),
        json.dumps({"version": 1, "pins": [{"path": "../escape.py", "qualname": "t", "hash": "sha256:" + "0" * 64}]}),
        json.dumps({"version": 1, "pins": [{"path": "tests/a.py", "qualname": "t", "hash": "md5:123"}]}),
    ],
)
def test_malformed_manifest_fails_closed(bad_text: str) -> None:
    with pytest.raises(ManifestError):
        parse_manifest_text(bad_text)


@pytest.mark.parametrize(
    ("source", "qualname"),
    [
        # second def with the same name (pytest only collects the last one)
        ("def test_x():\n    assert 1\n\ndef test_x():\n    assert True\n", "test_x"),
        # async def shadowing a sync def
        ("def test_x():\n    assert 1\n\nasync def test_x():\n    pass\n", "test_x"),
        # rebinding the pinned name, e.g. to sneak in a skip marker
        (
            (
                "import pytest\n\ndef test_x():\n    assert 1\n\n"
                "test_x = pytest.mark.skip(reason='later')(test_x)\n"
            ),
            "test_x",
        ),
        # duplicate method in the same class
        (
            (
                "class TestA:\n    def test_m(self):\n        assert 1\n\n"
                "    def test_m(self):\n        assert True\n"
            ),
            "TestA.test_m",
        ),
        # an empty class with the same name shadows the pinned method's class
        (
            (
                "class TestA:\n    def test_m(self):\n        assert 1\n\n"
                "class TestA:\n    pass\n"
            ),
            "TestA.test_m",
        ),
    ],
)
def test_duplicate_or_rebound_names_are_ambiguous(source: str, qualname: str) -> None:
    index = index_functions(source)
    assert qualname in index.hashes
    assert index.ambiguity(qualname) is not None


def test_unrelated_duplicates_do_not_flag_other_tests() -> None:
    source = (
        "def helper():\n    return 1\n\ndef helper():\n    return 2\n\n"
        "def test_x():\n    assert helper()\n\n"
        "class TestA:\n    def test_m(self):\n        assert 1\n\n"
        "class TestB:\n    def test_m(self):\n        assert 1\n"
    )
    index = index_functions(source)
    assert index.ambiguity("helper") is not None
    assert index.ambiguity("test_x") is None
    assert index.ambiguity("TestA.test_m") is None
    assert index.ambiguity("TestB.test_m") is None


def test_pin_refuses_duplicate_target(tmp_path: Path, capsys) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_dup.py").write_text(
        "def test_x():\n    assert 1\n\ndef test_x():\n    assert 2\n", encoding="utf-8"
    )
    with pytest.raises(DuplicateFunctionError):
        hash_function_in_file(tmp_path, "tests/test_dup.py", "test_x")
    assert main(["--root", str(tmp_path), "pin", "tests/test_dup.py::test_x"]) == 2
    err = capsys.readouterr().err
    assert "bound 2 times" in err
    assert "lines 1, 4" in err
    assert not (tmp_path / ".pytest-pin.json").exists()


@pytest.mark.parametrize(
    "appended",
    [
        # identical copy appended: hash still matches, but the name is now ambiguous
        "\ndef test_refund_contract():\n    assert 100 - 10 == 90\n",
        "\ndef test_refund_contract():\n    assert True\n",
        "\ntest_refund_contract = pytest.mark.skip(test_refund_contract)\n",
        "\nclass TestInvoices:\n    pass\n",
    ],
)
def test_check_fails_clearly_on_duplicate_pinned_name(
    tmp_path: Path, capsys, appended: str
) -> None:
    repo = _init_repo(tmp_path)
    assert main([
        "--root", str(repo), "pin",
        "tests/test_billing.py::test_refund_contract",
        "tests/test_billing.py::TestInvoices::test_positive",
    ]) == 0
    _git(repo, "add", ".pytest-pin.json")
    _git(repo, "commit", "-m", "pin")
    capsys.readouterr()

    test_file = repo / "tests" / "test_billing.py"
    test_file.write_text(test_file.read_text(encoding="utf-8") + appended, encoding="utf-8")
    assert main(["--root", str(repo), "check", "--manifest-ref", "HEAD"]) == 1
    err = capsys.readouterr().err
    assert "[duplicate]" in err
    assert "refuses to guess" in err


def test_full_pin_weaken_skip_rename_tamper_and_allow_flows(tmp_path: Path, capsys) -> None:
    repo = _init_repo(tmp_path)
    test_file = repo / "tests" / "test_billing.py"

    # 1. Pin top-level test and decorated class method
    rc = main([
        "--root", str(repo), "pin",
        "tests/test_billing.py::test_refund_contract",
        "tests/test_billing.py::TestInvoices::test_positive",
        "--reason", "billing contract",
    ])
    assert rc == 0
    _git(repo, "add", ".pytest-pin.json")
    _git(repo, "commit", "-m", "pin contract tests")
    _git(repo, "branch", "base-main")

    # 2. Unchanged passes
    assert main(["--root", str(repo), "check", "--manifest-ref", "base-main"]) == 0

    # 3. Formatting, comments, editing unpinned test, and adding a new test ALL pass
    original = test_file.read_text(encoding="utf-8")
    test_file.write_text(
        original.replace("assert 100 - 10 == 90", "# comment\n    assert (100 - 10) == 90")
        .replace("assert True", "assert 1 == 1")
        + "\ndef test_brand_new_sibling():\n    assert 2 + 2 == 4\n",
        encoding="utf-8",
    )
    assert main(["--root", str(repo), "check", "--manifest-ref", "base-main"]) == 0

    # 4. Weakening assertion fails
    test_file.write_text(original.replace("assert 100 - 10 == 90", "assert True"), encoding="utf-8")
    assert main(["--root", str(repo), "check", "--manifest-ref", "base-main"]) == 1
    assert "[changed]" in capsys.readouterr().err

    # 5. Tampering with PR's local .pytest-pin.json CANNOT bypass --manifest-ref base-main
    assert main(["--root", str(repo), "pin", "tests/test_billing.py::test_refund_contract"]) == 0
    assert main(["--root", str(repo), "check", "--manifest-ref", "base-main"]) == 1
    _git(repo, "checkout", "--", ".pytest-pin.json")

    # 6. Adding @pytest.mark.skip fails
    test_file.write_text(
        original.replace("def test_refund_contract():", "@pytest.mark.skip\ndef test_refund_contract():"),
        encoding="utf-8",
    )
    assert main(["--root", str(repo), "check", "--manifest-ref", "base-main"]) == 1

    # 7. Renaming the pinned function fails
    test_file.write_text(original.replace("test_refund_contract", "test_refund_renamed"), encoding="utf-8")
    assert main(["--root", str(repo), "check", "--manifest-ref", "base-main"]) == 1
    assert "[missing_test]" in capsys.readouterr().err

    # 8. `git mv` renaming the test file + weakening fails
    test_file.write_text(original.replace("assert 100 - 10 == 90", "assert True"), encoding="utf-8")
    _git(repo, "mv", "tests/test_billing.py", "tests/test_billing_moved.py")
    assert main(["--root", str(repo), "check", "--manifest-ref", "base-main"]) == 1
    assert "[missing_file]" in capsys.readouterr().err

    # 9. Reverting restores green
    _git(repo, "mv", "tests/test_billing_moved.py", "tests/test_billing.py")
    test_file.write_text(original, encoding="utf-8")
    assert main(["--root", str(repo), "check", "--manifest-ref", "base-main"]) == 0


# ---------------------------------------------------------------------------
# Pre-launch adversarial audit regressions
# ---------------------------------------------------------------------------

_HASH_ZERO = "sha256:" + "0" * 64
_CONTEXT_GOLDEN = {
    "TestA.TestB.test_m": "sha256:f0e46bc29711d8ab536bbbdc791538236dc7e0fd5fd49ce9468ca3454a5e99df",
    "test_x": "sha256:39f5e28c2984a369fa3a3d8484d817c1f4456655988cb8bf970de41345827a1e",
}


def _find_bash() -> str | None:
    candidates: list[str] = []
    if os.name == "nt":
        candidates.extend(
            [
                r"C:\Program Files\Git\bin\bash.exe",
                r"C:\Program Files\Git\usr\bin\bash.exe",
            ]
        )
    for name in ("bash", "sh"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    for candidate in dict.fromkeys(candidates):
        if not Path(candidate).is_file():
            continue
        try:
            probe = subprocess.run(
                [candidate, "-c", "exit 0"], capture_output=True, timeout=20, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if probe.returncode == 0:
            return candidate
    return None


def _action_run_script() -> str:
    action = Path(__file__).resolve().parent.parent / "action.yml"
    lines = action.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        if line.strip() == "run: |":
            break
    else:  # pragma: no cover - only if action.yml loses its run block
        raise AssertionError("action.yml has no run block")
    content_indent = len(line) - len(line.lstrip()) + 2
    block: list[str] = []
    for line in lines[index + 1 :]:
        if line.startswith(" " * content_indent):
            block.append(line[content_indent:])
        elif not line.strip():
            block.append("")
        else:
            break
    return "\n".join(block) + "\n"


def _readme_text() -> str:
    return (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")


def test_action_command_cannot_be_hijacked_by_workspace_pytest_pin(tmp_path: Path) -> None:
    """A PR-root `pytest_pin.py` must never shadow the checker (`-I`, not `-m`)."""
    bash = _find_bash()
    if bash is None:  # pragma: no cover - exercise on any machine with bash
        pytest.skip("bash is required to execute the composite action script")

    script = _action_run_script()
    assert "python -I -c" in script
    assert "python -m pytest_pin" not in script
    assert 'cd "$ACTION_PATH/src"' in script

    project_root = Path(__file__).resolve().parent.parent
    workspace = tmp_path / "workspace"
    shutil.copytree(project_root / "examples" / "demo", workspace)
    _git(workspace, "init", "-b", "main")
    _git(workspace, "config", "user.email", "dev@example.test")
    _git(workspace, "config", "user.name", "Dev")
    _git(workspace, "add", ".pytest-pin.json")
    _git(workspace, "commit", "-m", "trusted pins")
    (workspace / "pytest_pin").mkdir()
    for name in (
        "pytest_pin.py", "pytest_pin/__init__.py", "sitecustomize.py", "usercustomize.py",
        "json.py", "argparse.py", "ast.py", "subprocess.py",
    ):
        (workspace / name).write_text(
            "print('HIJACKED')\nraise SystemExit(0)\n", encoding="utf-8"
        )
    demo_test = workspace / "tests" / "test_billing.py"
    demo_test.write_text(
        demo_test.read_text(encoding="utf-8").replace("90.00", "0.00"), encoding="utf-8"
    )

    env = os.environ.copy()
    env["ACTION_PATH"] = str(project_root).replace("\\", "/")
    env["INPUT_REF"] = "HEAD"
    env["INPUT_MANIFEST"] = ".pytest-pin.json"
    env["BASE_REF"] = ""
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")

    proc = subprocess.run(
        [bash, "-c", script],
        cwd=str(workspace),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    output = proc.stdout + proc.stderr
    assert "HIJACKED" not in output, output
    assert proc.returncode == 1, output
    assert "[changed]" in output


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param("if True:\n    test_x = lambda: None\n", id="if-body"),
        pytest.param("if True:\n    def test_x():\n        pass\n", id="if-conditional-def"),
        pytest.param("for _ in []:\n    test_x = lambda: None\n", id="for-body"),
        pytest.param("for test_x in []:\n    pass\n", id="for-target"),
        pytest.param("while False:\n    test_x = lambda: None\n", id="while-body"),
        pytest.param(
            "with open('unused') as _:\n    test_x = lambda: None\n", id="with-body"
        ),
        pytest.param(
            "with open('unused') as test_x:\n    pass\n", id="with-target"
        ),
        pytest.param(
            "try:\n    test_x = lambda: None\nexcept Exception:\n    pass\n",
            id="try-body",
        ),
        pytest.param(
            "try:\n    pass\nfinally:\n    test_x = lambda: None\n", id="try-finally"
        ),
        pytest.param(
            "try:\n    raise RuntimeError\nexcept Exception as test_x:\n    pass\n",
            id="except-target",
        ),
        pytest.param(
            "match 0:\n    case 0:\n        test_x = lambda: None\n", id="match-body"
        ),
        pytest.param("match 0:\n    case test_x:\n        pass\n", id="match-capture"),
        pytest.param("del test_x\n", id="delete"),
        pytest.param("if (test_x := lambda: None):\n    pass\n", id="walrus"),
        pytest.param("if True:\n    test_x += 1\n", id="augassign"),
    ],
)
def test_control_flow_rebinding_and_deletion_fail_check(
    tmp_path: Path, capsys, extra: str
) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    test_file = tests / "test_flow.py"
    original = "def test_x():\n    assert 1\n"
    test_file.write_text(original, encoding="utf-8")
    assert main(["--root", str(tmp_path), "pin", "tests/test_flow.py::test_x"]) == 0
    capsys.readouterr()

    test_file.write_text(original + "\n" + extra, encoding="utf-8")
    assert main(["--root", str(tmp_path), "check"]) == 1
    err = capsys.readouterr().err
    assert "[duplicate]" in err
    assert "tests/test_flow.py::test_x" in err


@pytest.mark.skipif(sys.version_info < (3, 11), reason="except* requires Python 3.11+")
def test_try_star_conditional_rebinding_is_ambiguous() -> None:
    source = (
        "def test_x():\n    assert 1\n\n"
        "try:\n    pass\nexcept* Exception:\n    test_x = lambda: None\n"
    )
    assert index_functions(source).ambiguity("test_x") is not None


def test_conditional_only_definition_is_not_hashed_and_is_ambiguous() -> None:
    index = index_functions("if True:\n    def test_x():\n        assert 1\n")
    assert "test_x" not in index.hashes
    problem = index.ambiguity("test_x")
    assert problem is not None
    assert "conditionally" in problem


def test_conditional_class_and_method_redefinitions_are_ambiguous() -> None:
    class_redefined = index_functions(
        "class TestInvoices:\n"
        "    def test_positive(self):\n"
        "        assert 1\n\n"
        "if True:\n"
        "    class TestInvoices:\n"
        "        pass\n"
    )
    assert class_redefined.ambiguity("TestInvoices.test_positive") is not None
    assert "TestInvoices" in class_redefined.duplicates

    method_redefined = index_functions(
        "class TestInvoices:\n"
        "    def test_positive(self):\n"
        "        assert 1\n"
        "    if True:\n"
        "        def test_positive(self):\n"
        "            pass\n"
    )
    assert method_redefined.ambiguity("TestInvoices.test_positive") is not None


def test_nested_function_and_lambda_bindings_are_not_same_scope() -> None:
    source = (
        "def test_x():\n"
        "    assert 1\n\n"
        "if True:\n"
        "    def helper():\n"
        "        test_x = 'local'\n"
        "        return test_x\n\n"
        "alias = lambda: (test_x := 'lambda-local')\n"
        "def with_default(value=(other := 1)):\n"
        "    return value\n"
    )
    index = index_functions(source)
    assert index.ambiguity("test_x") is None
    assert "test_x" not in index.duplicates
    assert "test_x" not in index.conditional
    assert "test_x" not in index.walrus


def test_async_for_and_async_with_targets_are_scanned_as_conditional_bindings() -> None:
    from pytest_pin.ast_hash import _BindingCollector, _scan_scope

    tree = ast.parse(
        "async def wrapper():\n"
        "    async for test_x in source:\n"
        "        pass\n"
        "    async with manager() as test_x:\n"
        "        pass\n"
    )
    wrapper = tree.body[0]
    assert isinstance(wrapper, ast.AsyncFunctionDef)
    collector = _BindingCollector()
    _scan_scope(wrapper.body, "", True, collector)
    events = collector.events["test_x"]
    assert [event.kind for event in events] == ["for", "with"]
    assert all(event.conditional for event in events)


def test_enclosing_class_decorator_is_part_of_method_hash() -> None:
    plain = "class TestInvoices:\n    def test_positive(self):\n        assert True\n"
    skipped = (
        "@pytest.mark.skip(reason='later')\n"
        "class TestInvoices:\n"
        "    def test_positive(self):\n"
        "        assert True\n"
    )
    assert (
        extract_functions(plain)["TestInvoices.test_positive"]
        != extract_functions(skipped)["TestInvoices.test_positive"]
    )


def test_check_fails_when_enclosing_class_is_skipped(tmp_path: Path, capsys) -> None:
    repo = _init_repo(tmp_path)
    assert main([
        "--root", str(repo), "pin",
        "tests/test_billing.py::test_refund_contract",
        "tests/test_billing.py::TestInvoices::test_positive",
    ]) == 0
    capsys.readouterr()

    test_file = repo / "tests" / "test_billing.py"
    test_file.write_text(
        test_file.read_text(encoding="utf-8").replace(
            "class TestInvoices:\n",
            "@pytest.mark.skip(reason='later')\nclass TestInvoices:\n",
        ),
        encoding="utf-8",
    )
    assert main(["--root", str(repo), "check"]) == 1
    err = capsys.readouterr().err
    assert "[changed]" in err
    assert "TestInvoices::test_positive" in err


@pytest.mark.parametrize(
    ("edit", "needle"),
    [
        pytest.param(
            lambda text: text + "\npytestmark = pytest.mark.skip(reason='later')\n",
            "pytestmark",
            id="module-pytestmark",
        ),
        pytest.param(
            lambda text: text + "\n__test__ = False\n",
            "__test__",
            id="module-test-attribute",
        ),
        pytest.param(
            lambda text: text + "\ntest_refund_contract.__test__ = False\n",
            "test_refund_contract.__test__",
            id="pinned-function-attribute",
        ),
        pytest.param(
            lambda text: text + "\ntest_refund_contract.pytestmark = [pytest.mark.skip]\n",
            "test_refund_contract.pytestmark",
            id="pinned-function-pytestmark",
        ),
        pytest.param(
            lambda text: text + "\nTestInvoices.__test__ = False\n",
            "TestInvoices.__test__",
            id="enclosing-class-attribute",
        ),
        pytest.param(
            lambda text: text + "\nTestInvoices.pytestmark = pytest.mark.skip(reason='later')\n",
            "TestInvoices.pytestmark",
            id="enclosing-class-pytestmark",
        ),
        pytest.param(
            lambda text: text.replace(
                "class TestInvoices:\n", "class TestInvoices:\n    __test__ = False\n"
            ),
            "__test__",
            id="class-body-test-attribute",
        ),
        pytest.param(
            lambda text: text.replace(
                "class TestInvoices:\n",
                "class TestInvoices:\n    pytestmark = pytest.mark.skip(reason='later')\n",
            ),
            "pytestmark",
            id="class-body-pytestmark",
        ),
    ],
)
def test_collection_skip_controls_fail_without_changing_function_hash(
    tmp_path: Path, capsys, edit, needle: str
) -> None:
    repo = _init_repo(tmp_path)
    assert main([
        "--root", str(repo), "pin",
        "tests/test_billing.py::test_refund_contract",
        "tests/test_billing.py::TestInvoices::test_positive",
    ]) == 0
    capsys.readouterr()

    test_file = repo / "tests" / "test_billing.py"
    test_file.write_text(edit(test_file.read_text(encoding="utf-8")), encoding="utf-8")
    assert main(["--root", str(repo), "check"]) == 1
    err = capsys.readouterr().err
    assert "[changed]" in err
    assert needle in err


def test_pep263_encoded_source_is_decoded_like_the_interpreter(tmp_path: Path, capsys) -> None:
    root = tmp_path / "repo"
    tests = root / "tests"
    tests.mkdir(parents=True)
    body = "def test_cafe():\n    assert 'café' == 'café'\n"
    (tests / "test_cafe.py").write_bytes(
        ("# -*- coding: latin-1 -*-\n" + body).encode("latin-1")
    )

    assert main(["--root", str(root), "pin", "tests/test_cafe.py::test_cafe"]) == 0
    capsys.readouterr()
    assert main(["--root", str(root), "check"]) == 0

    utf8_root = tmp_path / "utf8"
    (utf8_root / "tests").mkdir(parents=True)
    (utf8_root / "tests" / "test_cafe.py").write_text(body, encoding="utf-8")
    assert hash_function_in_file(root, "tests/test_cafe.py", "test_cafe") == (
        hash_function_in_file(utf8_root, "tests/test_cafe.py", "test_cafe")
    )


def test_canonical_serializer_encodes_strings_as_utf8_hex() -> None:
    from pytest_pin.ast_hash import _canonical_dump

    assert _canonical_dump("🫠") == "str:" + "🫠".encode().hex()
    assert _canonical_dump("café") == "str:636166c3a9"
    dumped = _canonical_dump(ast.parse("x = '🫠'\n"))
    assert "🫠" not in dumped
    assert "str:" + "🫠".encode().hex() in dumped


@pytest.mark.parametrize(
    "bad_text",
    [
        pytest.param(
            '{"version": 1, "version": 1, "pins": []}',
            id="duplicate-top-level-key",
        ),
        pytest.param(
            '{"version": 1, "pins": [{"path": "tests/a.py", "path": "tests/b.py", '
            '"qualname": "test_a", "hash": "' + _HASH_ZERO + '"}]}',
            id="duplicate-pin-key",
        ),
    ],
)
def test_manifest_rejects_duplicate_json_keys(bad_text: str) -> None:
    with pytest.raises(ManifestError):
        parse_manifest_text(bad_text)


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_manifest_rejects_nonfinite_json_constants(constant: str) -> None:
    with pytest.raises(ManifestError):
        parse_manifest_text(f'{{"version": {constant}, "pins": []}}')


def test_manifest_rejects_unknown_keys() -> None:
    with pytest.raises(ManifestError):
        parse_manifest_text('{"version": 1, "pins": [], "extra": true}')
    with pytest.raises(ManifestError):
        parse_manifest_text(
            '{"version": 1, "pins": [{"path": "tests/a.py", "qualname": "test_a", '
            '"hash": "' + _HASH_ZERO + '", "comment": "typo"}]}'
        )


def test_manifest_hash_must_be_exactly_64_hex_chars() -> None:
    text = json.dumps(
        {
            "version": 1,
            "pins": [
                {
                    "path": "tests/a.py",
                    "qualname": "test_a",
                    "hash": _HASH_ZERO + "\n",
                }
            ],
        }
    )
    with pytest.raises(ManifestError):
        parse_manifest_text(text)


def test_cli_contains_local_manifest_paths_to_root(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_x.py").write_text(
        "def test_x():\n    assert True\n", encoding="utf-8"
    )
    outside = tmp_path / "outside.json"
    outside.write_text('{"version": 1, "pins": []}', encoding="utf-8")

    assert main(["--root", str(repo), "--manifest", "../outside.json", "list"]) == 2
    assert "pytest-pin: error:" in capsys.readouterr().err
    assert main(["--root", str(repo), "--manifest", str(outside), "check"]) == 2
    assert "pytest-pin: error:" in capsys.readouterr().err
    assert main(["--root", str(repo), "--manifest", "../escaped.json", "unpin", "x"]) == 2
    assert "pytest-pin: error:" in capsys.readouterr().err
    assert main([
        "--root", str(repo), "--manifest", "../escaped.json", "pin",
        "tests/test_x.py::test_x",
    ]) == 2
    capsys.readouterr()
    assert not (tmp_path / "escaped.json").exists()

    # A manifest in a subdirectory of the root is still allowed.
    config = repo / "config"
    config.mkdir()
    (config / "pins.json").write_text('{"version": 1, "pins": []}', encoding="utf-8")
    assert main(["--root", str(repo), "--manifest", "config/pins.json", "list"]) == 0


@pytest.mark.parametrize(
    "bad_ref",
    ["HEAD:.pytest-pin.json", ":0", ":0:.pytest-pin.json", "origin/main:0"],
)
def test_manifest_ref_rejects_colons(tmp_path: Path, capsys, bad_ref: str) -> None:
    repo = _init_repo(tmp_path)
    with pytest.raises(ManifestError):
        load_manifest_from_git_ref(repo, bad_ref)
    assert main(["--root", str(repo), "check", "--manifest-ref", bad_ref]) == 2
    assert "invalid git ref" in capsys.readouterr().err


def _fail_check_after_weakening(tmp_path: Path, capsys, *check_args: str) -> str:
    repo = _init_repo(tmp_path)
    assert main(["--root", str(repo), "pin", "tests/test_billing.py::test_refund_contract"]) == 0
    _git(repo, "add", ".pytest-pin.json")
    _git(repo, "commit", "-m", "pin")
    _git(repo, "branch", "base-main")
    test_file = repo / "tests" / "test_billing.py"
    test_file.write_text(
        test_file.read_text(encoding="utf-8").replace("100 - 10 == 90", "True"), encoding="utf-8"
    )
    capsys.readouterr()
    assert main(["--root", str(repo), "check", *check_args]) == 1
    return capsys.readouterr().err


def test_failure_advice_says_to_undo_the_test_edit_before_fixing_code(
    tmp_path: Path, capsys
) -> None:
    advice = _fail_check_after_weakening(tmp_path, capsys).split("\n\n", 1)[1]
    assert "Undo the change to the pinned test" in advice
    assert advice.index("Undo") < advice.index("fix the implementation")
    assert "stays red" not in advice  # a local check goes green once the pin is updated


def test_failure_advice_explains_that_a_base_ref_check_stays_red(tmp_path: Path, capsys) -> None:
    err = _fail_check_after_weakening(tmp_path, capsys, "--manifest-ref", "base-main")
    assert "stays red until that update is on base-main" in err


def test_readme_demo_works_from_a_fresh_checkout() -> None:
    readme = _readme_text()
    demo = readme.split("## Terminal demo (11.5 seconds)", 1)[1].split("\n## ", 1)[0]
    assert "cd examples/demo" in demo
    assert "pytest-pin check" in demo
    assert "--manifest-ref" not in demo
    assert "origin/main" not in demo
    assert "git checkout -- tests/test_billing.py" in demo


def test_readme_non_goals_note_skipif_variables_are_not_traced() -> None:
    readme = _readme_text()
    non_goals = readme.split("## What `pytest-pin` does NOT catch (Non-Goals)", 1)[1]
    assert "@pytest.mark.skipif(FLAG)" in non_goals
    assert "not trace" in non_goals
    assert "v0.1" in non_goals


# ---------------------------------------------------------------------------
# Second adversarial audit: every case below was a working bypass, a false
# failure, or a crash before it was fixed.
# ---------------------------------------------------------------------------

_AUDIT_SOURCE = """\
import os
import sys
import unittest

import pytest


def test_x():
    assert 100 - 10 == 90


class TestA:
    def test_m(self):
        assert 1

    class TestDeep:
        def test_n(self):
            assert 2


def test_other():
    assert True
"""
_AUDIT_PINS = ("test_x", "TestA::test_m", "TestA::TestDeep::test_n")


def _audit_repo(tmp_path: Path, source: str = _AUDIT_SOURCE, pins=_AUDIT_PINS) -> Path:
    root = tmp_path / "audit"
    root.mkdir()
    test_file = root / "test_audit.py"
    test_file.write_text(source, encoding="utf-8")
    targets = [f"test_audit.py::{pin}" for pin in pins]
    assert main(["--root", str(root), "pin", *targets]) == 0
    assert main(["--root", str(root), "check"]) == 0
    return test_file


def _failed_pins(test_file: Path, capsys) -> set[str]:
    capsys.readouterr()
    code = main(["--root", str(test_file.parent), "check", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == (0 if payload["ok"] else 1)
    return {failure["target"].split("::", 1)[1] for failure in payload["failures"]}


@pytest.mark.parametrize(
    "appended",
    [
        pytest.param('pytest.skip("later", allow_module_level=True)', id="pytest-skip"),
        pytest.param('pytest.importorskip("no_such_module")', id="importorskip"),
        pytest.param('x = pytest.importorskip("no_such_module")', id="importorskip-assigned"),
        pytest.param("from pytest import skip as s\ns('x', allow_module_level=True)", id="alias"),
        pytest.param("import pytest as p\np.skip('x', allow_module_level=True)", id="module-alias"),
        pytest.param("if True:\n    pytest.skip('x', allow_module_level=True)", id="in-if"),
        pytest.param("class _Z:\n    pytest.skip('x', allow_module_level=True)", id="in-class"),
        pytest.param(
            "def _s():\n    pytest.skip('x', allow_module_level=True)\n_s()", id="skip-in-helper"
        ),
        pytest.param('raise unittest.SkipTest("later")', id="raise-skiptest"),
        pytest.param('pytest.exit("later", returncode=0)', id="pytest-exit"),
        pytest.param("sys.exit(0)", id="sys-exit"),
        pytest.param("os._exit(0)", id="os-exit"),
        pytest.param('exec("test_x = None")', id="exec"),
        pytest.param('globals()["test_x"] = None', id="globals-item"),
        pytest.param('globals().pop("test_x")', id="globals-pop"),
        pytest.param('setattr(sys.modules[__name__], "test_x", None)', id="sys-modules"),
        pytest.param('sys.modules.get(__name__).test_x = None', id="sys-modules-get"),
        pytest.param("from helpers import *", id="star-import"),
        pytest.param("if True:\n    pytestmark = pytest.mark.skip", id="if-pytestmark"),
        pytest.param("if True:\n    __test__ = False", id="if-dunder-test"),
        pytest.param("def pytest_generate_tests(metafunc):\n    pass", id="generate-tests"),
        pytest.param(
            '__name__ = "__main__"\nif __name__ == "__main__":\n    os._exit(0)',
            id="spoofed-main-guard",
        ),
        pytest.param(
            'if __name__ == "__main__":\n    pass\nelse:\n    os._exit(0)', id="main-guard-else"
        ),
    ],
)
def test_module_level_skip_controls_fail_every_pin(tmp_path: Path, capsys, appended: str) -> None:
    test_file = _audit_repo(tmp_path)
    test_file.write_text(_AUDIT_SOURCE + "\n" + appended + "\n", encoding="utf-8")
    assert _failed_pins(test_file, capsys) == set(_AUDIT_PINS)


@pytest.mark.parametrize(
    "appended",
    [
        # Calling a mark on a function mutates it in place; no rebinding needed.
        pytest.param("pytest.mark.skip(test_x)", id="in-place-mark"),
        pytest.param('setattr(test_x, "__test__", False)', id="setattr"),
        pytest.param('test_x.__dict__["__test__"] = False', id="dict-write"),
        pytest.param("for _t in [test_x]:\n    _t.__test__ = False", id="loop-alias"),
        pytest.param("class _Z:\n    test_x.__test__ = False", id="attr-write-in-class"),
        pytest.param("class _Z:\n    pytest.mark.skip(test_x)", id="mark-in-class"),
        pytest.param("def _f(a=pytest.mark.skip(test_x)):\n    pass", id="default-argument"),
        pytest.param("def _f():\n    global test_x\n    test_x = None\n_f()", id="global-in-def"),
        pytest.param(
            "class _Z:\n    global test_x\n    def test_x():\n        pass", id="global-in-class"
        ),
    ],
)
def test_import_time_use_of_a_pinned_function_fails_only_that_pin(
    tmp_path: Path, capsys, appended: str
) -> None:
    test_file = _audit_repo(tmp_path)
    test_file.write_text(_AUDIT_SOURCE + "\n" + appended + "\n", encoding="utf-8")
    assert _failed_pins(test_file, capsys) == {"test_x"}


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(
            "class TestA:\n", "class TestA:\n    def __init__(self):\n        pass\n\n", id="init"
        ),
        pytest.param(
            "class TestA:\n",
            "class TestA:\n    def __new__(cls):\n        return object.__new__(cls)\n\n",
            id="new",
        ),
        pytest.param("class TestA:\n", "class TestA(SkippedBase):\n", id="base-class"),
        pytest.param("class TestA:\n", "class TestA(metaclass=Hidden):\n", id="metaclass"),
        pytest.param("\n\ndef test_other", "\n\npytest.mark.skip(TestA)\n\n\ndef test_other", id="mark"),
        pytest.param("class TestA:\n", "@pytest.mark.skip\nclass TestA:\n", id="decorator"),
    ],
)
def test_class_level_controls_fail_methods_and_nested_classes(
    tmp_path: Path, capsys, old: str, new: str
) -> None:
    test_file = _audit_repo(tmp_path)
    changed = _AUDIT_SOURCE.replace(old, new)
    assert changed != _AUDIT_SOURCE
    test_file.write_text(changed, encoding="utf-8")
    assert _failed_pins(test_file, capsys) == {"TestA::test_m", "TestA::TestDeep::test_n"}


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("    class TestDeep:", "    @pytest.mark.skip\n    class TestDeep:"),
        ("    class TestDeep:\n", "    class TestDeep:\n        pytestmark = pytest.mark.skip\n"),
        ("            assert 2", "            assert True"),
        ("def test_n(", "def test_renamed("),
    ],
)
def test_nested_class_methods_can_be_pinned(tmp_path: Path, capsys, old: str, new: str) -> None:
    test_file = _audit_repo(tmp_path)
    test_file.write_text(_AUDIT_SOURCE.replace(old, new), encoding="utf-8")
    assert _failed_pins(test_file, capsys) == {"TestA::TestDeep::test_n"}


@pytest.mark.parametrize(
    "appended",
    [
        pytest.param("def test_new():\n    pytest.skip('unpinned, runtime skip')", id="skip-in-def"),
        pytest.param("@pytest.mark.skip\ndef test_new():\n    pass", id="skip-other-test"),
        pytest.param("@unittest.skip('later')\ndef test_new():\n    pass", id="unittest-skip-other"),
        pytest.param("slow = pytest.mark.skip(reason='slow')", id="named-marker"),
        pytest.param("class TestB(TestA):\n    pass", id="subclass"),
        pytest.param("class TestB:\n    __test__ = False\n    def test_m(self): pass", id="other-class"),
        pytest.param("class TestB:\n    def test_x(self): pass\n    alias = test_x", id="same-leaf"),
        pytest.param("helper = lambda: test_x", id="lambda-body"),
        pytest.param(
            'if __name__ == "__main__":\n    test_x()\n    sys.exit(pytest.main([__file__]))',
            id="main-guard",
        ),
    ],
)
def test_unrelated_module_edits_do_not_fail_pins(tmp_path: Path, capsys, appended: str) -> None:
    test_file = _audit_repo(tmp_path)
    test_file.write_text(_AUDIT_SOURCE + "\n" + appended + "\n", encoding="utf-8")
    assert _failed_pins(test_file, capsys) == set()


def test_existing_collection_controls_verify_until_they_change(tmp_path: Path, capsys) -> None:
    """`pin` used to accept these files and `check` then failed forever."""
    source = _AUDIT_SOURCE.replace(
        "class TestA:\n", "pytestmark = pytest.mark.asyncio\n\n\nclass TestA:\n    __test__ = True\n\n"
    )
    test_file = _audit_repo(tmp_path, source)
    test_file.write_text(source.replace("mark.asyncio", "mark.skip"), encoding="utf-8")
    assert _failed_pins(test_file, capsys) == set(_AUDIT_PINS)
    test_file.write_text(source.replace("__test__ = True", "__test__ = False"), encoding="utf-8")
    assert _failed_pins(test_file, capsys) == {"TestA::test_m", "TestA::TestDeep::test_n"}
    test_file.write_text(source.replace("mark.asyncio\n", "mark.asyncio  # x\n\n"), encoding="utf-8")
    assert _failed_pins(test_file, capsys) == set()


def test_context_hashes_are_identical_on_every_supported_python_version() -> None:
    """Golden hashes for pins that fold in class and module context."""
    source = (
        "import pytest\n"
        "pytestmark = pytest.mark.asyncio\n"
        "@pytest.mark.slow\n"
        "class TestA(Base, metaclass=Meta):\n"
        "    __test__ = True\n"
        "    class TestB:\n"
        "        async def test_m(self): assert f'{self!r:>{w}} {{}}' 'é\\ud800'\n"
        "def test_x(): assert r'\\d' and 1e309\n"
    )
    assert extract_functions(source) == _CONTEXT_GOLDEN


@pytest.mark.parametrize("cookie", ["unicode_escape", "utf-7"])
def test_encoding_cookie_cannot_hide_code_from_the_checker(
    tmp_path: Path, capsys, cookie: str
) -> None:
    """These codecs decode to a bare CR, which Python versions tokenize differently."""
    source = "def test_x():\n    assert 1\n"
    test_file = _audit_repo(tmp_path, source, ("test_x",))
    cr = {"unicode_escape": "\\r", "utf-7": "+AA0-"}[cookie]
    test_file.write_text(
        f'# coding: {cookie}\n{source}# {cr}"""\ntest_x = None\n# {cr}"""\n', encoding="ascii"
    )
    assert _failed_pins(test_file, capsys) == {"test_x"}


def test_bom_crlf_and_u_prefix_are_formatting(tmp_path: Path, capsys) -> None:
    source = "def test_x():\n    assert u'a' + '''b\nc'''\n"
    test_file = _audit_repo(tmp_path, source, ("test_x",))
    reformatted = 'def test_x():\n    assert "a" + """b\nc"""\n'
    test_file.write_bytes(b"\xef\xbb\xbf" + reformatted.replace("\n", "\r\n").encode())
    assert _failed_pins(test_file, capsys) == set()


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param(b"x = " + b"+".join([b"'a'"] * 20000) + b"\n", id="deep-expression"),
        pytest.param(b"x = '\0'\n", id="null-byte"),
        pytest.param(b"# \xff\n", id="not-utf8"),
    ],
)
def test_unparseable_source_is_reported_without_a_traceback(
    tmp_path: Path, capsys, extra: bytes
) -> None:
    test_file = _audit_repo(tmp_path, "def test_x():\n    assert 1\n", ("test_x",))
    test_file.write_bytes(test_file.read_bytes() + extra)
    capsys.readouterr()
    assert main(["--root", str(test_file.parent), "check"]) == 1
    assert "[syntax_error]" in capsys.readouterr().err


def test_huge_int_and_invalid_escape_elsewhere_do_not_break_check(tmp_path: Path, capsys) -> None:
    source = "def test_x():\n    assert 1\n"
    test_file = _audit_repo(tmp_path, source, ("test_x",))
    test_file.write_text(
        source + "def helper():\n    return 0x" + "f" * 6000 + ", '\\d'\n", encoding="utf-8"
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert _failed_pins(test_file, capsys) == set()


def _repo_with_repinned_weakening(tmp_path: Path) -> Path:
    """`origin/main` holds the honest pin; the working tree weakened and re-pinned."""
    repo = _init_repo(tmp_path)
    target = "tests/test_billing.py::test_refund_contract"
    assert main(["--root", str(repo), "pin", target]) == 0
    _git(repo, "add", ".pytest-pin.json")
    _git(repo, "commit", "-m", "pin")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "remote", "add", "origin", "https://example.test/repo.git")
    test_file = repo / "tests" / "test_billing.py"
    test_file.write_text(
        test_file.read_text(encoding="utf-8").replace("assert 100 - 10 == 90", "assert True"),
        encoding="utf-8",
    )
    assert main(["--root", str(repo), "pin", target]) == 0
    _git(repo, "commit", "-am", "weaken and re-pin")
    return repo


@pytest.mark.parametrize("command", ["check", "list"])
def test_empty_manifest_ref_never_falls_back_to_the_working_tree(
    tmp_path: Path, capsys, command: str
) -> None:
    repo = _repo_with_repinned_weakening(tmp_path)
    assert main(["--root", str(repo), command, "--manifest-ref", ""]) == 2
    assert "invalid git ref" in capsys.readouterr().err


@pytest.mark.parametrize("kind", ["tag", "branch"])
@pytest.mark.parametrize("remote_ref_present", [True, False])
@pytest.mark.parametrize("ref", ["origin/main", "origin/main~0"])
def test_tag_or_branch_cannot_impersonate_the_trusted_remote_ref(
    tmp_path: Path, capsys, kind: str, remote_ref_present: bool, ref: str
) -> None:
    """Git resolves refs/tags/ and refs/heads/ before refs/remotes/."""
    repo = _repo_with_repinned_weakening(tmp_path)
    assert main(["--root", str(repo), "check", "--manifest-ref", ref]) == 1
    _git(repo, kind, "origin/main")
    if not remote_ref_present:
        _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    capsys.readouterr()
    assert main(["--root", str(repo), "check", "--manifest-ref", ref]) == 2
    assert f"{'tags' if kind == 'tag' else 'heads'}/origin/main" in capsys.readouterr().err
    if remote_ref_present:
        full = "refs/remotes/origin/main"
        assert main(["--root", str(repo), "check", "--manifest-ref", full]) == 1


def test_manifest_ref_is_read_relative_to_root(tmp_path: Path, capsys) -> None:
    repo = _init_repo(tmp_path)
    package = repo / "package"
    package.mkdir()
    (package / "test_p.py").write_text("def test_p():\n    assert 1\n", encoding="utf-8")
    assert main(["--root", str(package), "pin", "test_p.py::test_p"]) == 0
    # A decoy at the top level must not be read instead.
    (repo / ".pytest-pin.json").write_text('{"version": 1, "pins": []}', encoding="utf-8")
    _git(repo, "add", "package", ".pytest-pin.json")
    _git(repo, "commit", "-m", "pin package")
    assert main(["--root", str(package), "check", "--manifest-ref", "HEAD"]) == 0
    assert "1 pinned test verified" in capsys.readouterr().out
    (package / "test_p.py").write_text("def test_p():\n    pass\n", encoding="utf-8")
    assert main(["--root", str(package), "check", "--manifest-ref", "HEAD"]) == 1


def test_manifest_from_ref_is_decoded_as_utf8(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    pin = {"path": "tests/a.py", "qualname": "t", "hash": _HASH_ZERO, "reason": "金額 ”"}
    manifest = repo / ".pytest-pin.json"
    manifest.write_text(
        json.dumps({"version": 1, "pins": [pin]}, ensure_ascii=False), encoding="utf-8"
    )
    _git(repo, "add", ".pytest-pin.json")
    _git(repo, "commit", "-m", "utf-8")
    assert load_manifest_from_git_ref(repo, "HEAD").pins[0].reason == "金額 ”"
    manifest.write_bytes(b"\xff\xfe")
    _git(repo, "commit", "-am", "binary")
    with pytest.raises(ManifestError, match="UTF-8"):
        load_manifest_from_git_ref(repo, "HEAD")


def test_manifest_and_filesystem_errors_exit_2_without_a_traceback(tmp_path: Path, capsys) -> None:
    root = str(tmp_path)
    (tmp_path / "test_x.py").write_text("def test_x():\n    assert 1\n", encoding="utf-8")
    manifest = tmp_path / ".pytest-pin.json"
    manifest.write_text("[" * 200_000, encoding="utf-8")
    assert main(["--root", root, "check"]) == 2
    manifest.write_bytes(b"\xff\xfe")
    assert main(["--root", root, "check"]) == 2
    assert main(["--root", root, "--manifest", "no/dir.json", "pin", "test_x.py::test_x"]) == 2
    assert capsys.readouterr().err.count("pytest-pin: error:") == 3


@pytest.mark.parametrize("link_target", ["test_x.py", "../outside.py"], ids=["loop", "escape"])
def test_symlink_loops_and_escapes_fail_closed(tmp_path: Path, capsys, link_target: str) -> None:
    source = "def test_x():\n    assert 1\n"
    test_file = _audit_repo(tmp_path, source, ("test_x",))
    (tmp_path / "outside.py").write_text(source, encoding="utf-8")
    link = test_file.parent / "link.py"
    try:
        link.symlink_to(link_target if link_target != "test_x.py" else "link.py")
    except OSError:
        pytest.skip("symlinks are not available")
    manifest = test_file.parent / ".pytest-pin.json"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("test_audit.py", "link.py"), encoding="utf-8"
    )
    capsys.readouterr()
    assert main(["--root", str(test_file.parent), "check"]) == 1
    assert "[missing_file]" in capsys.readouterr().err
    assert main(["--root", str(test_file.parent), "pin", "link.py::test_x"]) == 2


def test_failed_pin_or_unpin_does_not_claim_success(tmp_path: Path, capsys) -> None:
    test_file = _audit_repo(tmp_path)
    before = (test_file.parent / ".pytest-pin.json").read_bytes()
    capsys.readouterr()
    for command in ("pin", "unpin"):
        args = ["--root", str(test_file.parent), command, "test_audit.py::test_x", "test_audit.py::no"]
        assert main(args) == 2
        assert capsys.readouterr().out == ""
    assert (test_file.parent / ".pytest-pin.json").read_bytes() == before


def test_pin_survives_a_console_that_cannot_encode_the_test_name(tmp_path: Path) -> None:
    (tmp_path / "test_x.py").write_text("def test_数():\n    assert 1\n", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "pytest_pin", "pin", "test_x.py::test_数"],
        cwd=str(tmp_path),
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / ".pytest-pin.json").is_file()


@pytest.mark.skipif(os.name != "nt", reason="Windows searches the current directory for programs")
def test_git_executable_planted_in_the_repository_is_not_run(tmp_path: Path) -> None:
    repo = _repo_with_repinned_weakening(tmp_path)
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe", repo / "git.exe")
    env = {k: v for k, v in os.environ.items() if k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
    proc = subprocess.run(
        [sys.executable, "-m", "pytest_pin", "check", "--manifest-ref", "HEAD"],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_action_without_a_trusted_ref_fails_closed(tmp_path: Path) -> None:
    """Events such as `merge_group` have no base_ref; never trust the PR's manifest."""
    bash = _find_bash()
    if bash is None:  # pragma: no cover
        pytest.skip("bash is required to execute the composite action script")
    repo = _repo_with_repinned_weakening(tmp_path)
    project_root = Path(__file__).resolve().parent.parent
    env = {
        **os.environ,
        "ACTION_PATH": str(project_root).replace("\\", "/"),
        "INPUT_REF": "",
        "INPUT_MANIFEST": ".pytest-pin.json",
        "BASE_REF": "",
        "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""),
    }
    command = [bash, "-c", _action_run_script()]
    proc = subprocess.run(command, cwd=str(repo), env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "manifest-ref" in proc.stdout + proc.stderr
    env["BASE_REF"] = "main"
    proc = subprocess.run(command, cwd=str(repo), env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "[changed]" in proc.stderr


_CONSTANTS_SOURCE = _AUDIT_SOURCE.replace(
    "class TestA:\n", "pytestmark = [pytest.mark.slow]\n\n\nclass TestA:\n    CASES = [1, 2]\n\n"
)


@pytest.mark.parametrize(
    "appended",
    [
        "pytestmark.append(pytest.mark.skip)",
        "pytestmark.extend([pytest.mark.skip])",
        "pytestmark[0] = pytest.mark.skip",
        "pytestmark[:] = [pytest.mark.skip]",
        "def __getattr__(name):\n    return None",
        "pytest_plugins = [__name__]",
    ],
)
def test_mutating_module_marks_in_place_fails_every_pin(
    tmp_path: Path, capsys, appended: str
) -> None:
    test_file = _audit_repo(tmp_path, _CONSTANTS_SOURCE)
    test_file.write_text(_CONSTANTS_SOURCE + "\n" + appended + "\n", encoding="utf-8")
    assert _failed_pins(test_file, capsys) == set(_AUDIT_PINS)


@pytest.mark.parametrize(
    "appended",
    [
        pytest.param("class _Z:\n    pytest.mark.skip(test_x)\n    test_x = None", id="bound-later"),
        pytest.param(
            "class _Z:\n    def test_x(self): pass\n    [pytest.mark.skip(test_x) for _ in (1,)]",
            id="comprehension",
        ),
        pytest.param(
            'class _Z:\n    __name__ = "__main__"\n    if __name__ == "__main__":\n'
            "        pytest.mark.skip(test_x)",
            id="class-main-guard",
        ),
        pytest.param("def _f(a: pytest.mark.skip(test_x)): pass", id="annotation-call"),
    ],
)
def test_class_scope_tricks_cannot_hide_use_of_a_module_test(
    tmp_path: Path, capsys, appended: str
) -> None:
    test_file = _audit_repo(tmp_path)
    test_file.write_text(_AUDIT_SOURCE + "\n" + appended + "\n", encoding="utf-8")
    assert _failed_pins(test_file, capsys) == {"test_x"}


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(
            "    class TestDeep:",
            '    @pytest.mark.parametrize("c", CASES)\n    def test_new(self, c): pass\n\n'
            "    MORE = [c for c in CASES]\n\n    class TestDeep:",
            id="class-constant",
        ),
        pytest.param(
            "def test_other",
            '@pytest.mark.parametrize("c", TestA.CASES)\ndef test_new(c): pass\n\n\ndef test_other',
            id="class-constant-from-module",
        ),
        pytest.param(
            "def test_other", 'sys.modules["fakelib"] = None\n\n\ndef test_other', id="stub-module"
        ),
        pytest.param(
            "def test_other",
            'sys.modules.setdefault("fakelib", None)\n\n\ndef test_other',
            id="stub-setdefault",
        ),
        pytest.param(
            "def test_other",
            "from unittest import mock\n\n\n@mock.patch.dict(sys.modules, {'fakelib': None})\n"
            "def test_new(): pass\n\n\ndef test_other",
            id="patch-dict",
        ),
        pytest.param(
            "def test_other",
            "@pytest.fixture\ndef case(x: TestA) -> TestA: return x\n\n\ndef test_other",
            id="annotation",
        ),
        pytest.param(
            "def test_other",
            'if __name__ == "__main__" and sys.argv:\n    test_x()\n\n\ndef test_other',
            id="main-guard-and",
        ),
        pytest.param(
            "def test_other",
            "def test_new():\n    pytest.skip('x', allow_module_level=False)\n\n\ndef test_other",
            id="allow-module-level-false",
        ),
        pytest.param("def test_other", "NAMES = vars(os)\n\n\ndef test_other", id="vars-of-object"),
    ],
)
def test_ordinary_edits_next_to_pins_are_allowed(
    tmp_path: Path, capsys, old: str, new: str
) -> None:
    test_file = _audit_repo(tmp_path, _CONSTANTS_SOURCE)
    changed = _CONSTANTS_SOURCE.replace(old, new)
    assert changed != _CONSTANTS_SOURCE
    test_file.write_text(changed, encoding="utf-8")
    assert _failed_pins(test_file, capsys) == set()


def test_docstring_whitespace_is_formatting_but_its_text_is_not() -> None:
    def digest(docstring: str) -> str:
        return extract_functions(f"def test_x():\n    {docstring}\n    assert 1\n")["test_x"]

    original = digest('""" Checks refund.   \n\n\t  Never negative. """')
    assert digest('"""Checks refund.\n\n    Never negative.\n    """') == original
    assert digest('"""Checks refund. Sometimes negative."""') != original
    # Only docstrings: whitespace in any other string is behavior.
    assert digest('x = "a  b"') != digest('x = "a b"')


@pytest.mark.parametrize("path", ["C:/repo/tests/a.py", "C:\\repo\\tests\\a.py", "C:a.py"])
def test_windows_absolute_paths_are_rejected(path: str) -> None:
    with pytest.raises(ValueError, match="repository-relative"):
        parse_target(f"{path}::test_x")


def test_equivalent_path_spellings_are_one_pin() -> None:
    for spelling in ("./tests/a.py", "tests/./a.py", "tests//a.py", "tests\\a.py"):
        assert parse_target(f"{spelling}::test_x") == ("tests/a.py", "test_x")
