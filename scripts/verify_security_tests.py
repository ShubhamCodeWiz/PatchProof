"""Run the unchanged repository-tool tests against isolated, one-fault copies.

Run with the project's Python. The printed test names are the tests that
distinguished each faulty copy from the passing baseline.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


PROJECT = Path(__file__).resolve().parents[1]
# Each replacement changes one decision. Never combine mutations: independent
# guards can preserve the same observable behavior, which is worth reporting.
MUTATIONS = [
    ("filename exclusions", "if name in _TEMPLATES:", "if True:"),
    ("case folding", "fnmatchcase(name.casefold(), pattern)", "fnmatchcase(name, pattern)"),
    ("template exceptions", "if name in _TEMPLATES:", "if False:"),
    ("directory-relative rules", "path.relative_to(directory).as_posix()", "path.name"),
    ("nested rule precedence", "reversed(rules)", "rules"),
    ("pruning ignored directories", "or _ignored(path, is_dir, rules)",
     "or (not is_dir and _ignored(path, is_dir, rules))"),
    ("ignore-file eligibility", "mode = _entry_mode(ignore, root)", "mode = ignore.stat().st_mode"),
    ("symlink classification", "info = path.lstat()", "info = path.stat()"),
    ("hard-link count", "and info.st_nlink == 1", ""),
    ("regular-file requirement", "stat.S_ISREG(info.st_mode) and", "True and"),
    ("junction rejection", "or path.is_junction()", ""),
    ("resolved containment", "if not path.resolve(strict=True).is_relative_to(root):", "if False:"),
    ("absolute-path rejection", "relative.anchor or ", ""),
    ("parent-component rejection", ' or ".." in relative.parts', ""),
    ("root canonicalization", "Path(repo_root).resolve(strict=True)", "Path(repo_root).absolute()"),
    ("missing checkout rejection", 'raise FileNotFoundError("No enclosing Git checkout")', "return current"),
    ("explicit root existence", "resolve(strict=True)\n    if not root.is_dir()",
     "resolve(strict=False)\n    if not root.is_dir()"),
    ("directory root validation", "raise NotADirectoryError(root)", "pass"),
    ("empty query validation", "if not query:", "if False:"),
    ("regex validation", 'raise ValueError(f"Invalid regex: {exc}") from exc', "expression = None"),
    ("literal matching", "re.compile(query) if regex else None", "re.compile(query)"),
    ("flag-like literal handling", "if not query:", 'if not query or query.startswith("--"):'),
    ("strict direct-read decoding", '.decode("utf-8")', '.decode("utf-8", errors="replace")'),
    ("per-file decode warning", '_LOG.warning("Skipping file with invalid UTF-8: %s", relative)', "pass"),
    ("discard partial matches", "            continue\n        matches.extend(file_matches)",
     "            pass\n        matches.extend(file_matches)"),
]


def run_suite(folder):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-q", "--junitxml=results.xml", "tests"],
        cwd=folder, text=True, capture_output=True, timeout=120,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    report = result.stdout + result.stderr
    if result.returncode not in (0, 1):
        raise RuntimeError(report)
    cases = ET.parse(folder / "results.xml").findall(".//testcase")
    failures = [case.attrib["name"] for case in cases if case.find("failure") is not None]
    if not cases or any(case.find("error") is not None for case in cases):
        raise RuntimeError(report)
    if bool(result.returncode) != bool(failures):
        raise RuntimeError(report)
    return len(cases), sorted(failures), report


def main():
    original = (PROJECT / "tools.py").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        (folder / "tests").mkdir()
        shutil.copy2(PROJECT / "tests/test_tools.py", folder / "tests")
        module = folder / "tools.py"
        module.write_text(original, encoding="utf-8")
        count, failures, report = run_suite(folder)
        if failures:
            raise RuntimeError("Baseline must pass first:\n" + report)
        print("Baseline:", report.strip().splitlines()[-1], flush=True)
        detected = 0
        for label, before, after in MUTATIONS:
            if original.count(before) != 1:
                raise RuntimeError(f"Update mutation for changed source: {label}")
            module.write_text(original.replace(before, after), encoding="utf-8")
            ran, failures, _ = run_suite(folder)
            if ran != count:
                raise RuntimeError(f"{label}: expected {count} tests, ran {ran}")
            print(label + ": " + (", ".join(failures) or "no failing test"), flush=True)
            if failures:
                detected += 1
        print(f"Detected {detected} of {len(MUTATIONS)} mutations on {sys.platform}.")


if __name__ == "__main__":
    main()
