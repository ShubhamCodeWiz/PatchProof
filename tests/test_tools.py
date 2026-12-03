import contextlib
import errno
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools import list_files, read_file, search_code


MARKER = "repository-test-marker"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def match(path, line_number=1, text=MARKER):
    return {"path": path, "line_number": line_number, "text": text}


class RepositoryToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.root = self.workspace / "checkout"
        origin = self.workspace / "origin.git"
        for args in (["init", "--bare", str(origin)], ["clone", str(origin), str(self.root)]):
            subprocess.run(["git", *args], check=True, capture_output=True)
        self.write("control.txt")

    def write(self, relative, text=MARKER):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def symlink(self, link, target):
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Cannot create test symlink: {exc}")

    def assert_blocked(self, relative):
        # Check the allowed control too, so dropping every result cannot pass.
        with self.subTest(tool="list_files", path=relative):
            paths = list_files(self.root)
            self.assertIn("control.txt", paths)
            self.assertNotIn(relative, paths)
        with self.subTest(tool="read_file", path=relative):
            with self.assertRaises(PermissionError):
                read_file(relative, self.root)
        with self.subTest(tool="search_code", path=relative):
            matches = search_code(MARKER, self.root)
            self.assertIn(match("control.txt"), matches)
            self.assertNotIn(relative, [item["path"] for item in matches])

    def assert_visible(self, relative):
        self.assertIn(relative, list_files(self.root))
        self.assertEqual(read_file(relative, self.root), MARKER)
        self.assertIn(match(relative), search_code(MARKER, self.root))

    def test_list_files_returns_sorted_recursive_paths_with_forward_slashes(self):
        self.write("a/deep/file.py")
        self.write("a.txt")
        self.assertEqual(list_files(self.root), ["a.txt", "a/deep/file.py", "control.txt"])

    def test_list_glob_matches_nested_files_case_sensitively(self):
        self.write("top.py")
        self.write("src/nested/module.py")
        self.write("src/other.PY")
        self.assertEqual(list_files(self.root, pattern="*.py"), ["src/nested/module.py", "top.py"])

    def test_list_files_includes_ordinary_hidden_project_files(self):
        self.write(".github/workflows/check.yml")
        self.assertIn(".github/workflows/check.yml", list_files(self.root))

    def test_nested_anchored_gitignore_applies_only_relative_to_its_directory(self):
        self.write("src/.gitignore", "/local.txt\n")
        for path in ("local.txt", "src/local.txt", "src/deep/local.txt"):
            self.write(path)
        self.assert_blocked("src/local.txt")
        self.assert_visible("local.txt")
        self.assert_visible("src/deep/local.txt")

    def test_nested_negation_overrides_ancestor_rule_in_a_visible_directory(self):
        self.write(".gitignore", "*.log\n")
        self.write("src/.gitignore", "!keep.log\n")
        self.write("src/keep.log")
        self.write("src/drop.log")
        self.assert_visible("src/keep.log")
        self.assert_blocked("src/drop.log")

    def test_child_negation_cannot_reopen_an_ignored_parent(self):
        self.write(".gitignore", "build/\n!build/keep.txt\n")
        self.write("build/.gitignore", "!keep.txt\n")
        self.write("build/keep.txt")
        self.assert_blocked("build/keep.txt")

    def test_symlinked_gitignore_cannot_supply_rules_from_outside_the_root(self):
        outside = self.workspace / "external-ignore"
        outside.write_text("control.txt\n", encoding="utf-8")
        self.symlink(self.root / ".gitignore", outside)
        self.assert_visible("control.txt")
        self.assert_blocked(".gitignore")

    def test_hard_linked_gitignore_cannot_supply_rules_from_outside_the_root(self):
        outside = self.workspace / "external-ignore"
        outside.write_text("control.txt\n", encoding="utf-8")
        os.link(outside, self.root / ".gitignore")
        self.assert_visible("control.txt")
        self.assert_blocked(".gitignore")

    def test_read_file_preserves_utf8_text_and_final_newline(self):
        self.write("src/example.txt", "café\n東京\n")
        self.assertEqual(read_file("src/example.txt", self.root), "café\n東京\n")

    def test_read_file_reports_missing_relative_path(self):
        with self.assertRaises(FileNotFoundError):
            read_file("missing.txt", self.root)

    def test_read_file_raises_exactly_unicode_decode_error_for_invalid_utf8(self):
        self.write("bad.txt").write_bytes(b"\xff")
        # Catch UnicodeDecodeError before ValueError when handling these separately.
        with self.assertRaises(UnicodeDecodeError) as caught:
            read_file("bad.txt", self.root)
        self.assertIs(type(caught.exception), UnicodeDecodeError)

    def test_read_file_rejects_absolute_paths_even_inside_root(self):
        with self.assertRaises(ValueError):
            read_file(str(self.root / "control.txt"), self.root)

    def test_read_file_rejects_parent_components_even_if_path_stays_inside_root(self):
        (self.root / "sub").mkdir()
        with self.assertRaises(ValueError):
            read_file("sub/../control.txt", self.root)

    def test_read_file_rejects_traversal_into_a_sibling_with_the_same_prefix(self):
        sibling = self.workspace / "checkout-other"
        sibling.mkdir()
        (sibling / "file").touch()
        with self.assertRaises(ValueError):
            read_file("../checkout-other/file", self.root)

    def test_innocent_named_symlink_cannot_expose_secret(self):
        self.symlink(self.root / "notes.txt", self.write(".env"))
        self.assert_blocked("notes.txt")

    def test_internal_and_external_file_and_directory_symlinks_are_excluded(self):
        inside = self.write("src/target.txt")
        outside = self.workspace / "outside" / "target.txt"
        outside.parent.mkdir()
        outside.write_text(MARKER, encoding="utf-8")
        for label, target in (("inside", inside), ("outside", outside)):
            file_link = f"{label}-file"
            dir_link = f"{label}-dir"
            self.symlink(self.root / file_link, target)
            self.symlink(self.root / dir_link, target.parent)
            self.assert_blocked(file_link)
            self.assert_blocked(f"{dir_link}/target.txt")

    def test_external_hard_link_cannot_expose_file_contents(self):
        outside = self.workspace / "private"
        outside.write_text(MARKER, encoding="utf-8")
        os.link(outside, self.root / "alias.txt")
        self.assert_blocked("alias.txt")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "Requires FIFO support")
    def test_each_tool_rejects_a_fifo_without_blocking(self):
        try:
            os.mkfifo(self.root / "pipe")
        except OSError as exc:
            if exc.errno in (errno.ENOSYS, errno.ENOTSUP, errno.EPERM):
                self.skipTest(f"Cannot create test FIFO: {exc}")
            raise
        # Isolate even listing: an accidental content probe could block on open.
        calls = {
            "list_files": "assert 'pipe' not in list_files(root)",
            "read_file": "with unittest.TestCase().assertRaises(PermissionError):\n    read_file('pipe', root)",
            "search_code": "assert search_code(marker, root) == [dict(path='control.txt', line_number=1, text=marker)]",
        }
        setup = "import sys, unittest\nfrom tools import list_files, read_file, search_code\nroot, marker = sys.argv[1:]\n"
        for name, check in calls.items():
            with self.subTest(tool=name):
                try:
                    result = subprocess.run(
                        [sys.executable, "-c", setup + check, str(self.root), MARKER],
                        cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=5,
                    )
                except subprocess.TimeoutExpired:
                    self.fail(f"{name} blocked on the FIFO for five seconds")
                self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(os.name == "nt", "Requires Windows junctions")
    def test_windows_directory_junction_cannot_expose_external_files(self):
        outside = self.workspace / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text(MARKER, encoding="utf-8")
        subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", "alias", str(outside)],
            cwd=self.root, check=True, capture_output=True,
        )
        self.assert_blocked("alias/secret.txt")

    def test_every_excluded_credential_name_is_blocked_at_root_and_nested_depth(self):
        filenames = (
            ".env", ".env.local", "production.env", ".envrc", ".netrc", ".npmrc",
            ".pypirc", ".git-credentials", "credentials.json", "service-account-prod.json",
            "cert.pem", "tls.key", "store.p12", "store.pfx", "id_rsa", "id_ed25519",
            "id_ecdsa", "id_dsa", ".pgpass", "terraform.tfstate",
        )
        blocked = []
        for prefix in ("", "nested/"):
            for name in (*filenames, ".git/marker", ".aws/marker", ".ssh/marker"):
                relative = prefix + name
                self.write(relative)
                blocked.append(relative)
        for relative in blocked:
            with self.subTest(credential_path=relative):
                self.assert_blocked(relative)

    def test_uppercase_dotenv_is_blocked(self):
        self.write(".ENV")
        self.assert_blocked(".ENV")

    def test_git_config_is_unreadable(self):
        self.assertTrue((self.root / ".git/config").is_file())
        with self.assertRaises(PermissionError):
            read_file(".git/config", self.root)

    def test_gitignore_negation_and_explicit_list_glob_cannot_expose_dotenv(self):
        self.write(".gitignore", "!.env\n")
        self.write(".env")
        self.assertEqual(list_files(self.root, pattern=".env"), [])
        self.assert_blocked(".env")

    def test_dotenv_templates_are_visible_unless_ignored_or_under_a_blocked_parent(self):
        self.write(".gitignore", "/ignored/\n")
        for name in (".env.example", ".env.sample", ".env.template"):
            with self.subTest(template=name):
                self.write(name)
                self.assert_visible(name)
                for parent in ("ignored", ".ssh"):
                    relative = f"{parent}/{name}"
                    self.write(relative)
                    self.assert_blocked(relative)

    def test_search_is_literal_and_case_sensitive_by_default(self):
        self.write("literal.txt", "A.B\nAxB\na.b\n")
        self.assertEqual(search_code("A.B", self.root), [match("literal.txt", 1, "A.B")])

    def test_flag_like_query_double_dash_pre_equals_x_is_literal_text(self):
        self.write("flag.txt", "--pre=x\n")
        self.assertEqual(search_code("--pre=x", self.root), [match("flag.txt", 1, "--pre=x")])

    def test_search_supports_opt_in_regex(self):
        self.write("regex.txt", "abc\na12\n")
        self.assertEqual(search_code(r"^a\d+$", self.root, regex=True), [match("regex.txt", 2, "a12")])

    def test_invalid_regex_is_rejected_even_with_no_eligible_files(self):
        (self.root / "control.txt").unlink()
        with self.assertRaisesRegex(ValueError, r"(?i)regex|pattern|unterminated"):
            search_code("[", self.root, regex=True)

    def test_empty_query_is_rejected_in_literal_and_regex_modes_in_empty_checkout(self):
        (self.root / "control.txt").unlink()
        for regex in (False, True):
            with self.subTest(regex=regex), self.assertRaisesRegex(ValueError, r"(?i)empty|non.?empty|blank"):
                search_code("", self.root, regex=regex)

    def test_search_returns_one_record_per_matching_line_sorted_by_path_and_line_number(self):
        self.write("z.txt", "hit")
        self.write("src/a b.txt").write_bytes(b"skip\r\nhit hit\r\nhit again\n")
        self.assertEqual(search_code("hit", self.root), [
            match("src/a b.txt", 2, "hit hit"), match("src/a b.txt", 3, "hit again"),
            match("z.txt", 1, "hit"),
        ])

    def test_search_returns_empty_list_when_no_lines_match(self):
        self.assertEqual(search_code("absent phrase", self.root), [])

    def test_search_warns_once_per_undecodable_file_discards_early_hits_and_keeps_valid_hits(self):
        paths = ("data/bad.txt", "data/also-bad.txt")
        private_text = "content-that-must-stay-out-of-logs"
        for relative in paths:
            self.write(relative).write_bytes(
                f"{MARKER} {private_text}\n".encode() + b"padding\n" * 16384 + b"\xff"
            )
        with self.assertLogs(level=logging.WARNING) as captured:
            result = search_code(MARKER, self.root)
        self.assertEqual(result, [match("control.txt")])
        self.assertEqual(len(captured.records), len(paths))
        messages = [record.getMessage().replace(os.sep, "/") for record in captured.records]
        for record, message in zip(captured.records, messages):
            self.assertEqual(record.levelno, logging.WARNING)
            self.assertNotIn(private_text, message)
            self.assertNotIn(self.root.as_posix(), message)
        for relative in paths:
            self.assertEqual(sum(relative in message for message in messages), 1)

    def assert_control_only(self, **kwargs):
        self.assertEqual(list_files(**kwargs), ["control.txt"])
        self.assertEqual(read_file("control.txt", **kwargs), MARKER)
        self.assertEqual(search_code(MARKER, **kwargs), [match("control.txt")])

    def test_default_root_is_discovered_from_nested_working_directory(self):
        nested = self.root / "a" / "b"
        nested.mkdir(parents=True)
        with contextlib.chdir(nested):
            self.assert_control_only()

    def test_root_discovery_accepts_a_dot_git_file_marker(self):
        metadata = self.workspace / "metadata"
        (self.root / ".git").rename(metadata)
        self.write(".git", f"gitdir: {metadata.as_posix()}\n")
        nested = self.root / "sub"
        nested.mkdir()
        with contextlib.chdir(nested):
            self.assert_control_only()

    def test_explicit_string_and_path_roots_work_from_outside_checkout(self):
        with contextlib.chdir(self.workspace):
            for root in (self.root, str(self.root)):
                with self.subTest(root_type=type(root).__name__):
                    self.assert_control_only(repo_root=root)

    def assert_root_error(self, expected, **kwargs):
        for tool, args in ((list_files, ()), (read_file, ("control.txt",)), (search_code, (MARKER,))):
            with self.subTest(tool=tool.__name__), self.assertRaises(expected):
                tool(*args, **kwargs)

    def test_default_discovery_reports_failure_outside_a_checkout(self):
        with contextlib.chdir(self.workspace):
            self.assert_root_error((ValueError, FileNotFoundError, RuntimeError))

    def test_nonexistent_explicit_root_raises_file_not_found_inside_a_valid_checkout(self):
        self.assert_root_error(FileNotFoundError, repo_root=self.root / "missing")

    def test_regular_file_used_as_root_raises_not_a_directory(self):
        self.assert_root_error(NotADirectoryError, repo_root=self.root / "control.txt")

    def test_symlinked_root_is_accepted_and_child_links_cannot_escape_resolved_boundary(self):
        alias = self.workspace / "alias"
        self.symlink(alias, self.root)
        outside = self.workspace / "secret"
        outside.write_text(MARKER, encoding="utf-8")
        self.symlink(self.root / "escape.txt", outside)
        self.assert_control_only(repo_root=alias)
        with self.assertRaises(PermissionError):
            read_file("escape.txt", alias)

    def test_root_with_a_symlinked_ancestor_is_accepted(self):
        with tempfile.TemporaryDirectory() as parent:
            alias = Path(parent) / "var-alias"
            self.symlink(alias, self.workspace)
            self.assert_control_only(repo_root=alias / self.root.name)


if __name__ == "__main__":
    unittest.main()
