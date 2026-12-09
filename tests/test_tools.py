from dataclasses import replace
import errno
import json
import functools
import logging
import os
from pathlib import Path
import subprocess
import sys

import pytest

import tools
from tools import ToolLimits, ToolLimitError, list_files, read_file, search_code


MARKER = "repository-test-marker"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def match(path, line_number=1, text=MARKER):
    return {"path": path, "line_number": line_number, "text": text}


def write(root, relative, text=MARKER):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture(scope="session")
def origin(tmp_path_factory):
    path = tmp_path_factory.mktemp("origin") / "origin.git"
    subprocess.run(["git", "init", "--bare", str(path)], check=True, capture_output=True)
    return path


def clone_checkout(parent, origin):
    checkout = parent / "checkout"
    subprocess.run(["git", "clone", str(origin), str(checkout)], check=True, capture_output=True)
    write(checkout, "control.txt")
    return checkout


@pytest.fixture
def root(tmp_path, origin):
    return clone_checkout(tmp_path, origin)


def symlink(link, target):
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Cannot create test symlink: {exc}")


def assert_blocked(root, relative):
    # Check the allowed control too, so dropping every result cannot pass.
    paths = list_files(root)["data"]
    assert "control.txt" in paths
    assert relative not in paths
    with pytest.raises(PermissionError):
        read_file(relative, root)
    matches = search_code(MARKER, root)["data"]
    assert match("control.txt") in matches
    assert relative not in [item["path"] for item in matches]


def assert_visible(root, relative):
    assert relative in list_files(root)["data"]
    assert read_file(relative, root)["data"] == MARKER
    assert match(relative) in search_code(MARKER, root)["data"]


def test_list_files_returns_sorted_recursive_paths_with_forward_slashes(root):
    write(root, "a/deep/file.py")
    write(root, "a.txt")
    assert list_files(root)["data"] == ["a.txt", "a/deep/file.py", "control.txt"]


def test_list_glob_matches_nested_files_case_sensitively(root):
    write(root, "top.py")
    write(root, "src/nested/module.py")
    write(root, "src/other.PY")
    assert list_files(root, pattern="*.py")["data"] == ["src/nested/module.py", "top.py"]


def test_list_files_includes_ordinary_hidden_project_files(root):
    write(root, ".github/workflows/check.yml")
    assert ".github/workflows/check.yml" in list_files(root)["data"]


def test_nested_anchored_gitignore_applies_only_relative_to_its_directory(root):
    write(root, "src/.gitignore", "/local.txt\n")
    for path in ("local.txt", "src/local.txt", "src/deep/local.txt"):
        write(root, path)
    assert_blocked(root, "src/local.txt")
    assert_visible(root, "local.txt")
    assert_visible(root, "src/deep/local.txt")


def test_nested_negation_overrides_ancestor_rule_in_a_visible_directory(root):
    write(root, ".gitignore", "*.log\n")
    write(root, "src/.gitignore", "!keep.log\n")
    write(root, "src/keep.log")
    write(root, "src/drop.log")
    assert_visible(root, "src/keep.log")
    assert_blocked(root, "src/drop.log")


def test_child_negation_cannot_reopen_an_ignored_parent(root):
    write(root, ".gitignore", "build/\n!build/keep.txt\n")
    write(root, "build/.gitignore", "!keep.txt\n")
    write(root, "build/keep.txt")
    assert_blocked(root, "build/keep.txt")


def test_symlinked_gitignore_cannot_supply_rules_from_outside_the_root(root, tmp_path):
    outside = tmp_path / "external-ignore"
    outside.write_text("control.txt\n", encoding="utf-8")
    symlink(root / ".gitignore", outside)
    assert_visible(root, "control.txt")
    assert_blocked(root, ".gitignore")


def test_hard_linked_gitignore_cannot_supply_rules_from_outside_the_root(root, tmp_path):
    outside = tmp_path / "external-ignore"
    outside.write_text("control.txt\n", encoding="utf-8")
    os.link(outside, root / ".gitignore")
    assert_visible(root, "control.txt")
    assert_blocked(root, ".gitignore")


def test_read_file_preserves_utf8_text_and_final_newline(root):
    write(root, "src/example.txt", "café\n東京\n")
    assert read_file("src/example.txt", root)["data"] == "café\n東京\n"


def test_read_file_reports_missing_relative_path(root):
    with pytest.raises(FileNotFoundError):
        read_file("missing.txt", root)


def test_read_file_raises_exactly_unicode_decode_error_for_invalid_utf8(root):
    write(root, "bad.txt").write_bytes(b"\xff")
    # Catch UnicodeDecodeError before ValueError when handling these separately.
    with pytest.raises(UnicodeDecodeError) as caught:
        read_file("bad.txt", root)
    assert type(caught.value) is UnicodeDecodeError


def test_read_file_rejects_absolute_paths_even_inside_root(root):
    with pytest.raises(ValueError):
        read_file(str(root / "control.txt"), root)


def test_read_file_rejects_parent_components_even_if_path_stays_inside_root(root):
    (root / "sub").mkdir()
    with pytest.raises(ValueError):
        read_file("sub/../control.txt", root)


def test_read_file_rejects_traversal_into_a_sibling_with_the_same_prefix(root, tmp_path):
    sibling = tmp_path / "checkout-other"
    sibling.mkdir()
    (sibling / "file").touch()
    with pytest.raises(ValueError):
        read_file("../checkout-other/file", root)


def test_innocent_named_symlink_cannot_expose_secret(root):
    symlink(root / "notes.txt", write(root, ".env"))
    assert_blocked(root, "notes.txt")


def test_internal_and_external_file_and_directory_symlinks_are_excluded(root, tmp_path):
    inside = write(root, "src/target.txt")
    outside = tmp_path / "outside" / "target.txt"
    outside.parent.mkdir()
    outside.write_text(MARKER, encoding="utf-8")
    for label, target in (("inside", inside), ("outside", outside)):
        file_link = f"{label}-file"
        dir_link = f"{label}-dir"
        symlink(root / file_link, target)
        symlink(root / dir_link, target.parent)
        assert_blocked(root, file_link)
        assert_blocked(root, f"{dir_link}/target.txt")


def test_external_hard_link_cannot_expose_file_contents(root, tmp_path):
    outside = tmp_path / "private"
    outside.write_text(MARKER, encoding="utf-8")
    os.link(outside, root / "alias.txt")
    assert_blocked(root, "alias.txt")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Requires FIFO support")
@pytest.mark.parametrize(("name", "check"), [
    ("list_files", "assert 'pipe' not in list_files(root)['data']"),
    ("read_file", "with pytest.raises(PermissionError): read_file('pipe', root)"),
    ("search_code", "assert search_code(marker, root)['data'] == [dict(path='control.txt', line_number=1, text=marker)]"),
], ids=["list_files", "read_file", "search_code"])
def test_each_tool_rejects_a_fifo_without_blocking(root, name, check):
    try:
        os.mkfifo(root / "pipe")
    except OSError as exc:
        if exc.errno in (errno.ENOSYS, errno.ENOTSUP, errno.EPERM):
            pytest.skip(f"Cannot create test FIFO: {exc}")
        raise
    # Isolate even listing: a content probe could block on open.
    setup = (
        "import sys, pytest\n"
        "from tools import list_files, read_file, search_code\n"
        "root, marker = sys.argv[1:]\n"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", setup + check, str(root), MARKER],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=5,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"{name} blocked on the FIFO for five seconds")
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows junctions")
def test_windows_directory_junction_cannot_expose_external_files(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text(MARKER, encoding="utf-8")
    subprocess.run(
        ["cmd", "/d", "/c", "mklink", "/J", "alias", str(outside)],
        cwd=root, check=True, capture_output=True,
    )
    assert_blocked(root, "alias/secret.txt")


EXCLUDED_PATHS = (
    ".env", ".env.local", "production.env", ".envrc", ".netrc", ".npmrc",
    ".pypirc", ".git-credentials", "credentials.json", "service-account-prod.json",
    "cert.pem", "tls.key", "store.p12", "store.pfx", "id_rsa", "id_ed25519",
    "id_ecdsa", "id_dsa", ".pgpass", "terraform.tfstate", ".git/marker",
    ".aws/marker", ".ssh/marker",
)
CREDENTIAL_CASES = [prefix + name for prefix in ("", "nested/") for name in EXCLUDED_PATHS]


@pytest.fixture(scope="module")
def credential_root(tmp_path_factory, origin):
    checkout = clone_checkout(tmp_path_factory.mktemp("credentials"), origin)
    for relative in CREDENTIAL_CASES:
        write(checkout, relative)
    return checkout


@pytest.mark.parametrize("relative", CREDENTIAL_CASES)
def test_every_excluded_credential_name_is_blocked_at_root_and_nested_depth(credential_root, relative):
    assert_blocked(credential_root, relative)


def test_uppercase_dotenv_is_blocked(root):
    write(root, ".ENV")
    assert_blocked(root, ".ENV")


def test_git_config_is_unreadable(root):
    assert (root / ".git/config").is_file()
    with pytest.raises(PermissionError):
        read_file(".git/config", root)


def test_gitignore_negation_and_explicit_list_glob_cannot_expose_dotenv(root):
    write(root, ".gitignore", "!.env\n")
    write(root, ".env")
    assert list_files(root, pattern=".env")["data"] == []
    assert_blocked(root, ".env")


@pytest.mark.parametrize("name", [".env.example", ".env.sample", ".env.template"])
def test_dotenv_templates_are_visible_unless_ignored_or_under_a_blocked_parent(root, name):
    write(root, ".gitignore", "/ignored/\n")
    write(root, name)
    assert_visible(root, name)
    for parent in ("ignored", ".ssh"):
        relative = f"{parent}/{name}"
        write(root, relative)
        assert_blocked(root, relative)


def test_search_is_literal_and_case_sensitive_by_default(root):
    write(root, "literal.txt", "A.B\nAxB\na.b\n")
    assert search_code("A.B", root)["data"] == [match("literal.txt", 1, "A.B")]


def test_flag_like_query_double_dash_pre_equals_x_is_literal_text(root):
    write(root, "flag.txt", "--pre=x\n")
    assert search_code("--pre=x", root)["data"] == [match("flag.txt", 1, "--pre=x")]


def test_search_supports_opt_in_regex(root):
    write(root, "regex.txt", "abc\na12\n")
    assert search_code(r"^a\d+$", root, regex=True)["data"] == [match("regex.txt", 2, "a12")]


def test_invalid_regex_is_rejected_even_with_no_eligible_files(root):
    (root / "control.txt").unlink()
    with pytest.raises(ValueError, match=r"(?i)regex|pattern|unterminated"):
        search_code("[", root, regex=True)


@pytest.mark.parametrize("regex", [False, True], ids=["literal", "regex"])
def test_empty_query_is_rejected_in_literal_and_regex_modes_in_empty_checkout(root, regex):
    (root / "control.txt").unlink()
    with pytest.raises(ValueError, match=r"(?i)empty|non.?empty|blank"):
        search_code("", root, regex=regex)


def test_search_returns_one_record_per_matching_line_sorted_by_path_and_line_number(root):
    write(root, "z.txt", "hit")
    write(root, "src/a b.txt").write_bytes(b"skip\r\nhit hit\r\nhit again\n")
    assert search_code("hit", root)["data"] == [
        match("src/a b.txt", 2, "hit hit"), match("src/a b.txt", 3, "hit again"),
        match("z.txt", 1, "hit"),
    ]


def test_search_returns_empty_list_when_no_lines_match(root):
    assert search_code("absent phrase", root)["data"] == []


def test_search_warns_once_per_undecodable_file_discards_early_hits_and_keeps_valid_hits(root, caplog):
    paths = ("data/bad.txt", "data/also-bad.txt")
    private_text = "content-that-must-stay-out-of-logs"
    for relative in paths:
        write(root, relative).write_bytes(
            f"{MARKER} {private_text}\n".encode() + b"padding\n" * 16384 + b"\xff"
        )
    with caplog.at_level(logging.WARNING):
        result = search_code(MARKER, root)["data"]
    assert result == [match("control.txt")]
    assert len(caplog.records) == len(paths)
    messages = [record.getMessage().replace(os.sep, "/") for record in caplog.records]
    for record, message in zip(caplog.records, messages):
        assert record.levelno == logging.WARNING
        assert private_text not in message
        assert root.as_posix() not in message
    for relative in paths:
        assert sum(relative in message for message in messages) == 1


def assert_control_only(**kwargs):
    assert list_files(**kwargs)["data"] == ["control.txt"]
    assert read_file("control.txt", **kwargs)["data"] == MARKER
    assert search_code(MARKER, **kwargs)["data"] == [match("control.txt")]


def test_default_root_is_discovered_from_nested_working_directory(root, monkeypatch):
    nested = root / "a" / "b"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    assert_control_only()


def test_root_discovery_accepts_a_dot_git_file_marker(root, tmp_path, monkeypatch):
    metadata = tmp_path / "metadata"
    (root / ".git").rename(metadata)
    write(root, ".git", f"gitdir: {metadata.as_posix()}\n")
    nested = root / "sub"
    nested.mkdir()
    monkeypatch.chdir(nested)
    assert_control_only()


@pytest.mark.parametrize("root_type", [str, Path])
def test_explicit_string_and_path_roots_work_from_outside_checkout(root, tmp_path, monkeypatch, root_type):
    monkeypatch.chdir(tmp_path)
    assert_control_only(repo_root=root_type(root))


@pytest.fixture(params=[
    pytest.param((list_files, ()), id="list_files"),
    pytest.param((read_file, ("control.txt",)), id="read_file"),
    pytest.param((search_code, (MARKER,)), id="search_code"),
])
def tool_call(request):
    tool, args = request.param
    return functools.partial(tool, *args)


def test_default_discovery_reports_failure_outside_a_checkout(tmp_path, monkeypatch, tool_call):
    monkeypatch.chdir(tmp_path)
    with pytest.raises((ValueError, FileNotFoundError, RuntimeError)):
        tool_call()


def test_nonexistent_explicit_root_raises_file_not_found_inside_a_valid_checkout(root, tool_call):
    with pytest.raises(FileNotFoundError):
        tool_call(repo_root=root / "missing")


def test_regular_file_used_as_root_raises_not_a_directory(root, tool_call):
    with pytest.raises(NotADirectoryError):
        tool_call(repo_root=root / "control.txt")


def test_symlinked_root_is_accepted_and_child_links_cannot_escape_resolved_boundary(root, tmp_path):
    alias = tmp_path / "alias"
    symlink(alias, root)
    outside = tmp_path / "secret"
    outside.write_text(MARKER, encoding="utf-8")
    symlink(root / "escape.txt", outside)
    assert_control_only(repo_root=alias)
    with pytest.raises(PermissionError):
        read_file("escape.txt", alias)


def test_root_with_a_symlinked_ancestor_is_accepted(root, tmp_path_factory):
    alias = tmp_path_factory.mktemp("aliases") / "var-alias"
    symlink(alias, root.parent)
    assert_control_only(repo_root=alias / root.name)


# Budget tests exercise the public envelope directly (older tests above inspect data).


def limits(**kwargs):
    return replace(ToolLimits(), **kwargs)


def serialized_size(result):
    return len(json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode())


@pytest.mark.parametrize("kwargs", [
    {"max_file_bytes": 0}, {"max_entries": -1}, {"max_matches": True},
    {"max_paths": 1.5}, {"timeout_seconds": float("inf")},
    {"timeout_seconds": float("nan")}, {"max_output_bytes": 1},
])
def test_invalid_limits_are_rejected(kwargs):
    with pytest.raises(ValueError):
        limits(**kwargs)


def test_complete_envelope_and_exact_file_boundary(tmp_path):
    write(tmp_path, "file", "é")
    result = tools.read_file("file", tmp_path, limits=limits(max_file_bytes=2))
    assert result == {"data": "é", "complete": True, "stop_reason": None,
                      "skipped": {"oversized": 0, "invalid_utf8": 0}}
    with pytest.raises(ToolLimitError, match="file_limit"):
        tools.read_file("file", tmp_path, limits=limits(max_file_bytes=1))


def test_read_range_uses_search_line_boundaries_and_preserves_endings(tmp_path):
    (tmp_path / "file").write_bytes(b"one\r\ntwo\rthree\nfour")
    assert read_file("file", tmp_path, start_line=1, end_line=1)["data"] == "one\r\n"
    assert read_file("file", tmp_path, start_line=2, end_line=9)["data"] == "two\rthree\nfour"
    assert read_file("file", tmp_path, start_line=5, end_line=9)["data"] == ""


@pytest.mark.parametrize("start,end", [(None, 2), (1, None), (0, 1), (2, 1)])
def test_invalid_read_range(tmp_path, start, end):
    with pytest.raises(ValueError, match="line numbers"):
        read_file("file", tmp_path, start_line=start, end_line=end)


def test_read_range_fits_even_when_full_result_exceeds_budget(tmp_path):
    write(tmp_path, "file", "a" * 4096 + "\nend")
    cap = limits(max_output_bytes=4096)
    with pytest.raises(ToolLimitError, match="output_limit"):
        read_file("file", tmp_path, limits=cap)
    assert read_file("file", tmp_path, start_line=2, end_line=2, limits=cap)["data"] == "end"


def test_direct_read_response_budget_includes_unicode_escaping_and_metadata(tmp_path):
    write(tmp_path, "file", 'é"\\\n' * 50)
    result = tools.read_file("file", tmp_path)
    size = serialized_size(result)
    assert tools.read_file("file", tmp_path, limits=limits(max_output_bytes=size)) == result
    with pytest.raises(ToolLimitError, match="output_limit"):
        tools.read_file("file", tmp_path, limits=limits(max_output_bytes=size - 1))


@pytest.mark.parametrize("operation", ["list", "search"])
def test_result_counts_stop_with_sorted_partial_results(tmp_path, operation):
    for name in ("z", "a", "b"):
        write(tmp_path, name, "hit\nhit\n")
    if operation == "list":
        result = tools.list_files(tmp_path, limits=limits(max_paths=2))
        assert result["data"] == sorted(result["data"])
    else:
        result = tools.search_code("hit", tmp_path, limits=limits(max_matches=2))
        assert result["data"] == sorted(result["data"], key=lambda x: (x["path"], x["line_number"]))
    assert len(result["data"]) == 2
    assert result["complete"] is False
    assert result["stop_reason"] == "result_limit"


def test_search_skips_oversized_and_invalid_files_and_keeps_valid_results(tmp_path):
    write(tmp_path, "large", "hit" * 100)
    write(tmp_path, "bad").write_bytes(b"hit\n\xff")
    write(tmp_path, "good", "hit")
    result = tools.search_code("hit", tmp_path, limits=limits(max_file_bytes=20))
    assert result["data"] == [match("good", 1, "hit")]
    assert result["skipped"] == {"oversized": 1, "invalid_utf8": 1}
    assert result["complete"] is False
    assert result["stop_reason"] is None


def test_long_matching_line_cannot_overflow_response(tmp_path):
    write(tmp_path, "large", "é" * 1000)
    result = tools.search_code("é", tmp_path, limits=limits(max_output_bytes=256))
    assert result["data"] == []
    assert result["stop_reason"] == "output_limit"
    assert serialized_size(result) <= 256


def test_listing_output_budget_includes_paths_and_metadata(tmp_path):
    for n in range(10):
        write(tmp_path, str(n) + "é" * 40)
    result = tools.list_files(tmp_path, limits=limits(max_output_bytes=512))
    assert result["data"]
    assert result["stop_reason"] == "output_limit"
    assert serialized_size(result) <= 512


@pytest.mark.parametrize("operation", ["list", "search", "read"])
def test_entry_budget_counts_filtered_and_unrelated_entries(tmp_path, operation):
    for n in range(100):
        write(tmp_path, f"file{n}", "no match")
    cap = limits(max_entries=3)
    if operation == "read":
        with pytest.raises(ToolLimitError, match="entry_limit"):
            tools.read_file("missing", tmp_path, limits=cap)
    elif operation == "list":
        result = tools.list_files(tmp_path, pattern="*.py", limits=cap)
        assert result["stop_reason"] == "entry_limit"
    else:
        result = tools.search_code("absent", tmp_path, limits=cap)
        assert result["stop_reason"] == "entry_limit"
        assert result["data"] == []


def test_scan_budget_and_exact_boundary(tmp_path):
    write(tmp_path, "file", "abcd")
    assert tools.search_code("absent", tmp_path, limits=limits(max_scan_bytes=4))["complete"]
    result = tools.search_code("absent", tmp_path, limits=limits(max_scan_bytes=3))
    assert result["stop_reason"] == "scan_limit"
    with pytest.raises(ToolLimitError, match="scan_limit"):
        tools.read_file("file", tmp_path, limits=limits(max_scan_bytes=3))


@pytest.mark.parametrize("cap,reason", [
    (limits(max_file_bytes=2), "ignore_file_limit"),
    (limits(max_scan_bytes=2), "scan_limit"),
])
def test_unprocessable_ignore_rules_stop_without_exposing_hidden_file(tmp_path, cap, reason):
    write(tmp_path, ".gitignore", "private\n")
    write(tmp_path, "private", "secret")
    for result in (tools.list_files(tmp_path, limits=cap),
                   tools.search_code("secret", tmp_path, limits=cap)):
        assert result["data"] == []
        assert result["stop_reason"] == reason
        assert not result["complete"]
    with pytest.raises(ToolLimitError, match=reason):
        tools.read_file("private", tmp_path, limits=cap)


def test_ignore_bytes_are_charged_before_direct_read(tmp_path):
    write(tmp_path, ".gitignore", "#\n")
    write(tmp_path, "file", "abcd")
    assert tools.read_file("file", tmp_path, limits=limits(max_scan_bytes=6))["complete"]
    with pytest.raises(ToolLimitError, match="scan_limit"):
        tools.read_file("file", tmp_path, limits=limits(max_scan_bytes=5))


def _broken_worker(connection, operation, args, cap):
    connection.close()


@pytest.mark.parametrize("operation", ["search", "read"])
def test_deadline_preserves_received_results_and_cleans_up(tmp_path, operation):
    # The outer timeout makes a supervision regression fail rather than hang pytest.
    script = tmp_path / "stall_check.py"
    script.write_text(f"""
import multiprocessing
import sys
import threading
import time
sys.path.insert(0, {str(PROJECT_ROOT)!r})
import tools


def stall(connection, operation, args, limits):
    if operation == "search":
        connection.send(("item", {{"path": "acknowledged", "line_number": 1, "text": "hit"}}))
    time.sleep(60)


if __name__ == "__main__":
    tools._worker = stall
    before = set(threading.enumerate())
    cap = tools.ToolLimits(timeout_seconds=1)
    start = time.monotonic()
    if sys.argv[1] == "search":
        result = tools.search_code("hit", sys.argv[2], limits=cap)
        assert result["data"] == [{{"path": "acknowledged", "line_number": 1, "text": "hit"}}]
        assert result["stop_reason"] == "deadline"
        assert not result["complete"]
    else:
        try:
            tools.read_file("file", sys.argv[2], limits=cap)
        except tools.ToolLimitError as exc:
            assert exc.reason == "deadline"
        else:
            raise AssertionError("Expected deadline error")
    assert time.monotonic() - start < 3
    assert not multiprocessing.active_children()
    assert set(threading.enumerate()) == before
""", encoding="utf-8")
    result = subprocess.run([sys.executable, str(script), operation, str(tmp_path)],
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_unexpected_worker_exit_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "_worker", _broken_worker)
    with pytest.raises(RuntimeError, match="without a result"):
        tools.list_files(tmp_path)


def test_pathological_regex_is_interrupted_under_outer_timeout(tmp_path):
    write(tmp_path, "file", "a" * 100 + "!")
    script = (
        "import sys\n"
        "from tools import search_code, ToolLimits\n"
        "result = search_code('(a+)+$', sys.argv[1], regex=True, "
        "limits=ToolLimits(timeout_seconds=0.5))\n"
        "assert result['stop_reason'] == 'deadline', result\n"
    )
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)],
                            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
