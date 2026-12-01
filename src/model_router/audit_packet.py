"""Zero-dependency Clean-Room Stage 4 Audit Packet generator (git diff + AST symbols + verification)."""
from __future__ import annotations

import ast
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_MAX_SPEC_CHARS = 6_000
_MAX_VERIFY_CHARS = 4_000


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


def _extract_changed_py_symbols(
    file_path: Path,
    intervals: list[tuple[int, int]] | None,
) -> tuple[str, ...]:
    """Extract top-level and class-qualified Python symbol names touched by hunk intervals."""
    try:
        src = file_path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(src, filename=str(file_path))
    except (OSError, SyntaxError, ValueError):
        return ()

    found: list[str] = []
    seen: set[str] = set()

    def _add(sym: str) -> None:
        if sym not in seen:
            seen.add(sym)
            found.append(sym)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = _node_start_line(node)
            end = getattr(node, "end_lineno", start) or start
            if intervals is None or _ranges_overlap(start, end, intervals):
                _add(node.name)
        elif isinstance(node, ast.ClassDef):
            c_start = _node_start_line(node)
            c_end = getattr(node, "end_lineno", c_start) or c_start
            if intervals is not None and not _ranges_overlap(c_start, c_end, intervals):
                continue
            method_spans: list[tuple[int, int]] = []
            matched_methods: list[str] = []
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    m_start = _node_start_line(child)
                    m_end = getattr(child, "end_lineno", m_start) or m_start
                    method_spans.append((m_start, m_end))
                    if intervals is None or _ranges_overlap(m_start, m_end, intervals):
                        matched_methods.append(f"{node.name}.{child.name}")
            if intervals is None:
                _add(node.name)
                for qname in matched_methods:
                    _add(qname)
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
                for qname in matched_methods:
                    _add(qname)

    return tuple(found)


def build_audit_packet(
    cwd: Path | str = "",
    *,
    base_ref: str = "HEAD",
    spec_path: Path | str = "",
    max_diff_chars: int = 24_000,
    verify_cmd: str = "",
) -> AuditPacket:
    """Build a deterministic clean-room Stage 4 audit packet from git diff, AST symbols, and verification."""
    work_dir = Path(cwd).expanduser().resolve() if str(cwd).strip() else Path.cwd().resolve()
    ref = base_ref.strip() or "HEAD"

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
    for rel in all_files:
        if not rel.lower().endswith(".py"):
            continue
        full_file = work_dir / rel
        if not full_file.is_file():
            continue
        intervals = None if rel in untracked_set else hunks_by_file.get(rel)
        if intervals is None and rel not in untracked_set:
            continue
        syms = _extract_changed_py_symbols(full_file, intervals)
        if syms:
            changed_symbols[rel] = syms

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
    )


def format_audit_packet(packet: AuditPacket) -> str:
    """Format an AuditPacket into a clean-room markdown prompt packet (zero narrative rationale)."""
    if packet.verify_passed is True:
        verify_status = f"PASS (`{packet.verify_cmd}`)"
    elif packet.verify_passed is False:
        verify_status = f"FAIL (`{packet.verify_cmd}`)"
    else:
        verify_status = "not run"

    lines: list[str] = [
        "# Clean-Room Stage 4 Audit Packet",
        "",
        f"- Base ref: `{packet.base_ref}`",
        f"- Changed files: `{len(packet.changed_files)}`",
        f"- Verification: {verify_status}",
    ]
    if packet.spec_path:
        lines.append(f"- Spec path: `{packet.spec_path}`")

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
    return "\n".join(lines)


__all__ = [
    "AuditPacket",
    "build_audit_packet",
    "format_audit_packet",
]
