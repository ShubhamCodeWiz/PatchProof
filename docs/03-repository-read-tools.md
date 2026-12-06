# Reading a local repository with PatchProof

PatchProof’s Spec Agent is the part of the project that turns a requested change into an engineering specification. It needs to find relevant files before it can explain a change. A **checkout** is a local directory containing the project’s files, such as `/work/shop`. The **root** is the directory chosen as the boundary for one call. A trusted Python caller chooses that directory and calls three standalone functions in `tools.py`. Each call runs in a short-lived Python worker process with configurable resource budgets. The agent has no connection to them yet.

Suppose `src/cart.py` has the line `    return total` on line 12. A caller can narrow its search in three steps:

| Call | Result in this example |
|---|---|
| `list_files("/work/shop", pattern="*.py")` | `data` contains sorted eligible Python paths, including `src/cart.py`. |
| `search_code("return total", "/work/shop")` | `data` contains matching-line records such as `{"path": "src/cart.py", "line_number": 12, "text": "    return total"}`. |
| `read_file("src/cart.py", "/work/shop")` | `data` contains the complete file text, including original line endings, or the call raises an error. |

All three use the same eligibility checks. Guessing a hidden file’s name gives a caller no more access than finding its name through listing. The functions read local files. They do not run project code, edit files, contact a service, or require credentials.

## Who chooses the boundary?

The caller is trusted to choose the root. Pass a string or a Python `Path` object. An explicit root can be **any existing directory** accessible to the process. It need not contain a Git repository. An explicit `/work/shop/src` starts there and loads ignore rules from there downward. Rules in `/work/shop/.gitignore` are outside that call. Letting an untrusted caller choose the root would let it select a different readable directory entirely.

Omitting the root starts discovery in the process’s current directory. The code checks that directory and then its parents. It uses the nearest qualifying Git marker. A regular file named `.git` qualifies without opening it. Git can use this form when its bookkeeping lives elsewhere. A directory named `.git` must contain an entry named `HEAD`, normally Git’s record of the current revision. The check only looks for the entry. This extra condition came from a real failure: an empty `/tmp/.git` otherwise made the whole temporary directory look like a checkout. Discovery never runs Git.

A **symlink** is a filesystem entry that points to another path, such as `/work/current` pointing to `/work/shop`. A **junction** is a Windows directory entry that redirects access to another directory, such as `C:\work\shared` opening `D:\shared`. Discovery skips a symlink marker and a junction used as a directory marker. Once the caller or discovery selects the root, the code resolves its actual location once. A root alias is valid. This accommodates paths such as a macOS temporary directory reached through `/var`. A missing root or missing enclosing checkout raises `FileNotFoundError`. An explicit root that is a file raises `NotADirectoryError`.

## What can cross that boundary?

A **hard link** is another name for the same stored file, such as `report.txt` and `copy.txt` referring to exactly the same bytes even after either name is renamed. A **regular file** stores bytes on disk, such as a Python source file. A **named pipe**, also called a FIFO, passes data between processes: opening a pipe named `events` to read can wait for a writer.

| Rule | Allowed | Blocked | Attack or failure it addresses |
|---|---|---|---|
| Direct-read path | A path relative to the root, such as `src/cart.py`. | A path anchored to a filesystem location, or any `..` component, even in `src/../README.md`. | A caller could request a neighboring checkout or a known host file. |
| Location of an entry | An entry whose resolved location is under the chosen root. | An entry that resolves outside it. The test uses whole path components. | A sibling named `shop-private` must never qualify merely because its name starts with `shop`. |
| Links below the root | Ordinary directories and eligible regular files. | File and directory symlinks and Windows junctions, including links to internal targets. | A harmless name could redirect a read into a private directory or to an excluded file inside the checkout. |
| Number of names | A regular file with exactly one filesystem link. | Every multiply linked regular file, even if both names are legitimate project files. | A second name could expose private bytes while the visible path stays entirely inside the root. |
| Entry type | Directories for traversal and regular files for results. | Pipes, sockets, devices, and other special entries. | Opening a pipe could hang a search. Opening a device could read a live data source. |

These checks assume paths stay stable during each call. **TOCTOU** means “time of check to time of use”: for example, another process could replace a checked file with a symlink before Python opens it. Renaming a parent directory or adding a hard link during a call can also invalidate a check. The code inspects entries and later opens them by name. It does not lock the checkout or take a snapshot. The operating system’s permissions still apply.

## Which names are visible?

A **glob** is a filename pattern with wildcards, such as `*.key` for names ending in `.key`. The built-in exclusions apply to every path component at every depth. Matching ignores letter case, so `.ENV` is blocked. An excluded directory hides all its children.

| Blocked names or globs | What can stay visible | What the rule protects |
|---|---|---|
| `.git` | Project source and ordinary hidden configuration such as `.github/workflows/check.yml`. | Git configuration and history can disclose information absent from visible source. |
| `.env`, `.env.*`, `*.env`, `.envrc` | The exact lowercase names `.env.example`, `.env.sample`, and `.env.template`, subject to all other checks. | Environment files often hold passwords or service credentials. Templates are useful for learning which settings the project expects. |
| `.aws`, `.ssh`, `.netrc`, `.npmrc`, `.pypirc`, `.git-credentials`, `.pgpass`, `credentials.json`, `service-account*.json` | Other eligible configuration files. | These names commonly hold access details for cloud services, servers, package registries, databases, or Git. |
| `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa`, `id_ed25519`, `id_ecdsa`, `id_dsa` | Documentation and other eligible files alongside them. | Key material can let its holder authenticate as someone else. The broad patterns also hide some public certificates. |
| `*.tfstate` | Other eligible infrastructure files. | A saved infrastructure state can contain deployed credentials or private settings. |

**Content scanning** means inspecting the bytes inside a file for signs of a secret, such as finding a password in `README.md`. The tools check names only. A real password pasted into a permitted template or source file is readable and searchable. The three template exceptions use exact spelling. For example, `.ENV.EXAMPLE` still matches the blocked pattern.

A `.gitignore` file describes names a project wants tools to skip, such as `*.log`. A **.gitignore negation** is a rule beginning with `!` that makes a previously ignored path eligible again, such as `!keep.log` after `*.log`. **pathspec** is the Python library that interprets these patterns, for example deciding whether `*.log` matches `src/debug.log`. The tools use its `GitIgnoreSpec` matcher to handle Git-style patterns without implementing their syntax from scratch.

Each visited directory contributes its own ordinary, single-link, in-root `.gitignore`. The tool checks its filesystem type and location before reading its rules. This prevents a linked ignore file from importing rules from outside the checkout. Each pattern is relative to the directory containing it. For example, `/local.txt` in `src/.gitignore` applies to `src/local.txt` and leaves `src/deep/local.txt` alone. The deepest directory with a matching rule decides. The matcher handles rule order within each file. Only these local ignore files contribute rules. Git’s global settings, private exclude file, and list of tracked files are never consulted.

**Pruning** means skipping a directory and every file beneath it, such as stopping at `build/` before examining `build/keep.txt`. A negation inside an ignored directory has no effect because the walk never enters it. A negation in a visible directory can restore an ordinary ignored file. It cannot restore a built-in exclusion. Even with `!.env` in the root ignore file, `list_files(pattern=".env")["data"]` returns an empty list. This prevents repository rules and caller filters from becoming routes around the credential policy.

Ignore rules also affect what a reader can conclude. A repository author can hide ordinary source from all three tools. An empty search therefore answers only “did any eligible, decodable file match?” The pattern filter on listing narrows that view further. It grants no access.

## Results and resource budgets

Every successful call returns a JSON-compatible dictionary:

```python
{
    "data": [],  # list: paths; search: matching-line records; read: complete text
    "complete": True,
    "stop_reason": None,
    "skipped": {"oversized": 0, "invalid_utf8": 0},
}
```

Search and listing can return partial results. Always inspect `complete`: an empty incomplete search is not proof that no eligible file matches. `stop_reason` is `deadline`, `entry_limit`, `scan_limit`, `result_limit`, `output_limit`, or `ignore_file_limit` when a budget stops the operation. Search can finish traversal with `stop_reason=None` but `complete=False` when files were skipped. Counts describe only work already processed by the parent, not unseen files.

| `ToolLimits` field | Default | Applies to |
|---|---:|---|
| `max_file_bytes` | 1 MiB | Every content read, including ignore files |
| `max_matches` | 100 | Matching lines returned by search |
| `max_paths` | 1,000 | Paths returned by listing |
| `max_output_bytes` | 64 KiB | Entire serialized response, including metadata |
| `max_entries` | 10,000 | Directory entries examined before filtering |
| `max_scan_bytes` | 50 MiB | Actual bytes read across files, including ignore files |
| `timeout_seconds` | 5 | Worker startup and execution |

MiB and KiB mean powers of 1024. Counts and byte budgets must be positive integers; time must be positive and finite. The response budget must fit reserved metadata. Application code may supply an immutable `ToolLimits` with the keyword-only `limits` argument. A future agent wrapper must bind both root and limits in trusted application code; do not expose these controls as model arguments.

The response measurement is `len(json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode("utf-8"))`. Escaped Unicode, quotes, and backslashes count. Search/list reserve space for final metadata before admitting a result, so they can stop slightly below the configured ceiling. Individual matching lines and paths are never truncated. A count ceiling conservatively stops immediately, even if that result happens to be the last one. The collected subset is sorted; it is not guaranteed to be the globally first subset.

Direct reads either return complete text or raise `ToolLimitError`, whose `reason` identifies the exhausted budget (`file_limit`, `output_limit`, `entry_limit`, `scan_limit`, `ignore_file_limit`, or `deadline`). Thus a file below 1 MiB can still fail the 64 KiB response ceiling. Existing path, filesystem, and strict UTF-8 exceptions are preserved. Catch `UnicodeDecodeError` before its superclass `ValueError`.

Search skips oversized or invalid-UTF-8 files and reports counts. Invalid-UTF-8 skips also produce one parent-side log warning with the relative filename and no contents. Files are bounded and fully decoded before matching, so a bad byte near the end cannot leak earlier matches. Other filesystem errors still fail the call. Listing does not read ordinary file contents and may list oversized or non-UTF-8 files.

Eligible `.gitignore` files must be read and parsed before traversing their directory. An oversized ignore file stops the operation with `ignore_file_limit`; exhausting the shared byte budget stops with `scan_limit`. The tools never omit applicable ignore rules and continue. Direct reads count unrelated directory entries they examine, too. File contents are read only if their size fits the remaining scan budget.

Each call uses a spawned worker process. The parent receives incremental messages through bounded buffering and supervises the deadline separately from message reception. At expiry it terminates the worker, returns acknowledged search/list results, or raises a read limit error. Startup counts against the deadline; scheduling and cleanup may add a small return latency. These limits bound work and data, not process RSS or hostile operating-system behavior. The stable-checkout assumption still applies.

When calling from a Python script, protect application entry with `if __name__ == "__main__":` for multiprocessing spawn:

```python
from tools import ToolLimits, search_code

if __name__ == "__main__":
    result = search_code("return", "/work/shop", limits=ToolLimits())
    print(result["data"])
    if not result["complete"]:
        print(result["stop_reason"], result["skipped"])
```

Listing retains its case-sensitive whole-relative-path glob. Search remains case-sensitive literal text by default; `regex=True` uses Python regex syntax. Empty or invalid expressions raise `ValueError`. Search returns one record per matching line, with one-based line numbers and line endings removed. Direct reads preserve original line endings. No extension filter or separate binary detector is added.

## Earlier proposals and the implementation

The first proposal called for **ripgrep**, a command-line program that searches files for matching lines, for example finding `total` in Python files. The revised design chose Python search so the shared file walk controls every read. There is no external search executable, command option parsing, filename batching, or command-output parsing. Python workers provide interruptible execution without changing regex syntax. The module requires Python 3.12 or newer and pathspec. The project declares pathspec 1.1.1 or newer and locks version 1.1.1. Git is used to construct test checkouts only.

The early project notes describe line-range reads, editing, Git operations, test execution, and eventual agent calls. The shipped interface reads whole files. The other operations belong to later project work. V1 uses on-demand reads so a caller can find relevant source without sending the entire checkout to a model or maintaining a separate search index. The final plan also described Git directory discovery more loosely than the code. The extra `HEAD` check is intentional. An explicit root still needs only to be a directory.

A **least-privilege token** is a credential granting only the access a task needs, such as permission to read one private repository when fetching its checkout. Local reads use the permissions of the running process. There is no token argument. A future fetcher’s token could limit access to a remote service. It would provide no restriction on what the local process could read.

## How to verify this version

From the project directory, use `uv`, the project’s Python package manager. The first command runs the tests against temporary local clones. The second runs the same tests against temporary copies with one deliberate change at a time. This is called mutation testing: a failing test shows that it noticed that particular change.

```sh
uv run --locked pytest -v
uv run --locked python scripts/verify_security_tests.py
```

On Linux, the original unittest suite passed 39 tests and skipped the Windows junction test. Pytest reports parametrized cases separately. The migrated suite passed 96 cases with the same skip. The verifier detected 22 of 25 changes. Disabling resolved containment alone left traversal and link checks in place. Removing the explicit directory check still produced the expected error later. Linux could not exercise junction rejection. These results identify which checks the suite distinguishes independently. The pipe test runs each tool in a separate process with a five-second timeout so a blocked read fails the test suite promptly.

The bounded-tool suite passes 121 tests on Linux, with the Windows junction test skipped. It covers response and scan budgets, incomplete results, UTF-8 handling, stalled-worker cleanup, and interruption of a pathological regex under an outer timeout.

## V2 checklist

Only the pre-integration requirements below have an agreed deadline. The other triggers are reasons to reconsider an option. Their adoption remains open.

- [x] **Bound resource use before agent integration.** Configurable budgets and supervised workers now bound file reads, traversal, scan bytes, results, response size, and execution time. Structured metadata identifies incomplete results.
- [x] **Surface skipped-file warnings before agent integration.** Search returns oversized and invalid-UTF-8 counts and marks results incomplete; invalid-UTF-8 log warnings remain available.
- [ ] **Bind agent calls to the intended checkout when wiring up the Spec Agent.** The Python caller currently controls the root. Decide how trusted application code supplies it before a model can request reads. Revisit remote credentials only when implementing private checkout retrieval.
- [ ] **Revisit TOCTOU protection when another process can modify a checkout during a call.** The stability assumption would then fail. How to isolate the checkout or keep the checked file open safely on each supported platform is open.
- [ ] **Exercise junctions on Windows when validating Windows support.** Linux cannot establish their behavior. Revisit independent containment and directory-validation coverage when changing those checks.
- [ ] **Consider line ranges and file-type filters when whole-file results or broad searches cost too much.** Consider an `ignore_case` option when callers need matches across spelling variants. Preserve the existing defaults for current callers.
- [ ] **Revisit content scanning when filename-based filtering is insufficient for the intended repositories.** Ordinary files and templates can contain real credentials. Detection rules and the treatment of false alarms are open.
- [ ] **Reconsider ripgrep if measured search time becomes a problem.** Keep the Python interface and the explicit eligible file list. A future command must use `-e` to identify the query as a pattern and `--no-config` to ignore user configuration. Confirm that matching, decoding, and warnings retain the promised behavior before switching.
- [ ] **Revisit an index only if on-demand lookup fails the search workload.** An index stores a separate searchable representation of the files. It adds storage and must stay current as files and access rules change. The project has set no threshold for adopting one.
