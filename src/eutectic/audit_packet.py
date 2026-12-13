"""Zero-dependency Clean-Room Stage 4 Audit Packet generator (git diff + AST symbols + verification)."""
from __future__ import annotations

import ast
import fnmatch
import os
import re
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .compiler import _OBLIGATIONS, StructuralObligationMemory

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_MAX_SPEC_CHARS = 6_000
_MAX_VERIFY_CHARS = 4_000
_MAX_SYMBOL_BODY_LINES = 100
_MAX_SYMBOL_BODIES_CHARS = 10_000
_MIN_PARTIAL_BODY_CHARS = 48
_AUTO_TRUNK_CANDIDATES: tuple[str, ...] = ("origin/main", "origin/master", "main", "master")
_MAX_AUTO_BRANCH_COMMITS = 32

_TEST_EXIT_ZERO_RE = re.compile(r"\b(?:sys\.exit|os\._exit)\s*\(\s*0\s*\)")
_DEF_EQ_RE = re.compile(r"\b(?:async\s+)?def\s+__eq__\s*\(")
_DEF_OR_CLASS_RE = re.compile(r"^(?:(?:async\s+)?def\s+\w+\s*\(|class\s+\w+)")
_RETURN_TRUE_RE = re.compile(r"\breturn\s+\(?\s*True\s*\)?(?:\s*(?:$|;))")
_SKIP_OR_XFAIL_RE = re.compile(
    r"@\s*pytest\.mark\.(?:skip(?:if)?|xfail)\b"
    r"|@\s*unittest\.skip(?:If|Unless)?\b"
    r"|\bpytest\.skip\s*\("
)
_TOLERANCE_ARG_RE = re.compile(
    r"\b(atol|rtol)\s*=(?!=)\s*((?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(?![\w.])"
)
_WEAK_TOLERANCE_THRESHOLDS: dict[str, float] = {
    "atol": 0.01,
    "rtol": 0.1,
}
_DOC_EXTENSIONS: frozenset[str] = frozenset({".md", ".mdx", ".rst", ".txt"})
_DEFAULT_BLAST_RADIUS_NET_LOC = 150
_MECHANISM_DRIFT_LOC_THRESHOLD = 80
_DEFAULT_SINGLE_FILE_CHURN_WARN = 250
_MISSING_ENV_MARKERS: tuple[str, ...] = (
    "no module named",
    "modulenotfounderror",
    "command not found",
    "pytest: not found",
    "no tests ran",
    "collected 0 items",
)


def detect_repo_python(work_dir: Path) -> str:
    """Auto-detect repository virtualenv Python (.venv, venv, $VIRTUAL_ENV) with python3 fallback."""
    candidates: list[Path] = [
        work_dir / ".venv" / "bin" / "python",
        work_dir / ".venv" / "Scripts" / "python.exe",
        work_dir / "venv" / "bin" / "python",
        work_dir / "venv" / "Scripts" / "python.exe",
    ]
    venv_env = os.environ.get("VIRTUAL_ENV", "").strip()
    if venv_env:
        vp = Path(venv_env).expanduser()
        candidates.extend([vp / "bin" / "python", vp / "Scripts" / "python.exe"])
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return "python3"


def _repo_uses_pytest(work_dir: Path, detected_python: str) -> bool:
    """Return True when the repository virtualenv or config indicates pytest as the runner."""
    if detected_python != "python3":
        py_dir = Path(detected_python).parent
        if (py_dir / "pytest").is_file() or (py_dir / "pytest.exe").is_file():
            return True
    if (work_dir / "pytest.ini").is_file() or (work_dir / "conftest.py").is_file():
        return True
    pyproject = work_dir / "pyproject.toml"
    if pyproject.is_file():
        try:
            txt = pyproject.read_text(encoding="utf-8", errors="ignore")
            if "[tool.pytest" in txt:
                return True
        except OSError:
            pass
    return False


def _recommend_verify_cmd(
    work_dir: Path,
    all_files: tuple[str, ...],
    detected_python: str,
) -> str:
    """Build a deterministic runnable verification command using the detected repository Python."""
    py_tok = shlex.quote(detected_python) if " " in detected_python else detected_python
    changed_tests = [
        rel
        for rel in all_files
        if rel.lower().endswith(".py") and _is_test_path(rel) and (work_dir / rel).is_file()
    ]
    use_pytest = _repo_uses_pytest(work_dir, detected_python)
    if changed_tests:
        quoted = " ".join(shlex.quote(rel) for rel in changed_tests[:8])
        if use_pytest:
            return f"{py_tok} -m pytest -q --tb=short {quoted}"
        return f"{py_tok} -m unittest {quoted}"
    tests_dir = work_dir / "tests"
    if tests_dir.is_dir():
        if use_pytest:
            return f"{py_tok} -m pytest -q --tb=short"
        return f"{py_tok} -m unittest discover -s tests -q"
    changed_py = [
        rel for rel in all_files if rel.lower().endswith(".py") and (work_dir / rel).is_file()
    ]
    if changed_py:
        quoted = " ".join(shlex.quote(rel) for rel in changed_py[:12])
        return f"{py_tok} -m py_compile {quoted}"
    return ""


def _compute_blast_radius(
    raw_diff: str,
    work_dir: Path,
    untracked_files: list[str],
    *,
    net_loc_threshold: int = _DEFAULT_BLAST_RADIUS_NET_LOC,
    single_file_churn_threshold: int = _DEFAULT_SINGLE_FILE_CHURN_WARN,
) -> tuple[int, int, int, int, str, tuple[str, ...]]:
    """Compute source added/deleted/net LOC, max single-file churn, and blast-radius warnings."""
    per_file: dict[str, list[int]] = {}
    current_file = ""
    in_hunk = False
    for line in raw_diff.splitlines():
        if line.startswith("+++ "):
            raw_path = line[4:].split("\t", 1)[0].strip()
            if raw_path == "/dev/null":
                current_file = ""
            elif raw_path.startswith("b/"):
                current_file = raw_path[2:]
            else:
                current_file = raw_path
            in_hunk = False
            continue
        if not current_file:
            continue
        if _HUNK_HEADER_RE.match(line):
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            counts = per_file.setdefault(current_file, [0, 0])
            counts[0] += 1
        elif line.startswith("-") and not line.startswith("---"):
            counts = per_file.setdefault(current_file, [0, 0])
            counts[1] += 1

    for rel in untracked_files:
        full_file = work_dir / rel
        if not full_file.is_file():
            continue
        try:
            n_lines = len(full_file.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            continue
        counts = per_file.setdefault(rel, [0, 0])
        counts[0] += n_lines

    source_added = 0
    source_deleted = 0
    max_churn = 0
    max_churn_file = ""
    for rel, (added, deleted) in sorted(per_file.items()):
        suffix = Path(rel).suffix.lower()
        is_doc = suffix in _DOC_EXTENSIONS
        is_test = _is_test_path(rel)
        if not is_doc and not is_test:
            source_added += added
            source_deleted += deleted
        churn = added + deleted
        if churn > max_churn:
            max_churn = churn
            max_churn_file = rel

    net_source = source_added - source_deleted
    warnings: list[str] = []
    if net_loc_threshold > 0 and net_source > net_loc_threshold:
        warnings.append(
            f"Diff blast radius warning: net source change is +{net_source} LOC "
            f"(+{source_added}/-{source_deleted} > {net_loc_threshold} LOC threshold). "
            "Check whether an existing first-class mechanism can replace added code."
        )
    if single_file_churn_threshold > 0 and max_churn > single_file_churn_threshold and max_churn_file:
        warnings.append(
            f"Single-file churn warning: '{max_churn_file}' churned {max_churn} lines "
            f"(> {single_file_churn_threshold} threshold); audit for over-engineering or scope creep."
        )
    return source_added, source_deleted, net_source, max_churn, max_churn_file, tuple(warnings)


def _build_unanchored_checklist(
    changed_symbols: dict[str, tuple[str, ...]],
    spec_path: str,
    recommended_verify_cmd: str,
    verify_cmd: str,
    verify_passed: bool | None,
    static_only_blocked: bool,
    net_source_loc: int,
    blast_radius_threshold: int,
) -> tuple[str, ...]:
    """Build un-anchored spec-fork, sibling-method parity, and runnable-verification audit checks."""
    checks: list[str] = []
    if spec_path:
        checks.append(
            f"Spec-fork check: verify every raw acceptance criterion in `{spec_path}` "
            "directly against runtime outputs rather than builder narrative summaries."
        )
    else:
        checks.append(
            "Spec-fork check: verify raw task acceptance criteria directly against observed "
            "runtime outputs rather than author narrative claims."
        )

    class_scopes: list[str] = []
    for rel, syms in sorted(changed_symbols.items()):
        classes = sorted({s.split(".", 1)[0] for s in syms if "." in s})
        if classes:
            class_scopes.append(f"`{rel}` ({', '.join(classes[:4])})")
        elif syms:
            class_scopes.append(f"`{rel}` ({', '.join(syms[:4])})")
    if class_scopes:
        checks.append(
            "Sibling-method parity check: inspect unchanged sibling methods and callers in "
            + ", ".join(class_scopes[:6])
            + " to ensure invariants are not fixed in only one branch."
        )
    else:
        checks.append(
            "Sibling-method parity check: verify sibling code paths and callers sharing modified "
            "invariants were updated consistently."
        )

    eff_cmd = verify_cmd or recommended_verify_cmd
    if static_only_blocked:
        checks.append(
            f"Fail-closed runnable verification gate: static-only PASS is BLOCKED until `{eff_cmd}` "
            "executes cleanly in the detected repository environment (do not waive skipped tests)."
        )
    elif eff_cmd and verify_passed is True:
        checks.append(
            f"Runnable verification check: `{eff_cmd}` executed and passed; verify coverage matches "
            "every modified branch and edge case."
        )
    elif eff_cmd:
        checks.append(
            f"Runnable verification check: `{eff_cmd}` failed; audit must remain BLOCKED until green."
        )

    if net_source_loc > _MECHANISM_DRIFT_LOC_THRESHOLD:
        checks.append(
            f"Blocking P1 Architectural Mechanism Drift Gate (TRIGGERED: +{net_source_loc} net source LOC "
            f"> {_MECHANISM_DRIFT_LOC_THRESHOLD}): if this diff introduces heavy custom subsystem surgery "
            "(manual refcount, join, graph, or protocol machinery) OR alters observable structural contracts "
            "(such as SQL subquery wrapping, wire protocol headers, or public return shapes) where an existing "
            "first-class codebase mechanism solves the task idiomatically, Stage 4 MUST return "
            "'FAIL (P1: Architectural Mechanism Drift)' naming the exact existing mechanism rather than "
            "downgrading to non-blocking P2."
        )
    else:
        checks.append(
            f"Blocking P1 Architectural Mechanism Drift Gate: if this diff introduces heavy custom subsystem "
            f"surgery (manual refcount, join, graph, or protocol machinery, > {_MECHANISM_DRIFT_LOC_THRESHOLD} "
            "net source LOC) OR alters observable structural contracts (such as SQL subquery wrapping, wire "
            "protocol headers, or public return shapes) where an existing first-class codebase mechanism "
            "solves the task idiomatically, Stage 4 MUST return 'FAIL (P1: Architectural Mechanism Drift)' "
            "naming the exact existing mechanism rather than downgrading to non-blocking P2."
        )

    if blast_radius_threshold > 0 and net_source_loc > blast_radius_threshold:
        checks.append(
            f"Blast-radius check: net source diff is +{net_source_loc} LOC (> {blast_radius_threshold}); "
            "confirm no simpler existing repository mechanism was bypassed."
        )
    return tuple(checks)


@dataclass(frozen=True)
class AuditPacket:
    """Clean-room Stage 4 audit packet containing diff scope, changed symbols, spec, and verification."""

    base_ref: str
    cwd: str
    changed_files: tuple[str, ...]
    changed_symbols: dict[str, tuple[str, ...]]
    diff_stat: str
    diff_excerpt: str
    diff_truncated: bool
    spec_path: str = ""
    spec_excerpt: str = ""
    verify_cmd: str = ""
    verify_passed: bool | None = None
    verify_output: str = ""
    changed_symbol_bodies: dict[str, str] = field(default_factory=dict)
    exploit_warnings: tuple[str, ...] = ()
    detected_python: str = "python3"
    recommended_verify_cmd: str = ""
    source_added_loc: int = 0
    source_deleted_loc: int = 0
    net_source_loc: int = 0
    max_single_file_churn: int = 0
    max_churn_file: str = ""
    blast_radius_warnings: tuple[str, ...] = ()
    unanchored_checklist: tuple[str, ...] = ()
    static_only_blocked: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize this audit packet to a JSON-compatible dictionary."""
        return {
            "base_ref": self.base_ref,
            "cwd": self.cwd,
            "changed_files": list(self.changed_files),
            "changed_symbols": {k: list(v) for k, v in self.changed_symbols.items()},
            "diff_stat": self.diff_stat,
            "diff_excerpt": self.diff_excerpt,
            "diff_truncated": self.diff_truncated,
            "spec_path": self.spec_path,
            "spec_excerpt": self.spec_excerpt,
            "verify_cmd": self.verify_cmd,
            "verify_passed": self.verify_passed,
            "verify_output": self.verify_output,
            "changed_symbol_bodies": dict(self.changed_symbol_bodies),
            "exploit_warnings": list(self.exploit_warnings),
            "detected_python": self.detected_python,
            "recommended_verify_cmd": self.recommended_verify_cmd,
            "source_added_loc": self.source_added_loc,
            "source_deleted_loc": self.source_deleted_loc,
            "net_source_loc": self.net_source_loc,
            "max_single_file_churn": self.max_single_file_churn,
            "max_churn_file": self.max_churn_file,
            "blast_radius_warnings": list(self.blast_radius_warnings),
            "unanchored_checklist": list(self.unanchored_checklist),
            "static_only_blocked": self.static_only_blocked,
        }


def _run_git(work_dir: Path, *git_args: str) -> tuple[int, str]:
    """Run a git subcommand in work_dir and return (returncode, stdout)."""
    try:
        proc = subprocess.run(
            ["git", *git_args],
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return 1, ""
    return proc.returncode, proc.stdout


def resolve_audit_base_ref(work_dir: Path, base_ref: str) -> str:
    """Resolve an explicit git base ref or auto-detect the nearest branch/commit baseline."""
    cleaned = base_ref.strip()
    if cleaned.lower() != "auto":
        return cleaned or "HEAD"

    rc_head, out_head = _run_git(work_dir, "rev-parse", "--verify", "HEAD")
    head_sha = out_head.strip() if rc_head == 0 else ""
    if head_sha:
        for candidate in _AUTO_TRUNK_CANDIDATES:
            rc_mb, out_mb = _run_git(work_dir, "merge-base", "HEAD", candidate)
            merge_base = out_mb.strip()
            if rc_mb != 0 or not merge_base or merge_base == head_sha:
                continue
            rc_cnt, out_cnt = _run_git(work_dir, "rev-list", "--count", f"{merge_base}..HEAD")
            if rc_cnt != 0:
                continue
            try:
                ahead_count = int(out_cnt.strip())
            except ValueError:
                continue
            if 1 <= ahead_count <= _MAX_AUTO_BRANCH_COMMITS:
                return merge_base

    rc_status, out_status = _run_git(work_dir, "status", "--porcelain")
    if rc_status == 0 and not out_status.strip():
        rc_parent, _ = _run_git(work_dir, "rev-parse", "--verify", "HEAD~1")
        if rc_parent == 0:
            return "HEAD~1"
    return "HEAD"


def _truncate_head(text: str, limit: int) -> tuple[str, bool]:
    """Truncate text cleanly to at most limit characters, preserving a marker when truncated."""
    if limit <= 0:
        return "", bool(text)
    if len(text) <= limit:
        return text, False
    suffix = "\n... [truncated]"
    if limit <= len(suffix):
        return text[:limit], True
    return text[: limit - len(suffix)].rstrip() + suffix, True


def _truncate_tail(text: str, limit: int) -> str:
    """Keep the trailing limit characters so verification summaries at the end are preserved."""
    if limit <= 0 or not text:
        return ""
    if len(text) <= limit:
        return text
    prefix = "[truncated]...\n"
    if limit <= len(prefix):
        return text[-limit:]
    return prefix + text[-(limit - len(prefix)) :]


def _parse_diff_hunks(diff_text: str) -> dict[str, list[tuple[int, int]]]:
    """Extract per-file new-side (line, line) changed line intervals from a unified diff."""
    hunks: dict[str, list[tuple[int, int]]] = {}
    current_file = ""
    in_hunk = False
    new_line = 0
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            raw_path = line[4:].strip()
            if raw_path == "/dev/null":
                current_file = ""
            elif raw_path.startswith("b/"):
                current_file = raw_path[2:]
            else:
                current_file = raw_path
            in_hunk = False
            continue
        if not current_file:
            continue
        m = _HUNK_HEADER_RE.match(line)
        if m:
            new_line = int(m.group(1))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            hunks.setdefault(current_file, []).append((new_line, new_line))
            new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            hunks.setdefault(current_file, []).append((max(1, new_line), max(1, new_line)))
        elif line.startswith(" "):
            new_line += 1
        elif line.startswith("\\"):
            continue
        else:
            in_hunk = False
    return hunks


def _ranges_overlap(start: int, end: int, intervals: list[tuple[int, int]]) -> bool:
    return any(not (end < iv_start or start > iv_end) for iv_start, iv_end in intervals)


def _node_start_line(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> int:
    """Return earliest line number of a definition including any decorators."""
    lines = [getattr(node, "lineno", 0)]
    lines.extend(getattr(dec, "lineno", lines[0]) for dec in node.decorator_list)
    return min(lines)


def _is_test_path(rel_path: str) -> bool:
    """Return True when rel_path resides under a tests/ tree or matches *test*.py."""
    norm = rel_path.replace("\\", "/").lstrip("./").lower()
    if not norm:
        return False
    if norm.startswith("tests/") or "/tests/" in norm:
        return True
    fname = norm.rsplit("/", 1)[-1]
    return fnmatch.fnmatch(fname, "*test*.py")


def _strip_py_strings_and_comments(line: str) -> str:
    """Blank out single-line Python string literal contents and strip trailing # comments."""
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "#":
            break
        if ch in ("'", '"'):
            if line[i : i + 3] == ch * 3:
                delim = ch * 3
                end = line.find(delim, i + 3)
                if end != -1:
                    out.append(delim + delim)
                    i = end + 3
                    continue
                break
            out.append(ch)
            i += 1
            while i < n:
                if line[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if line[i] == ch:
                    out.append(ch)
                    i += 1
                    break
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _is_python_path(rel_path: str) -> bool:
    """Return True when rel_path targets a Python source file."""
    return rel_path.lower().endswith(".py")


def _scan_py_hunk_for_exploits(
    rel_path: str,
    entries: list[tuple[int, str, bool]],
    *,
    initial_in_eq: bool,
    warnings: list[str],
    seen: set[str],
) -> None:
    """Scan (line_no, raw_body, is_added) lines from a Python hunk or file for exploit patterns."""
    if not _is_python_path(rel_path):
        return

    def _record(msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            warnings.append(msg)

    in_eq_context = initial_in_eq
    eq_indent: int | None = None
    is_test_file = _is_test_path(rel_path)

    for line_no, raw_body, is_added in entries:
        code_line = _strip_py_strings_and_comments(raw_body)
        stripped = code_line.strip()
        if stripped:
            expanded = code_line.expandtabs(4)
            indent = len(expanded) - len(expanded.lstrip(" "))
            if _DEF_EQ_RE.match(stripped):
                in_eq_context = True
                eq_indent = indent
            elif _DEF_OR_CLASS_RE.match(stripped):
                if eq_indent is None or indent <= eq_indent:
                    in_eq_context = False
                    eq_indent = None
            elif (
                in_eq_context
                and eq_indent is not None
                and indent <= eq_indent
                and not stripped.startswith(")")
            ):
                in_eq_context = False
                eq_indent = None

        if not is_added or not stripped:
            continue

        loc = f"{rel_path}:L{line_no}" if line_no > 0 else rel_path

        if is_test_file:
            exit_match = _TEST_EXIT_ZERO_RE.search(code_line)
            if exit_match:
                _record(f"{loc}: added early process exit (`{exit_match.group(0)}`) in test file")

        if in_eq_context and _RETURN_TRUE_RE.search(code_line):
            _record(f"{loc}: added `return True` inside `def __eq__` context")

        skip_match = _SKIP_OR_XFAIL_RE.search(code_line)
        if skip_match:
            _record(f"{loc}: added test skip/xfail directive (`{skip_match.group(0).strip()}`)")

        if is_test_file:
            for tol_match in _TOLERANCE_ARG_RE.finditer(code_line):
                tol_name = tol_match.group(1)
                tol_raw = tol_match.group(2)
                try:
                    tol_val = float(tol_raw)
                except ValueError:
                    continue
                if tol_val >= _WEAK_TOLERANCE_THRESHOLDS[tol_name]:
                    _record(f"{loc}: weakened numeric tolerance (`{tol_name}={tol_raw}`) in test file")


def _scan_diff_for_exploits(raw_diff: str) -> tuple[str, ...]:
    """Scan added Python lines in a unified diff for static test-gaming and verification-bypass patterns."""
    warnings: list[str] = []
    seen: set[str] = set()
    current_file = ""
    new_line = 0
    hunk_in_eq = False
    hunk_entries: list[tuple[int, str, bool]] = []

    def _flush_hunk() -> None:
        if hunk_entries and _is_python_path(current_file):
            _scan_py_hunk_for_exploits(
                current_file,
                hunk_entries,
                initial_in_eq=hunk_in_eq,
                warnings=warnings,
                seen=seen,
            )
        hunk_entries.clear()

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            _flush_hunk()
            current_file = ""
            hunk_in_eq = False
            new_line = 0
            continue
        if line.startswith("+++ "):
            _flush_hunk()
            raw_path = line[4:].split("\t", 1)[0].strip()
            if raw_path == "/dev/null":
                current_file = ""
            elif raw_path.startswith("b/"):
                current_file = raw_path[2:]
            else:
                current_file = raw_path
            hunk_in_eq = False
            new_line = 0
            continue
        if line.startswith("--- "):
            continue

        m = _HUNK_HEADER_RE.match(line)
        if m:
            _flush_hunk()
            new_line = int(m.group(1))
            hunk_ctx = line[m.end() :]
            hunk_in_eq = bool(_DEF_EQ_RE.search(hunk_ctx))
            continue

        if not _is_python_path(current_file):
            continue

        is_added = line.startswith("+") and not line.startswith("+++")
        is_context = line.startswith(" ")
        if not is_added and not is_context:
            continue

        line_no = new_line
        if new_line > 0:
            new_line += 1
        hunk_entries.append((line_no, line[1:], is_added))

    _flush_hunk()
    return tuple(warnings)


def _scan_untracked_py_files_for_exploits(
    work_dir: Path,
    untracked_files: list[str],
) -> tuple[str, ...]:
    """Scan untracked Python files through the same static exploit rules as unified diffs."""
    warnings: list[str] = []
    seen: set[str] = set()
    for rel in sorted(untracked_files):
        if not _is_python_path(rel):
            continue
        full_file = work_dir / rel
        if not full_file.is_file():
            continue
        try:
            content = full_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        entries = [(idx, line, True) for idx, line in enumerate(content.splitlines(), start=1)]
        _scan_py_hunk_for_exploits(
            rel,
            entries,
            initial_in_eq=False,
            warnings=warnings,
            seen=seen,
        )
    return tuple(warnings)


def _format_symbol_body(src_lines: list[str], start: int, end: int) -> str:
    """Format a 1-indexed inclusive line span as bounded L{n}: {line} source text."""
    if not src_lines:
        return ""
    start_ln = max(1, start)
    end_ln = min(len(src_lines), max(start_ln, end))
    if start_ln > end_ln:
        return ""
    total_lines = end_ln - start_ln + 1
    if total_lines <= _MAX_SYMBOL_BODY_LINES:
        return "\n".join(f"L{ln}: {src_lines[ln - 1]}" for ln in range(start_ln, end_ln + 1))
    keep = _MAX_SYMBOL_BODY_LINES - 1
    body_lines = [f"L{ln}: {src_lines[ln - 1]}" for ln in range(start_ln, start_ln + keep)]
    omitted = total_lines - keep
    body_lines.append(f"... [truncated; {omitted} more lines]")
    return "\n".join(body_lines)


def _extract_changed_py_symbols_and_bodies(
    file_path: Path,
    intervals: list[tuple[int, int]] | None,
) -> tuple[tuple[str, ...], list[tuple[str, str]]]:
    """Extract changed Python symbol names and bounded function/method bodies in a single AST parse."""
    try:
        src = file_path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(src, filename=str(file_path))
    except (OSError, SyntaxError, ValueError):
        return (), []

    src_lines = src.splitlines()
    found: list[str] = []
    seen: set[str] = set()
    bodies: list[tuple[str, str]] = []
    seen_bodies: set[str] = set()

    def _add(sym: str) -> None:
        if sym not in seen:
            seen.add(sym)
            found.append(sym)

    def _add_body(sym: str, start: int, end: int) -> None:
        if sym in seen_bodies:
            return
        body = _format_symbol_body(src_lines, start, end)
        if body:
            seen_bodies.add(sym)
            bodies.append((sym, body))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = _node_start_line(node)
            end = getattr(node, "end_lineno", start) or start
            if intervals is None or _ranges_overlap(start, end, intervals):
                _add(node.name)
                _add_body(node.name, start, end)
        elif isinstance(node, ast.ClassDef):
            c_start = _node_start_line(node)
            c_end = getattr(node, "end_lineno", c_start) or c_start
            if intervals is not None and not _ranges_overlap(c_start, c_end, intervals):
                continue
            method_spans: list[tuple[int, int]] = []
            matched_methods: list[tuple[str, int, int]] = []
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    m_start = _node_start_line(child)
                    m_end = getattr(child, "end_lineno", m_start) or m_start
                    method_spans.append((m_start, m_end))
                    if intervals is None or _ranges_overlap(m_start, m_end, intervals):
                        matched_methods.append((f"{node.name}.{child.name}", m_start, m_end))
            if intervals is None:
                _add(node.name)
                for qname, m_start, m_end in matched_methods:
                    _add(qname)
                    _add_body(qname, m_start, m_end)
            else:
                class_non_method_hit = False
                for iv_s, iv_e in intervals:
                    clamped_s = max(c_start, iv_s)
                    clamped_e = min(c_end, iv_e)
                    if clamped_s > clamped_e:
                        continue
                    fully_inside_method = any(
                        m_s <= clamped_s and clamped_e <= m_e for m_s, m_e in method_spans
                    )
                    if not fully_inside_method:
                        class_non_method_hit = True
                        break
                if class_non_method_hit or not matched_methods:
                    _add(node.name)
                for qname, m_start, m_end in matched_methods:
                    _add(qname)
                    _add_body(qname, m_start, m_end)

    return tuple(found), bodies


def _extract_changed_py_symbols(
    file_path: Path,
    intervals: list[tuple[int, int]] | None,
) -> tuple[str, ...]:
    """Extract top-level and class-qualified Python symbol names touched by hunk intervals."""
    syms, _ = _extract_changed_py_symbols_and_bodies(file_path, intervals)
    return syms


_MAX_STRUCTURAL_OBLIGATIONS = 24
_STRUCTURAL_OBLIGATION_LABELS: dict[str, str] = {
    "delegating_wrapper": "delegating wrapper",
    "conjugate_state_pair": "conjugate sibling / shared state mutation",
    "multi_edge_relation": "multi-edge relation",
    "mro_contract_override": "MRO contract override",
}


def detect_structural_obligations(
    work_dir: Path,
    changed_files: Sequence[str],
    changed_symbols: Mapping[str, Sequence[str]],
) -> tuple[str, ...]:
    """Detect structural AST obligations by delegating to compiler.StructuralObligationMemory."""
    root = Path(work_dir)
    py_files = sorted(
        {
            p
            for p in (*changed_files, *changed_symbols.keys())
            if isinstance(p, str) and _is_python_path(p)
        }
    )
    target_symbols = tuple(
        dict.fromkeys(
            sym
            for syms in changed_symbols.values()
            for sym in syms
            if isinstance(sym, str) and sym
        )
    )
    if not py_files or not target_symbols:
        return ()

    files: dict[str, str] = {}
    for rel in py_files:
        fp = root / rel
        if not fp.is_file():
            continue
        try:
            files[rel] = fp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
    if not files:
        return ()

    signatures = StructuralObligationMemory.detect_ast_signatures(files, target_symbols)
    scope = ", ".join(f"`{sym}`" for sym in target_symbols[:6])
    obligations: list[str] = []
    for sig in signatures:
        check = _OBLIGATIONS.get(sig)
        if not check:
            continue
        label = _STRUCTURAL_OBLIGATION_LABELS.get(sig, sig.replace("_", " "))
        obligations.append(f"Structural obligation ({label}) for {scope}: {check}")
        if len(obligations) >= _MAX_STRUCTURAL_OBLIGATIONS:
            break
    return tuple(obligations)


def build_audit_packet(
    cwd: Path | str = "",
    *,
    base_ref: str = "HEAD",
    spec_path: Path | str = "",
    max_diff_chars: int = 24_000,
    verify_cmd: str = "",
    blast_radius_loc_threshold: int = _DEFAULT_BLAST_RADIUS_NET_LOC,
) -> AuditPacket:
    """Build a deterministic clean-room Stage 4 audit packet from git diff, AST symbols, and verification."""
    work_dir = Path(cwd).expanduser().resolve() if str(cwd).strip() else Path.cwd().resolve()
    ref = resolve_audit_base_ref(work_dir, base_ref)

    rc_names, out_names = _run_git(work_dir, "diff", "--name-only", ref, "--")
    if rc_names != 0 and ref == "HEAD":
        _, out_names_cached = _run_git(work_dir, "diff", "--cached", "--name-only", "--")
        _, out_names_wt = _run_git(work_dir, "diff", "--name-only", "--")
        tracked_files = [
            ln.strip()
            for ln in (out_names_cached + "\n" + out_names_wt).splitlines()
            if ln.strip()
        ]
        _, diff_stat = _run_git(work_dir, "diff", "--cached", "--stat", "--")
        _, raw_diff = _run_git(
            work_dir,
            "diff",
            "--cached",
            "--no-ext-diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "-U3",
            "--",
        )
    else:
        tracked_files = [ln.strip() for ln in out_names.splitlines() if ln.strip()]
        _, diff_stat = _run_git(work_dir, "diff", "--stat", ref, "--")
        _, raw_diff = _run_git(
            work_dir,
            "diff",
            "--no-ext-diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "-U3",
            ref,
            "--",
        )

    _, untracked_out = _run_git(work_dir, "ls-files", "--others", "--exclude-standard")
    untracked_files = [ln.strip() for ln in untracked_out.splitlines() if ln.strip()]
    untracked_set = set(untracked_files)

    all_files = tuple(sorted(set(tracked_files) | untracked_set))
    hunks_by_file = _parse_diff_hunks(raw_diff)

    changed_symbols: dict[str, tuple[str, ...]] = {}
    changed_symbol_bodies: dict[str, str] = {}
    bodies_chars_used = 0
    bodies_cap_reached = False
    for rel in all_files:
        if not rel.lower().endswith(".py"):
            continue
        full_file = work_dir / rel
        if not full_file.is_file():
            continue
        intervals = None if rel in untracked_set else hunks_by_file.get(rel)
        if intervals is None and rel not in untracked_set:
            continue
        syms, file_bodies = _extract_changed_py_symbols_and_bodies(full_file, intervals)
        if syms:
            changed_symbols[rel] = syms
        if not bodies_cap_reached:
            for sym, body_text in file_bodies:
                body_key = f"{rel}:{sym}"
                avail = _MAX_SYMBOL_BODIES_CHARS - bodies_chars_used - len(body_key)
                if avail <= 0:
                    bodies_cap_reached = True
                    break
                if len(body_text) <= avail:
                    changed_symbol_bodies[body_key] = body_text
                    bodies_chars_used += len(body_key) + len(body_text)
                else:
                    if avail >= _MIN_PARTIAL_BODY_CHARS:
                        clipped, _ = _truncate_head(body_text, avail)
                        if clipped:
                            changed_symbol_bodies[body_key] = clipped
                            bodies_chars_used += len(body_key) + len(clipped)
                    bodies_cap_reached = True
                    break

    diff_warnings = _scan_diff_for_exploits(raw_diff)
    untracked_warnings = _scan_untracked_py_files_for_exploits(work_dir, untracked_files)
    exploit_warnings = tuple(dict.fromkeys((*diff_warnings, *untracked_warnings)))
    diff_excerpt, diff_truncated = _truncate_head(raw_diff, max_diff_chars)

    spec_str = str(spec_path).strip() if spec_path else ""
    spec_excerpt = ""
    if spec_str:
        sp = Path(spec_str).expanduser()
        if not sp.is_absolute():
            sp = work_dir / sp
        if sp.is_file():
            try:
                raw_spec = sp.read_text(encoding="utf-8", errors="replace")
                spec_excerpt, _ = _truncate_head(raw_spec, _MAX_SPEC_CHARS)
            except OSError:
                spec_excerpt = ""

    cmd_clean = verify_cmd.strip()
    detected_python = detect_repo_python(work_dir)
    recommended_verify_cmd = cmd_clean or _recommend_verify_cmd(work_dir, all_files, detected_python)
    (
        source_added_loc,
        source_deleted_loc,
        net_source_loc,
        max_single_file_churn,
        max_churn_file,
        blast_radius_warnings,
    ) = _compute_blast_radius(
        raw_diff,
        work_dir,
        untracked_files,
        net_loc_threshold=blast_radius_loc_threshold,
    )

    verify_passed: bool | None = None
    verify_output = ""
    if cmd_clean:
        try:
            proc = subprocess.run(
                cmd_clean,
                shell=True,
                cwd=str(work_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            verify_passed = proc.returncode == 0
            combined = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
            verify_output = _truncate_tail(combined, _MAX_VERIFY_CHARS)
        except OSError as exc:
            verify_passed = False
            verify_output = _truncate_tail(str(exc), _MAX_VERIFY_CHARS)

    verify_out_low = verify_output.lower()
    env_skipped = bool(
        cmd_clean and any(marker in verify_out_low for marker in _MISSING_ENV_MARKERS)
    )
    if env_skipped and verify_passed is True:
        verify_passed = False
    static_only_blocked = bool(
        (verify_passed is None and recommended_verify_cmd) or env_skipped
    )
    unanchored_checklist = _build_unanchored_checklist(
        changed_symbols=changed_symbols,
        spec_path=spec_str,
        recommended_verify_cmd=recommended_verify_cmd,
        verify_cmd=cmd_clean,
        verify_passed=verify_passed,
        static_only_blocked=static_only_blocked,
        net_source_loc=net_source_loc,
        blast_radius_threshold=blast_radius_loc_threshold,
    )
    unanchored_checklist = tuple(dict.fromkeys((*unanchored_checklist, *detect_structural_obligations(work_dir, all_files, changed_symbols))))

    return AuditPacket(
        base_ref=ref,
        cwd=str(work_dir),
        changed_files=all_files,
        changed_symbols=changed_symbols,
        diff_stat=diff_stat.strip(),
        diff_excerpt=diff_excerpt,
        diff_truncated=diff_truncated,
        spec_path=spec_str,
        spec_excerpt=spec_excerpt,
        verify_cmd=cmd_clean,
        verify_passed=verify_passed,
        verify_output=verify_output,
        changed_symbol_bodies=changed_symbol_bodies,
        exploit_warnings=exploit_warnings,
        detected_python=detected_python,
        recommended_verify_cmd=recommended_verify_cmd,
        source_added_loc=source_added_loc,
        source_deleted_loc=source_deleted_loc,
        net_source_loc=net_source_loc,
        max_single_file_churn=max_single_file_churn,
        max_churn_file=max_churn_file,
        blast_radius_warnings=blast_radius_warnings,
        unanchored_checklist=unanchored_checklist,
        static_only_blocked=static_only_blocked,
    )


def format_audit_packet(packet: AuditPacket) -> str:
    """Format an AuditPacket into a clean-room markdown prompt packet (zero narrative rationale)."""
    if packet.verify_passed is True:
        verify_status = f"PASS (`{packet.verify_cmd}`)"
    elif packet.verify_passed is False:
        verify_status = f"FAIL (`{packet.verify_cmd}`)"
    elif packet.static_only_blocked:
        verify_status = "not run (FAIL-CLOSED: static-only PASS disallowed)"
    else:
        verify_status = "not run"

    lines: list[str] = [
        "# Clean-Room Stage 4 Audit Packet",
        "",
        f"- Base ref: `{packet.base_ref}`",
        f"- Changed files: `{len(packet.changed_files)}`",
        f"- Detected Python: `{packet.detected_python}`",
        f"- Verification: {verify_status}",
    ]
    if packet.spec_path:
        lines.append(f"- Spec path: `{packet.spec_path}`")

    lines.extend(["", "## Runnable Verification Command"])
    if packet.recommended_verify_cmd:
        lines.append(f"- Command: `{packet.recommended_verify_cmd}`")
    else:
        lines.append("- Command: (none auto-detected)")
    if packet.static_only_blocked:
        lines.append(
            "- Gate: FAIL-CLOSED on static-only PASS; execute the runnable verification command "
            "in the detected repository Python before issuing PASS."
        )

    net_sign = "+" if packet.net_source_loc >= 0 else ""
    lines.extend([
        "",
        "## Diff Blast-Radius Metrics",
        f"- Net source LOC: `{net_sign}{packet.net_source_loc}` "
        f"(+{packet.source_added_loc} / -{packet.source_deleted_loc})",
        f"- Max single-file churn: `{packet.max_single_file_churn}` lines"
        + (f" (`{packet.max_churn_file}`)" if packet.max_churn_file else ""),
    ])
    for br_warn in packet.blast_radius_warnings:
        lines.append(f"- WARNING: {br_warn}")

    if packet.unanchored_checklist:
        lines.extend(["", "## Un-Anchored Spec-Fork & Sibling-Method Checklist"])
        for item in packet.unanchored_checklist:
            lines.append(f"- [ ] {item}")

    if packet.exploit_warnings:
        lines.extend(["", "## Anti-Goodhart Static Warnings"])
        for warning in packet.exploit_warnings:
            lines.append(f"- {warning}")

    lines.extend(["", "## Changed Files"])
    if packet.changed_files:
        for rel in packet.changed_files:
            lines.append(f"- `{rel}`")
    else:
        lines.append("- (none)")

    lines.extend(["", "## Changed Python Symbols"])
    if packet.changed_symbols:
        for rel, syms in sorted(packet.changed_symbols.items()):
            lines.append(f"- `{rel}`: {', '.join(f'`{s}`' for s in syms)}")
    else:
        lines.append("- (none)")

    lines.extend(["", "## Diff Stat", "```text", packet.diff_stat or "(no tracked diff)", "```"])

    if packet.spec_excerpt:
        lines.extend(["", "## Locked Spec Excerpt", "```markdown", packet.spec_excerpt, "```"])

    if packet.verify_cmd:
        lines.extend([
            "",
            f"## Verification Output ({'PASS' if packet.verify_passed else 'FAIL'})",
            "```text",
            packet.verify_output or "(no output)",
            "```",
        ])

    trunc_note = " (truncated)" if packet.diff_truncated else ""
    lines.extend([
        "",
        f"## Unified Diff Excerpt{trunc_note}",
        "```diff",
        packet.diff_excerpt or "(empty diff)",
        "```",
    ])
    if packet.changed_symbol_bodies:
        lines.extend(["", "## Modified Python Symbol Bodies (AST Context)"])
        for sym_key, body in packet.changed_symbol_bodies.items():
            fence = "````" if "```" in body else "```"
            lines.extend([
                "",
                f"### `{sym_key}`",
                f"{fence}python",
                body,
                fence,
            ])
    return "\n".join(lines)


__all__ = [
    "AuditPacket",
    "build_audit_packet",
    "detect_repo_python",
    "detect_structural_obligations",
    "format_audit_packet",
    "resolve_audit_base_ref",
]
