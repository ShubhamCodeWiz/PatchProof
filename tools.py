"""Read-only tools for a local checkout that stays stable during each call.

Concurrent replacement of checked paths can invalidate the access checks.
Secret exclusions are filename-based. Limits bound work and returned data,
not operating-system memory. Application code must control roots and limits.
"""

import io
import json
import logging
import math
import multiprocessing
import os
import queue
import threading
import time
from contextlib import closing
from dataclasses import dataclass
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
    # If no root was given, look for a Git checkout from the working directory upward.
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
    # Relative roots start at the working directory. resolve() makes the path absolute
    # and strict=True requires it to exist.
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


def _directory_rules(directory: Path, root: Path, rules: IgnoreRules, budget: "_Budget") -> IgnoreRules:
    # Carry the parent directories' rules forward and add this directory's .gitignore.
    ignore = directory / ".gitignore"
    try:
        mode = _entry_mode(ignore, root)
    except FileNotFoundError:
        return rules
    if stat.S_ISREG(mode):
        raw = budget.read(ignore, ignore=True)
        with io.StringIO(raw.decode("utf-8-sig", errors="surrogateescape"), newline=None) as stream:
            return (*rules, (directory, GitIgnoreSpec.from_lines(stream)))
    return rules


def _ignored(path: Path, is_dir: bool, rules: IgnoreRules) -> bool:
    # Check the nearest .gitignore first. A rule can either ignore or include a path.
    for directory, spec in reversed(rules):
        relative = path.relative_to(directory).as_posix()
        if is_dir:
            relative += "/"
        decision = spec.check_file(relative, separators=("/",)).include
        if decision is not None:
            return decision
    return False


def _eligible_files(root: Path, budget: "_Budget", target: Path | None = None) -> Iterator[Path]:
    """Walk eligible entries without materializing directory contents."""
    # Each pending directory carries the ignore rules inherited from its parents.
    pending: list[tuple[Path, IgnoreRules]] = [(root, ())]
    while pending:
        directory, inherited = pending.pop()
        rules = _directory_rules(directory, root, inherited, budget)
        with os.scandir(directory) as entries:
            for entry in entries:
                budget.examine()
                path = Path(entry.path)
                # When reading one file, only follow entries on the way to that file.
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


class ToolLimitError(RuntimeError):
    """A complete direct read could not fit a configured budget."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def _result(data, reason=None, skipped=None):
    # Every successful call returns one dictionary. `data` contains the paths for
    # list_files(), the file text for read_file(), or the matches for search_code().
    # The other keys describe the whole operation, including any early stop or skips.
    skipped = skipped or {"oversized": 0, "invalid_utf8": 0}
    return {"data": data, "complete": reason is None and not any(skipped.values()),
            "stop_reason": reason, "skipped": skipped.copy()}


def _json_size(value) -> int:
    return len(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("utf-8"))


@dataclass(frozen=True)
class ToolLimits:
    max_file_bytes: int = 1024 * 1024
    max_matches: int = 100
    max_paths: int = 1000
    max_output_bytes: int = 64 * 1024
    max_entries: int = 10_000
    max_scan_bytes: int = 50 * 1024 * 1024
    timeout_seconds: float = 5.0

    def __post_init__(self):
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if name == "timeout_seconds":
                valid = type(value) in (int, float) and math.isfinite(value) and value > 0
            else:
                valid = type(value) is int and value > 0
            if not valid:
                raise ValueError(f"{name} must be positive and finite")
        if self.max_output_bytes < self.envelope_size():
            raise ValueError("max_output_bytes cannot fit result metadata")

    def envelope_size(self):
        # Reserve the longest reason and maximum possible counters throughout.
        return _json_size(_result([], "ignore_file_limit", {
            "oversized": self.max_entries, "invalid_utf8": self.max_entries}))


DEFAULT_LIMITS = ToolLimits()


# Track how many directory entries and bytes the worker has examined so far.
class _Budget:
    def __init__(self, limits):
        self.limits = limits
        self.entries = 0
        self.scanned = 0

    def examine(self):
        if self.entries >= self.limits.max_entries:
            raise ToolLimitError("entry_limit")
        self.entries += 1

    def read(self, path, *, ignore=False):
        size = path.stat().st_size
        if size > self.limits.max_file_bytes:
            raise ToolLimitError("ignore_file_limit" if ignore else "file_limit")
        if size > self.limits.max_scan_bytes - self.scanned:
            raise ToolLimitError("scan_limit")
        # The checkout must stay stable. Even if it grows, never perform an
        # unbounded read or silently return a prefix as a complete file.
        with path.open("rb") as stream:
            raw = stream.read(size)
            if os.fstat(stream.fileno()).st_size != size:
                raise RuntimeError("File changed during read")
        self.scanned += len(raw)
        if len(raw) != size:
            raise RuntimeError("File changed during read")
        return raw


# Check how many items and JSON bytes a list or search can return.
class _Output:
    def __init__(self, limits, send, maximum):
        self.limits, self.send, self.maximum = limits, send, maximum
        self.size = limits.envelope_size()
        self.count = 0

    def add(self, item):
        size = _json_size(item) + bool(self.count)
        if self.size + size > self.limits.max_output_bytes:
            raise ToolLimitError("output_limit")
        self.send(("item", item))
        self.size += size
        self.count += 1
        if self.count >= self.maximum:
            raise ToolLimitError("result_limit")


def _execute(operation, args, limits, send):
    # This runs in the worker process. Each operation unpacks the arguments passed
    # by its public function, then uses send() to pass results back to _run().
    budget = _Budget(limits)
    if operation == "search":
        query, repo_root, regex = args
        if not query:
            raise ValueError("Search query cannot be empty")
        try:
            expression = re.compile(query) if regex else None
        except re.error as exc:
            raise ValueError(f"Invalid regex: {exc}") from exc
    elif operation == "list":
        repo_root, pattern = args
    else:
        path, repo_root, start_line, end_line = args
    root = _root(repo_root)
    if operation == "read":
        # The file path is relative to repo_root. For example, the caller can pass
        # "src/main.py" and the code below joins it to the chosen root.
        relative = Path(path)
        if relative.anchor or ".." in relative.parts:
            raise ValueError("Expected a relative path without '..' components")
        if not relative.parts:
            raise IsADirectoryError(root)
        with closing(_eligible_files(root, budget, root / relative)) as files:
            entry = next(files, None)
        if entry is None:
            raise FileNotFoundError(relative)
        text = budget.read(entry).decode("utf-8")
        if start_line is not None:
            # Match search_code's CR/LF line boundaries, preserving original endings.
            with io.StringIO(text, newline="") as lines:
                selected = []
                for number, line in enumerate(lines, 1):
                    if number >= start_line:
                        selected.append(line)
                    if number == end_line:
                        break
                text = "".join(selected)
        if _json_size(_result(text)) > limits.max_output_bytes:
            raise ToolLimitError("output_limit")
        send(("text", text))
        return

    output = _Output(limits, send, limits.max_paths if operation == "list" else limits.max_matches)
    with closing(_eligible_files(root, budget)) as files:
        for path in files:
            # Turn a full path into a root-relative string such as "src/main.py".
            relative = path.relative_to(root).as_posix()
            if operation == "list":
                # Send one path string per match. _run() collects them into a list.
                if pattern is None or fnmatchcase(relative, pattern):
                    output.add(relative)
                continue
            # Search needs file contents. Report oversized or invalid UTF-8 files
            # as skips so the caller can tell that the result is incomplete.
            try:
                raw = budget.read(path)
            except ToolLimitError as exc:
                if exc.reason != "file_limit":
                    raise
                send(("skip", ("oversized", relative)))
                continue
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError:
                send(("skip", ("invalid_utf8", relative)))
                continue
            # Universal newlines match the old text-file iterator, including CR.
            with io.StringIO(content, newline=None) as stream:
                for number, line in enumerate(stream, 1):
                    text = line.removesuffix("\n")
                    found = expression.search(text) if expression is not None else query in text
                    if found:
                        output.add({"path": relative, "line_number": number, "text": text})


def _worker(connection, operation, args, limits):
    # Forward completion or an exception after _execute() sends its results.
    try:
        _execute(operation, args, limits, connection.send)
        connection.send(("done", None))
    except Exception as exc:
        connection.send(("error", exc))
    finally:
        connection.close()


def _receive(connection, messages, stopped):
    """A partial pipe frame must never block the supervising thread."""
    try:
        while not stopped.is_set():
            try:
                message = connection.recv()
            except (EOFError, OSError):
                message = ("closed", None)
            while not stopped.is_set():
                try:
                    messages.put(message, timeout=0.05)
                    break
                except queue.Full:
                    pass
            if message[0] in ("closed", "done", "error"):
                return
    finally:
        connection.close()


def _run(operation, args, limits):
    # Run filesystem work in a separate process so it can be stopped on timeout.
    if not isinstance(limits, ToolLimits):
        raise TypeError("limits must be a ToolLimits instance")
    deadline = time.monotonic() + limits.timeout_seconds
    context = multiprocessing.get_context("spawn")
    receive, send = context.Pipe(duplex=False)
    process = context.Process(target=_worker, args=(send, operation, args, limits))
    messages = queue.Queue(maxsize=8)
    stopped = threading.Event()
    # The reader thread waits on the pipe while this function waits on the queue
    # with a timeout. This keeps a slow pipe read from blocking the deadline check.
    reader = threading.Thread(target=_receive, args=(receive, messages, stopped), daemon=True)
    # A read produces one string. A list or search produces multiple items in a list.
    data = "" if operation == "read" else []
    skipped = {"oversized": 0, "invalid_utf8": 0}
    reason = None
    started = False
    try:
        process.start()
        started = True
        send.close()
        reader.start()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                reason = "deadline"
                break
            try:
                kind, value = messages.get(timeout=remaining)
            except queue.Empty:
                reason = "deadline"
                break
            # The message type tells us how to update the result. An "item" adds
            # one path or search match, while "text" supplies the full file contents.
            if kind == "item":
                data.append(value)
            elif kind == "text":
                data = value
            elif kind == "skip":
                category, relative = value
                skipped[category] += 1
                if category == "invalid_utf8":
                    _LOG.warning("Skipping file with invalid UTF-8: %s", relative)
            elif kind == "done":
                break
            elif kind == "error":
                if isinstance(value, ToolLimitError):
                    reason = value.reason
                    break
                raise value
            else:
                raise RuntimeError("Repository tool worker exited without a result")
    finally:
        stopped.set()
        send.close()
        if started:
            if process.is_alive():
                process.terminate()
            process.join(timeout=0.2)
            if process.is_alive():
                process.kill()
                process.join(timeout=0.2)
            if not process.is_alive():
                process.close()
        if reader.ident is not None:
            reader.join(timeout=0.2)
        else:
            receive.close()
    # A direct read needs the complete file. A list or search can return what it
    # collected so far, with the reason it stopped in the result dictionary.
    if operation == "read" and reason:
        raise ToolLimitError(reason)
    if operation == "list":
        data.sort()
    elif operation == "search":
        data.sort(key=lambda hit: (hit["path"], hit["line_number"]))
    return _result(data, reason, skipped)


# Start here when tracing a public call. _run() starts _worker(), which calls
# _execute(). _run() then collects the worker's messages and calls _result().
def list_files(repo_root: Root = None, *, pattern: str | None = None,
               limits: ToolLimits = DEFAULT_LIMITS) -> dict:
    """Return bounded sorted paths and completeness metadata."""
    return _run("list", (repo_root, pattern), limits)


def read_file(path: str | Path, repo_root: Root = None, *,
              start_line: int | None = None, end_line: int | None = None,
              limits: ToolLimits = DEFAULT_LIMITS) -> dict:
    """Return UTF-8 text for the whole file or an inclusive, one-based line range."""
    if start_line is not None or end_line is not None:
        if type(start_line) is not int or type(end_line) is not int or not 1 <= start_line <= end_line:
            raise ValueError("Supply both line numbers with 1 <= start_line <= end_line")
    return _run("read", (path, repo_root, start_line, end_line), limits)


def search_code(query: str, repo_root: Root = None, *, regex: bool = False,
                limits: ToolLimits = DEFAULT_LIMITS) -> dict:
    """Search the target repository for literal text
    and return matching lines with their paths and line numbers."""
    return _run("search", (query, repo_root, regex), limits)


# This manual check runs with `uv run tools.py`. Importing tools skips this block.
if __name__ == "__main__":
    root = "/home/lynx/blog_website"

    # list all the files in root.
    result = list_files(root, pattern="*.html")
    for i, res in enumerate(result['data'], start=1):
        print(f"{i} {res}")

    # search code in a file
    result = search_code("Post not found", root)
    for key in result["data"]:
        print(f"\n{key}")

    # read a file
    result = read_file("templates/edit.html", root)
    print(result)

    