"""Read-only tools for a local checkout that stays stable during each call.

Concurrent replacement of checked paths can invalidate the access checks.
Secret exclusions are filename-based. File, scan and output size limits and
warning visibility need to be addressed before exposing the tools to an agent.
"""

import logging
import re
import stat
from collections.abc import Iterator
from fnmatch import fnmatchcase
from pathlib import Path

from pathspec import GitIgnoreSpec


_LOG = logging.getLogger(__name__)
_BLOCKED = (
    ".git", ".env", ".env.*", "*.env", ".envrc", ".aws", ".ssh", ".netrc",
    ".npmrc", ".pypirc", ".git-credentials", "credentials.json",
    "service-account*.json", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa",
    "id_ed25519", "id_ecdsa", "id_dsa", ".pgpass", "*.tfstate",
)
_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
type Root = str | Path | None
type IgnoreRules = tuple[tuple[Path, GitIgnoreSpec], ...]


def _root(repo_root: Root) -> Path:
    if repo_root is None:
        current = Path.cwd()
        for directory in (current, *current.parents):
            marker = directory / ".git"
            try:
                mode = marker.lstat().st_mode
                if stat.S_ISDIR(mode):
                    # Empty sandbox marker directories can appear above a checkout.
                    if marker.is_junction():
                        continue
                    (marker / "HEAD").lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(mode) or stat.S_ISDIR(mode):
                repo_root = directory
                break
        else:
            raise FileNotFoundError("No enclosing Git checkout")
    root = Path(repo_root).resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(root)
    return root


def _blocked_name(name: str) -> bool:
    if name in _TEMPLATES:
        return False
    return any(fnmatchcase(name.casefold(), pattern) for pattern in _BLOCKED)


def _entry_mode(path: Path, root: Path) -> int:
    """Return the mode of a safe directory or regular file, or zero."""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or path.is_junction():
        return 0
    if not path.resolve(strict=True).is_relative_to(root):
        return 0
    if stat.S_ISDIR(info.st_mode):
        return info.st_mode
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        return info.st_mode
    return 0


def _directory_rules(directory: Path, root: Path, rules: IgnoreRules) -> IgnoreRules:
    ignore = directory / ".gitignore"
    try:
        mode = _entry_mode(ignore, root)
    except FileNotFoundError:
        return rules
    if stat.S_ISREG(mode):
        with ignore.open(encoding="utf-8-sig", errors="surrogateescape") as stream:
            return (*rules, (directory, GitIgnoreSpec.from_lines(stream)))
    return rules


def _ignored(path: Path, is_dir: bool, rules: IgnoreRules) -> bool:
    for directory, spec in reversed(rules):
        relative = path.relative_to(directory).as_posix()
        if is_dir:
            relative += "/"
        decision = spec.check_file(relative, separators=("/",)).include
        if decision is not None:
            return decision
    return False


def _eligible_files(root: Path, target: Path | None = None) -> Iterator[Path]:
    """Walk eligible entries, pruning unrelated branches for a direct read."""
    pending: list[tuple[Path, IgnoreRules]] = [(root, ())]
    while pending:
        directory, inherited = pending.pop()
        rules = _directory_rules(directory, root, inherited)
        for path in directory.iterdir():
            if target is not None and not target.is_relative_to(path):
                continue
            mode = 0 if _blocked_name(path.name) else _entry_mode(path, root)
            is_dir = stat.S_ISDIR(mode)
            if not mode or _ignored(path, is_dir, rules):
                if target is not None:
                    raise PermissionError(f"Excluded path: {path.relative_to(root)}")
                continue
            if is_dir:
                if path == target:
                    raise IsADirectoryError(path)
                pending.append((path, rules))
            elif target is None or path == target:
                yield path
            else:
                raise NotADirectoryError(path)


def list_files(repo_root: Root = None, *, pattern: str | None = None) -> list[str]:
    """Return sorted relative POSIX paths, optionally filtered by a case-sensitive glob."""
    root = _root(repo_root)
    paths = (path.relative_to(root).as_posix() for path in _eligible_files(root))
    return sorted(path for path in paths if pattern is None or fnmatchcase(path, pattern))


def read_file(path: str | Path, repo_root: Root = None) -> str:
    """Read eligible UTF-8 text. Excluded paths raise PermissionError.

    Catch UnicodeDecodeError before its superclass ValueError when distinguishing
    invalid UTF-8 from an invalid relative path.
    """
    root = _root(repo_root)
    relative = Path(path)
    if relative.anchor or ".." in relative.parts:
        raise ValueError("Expected a relative path without '..' components")
    if not relative.parts:
        raise IsADirectoryError(root)
    entry = next(_eligible_files(root, root / relative), None)
    if entry is None:
        raise FileNotFoundError(relative)
    return entry.read_bytes().decode("utf-8")


def search_code(query: str, repo_root: Root = None, *, regex: bool = False) -> list[dict]:
    """Return matching lines from eligible UTF-8 files, ordered by path and line."""
    if not query:
        raise ValueError("Search query cannot be empty")
    try:
        expression = re.compile(query) if regex else None
    except re.error as exc:
        raise ValueError(f"Invalid regex: {exc}") from exc

    root = _root(repo_root)
    matches = []
    for path in _eligible_files(root):
        relative = path.relative_to(root).as_posix()
        file_matches = []
        try:
            with path.open(encoding="utf-8") as stream:
                for number, line in enumerate(stream, 1):
                    text = line.removesuffix("\n")
                    found = expression.search(text) if expression is not None else query in text
                    if found:
                        file_matches.append({"path": relative, "line_number": number, "text": text})
        except UnicodeDecodeError:
            _LOG.warning("Skipping file with invalid UTF-8: %s", relative)
            continue
        matches.extend(file_matches)
    return sorted(matches, key=lambda hit: (hit["path"], hit["line_number"]))
