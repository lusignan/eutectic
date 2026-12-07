"""PreToolUse guards for subagents, workflows, and inline parent-pool edit caps."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import posixpath
import re
import time
from collections import deque
from pathlib import Path
from typing import Any

from .config import RouterConfig, turn_edits_state_path
from .quota import atomic_write_json, parse_iso_utc
from .text import (
    _WORKER_TAG_RE,
    BYPASS_TURN_FLAGS,
    INLINE_EDIT_TURN_FLAGS,
    LONG_WORKER_OVERRIDE_FLAGS,
    PARENT_READ_OVERRIDE_FLAGS,
    REREAD_OVERRIDE_FLAGS,
    SCHEDULE_OVERRIDE_FLAGS,
    TEST_EDIT_OVERRIDE_FLAGS,
    TEST_LOCK_TAGS,
    WORKER_EDIT_OVERRIDE_FLAGS,
    extract_turn_flags,
    strip_code_spans,
)

ALLOW: dict[str, Any] = {"decision": "allow"}

DOC_EXTENSIONS: frozenset[str] = frozenset({
    ".md",
    ".mdx",
    ".rst",
    ".txt",
})

EDIT_TOOLS: frozenset[str] = frozenset({
    "edit_file",
    "write_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
})

READ_TOOLS: frozenset[str] = frozenset({
    "read_file",
    "grep_search",
    "find_by_name",
    "list_dir",
})

SHELL_TOOLS: frozenset[str] = frozenset({
    "run_command",
    "Bash",
})

EXECUTOR_OP_TOOLS: frozenset[str] = READ_TOOLS | frozenset({
    "run_command",
})

_ALL_EDIT_TOOLS: frozenset[str] = EDIT_TOOLS | frozenset({
    "Edit",
    "MultiEdit",
    "Write",
    "NotebookEdit",
    "replace",
})

_ALL_READ_TOOLS: frozenset[str] = READ_TOOLS | frozenset({
    "Read",
    "Grep",
    "Glob",
    "read_many_files",
    "search_file_content",
    "glob",
    "list_directory",
})

_ALL_SHELL_TOOLS: frozenset[str] = SHELL_TOOLS | frozenset({
    "run_shell_command",
    "shell",
    "execute_command",
    "terminal",
})

_GOVERNANCE_STATUS_FILENAMES: frozenset[str] = frozenset({
    "status.md",
    "decisions.md",
    "roadmap.md",
    "changelog.md",
    "report.md",
})

_STATUS_SLICE_EXTENSIONS: frozenset[str] = frozenset({
    ".log",
    ".txt",
    ".json",
    ".md",
})

_LOCKED_TEST_BASENAMES: frozenset[str] = frozenset({
    "conftest.py",
    "prepare.py",
    "autoresearch.sh",
    "autoresearch.checks.sh",
})

_WORKER_BUILDER_OR_DYAD_TAGS: frozenset[str] = frozenset({
    "[builder-xhigh]",
    "[builder-high]",
    "[builder]",
    "[builder-research]",
    "[builder-dyad]",
    "[neon]",
    "[neon-kernel]",
    "[neon-research]",
    "[neon-dyad]",
    "[neon-high]",
    "[dyad]",
    "[architect-dyad]",
    "[carbon-dyad]",
    "[architect-build]",
    "[carbon-build]",
})

_WORKER_SCOUT_TAGS: frozenset[str] = frozenset({
    "[scout]",
    "[q-scout]",
    "[scout-low]",
})

_WORKER_AUDITOR_TAGS: frozenset[str] = frozenset({
    "[cross-audit]",
    "[triad-audit]",
    "[forensic]",
    "[opus]",
    "[architect]",
    "[carbon]",
})

_WORKER_GRUNT_TAGS: frozenset[str] = frozenset({
    "[grunt]",
    "[grunt-low]",
})

_MUTATING_GIT_SUBCOMMANDS: frozenset[str] = frozenset({
    "commit",
    "reset",
    "merge",
    "checkout",
    "restore",
    "clean",
    "rm",
    "mv",
    "stash",
    "apply",
    "revert",
    "rebase",
    "cherry-pick",
    "am",
})

_GIT_GLOBAL_VALUE_FLAGS: frozenset[str] = frozenset({
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--config-env",
    "--exec-path",
})

_MUTATING_FS_COMMANDS: frozenset[str] = frozenset({
    "rm",
    "mv",
    "cp",
    "tee",
    "unlink",
    "rmdir",
    "shred",
    "truncate",
    "dd",
    "install",
    "ln",
    "patch",
})

_SHELL_PREFIX_KEYWORDS: frozenset[str] = frozenset({
    "if",
    "then",
    "elif",
    "else",
    "do",
    "while",
    "until",
    "!",
    "time",
    "coproc",
})

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

_ENV_VALUE_FLAGS: frozenset[str] = frozenset({
    "-u",
    "-C",
    "-P",
    "--unset",
    "--chdir",
})

_XARGS_VALUE_FLAGS: frozenset[str] = frozenset({
    "-a",
    "-d",
    "-E",
    "-I",
    "-J",
    "-L",
    "-n",
    "-P",
    "-R",
    "-s",
    "-S",
    "--arg-file",
    "--delimiter",
    "--eof",
    "--replace",
    "--max-lines",
    "--max-args",
    "--max-procs",
    "--max-chars",
})

_SUDO_VALUE_FLAGS: frozenset[str] = frozenset({
    "-u",
    "-g",
    "-C",
    "-h",
    "-p",
    "-r",
    "-t",
    "-T",
    "-U",
    "--user",
    "--group",
    "--chdir",
})

_TIMEOUT_VALUE_FLAGS: frozenset[str] = frozenset({
    "-s",
    "-k",
    "--signal",
    "--kill-after",
})

_SUBSHELL_BINARIES: frozenset[str] = frozenset({
    "sh",
    "bash",
    "zsh",
    "dash",
    "ksh",
})

_MAX_SHELL_SCAN_DEPTH = 8

_TRUNCATED_JSON_CONTENT_RE = re.compile(r'"content"\s*:\s*"')
_TRUNCATED_JSON_TEXT_RE = re.compile(r'"text"\s*:\s*"')
_ENVELOPE_TAG_PREFIX_RE = re.compile(
    r"^(?:</?system_message>|</?swarm_worker>)\s*",
    re.IGNORECASE,
)
_ENVELOPE_TAG_SUFFIX_RE = re.compile(
    r"\s*(?:</?system_message>|</?swarm_worker>)$",
    re.IGNORECASE,
)
_MESSAGE_META_PREFIX_RE = re.compile(
    r"^\[message\]\s+(?:[^\n]*?\s)?content=",
    re.IGNORECASE,
)
_HEADER_BOILERPLATE_PREFIXES: tuple[str, ...] = (
    "you have just started",
    "you are a worker",
    "[swarm]",
    "[board]",
    "[quota]",
)

_HANDOFF_GIT_SUBCOMMANDS: frozenset[str] = frozenset({
    "status",
    "diff",
    "log",
    "add",
    "commit",
})

_FORBIDDEN_UNQUOTED_SHELL_CHARS: frozenset[str] = frozenset({
    "\n",
    "\r",
    ";",
    "|",
    "`",
    "(",
    ")",
    "<",
    ">",
    "{",
    "}",
    "$",
})

_SWARM_TRANSCRIPT_MARKERS: tuple[str, ...] = (
    "[neon-kernel]",
    "[neon-research]",
    "[neon-dyad]",
    "[neon-high]",
    "[neon]",
    "[builder-xhigh]",
    "[builder-research]",
    "[builder-dyad]",
    "[builder-high]",
    "[builder]",
    "[scout]",
    "[q-scout]",
    "[scout-low]",
    "[carbon-dyad]",
    "[carbon-build]",
    "[carbon]",
    "[architect-dyad]",
    "[architect-build]",
    "[architect]",
    "[cross-audit]",
    "[triad-audit]",
    "[forensic]",
    "[grunt]",
    "[grunt-low]",
    "<swarm_worker>",
)

_EXPLICIT_SCHEDULE_REQUEST_RE = re.compile(
    r"(?:(?<!\w)/(?:schedule|automation)\b"
    r"|\b(?:schedule|timer|alarm|remind\w*|cron|every\s+\w+|in\s+\d+\s*(?:s|sec\w*|m|min\w*|h|hour\w*))\b)",
    re.IGNORECASE,
)

_VERIFY_CMD_RE = re.compile(
    r"\b(?:pytest|unittest|mypy|ruff|py_compile|compileall"
    r"|cargo\s+(?:test|check)|go\s+test|(?:npm|pnpm|yarn)\s+test"
    r"|vitest|jest|tsc|make\s+test)\b",
    re.IGNORECASE,
)

_VERIFY_FAIL_RE = re.compile(
    r"(?:command exited with code\s+[1-9]\d*"
    r"|exit code:\s*[1-9]\d*"
    r"|exited with status\s+[1-9]\d*"
    r"|traceback \(most recent call last\):"
    r"|^FAILED\s*\("
    r"|==+[^\n]*?\b[1-9]\d*\s+(?:failed|errors?)\b)",
    re.IGNORECASE | re.MULTILINE,
)


def is_gemini_parent(model_name: str) -> bool:
    """Return True when the active session model draws from the shared weekly Gemini pool."""
    m = model_name.strip().lower()
    if "claude" in m or "gpt" in m:
        return False
    return m in ("", "auto") or "gemini" in m or "orchestrator" in m


def handle_subagent(
    args: dict[str, Any],
    model_name: str,
    cfg: RouterConfig | None = None,
    transcript_path: str = "",
) -> dict[str, Any]:
    """Block unmanaged parent-pool invoke_subagent calls except configured specialist subagents."""
    del transcript_path
    if not is_gemini_parent(model_name):
        return ALLOW

    conf = cfg or RouterConfig.default()
    specialists = frozenset(s.lower() for s in conf.specialist_subagents)

    types: list[str] = []
    tn = args.get("TypeName")
    if tn:
        types.append(str(tn).strip().lower())
    subs = args.get("Subagents")
    if isinstance(subs, list):
        for item in subs:
            if isinstance(item, dict) and item.get("TypeName"):
                types.append(str(item["TypeName"]).strip().lower())

    if types and all(t in specialists for t in types):
        return ALLOW

    return {
        "decision": "deny",
        "reason": (
            "Eutectic (Alloy policy): invoke_subagent inherits the parent context/pool. "
            'Use the Alloy swarm pipeline instead: Architect writes the spec -> swarm(action="add", '
            f'name="neon-builder", model="{conf.models.builder_xhigh}", brief="...") builds the code -> '
            'Grunt ("[grunt]") handles docs/exports/commits -> Architect ("[carbon]") audits.'
        ),
    }


def handle_workflow(
    args: dict[str, Any],
    model_name: str,
    cfg: RouterConfig | None = None,
    transcript_path: str = "",
) -> dict[str, Any]:
    """Block unmanaged run_workflow agent(...) calls from a Gemini parent unless [allow-gemini] is set."""
    del transcript_path
    if not is_gemini_parent(model_name):
        return ALLOW

    conf = cfg or RouterConfig.default()
    parts: list[str] = []
    if args.get("Script"):
        parts.append(str(args["Script"]))
    sp = args.get("ScriptPath")
    if sp:
        p = Path(str(sp)).expanduser()
        if p.is_file():
            with contextlib.suppress(OSError):
                parts.append(p.read_text(encoding="utf-8", errors="ignore"))
    src = "\n".join(parts)
    src_low = src.lower()
    if "agent(" in src and not any(
        flag in src_low for flag in (BYPASS_TURN_FLAGS | INLINE_EDIT_TURN_FLAGS)
    ):
        return {
            "decision": "deny",
            "reason": (
                "Eutectic (Alloy policy): run_workflow agent() spawns unmanaged parent-pool agents. "
                f'Fan out via swarm(action="add", ...) using Builder ("{conf.models.builder_xhigh}") for code/empirical '
                'sweeps, Grunt ("[grunt]") for grunt work, and Architect ("[carbon]") for audits.'
            ),
        }
    return ALLOW


def resolve_transcript_path(payload: dict[str, Any]) -> str:
    """Resolve the active transcript JSONL path from explicit payload fields or brain-dir fallback."""
    for key in ("agentTranscriptPath", "transcriptPath", "transcript_path", "agent_transcript_path"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    conv_id = ""
    for key in ("conversationId", "session_id"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            conv_id = val.strip()
            break
    if not conv_id or conv_id == "." or "/" in conv_id or "\\" in conv_id or ".." in conv_id:
        return ""

    brain_env = (
        os.environ.get("EUTECTIC_BRAIN_DIR", "").strip()
        or os.environ.get("MODEL_ROUTER_BRAIN_DIR", "").strip()
        or os.environ.get("AGY_ROUTER_BRAIN_DIR", "").strip()
    )
    if brain_env:
        brain_dir = Path(brain_env).expanduser()
    else:
        try:
            brain_dir = Path.home() / ".gemini" / "antigravity" / "brain"
        except (OSError, RuntimeError):
            return ""

    logs_dir = brain_dir / conv_id / ".system_generated" / "logs"
    for fname in ("transcript.jsonl", "transcript_full.jsonl"):
        cand = logs_dir / fname
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return ""


def _canonicalize_path(raw_path: str) -> str:
    """Normalize path separators to POSIX and collapse dot segments cleanly."""
    cleaned = raw_path.replace("\\", "/").strip()
    if not cleaned:
        return ""
    return posixpath.normpath(cleaned)


def is_swarm_or_kernel_transcript(transcript_path: str) -> bool:
    """Return True if transcript_path belongs to a spawned swarm worker (exempt from inline parent cap)."""
    if not transcript_path:
        return False
    if "/subagents/" in _canonicalize_path(transcript_path).lower():
        return True
    p = Path(transcript_path).expanduser()
    if not p.is_file():
        full_p = p.with_name("transcript_full.jsonl")
        if full_p.is_file():
            p = full_p
        else:
            return False
    try:
        with p.open("r", encoding="utf-8", errors="ignore") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    first_line = head.splitlines()[0] if head else ""
    if first_line:
        try:
            first_obj = json.loads(first_line)
        except ValueError:
            first_obj = None
        if isinstance(first_obj, dict):
            if bool(first_obj.get("isSidechain")):
                return True
            if first_obj.get("step_index") == 0 and first_obj.get("type") == "SYSTEM_MESSAGE":
                return True
            row_type_up = str(first_obj.get("type") or "").strip().upper()
            row_src_up = str(first_obj.get("source") or "").strip().upper()
            raw_msg = first_obj.get("message")
            is_cc_user_root = not bool(first_obj.get("isSidechain")) and (
                first_obj.get("type") == "user"
                or (isinstance(raw_msg, dict) and raw_msg.get("role") == "user")
            )
            if (
                row_type_up == "USER_INPUT"
                or row_src_up == "USER_EXPLICIT"
                or (is_cc_user_root and "<swarm_worker>" not in first_line.lower())
            ):
                return False
    low = head.lower()
    return any(t in low for t in _SWARM_TRANSCRIPT_MARKERS)


def _read_worker_header_text(transcript_path: str) -> str:
    """Read the initial 4 KB header from transcript_full.jsonl (falling back to transcript.jsonl)."""
    if not transcript_path:
        return ""
    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    candidates: list[Path] = [full_p, p] if full_p != p else [p]
    for cand in candidates:
        if not cand.is_file():
            continue
        try:
            with cand.open("r", encoding="utf-8", errors="ignore") as fh:
                head = fh.read(4096)
        except OSError:
            continue
        first_line = head.splitlines()[0].strip() if head else ""
        if first_line:
            try:
                if isinstance(json.loads(first_line), dict):
                    return head
            except ValueError:
                pass
    if p.is_file():
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as fh:
                return fh.read(4096)
        except OSError:
            return ""
    return ""


def _decode_partial_json_string(raw: str, start: int) -> str:
    """Decode as much of a possibly truncated JSON string literal starting after its opening quote."""
    i = start
    n = len(raw)
    chars: list[str] = []
    while i < n:
        ch = raw[i]
        if ch == '"':
            break
        if ch == "\\":
            if i + 1 >= n:
                break
            nxt = raw[i + 1]
            if nxt == "n":
                chars.append("\n")
                i += 2
            elif nxt == "r":
                chars.append("\r")
                i += 2
            elif nxt == "t":
                chars.append("\t")
                i += 2
            elif nxt in ('"', "\\", "/"):
                chars.append(nxt)
                i += 2
            elif nxt == "b":
                chars.append("\b")
                i += 2
            elif nxt == "f":
                chars.append("\f")
                i += 2
            elif nxt == "u" and i + 6 <= n:
                hex_part = raw[i + 2 : i + 6]
                try:
                    code = int(hex_part, 16)
                except ValueError:
                    break
                if 0xD800 <= code <= 0xDFFF:
                    chars.append(" ")
                else:
                    chars.append(chr(code))
                i += 6
            else:
                break
            continue
        chars.append(ch)
        i += 1
    return "".join(chars)


def _extract_worker_header_messages(head_text: str) -> list[str]:
    """Extract leading non-assistant message texts from the first 4 KB of a worker transcript."""
    if not head_text:
        return []
    messages: list[str] = []
    plain_lines: list[str] = []
    parsed_any = False
    for raw_line in head_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            if (
                '"PLANNER_RESPONSE"' in line
                or '"type": "assistant"' in line
                or '"type":"assistant"' in line
                or '"role": "assistant"' in line
                or '"role":"assistant"' in line
            ):
                break
            if line.startswith("{"):
                m = _TRUNCATED_JSON_CONTENT_RE.search(line) or _TRUNCATED_JSON_TEXT_RE.search(line)
                if m is not None:
                    decoded = _decode_partial_json_string(line, m.end())
                    if decoded:
                        messages.append(decoded)
                        parsed_any = True
                continue
            plain_lines.append(line)
            continue
        if not isinstance(obj, dict):
            continue
        parsed_any = True
        row_type_up = str(obj.get("type") or "").strip().upper()
        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()
        if row_type_up == "PLANNER_RESPONSE" or role == "assistant" or row_type_up == "ASSISTANT":
            break
        content = _flatten_content_text(msg.get("content"))
        if content:
            messages.append(content)
    if plain_lines and not parsed_any:
        return ["\n".join(plain_lines)[:4096]]
    if messages:
        return messages
    return [] if parsed_any else [head_text[:4096]]


def _extract_worker_header_content(head_text: str) -> str:
    """Extract initial assignment text from the first 4 KB of a worker transcript."""
    messages = _extract_worker_header_messages(head_text)
    return "\n".join(messages)[:4096]


def _unwrap_envelope_line(raw_line: str) -> str:
    """Strip Antigravity <SYSTEM_MESSAGE>, <swarm_worker>, and [Message] ... content= wrappers."""
    cur = raw_line.strip()
    while cur:
        nxt = _ENVELOPE_TAG_PREFIX_RE.sub("", cur, count=1).strip()
        if nxt != cur:
            cur = nxt
            continue
        nxt = _MESSAGE_META_PREFIX_RE.sub("", cur, count=1).strip()
        if nxt != cur:
            cur = nxt
            continue
        nxt = _ENVELOPE_TAG_SUFFIX_RE.sub("", cur, count=1).strip()
        if nxt != cur:
            cur = nxt
            continue
        break
    return cur


def _extract_message_header_tags_checked(text: str) -> tuple[set[str], bool]:
    """Extract worker/control tags from the first substantive unwrapped line and report if found."""
    clean_full = strip_code_spans(text)
    for raw_line in clean_full.splitlines():
        unwrapped = _unwrap_envelope_line(raw_line)
        if not unwrapped:
            continue
        low_line = unwrapped.lower()
        if low_line.startswith("the following is a <system_message>"):
            continue
        if low_line.startswith(_HEADER_BOILERPLATE_PREFIXES):
            matches = _WORKER_TAG_RE.findall(low_line[:240])
            if matches:
                return {m.lower() for m in matches}, True
            continue
        return {m.lower() for m in _WORKER_TAG_RE.findall(low_line[:240])}, True
    return set(), False


def _extract_message_header_tags(text: str) -> set[str]:
    """Extract explicit worker/control tags from the first substantive header line of a message."""
    tags, _ = _extract_message_header_tags_checked(text)
    return tags


def _extract_header_role_tags(head_text: str) -> tuple[set[str], str]:
    """Extract explicit role/control tags from the first substantive leading worker header message."""
    messages = _extract_worker_header_messages(head_text)
    if not messages:
        return set(), ""
    clean_full = strip_code_spans("\n".join(messages)[:4096])
    for msg_text in messages:
        tags, found = _extract_message_header_tags_checked(msg_text)
        if found:
            return tags, clean_full
    return set(), clean_full


def _infer_worker_role_max_turns(head_text: str, cfg: RouterConfig | None = None) -> int:
    """Infer role-calibrated worker turn cap from the initial 4 KB worker transcript header."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    if th.max_worker_turns <= 0:
        return 0
    tags, _ = _extract_header_role_tags(head_text)
    if tags & _WORKER_BUILDER_OR_DYAD_TAGS:
        return th.max_worker_turns
    if tags & _WORKER_SCOUT_TAGS:
        return (
            min(th.max_worker_turns, th.max_scout_worker_turns)
            if th.max_scout_worker_turns > 0
            else th.max_worker_turns
        )
    if tags & _WORKER_AUDITOR_TAGS:
        return (
            min(th.max_worker_turns, th.max_auditor_worker_turns)
            if th.max_auditor_worker_turns > 0
            else th.max_worker_turns
        )
    if tags & _WORKER_GRUNT_TAGS:
        return (
            min(th.max_worker_turns, th.max_grunt_worker_turns)
            if th.max_grunt_worker_turns > 0
            else th.max_worker_turns
        )
    return th.max_worker_turns


def _is_readonly_worker_header(head_text: str) -> str:
    """Return a non-empty read-only role label when the worker header defines a read-only role."""
    tags, clean_full = _extract_header_role_tags(head_text)
    if tags & _WORKER_BUILDER_OR_DYAD_TAGS:
        return ""
    if tags & _WORKER_SCOUT_TAGS:
        return "scout"
    if tags & {"[cross-audit]", "[triad-audit]"}:
        return "cross-audit"
    if tags & {"[architect]", "[carbon]"}:
        low_body = clean_full[:4096].lower()
        if any(tok in low_body for tok in ("audit", "review", "diff")):
            return "clean-room-auditor"
    return ""


def _scan_backtick(cmd: str, start: int, *, in_double: bool) -> tuple[str, int]:
    """Extract inner command text and end offset for a backtick command substitution."""
    i = start + 1
    n = len(cmd)
    chars: list[str] = []
    escapable = ("\\", "`", "$", '"') if in_double else ("\\", "`", "$")
    while i < n:
        ch = cmd[i]
        if ch == "\\" and i + 1 < n:
            nxt = cmd[i + 1]
            if nxt in escapable:
                chars.append(nxt)
            else:
                chars.append(cmd[i : i + 2])
            i += 2
            continue
        if ch == "`":
            return "".join(chars), i + 1
        chars.append(ch)
        i += 1
    return "".join(chars), n


def _scan_dollar_paren(cmd: str, start: int) -> tuple[str, int]:
    """Extract inner command text and end offset for $(...), <(...), or >(...)."""
    i = start + 2
    n = len(cmd)
    depth = 1
    in_single = False
    in_double = False
    while i < n and depth > 0:
        ch = cmd[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
                i += 1
                continue
            if ch == "$" and i + 1 < n and cmd[i + 1] == "(":
                _, i = _scan_dollar_paren(cmd, i)
                continue
            if ch == "`":
                _, i = _scan_backtick(cmd, i, in_double=True)
                continue
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "`":
            _, i = _scan_backtick(cmd, i, in_double=False)
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth -= 1
            if depth == 0:
                return cmd[start + 2 : i], i + 1
            i += 1
            continue
        i += 1
    return cmd[start + 2 : n], n


def _is_pure_arithmetic_inner(inner: str) -> bool:
    """Return True when the inner text of $((...)) closes its opening paren at the final char."""
    if len(inner) < 2 or inner[0] != "(" or inner[-1] != ")":
        return False
    depth = 0
    in_single = False
    in_double = False
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
                i += 1
                continue
            if ch == "$" and i + 1 < n and inner[i + 1] == "(":
                _, i = _scan_dollar_paren(inner, i)
                continue
            if ch == "`":
                _, i = _scan_backtick(inner, i, in_double=True)
                continue
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "`":
            _, i = _scan_backtick(inner, i, in_double=False)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i == n - 1
        i += 1
    return False


def _extract_shell_substitutions(cmd: str) -> list[str]:
    """Extract executable subcommands from unquoted or double-quoted $(...), `...`, and <(...)/(>...)."""
    subs: list[str] = []
    i = 0
    n = len(cmd)
    in_single = False
    in_double = False
    while i < n:
        ch = cmd[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
                i += 1
                continue
            if ch == "$" and i + 1 < n and cmd[i + 1] == "(":
                is_arith_prefix = i + 2 < n and cmd[i + 2] == "("
                inner, i = _scan_dollar_paren(cmd, i)
                if is_arith_prefix and _is_pure_arithmetic_inner(inner):
                    subs.extend(_extract_shell_substitutions(inner[1:-1]))
                else:
                    subs.append(inner)
                continue
            if ch == "`":
                inner, i = _scan_backtick(cmd, i, in_double=True)
                subs.append(inner)
                continue
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "$" and i + 1 < n and cmd[i + 1] == "(":
            is_arith_prefix = i + 2 < n and cmd[i + 2] == "("
            inner, i = _scan_dollar_paren(cmd, i)
            if is_arith_prefix and _is_pure_arithmetic_inner(inner):
                subs.extend(_extract_shell_substitutions(inner[1:-1]))
            else:
                subs.append(inner)
            continue
        if ch == "`":
            inner, i = _scan_backtick(cmd, i, in_double=False)
            subs.append(inner)
            continue
        if ch in ("<", ">") and i + 1 < n and cmd[i + 1] == "(":
            inner, i = _scan_dollar_paren(cmd, i)
            subs.append(inner)
            continue
        i += 1
    return subs


def _has_unsafe_shell_redirection(cmd: str, *, _depth: int = 0) -> bool:
    """Return True when any unquoted or substituted > / >> redirection targets outside /dev/null and /tmp/."""
    i = 0
    n = len(cmd)
    in_single = False
    in_double = False
    while i < n:
        ch = cmd[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "$" and i + 1 < n and cmd[i + 1] == "(":
                _, i = _scan_dollar_paren(cmd, i)
                continue
            if ch == "`":
                _, i = _scan_backtick(cmd, i, in_double=True)
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "$" and i + 1 < n and cmd[i + 1] == "(":
            _, i = _scan_dollar_paren(cmd, i)
            continue
        if ch == "`":
            _, i = _scan_backtick(cmd, i, in_double=False)
            continue
        if ch == "<" and i + 1 < n and cmd[i + 1] == "(":
            _, i = _scan_dollar_paren(cmd, i)
            continue
        if ch == ">":
            i += 1
            is_append = False
            if i < n and cmd[i] == ">":
                is_append = True
                i += 1
            elif i < n and cmd[i] == "|":
                i += 1
            if not is_append and i < n and cmd[i] == "&":
                # File-descriptor duplication (e.g. 2>&1, >&2, >&-) is not a workspace write,
                # whereas bash/zsh `>&file` (e.g. `>&1foo.txt`, `>&-foo.txt`) writes to a file.
                i += 1
                while i < n and cmd[i] in " \t":
                    i += 1
                j = i
                if j < n and cmd[j] == "-":
                    j += 1
                elif j < n and cmd[j].isdigit():
                    while j < n and cmd[j].isdigit():
                        j += 1
                    if j < n and cmd[j] == "-":
                        j += 1
                if j > i and (j == n or cmd[j].isspace() or cmd[j] in ";&|)"):
                    i = j
                    continue
            while i < n and cmd[i] in " \t":
                i += 1
            target_chars: list[str] = []
            while i < n and cmd[i] not in " \t\r\n;|&()<>":
                if cmd[i] == "'" and i + 1 < n:
                    i += 1
                    while i < n and cmd[i] != "'":
                        target_chars.append(cmd[i])
                        i += 1
                    if i < n:
                        i += 1
                    continue
                if cmd[i] == '"' and i + 1 < n:
                    i += 1
                    while i < n and cmd[i] != '"':
                        if cmd[i] == "\\" and i + 1 < n:
                            target_chars.append(cmd[i + 1])
                            i += 2
                            continue
                        if cmd[i] == "$" and i + 1 < n and cmd[i + 1] == "(":
                            start_sub = i
                            _, i = _scan_dollar_paren(cmd, i)
                            target_chars.append(cmd[start_sub:i])
                            continue
                        if cmd[i] == "`":
                            start_sub = i
                            _, i = _scan_backtick(cmd, i, in_double=True)
                            target_chars.append(cmd[start_sub:i])
                            continue
                        target_chars.append(cmd[i])
                        i += 1
                    if i < n:
                        i += 1
                    continue
                if cmd[i] == "\\" and i + 1 < n:
                    target_chars.append(cmd[i + 1])
                    i += 2
                    continue
                target_chars.append(cmd[i])
                i += 1
            target = "".join(target_chars).strip()
            canon_target = _canonicalize_path(target)
            safe_target = canon_target == "/dev/null" or (
                canon_target.startswith("/tmp/") and ".." not in target
            )
            if not safe_target:
                return True
            continue
        i += 1

    subs = _extract_shell_substitutions(cmd)
    if subs:
        if _depth >= _MAX_SHELL_SCAN_DEPTH:
            return True
        for sub in subs:
            if _has_unsafe_shell_redirection(sub, _depth=_depth + 1):
                return True
    return False


def _consume_shell_redirection_target(cmd: str, start: int) -> int:
    """Advance past a redirection target token (respecting quotes, escapes, and substitutions)."""
    i = start
    n = len(cmd)
    while i < n and cmd[i] in " \t":
        i += 1
    while i < n and cmd[i] not in " \t\r\n;|&()<>":
        ch = cmd[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            i += 1
            while i < n and cmd[i] != "'":
                i += 1
            if i < n:
                i += 1
            continue
        if ch == '"':
            i += 1
            while i < n:
                if cmd[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if cmd[i] == "$" and i + 1 < n and cmd[i + 1] == "(":
                    _, i = _scan_dollar_paren(cmd, i)
                    continue
                if cmd[i] == "`":
                    _, i = _scan_backtick(cmd, i, in_double=True)
                    continue
                if cmd[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        if ch == "$" and i + 1 < n and cmd[i + 1] == "(":
            _, i = _scan_dollar_paren(cmd, i)
            continue
        if ch == "`":
            _, i = _scan_backtick(cmd, i, in_double=False)
            continue
        i += 1
    return i


def _split_shell_command_segments(cmd: str) -> list[list[str]]:
    """Split a shell command string into argv token lists for each simple command segment."""
    segments: list[list[str]] = []
    cur_seg: list[str] = []
    cur_tok: list[str] = []
    has_tok = False
    tok_quoted = False
    i = 0
    n = len(cmd)

    def _flush_tok() -> None:
        nonlocal cur_tok, has_tok, tok_quoted
        if has_tok:
            cur_seg.append("".join(cur_tok))
            cur_tok = []
            has_tok = False
            tok_quoted = False

    def _flush_seg() -> None:
        nonlocal cur_seg
        _flush_tok()
        if cur_seg:
            segments.append(cur_seg)
            cur_seg = []

    while i < n:
        ch = cmd[i]
        if ch in (" ", "\t"):
            _flush_tok()
            i += 1
            continue

        if ch == "#" and not has_tok:
            while i < n and cmd[i] not in ("\n", "\r"):
                i += 1
            continue

        if ch in ("\n", "\r", ";", "|", "(", ")"):
            _flush_seg()
            i += 1
            continue

        if ch == "&":
            if i + 1 < n and cmd[i + 1] == ">":
                _flush_tok()
                i += 2
                if i < n and cmd[i] == ">":
                    i += 1
                i = _consume_shell_redirection_target(cmd, i)
                continue
            _flush_seg()
            i += 1
            continue

        if ch in ("{", "}") and not has_tok:
            nxt_is_boundary = i + 1 >= n or cmd[i + 1] in " \t\r\n;|&()"
            if nxt_is_boundary:
                _flush_seg()
                i += 1
                continue

        if ch in ("<", ">"):
            if i + 1 < n and cmd[i + 1] == "(":
                _, i = _scan_dollar_paren(cmd, i)
                cur_tok.append("SUBST")
                has_tok = True
                continue
            if has_tok and not tok_quoted and "".join(cur_tok).isdigit():
                cur_tok = []
                has_tok = False
                tok_quoted = False
            else:
                _flush_tok()
            i += 1
            if ch == "<":
                if i < n and cmd[i] == "<":
                    i += 1
                    if i < n and cmd[i] in ("<", "-"):
                        i += 1
                elif i < n and cmd[i] in ("&", ">"):
                    i += 1
            else:
                if i < n and cmd[i] in (">", "&", "|"):
                    i += 1
            i = _consume_shell_redirection_target(cmd, i)
            continue

        if ch == "\\":
            if i + 1 < n:
                if cmd[i + 1] in ("\n", "\r"):
                    i += 2
                    continue
                cur_tok.append(cmd[i + 1])
                has_tok = True
                tok_quoted = True
                i += 2
                continue
            i += 1
            continue

        if ch == "'":
            has_tok = True
            tok_quoted = True
            i += 1
            while i < n and cmd[i] != "'":
                cur_tok.append(cmd[i])
                i += 1
            if i < n:
                i += 1
            continue

        if ch == '"':
            has_tok = True
            tok_quoted = True
            i += 1
            while i < n:
                if cmd[i] == "\\" and i + 1 < n:
                    nxt = cmd[i + 1]
                    if nxt in ('"', "\\", "$", "`"):
                        cur_tok.append(nxt)
                    elif nxt != "\n":
                        cur_tok.append(cmd[i : i + 2])
                    i += 2
                    continue
                if cmd[i] == "$" and i + 1 < n and cmd[i + 1] == "(":
                    _, i = _scan_dollar_paren(cmd, i)
                    cur_tok.append("SUBST")
                    continue
                if cmd[i] == "`":
                    _, i = _scan_backtick(cmd, i, in_double=True)
                    cur_tok.append("SUBST")
                    continue
                if cmd[i] == '"':
                    i += 1
                    break
                cur_tok.append(cmd[i])
                i += 1
            continue

        if ch == "$" and i + 1 < n and cmd[i + 1] == "(":
            _, i = _scan_dollar_paren(cmd, i)
            cur_tok.append("SUBST")
            has_tok = True
            continue

        if ch == "`":
            _, i = _scan_backtick(cmd, i, in_double=False)
            cur_tok.append("SUBST")
            has_tok = True
            continue

        cur_tok.append(ch)
        has_tok = True
        i += 1

    _flush_seg()
    return segments


def _is_mutating_git_tokens(tokens: list[str]) -> bool:
    """Return True when tokenized git invocation executes a workspace-mutating subcommand or output write."""
    pos = 1
    n = len(tokens)
    while pos < n and tokens[pos].startswith("-"):
        flag = tokens[pos]
        if flag == "--":
            pos += 1
            break
        if flag in _GIT_GLOBAL_VALUE_FLAGS:
            pos += 2
            continue
        pos += 1
    if pos >= n:
        return False
    subcmd = tokens[pos].lower()
    if subcmd in _MUTATING_GIT_SUBCOMMANDS:
        return True
    rest = tokens[pos + 1 :]
    if subcmd in ("diff", "log"):
        for arg in rest:
            if arg == "--output" or arg.startswith("--output="):
                return True
    return False


def _is_mutating_sed_tokens(tokens: list[str]) -> bool:
    """Return True when tokenized sed/gsed invocation enables in-place editing (-i / --in-place)."""
    pos = 1
    n = len(tokens)
    while pos < n:
        arg = tokens[pos]
        if arg == "--":
            break
        if arg in ("-e", "-f"):
            pos += 2
            continue
        if arg == "--in-place" or arg.startswith("--in-place="):
            return True
        if arg.startswith("-") and not arg.startswith("--") and len(arg) >= 2:
            for ch in arg[1:]:
                if ch == "i":
                    return True
                if ch in ("e", "f"):
                    break
        pos += 1
    return False


def _is_mutating_perl_tokens(tokens: list[str]) -> bool:
    """Return True when tokenized perl invocation enables in-place editing (-i)."""
    pos = 1
    n = len(tokens)
    while pos < n:
        arg = tokens[pos]
        if arg == "--" or arg == "-" or not arg.startswith("-"):
            break
        if arg in ("-e", "-E", "-I"):
            pos += 2
            continue
        if not arg.startswith("--") and len(arg) >= 2:
            for ch in arg[1:]:
                if ch == "i":
                    return True
                if ch in ("e", "E", "I", "M", "m", "F", "d", "x", "V", "v", "0"):
                    break
        pos += 1
    return False


def _is_mutating_command_tokens(tokens: list[str], *, _depth: int = 0) -> bool:
    """Return True when a tokenized simple command mutates workspace files (unwrapping wrappers)."""
    cur = list(tokens)
    steps = 0
    while cur and steps < 16:
        steps += 1
        head = cur[0]
        if head in _SHELL_PREFIX_KEYWORDS:
            cur = cur[1:]
            continue
        if _ENV_ASSIGN_RE.match(head):
            cur = cur[1:]
            continue

        cmd_name = posixpath.basename(head).lower()
        if cmd_name == "env":
            idx = 1
            while idx < len(cur):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if tok in ("-S", "--split-string"):
                    if idx + 1 < len(cur) and (
                        _depth >= _MAX_SHELL_SCAN_DEPTH
                        or _is_mutating_shell_command(cur[idx + 1], _depth=_depth + 1)
                    ):
                        return True
                    idx += 2
                    continue
                if tok.startswith("--split-string="):
                    split_val = tok.split("=", 1)[1]
                    if _depth >= _MAX_SHELL_SCAN_DEPTH or _is_mutating_shell_command(
                        split_val, _depth=_depth + 1
                    ):
                        return True
                    idx += 1
                    continue
                if tok.startswith("-S") and len(tok) > 2:
                    if _depth >= _MAX_SHELL_SCAN_DEPTH or _is_mutating_shell_command(
                        tok[2:], _depth=_depth + 1
                    ):
                        return True
                    idx += 1
                    continue
                if tok in _ENV_VALUE_FLAGS:
                    idx += 2
                    continue
                if tok.startswith("-") or _ENV_ASSIGN_RE.match(tok):
                    idx += 1
                    continue
                break
            cur = cur[idx:]
            continue

        if cmd_name == "command":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if not tok.startswith("--") and ("v" in tok[1:] or "V" in tok[1:]):
                    return False
                idx += 1
            cur = cur[idx:]
            continue

        if cmd_name == "builtin" or cmd_name == "nohup":
            idx = 1
            if idx < len(cur) and cur[idx] == "--":
                idx += 1
            cur = cur[idx:]
            continue

        if cmd_name == "exec":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if tok == "-a":
                    idx += 2
                    continue
                idx += 1
            cur = cur[idx:]
            continue

        if cmd_name == "nice":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if tok in ("-n", "--adjustment"):
                    idx += 2
                    continue
                idx += 1
            cur = cur[idx:]
            continue

        if cmd_name == "timeout":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if tok in _TIMEOUT_VALUE_FLAGS:
                    idx += 2
                    continue
                idx += 1
            if idx < len(cur):
                idx += 1
            cur = cur[idx:]
            continue

        if cmd_name == "sudo":
            idx = 1
            while idx < len(cur):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if tok in _SUDO_VALUE_FLAGS:
                    idx += 2
                    continue
                if tok.startswith("-") or _ENV_ASSIGN_RE.match(tok):
                    idx += 1
                    continue
                break
            cur = cur[idx:]
            continue

        if cmd_name == "xargs":
            idx = 1
            while idx < len(cur) and cur[idx].startswith("-"):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if tok in _XARGS_VALUE_FLAGS:
                    idx += 2
                    continue
                idx += 1
            cur = cur[idx:]
            continue

        if cmd_name == "eval" and len(cur) > 1:
            return _depth >= _MAX_SHELL_SCAN_DEPTH or _is_mutating_shell_command(
                " ".join(cur[1:]), _depth=_depth + 1
            )

        if cmd_name in _SUBSHELL_BINARIES:
            idx = 1
            has_c = False
            while idx < len(cur) and len(cur[idx]) >= 2 and cur[idx][0] in ("-", "+"):
                tok = cur[idx]
                if tok == "--":
                    idx += 1
                    break
                if tok in ("-o", "+o"):
                    idx += 2
                    continue
                if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
                    has_c = True
                idx += 1
            if has_c and idx < len(cur):
                return _depth >= _MAX_SHELL_SCAN_DEPTH or _is_mutating_shell_command(
                    cur[idx], _depth=_depth + 1
                )
            return False

        if cmd_name == "find":
            idx = 1
            while idx < len(cur):
                tok = cur[idx]
                if tok == "-delete":
                    return True
                if tok in ("-exec", "-execdir", "-ok", "-okdir"):
                    end = idx + 1
                    while end < len(cur) and cur[end] not in (";", "+"):
                        end += 1
                    sub_tokens = cur[idx + 1 : end]
                    if sub_tokens and (
                        _depth >= _MAX_SHELL_SCAN_DEPTH
                        or _is_mutating_command_tokens(sub_tokens, _depth=_depth + 1)
                    ):
                        return True
                    idx = end + 1
                    continue
                idx += 1
            return False

        if cmd_name in _MUTATING_FS_COMMANDS:
            return True
        if cmd_name == "git":
            return _is_mutating_git_tokens(cur)
        if cmd_name in ("sed", "gsed"):
            return _is_mutating_sed_tokens(cur)
        if cmd_name == "perl":
            return _is_mutating_perl_tokens(cur)
        return False

    return False


def _is_mutating_shell_command(cmd: str, *, _depth: int = 0) -> bool:
    """Return True when a shell command performs workspace mutations disallowed for read-only workers."""
    if not cmd or not cmd.strip():
        return False
    if _has_unsafe_shell_redirection(cmd, _depth=_depth):
        return True
    for seg in _split_shell_command_segments(cmd):
        if _is_mutating_command_tokens(seg, _depth=_depth):
            return True
    subs = _extract_shell_substitutions(cmd)
    if subs:
        if _depth >= _MAX_SHELL_SCAN_DEPTH:
            return True
        for sub in subs:
            if _is_mutating_shell_command(sub, _depth=_depth + 1):
                return True
    return False


def _is_locked_test_path(target_path: str) -> bool:
    """Return True when target_path touches protected test/benchmark/evaluation harness files."""
    norm = _canonicalize_path(target_path)
    if not norm or norm == ".":
        return False
    low = norm.lower()
    while low.startswith("./"):
        low = low[2:]
    if low.startswith(("tests/", "benchmarks/")) or "/tests/" in low or "/benchmarks/" in low:
        return True
    fname = low.rsplit("/", 1)[-1]
    if fname in _LOCKED_TEST_BASENAMES:
        return True
    return (fname.startswith("test_") and fname.endswith(".py")) or fname.endswith("_test.py")


def _parse_optional_int(val: Any) -> int | None:
    if isinstance(val, int) and not isinstance(val, bool):
        return int(val)
    if isinstance(val, str) and val.strip():
        try:
            return int(val.strip())
        except ValueError:
            return None
    return None


def _extract_read_span(call_args: dict[str, Any]) -> tuple[int | None, int | None]:
    """Extract normalized (start_line, end_line) from Antigravity or Claude Code read tool args."""
    start = _parse_optional_int(call_args.get("StartLine"))
    end = _parse_optional_int(call_args.get("EndLine"))
    if start is not None or end is not None:
        return start, end
    offset = _parse_optional_int(call_args.get("offset"))
    limit = _parse_optional_int(call_args.get("limit"))
    if offset is not None:
        if limit is not None and limit > 0:
            return offset, offset + limit - 1
        return offset, None
    if limit is not None and limit > 0:
        return 1, limit
    return None, None


def _range_covers(
    prior_start: int | None,
    prior_end: int | None,
    cur_start: int | None,
    cur_end: int | None,
) -> bool:
    """Return True when a prior read range [prior_start, prior_end] covers [cur_start, cur_end]."""
    if prior_start is None and prior_end is None:
        return True
    p_s = 1 if prior_start is None else prior_start
    c_s = 1 if cur_start is None else cur_start
    if p_s > c_s:
        return False
    return prior_end is None or (cur_end is not None and cur_end <= prior_end)


def _is_exempt_parent_status_read(
    args: dict[str, Any],
    normalized_target: str,
    max_status_read_lines: int,
) -> bool:
    """Return True for bounded governance/status reads exempt from heavy parent scout-offload caps."""
    if not normalized_target:
        return False
    p = Path(normalized_target)
    if p.name.lower() in _GOVERNANCE_STATUS_FILENAMES:
        return True
    if max_status_read_lines > 0 and p.suffix.lower() in _STATUS_SLICE_EXTENSIONS:
        start, end = _extract_read_span(args)
        eff_start = 1 if (start is None and end is not None) else start
        if (
            eff_start is not None
            and end is not None
            and end >= eff_start
            and (end - eff_start + 1) <= max_status_read_lines
        ):
            return True
    return False


def _parse_args_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
        except ValueError:
            return None
        if isinstance(loaded, dict):
            return loaded
    return None


def _extract_row_tool_calls(obj: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Extract (tool_name, args_dict) pairs from an Antigravity or Claude Code JSONL transcript row."""
    row_type = str(obj.get("type") or "").strip()
    row_type_up = row_type.upper()
    raw_msg = obj.get("message")
    msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
    role = str(msg.get("role") or "").strip().lower()

    out: list[tuple[str, dict[str, Any]]] = []
    if row_type_up in ("PLANNER_RESPONSE", "TOOL_CALL"):
        raw_calls = obj.get("tool_calls") or obj.get("toolCalls")
        if isinstance(raw_calls, list):
            call_items = raw_calls
        elif row_type_up == "TOOL_CALL":
            call_items = [obj]
        else:
            call_items = []
        for tc in call_items:
            if not isinstance(tc, dict):
                continue
            raw_fn = tc.get("function")
            fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else tc
            tname = str(fn.get("name") or tc.get("tool_name") or "").strip()
            if not tname:
                continue
            raw_a: Any = None
            for container in (fn, tc):
                if "args" in container:
                    raw_a = container.get("args")
                    break
                if "arguments" in container:
                    raw_a = container.get("arguments")
                    break
                if "input" in container:
                    raw_a = container.get("input")
                    break
            out.append((tname, _parse_args_dict(raw_a) or {}))
    elif role == "assistant" or row_type == "assistant":
        content = msg.get("content")
        if isinstance(content, list):
            for blk in content:
                if not isinstance(blk, dict):
                    continue
                if str(blk.get("type") or "").strip().lower() != "tool_use":
                    continue
                tname = str(blk.get("name") or "").strip()
                if not tname:
                    continue
                raw_a = blk.get("input") if "input" in blk else blk.get("args")
                out.append((tname, _parse_args_dict(raw_a) or {}))
    return out


def transcript_bytes(transcript_path: str) -> int:
    """Return max byte size across the active transcript and sibling transcript_full.jsonl."""
    if not transcript_path:
        return 0
    p = Path(transcript_path).expanduser()
    mx = 0
    for cand in (p, p.with_name("transcript_full.jsonl")):
        try:
            if cand.is_file():
                mx = max(mx, int(cand.stat().st_size))
        except OSError:
            pass
    return mx


def _extract_claude_user_prompt_text(content: Any) -> str | None:
    """Return user prompt text for a real Claude Code user message, or None for tool_result rows."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        has_tool_result = any(
            isinstance(blk, dict) and str(blk.get("type") or "").strip().lower() == "tool_result"
            for blk in content
        )
        if has_tool_result:
            return None
        parts = [
            str(blk.get("text") or "")
            for blk in content
            if isinstance(blk, dict) and str(blk.get("type") or "").strip().lower() == "text"
        ]
        joined = "\n".join(p for p in parts if p)
        return joined if joined else None
    return None


def infer_claude_last_user_input(transcript_path: str) -> str:
    """Extract the latest real non-tool_result Claude Code user prompt text from transcript_path."""
    if not transcript_path:
        return ""
    p = Path(transcript_path).expanduser()
    if not p.is_file():
        return ""
    try:
        size = p.stat().st_size
        if size <= 0:
            return ""
        with p.open("rb") as fh:
            for window in (32_768, 262_144, 2_097_152):
                offset = max(0, size - window)
                fh.seek(offset)
                chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
                lines = chunk.splitlines()
                if offset > 0 and lines:
                    lines = lines[1:]
                for line in reversed(lines):
                    if '"user"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    row_type = str(obj.get("type") or "").strip()
                    raw_msg = obj.get("message")
                    msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
                    role = str(msg.get("role") or "").strip().lower()
                    if role == "user" or row_type == "user":
                        prompt_txt = _extract_claude_user_prompt_text(msg.get("content"))
                        if prompt_txt is not None:
                            return prompt_txt
                if offset == 0:
                    break
    except OSError:
        return ""
    return ""


def latest_turn_and_batch_context(transcript_path: str) -> tuple[str, str]:
    """Return (user_turn_salt, batch_id) from the tail of Antigravity or Claude Code transcriptPath."""
    if not transcript_path:
        return "", ""
    p = Path(transcript_path).expanduser()
    if not p.is_file():
        return "", ""
    user_salt = ""
    latest_planner = "init"
    saw_planner = False
    try:
        size = p.stat().st_size
        if size <= 0:
            return "", ""
        with p.open("rb") as fh:
            for window in (262_144, 2_097_152):
                offset = max(0, size - window)
                fh.seek(offset)
                chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
                lines = chunk.splitlines()
                if offset > 0 and lines:
                    lines = lines[1:]
                for line_idx in range(len(lines) - 1, -1, -1):
                    line = lines[line_idx]
                    if not saw_planner and '"PLANNER_RESPONSE"' in line:
                        try:
                            p_obj = json.loads(line)
                            if isinstance(p_obj, dict) and p_obj.get("type") == "PLANNER_RESPONSE":
                                latest_planner = f"p{p_obj.get('step_index')}"
                                saw_planner = True
                                continue
                        except ValueError:
                            pass
                    if '"USER_INPUT"' in line:
                        try:
                            u_obj = json.loads(line)
                            if isinstance(u_obj, dict) and u_obj.get("type") == "USER_INPUT":
                                user_salt = f"{u_obj.get('step_index')}:{u_obj.get('created_at') or ''}"
                                return user_salt, latest_planner
                        except ValueError:
                            pass
                    if not saw_planner and '"assistant"' in line:
                        try:
                            a_obj = json.loads(line)
                        except ValueError:
                            a_obj = None
                        if isinstance(a_obj, dict):
                            a_type = str(a_obj.get("type") or "").strip()
                            a_raw_msg = a_obj.get("message")
                            a_msg: dict[str, Any] = a_raw_msg if isinstance(a_raw_msg, dict) else a_obj
                            a_role = str(a_msg.get("role") or "").strip().lower()
                            if a_type == "assistant" or a_role == "assistant":
                                msg_id = str(
                                    a_msg.get("id")
                                    or a_obj.get("uuid")
                                    or a_obj.get("requestId")
                                    or ""
                                ).strip()
                                latest_planner = f"cc:{msg_id}" if msg_id else f"cc{line_idx}"
                                saw_planner = True
                                continue
                    if '"user"' in line:
                        try:
                            cu_obj = json.loads(line)
                        except ValueError:
                            cu_obj = None
                        if isinstance(cu_obj, dict):
                            cu_type = str(cu_obj.get("type") or "").strip()
                            cu_raw_msg = cu_obj.get("message")
                            cu_msg: dict[str, Any] = cu_raw_msg if isinstance(cu_raw_msg, dict) else cu_obj
                            cu_role = str(cu_msg.get("role") or "").strip().lower()
                            if cu_type == "user" or cu_role == "user":
                                prompt_txt = _extract_claude_user_prompt_text(cu_msg.get("content"))
                                if prompt_txt is not None:
                                    uid = str(cu_obj.get("uuid") or cu_obj.get("id") or "").strip()
                                    uts = str(
                                        cu_obj.get("timestamp") or cu_obj.get("created_at") or ""
                                    ).strip()
                                    if uid or uts:
                                        user_salt = f"cc:{uid or line_idx}:{uts}"
                                    else:
                                        phash = hashlib.sha1(
                                            prompt_txt.encode("utf-8", "ignore")
                                        ).hexdigest()[:8]
                                        user_salt = f"cc:{line_idx}:{phash}"
                                    return user_salt, latest_planner
                if offset == 0:
                    break
    except OSError:
        return "", ""
    return user_salt, latest_planner


def _flatten_content_text(val: Any) -> str:
    """Extract concatenated text from a string or Anthropic-style content block list."""
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts: list[str] = []
        for item in val:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text") or item.get("content")
                if isinstance(txt, str):
                    parts.append(txt)
        return "\n".join(parts)
    return ""


def _extract_cmd_from_args(raw_args: Any) -> str:
    """Extract a shell command string from tool arguments across Antigravity and Claude Code schemas."""
    if isinstance(raw_args, str):
        raw_str = raw_args
        try:
            parsed = json.loads(raw_str)
            if isinstance(parsed, dict):
                raw_args = parsed
            else:
                return raw_str
        except ValueError:
            return raw_str
    if isinstance(raw_args, dict):
        for key in ("CommandLine", "command", "cmd", "command_line", "script"):
            val = raw_args.get(key)
            if isinstance(val, str) and val.strip():
                return val
    return ""


def _is_post_message_tool(name: str) -> bool:
    low = name.strip().lower()
    return low == "post_message" or low.endswith(("__post_message", "/post_message", ".post_message"))


def _is_command_tool(name: str) -> bool:
    low = name.strip().lower()
    return low in ("run_command", "bash", "shell", "execute_command", "terminal") or low.endswith(
        ("__run_command", "/run_command", ".run_command", "__bash", "/bash")
    )


_EXEMPT_AGENT_CONFIG_SUFFIXES: tuple[str, ...] = (
    ".agents/eutectic.json",
    ".agents/model-router.json",
    ".agents/alloy.json",
)


def _is_exempt_agent_config_path(normalized_target: str) -> bool:
    """Return True for canonicalized .agents/{eutectic,model-router,alloy}.json config paths."""
    canon = _canonicalize_path(normalized_target)
    if not canon:
        return False
    return any(
        canon == suffix or canon.endswith(f"/{suffix}")
        for suffix in _EXEMPT_AGENT_CONFIG_SUFFIXES
    )


def _is_non_worktree_gemini_state_path(normalized_target: str) -> bool:
    """Return True for Gemini/brain internal state paths, excluding Antigravity worktrees."""
    canon = _canonicalize_path(normalized_target)
    if not canon:
        return False
    return "/brain/" in canon or (
        "/.gemini/" in canon
        and "/.gemini/antigravity/worktrees/" not in canon
    )


def _split_handoff_shell_segments(cmd: str) -> list[list[str]] | None:
    """Parse a shell command into &&-delimited argv segments, rejecting unsafe shell syntax."""
    if not cmd or not cmd.strip():
        return None

    segments: list[list[str]] = []
    cur_seg: list[str] = []
    cur_tok: list[str] = []
    has_tok = False
    in_single = False
    in_double = False
    i = 0
    n = len(cmd)

    while i < n:
        ch = cmd[i]
        if in_single:
            if ch == "'":
                in_single = False
            else:
                cur_tok.append(ch)
            i += 1
            continue

        if in_double:
            if ch == "\\":
                if i + 1 >= n:
                    return None
                cur_tok.append(cmd[i + 1])
                i += 2
                continue
            if ch == '"':
                in_double = False
                i += 1
                continue
            if ch == "`" or (ch == "$" and i + 1 < n and cmd[i + 1] == "("):
                return None
            cur_tok.append(ch)
            i += 1
            continue

        if ch in (" ", "\t"):
            if has_tok:
                cur_seg.append("".join(cur_tok))
                cur_tok = []
                has_tok = False
            i += 1
            continue

        if ch in _FORBIDDEN_UNQUOTED_SHELL_CHARS:
            return None

        if ch == "#" and not has_tok:
            return None

        if ch == "&":
            if i + 1 < n and cmd[i + 1] == "&" and (i + 2 >= n or cmd[i + 2] != "&"):
                if has_tok:
                    cur_seg.append("".join(cur_tok))
                    cur_tok = []
                    has_tok = False
                if not cur_seg:
                    return None
                segments.append(cur_seg)
                cur_seg = []
                i += 2
                continue
            return None

        if ch == "'":
            in_single = True
            has_tok = True
            i += 1
            continue

        if ch == '"':
            in_double = True
            has_tok = True
            i += 1
            continue

        if ch == "\\":
            if i + 1 >= n or cmd[i + 1] in ("\n", "\r"):
                return None
            cur_tok.append(cmd[i + 1])
            has_tok = True
            i += 2
            continue

        cur_tok.append(ch)
        has_tok = True
        i += 1

    if in_single or in_double:
        return None
    if has_tok:
        cur_seg.append("".join(cur_tok))
    if not cur_seg:
        return None
    segments.append(cur_seg)
    return segments


def _is_handoff_git_segment(tokens: list[str]) -> bool:
    """Return True when a single tokenized command is a clean read-only/commit handoff git call."""
    if not tokens or tokens[0] != "git":
        return False

    pos = 1
    n = len(tokens)
    while pos < n and tokens[pos].startswith("-"):
        flag = tokens[pos]
        if flag == "-C":
            if pos + 1 >= n or not tokens[pos + 1] or tokens[pos + 1].startswith("-"):
                return False
            pos += 2
        elif (
            (flag.startswith("-C") and len(flag) > 2 and not flag[2:].startswith("-"))
            or flag in ("--no-pager", "-P", "--no-optional-locks")
        ):
            pos += 1
        else:
            return False

    if pos >= n:
        return False

    subcmd = tokens[pos]
    if subcmd not in _HANDOFF_GIT_SUBCOMMANDS:
        return False

    rest = tokens[pos + 1 :]
    if subcmd in ("diff", "log"):
        for arg in rest:
            if arg == "--ext-diff" or arg == "--output" or arg.startswith("--output="):
                return False
    return True


def is_handoff_git_command(cmd: str) -> bool:
    """Return True only for clean read-only/commit handoff git commands without unsafe chaining."""
    segments = _split_handoff_shell_segments(cmd)
    if not segments:
        return False

    saw_git = False
    for idx, tokens in enumerate(segments):
        if tokens[0] == "cd":
            if (
                idx != 0
                or len(segments) < 2
                or len(tokens) != 2
                or not tokens[1]
                or tokens[1].startswith("-")
            ):
                return False
            continue
        if not _is_handoff_git_segment(tokens):
            return False
        saw_git = True
    return saw_git


def _is_inflight_antigravity_planner_row(
    rows: list[dict[str, Any]],
    row_idx: int,
    has_generic_rows: bool,
) -> bool:
    """Return True when rows[row_idx] is a trailing in-flight Antigravity PLANNER_RESPONSE."""
    obj = rows[row_idx]
    if str(obj.get("type") or "").strip().upper() != "PLANNER_RESPONSE":
        return False
    tcs = obj.get("tool_calls")
    if not isinstance(tcs, list) or not tcs:
        return False
    # Synthetic unit-test fixtures omit live Antigravity metadata and GENERIC result rows.
    is_live_schema = (
        has_generic_rows
        or str(obj.get("source") or "").strip().upper() == "MODEL"
        or "status" in obj
        or "model" in obj
        or "thinking" in obj
    )
    if not is_live_schema:
        return False
    generic_after = 0
    for nxt in rows[row_idx + 1 :]:
        ntype = str(nxt.get("type") or "").strip().upper()
        if ntype in ("PLANNER_RESPONSE", "USER_INPUT", "SYSTEM_MESSAGE"):
            return False
        if ntype == "GENERIC":
            generic_after += 1
    return generic_after < len(tcs)


def _check_worker_edit_mismatch_loop(
    target_path: str,
    transcript_path: str,
    conf: RouterConfig,
) -> dict[str, Any] | None:
    """Block repeated edit_file target-not-found retries on the same file until re-read."""
    max_mismatches = conf.thresholds.max_worker_edit_mismatches
    if max_mismatches <= 0 or not target_path or not transcript_path:
        return None
    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    target = full_p if full_p.is_file() else p
    if not target.is_file():
        return None
    try:
        size = target.stat().st_size
        if size <= 0:
            return None
        with target.open("rb") as fh:
            offset = max(0, size - 131_072)
            fh.seek(offset)
            chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
    except OSError:
        return None
    lines = chunk.splitlines()
    if offset > 0 and lines:
        lines = lines[1:]

    norm_target = _canonicalize_path(target_path)
    target_base = Path(norm_target).name
    mismatch_streak = 0
    last_edit_hit_target = False

    for line in lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        row_type_up = str(obj.get("type") or "").strip().upper()
        if row_type_up in ("USER_INPUT", "SYSTEM_MESSAGE"):
            mismatch_streak = 0
            last_edit_hit_target = False
            continue
        for tname, call_args in _extract_row_tool_calls(obj):
            if tname in ("read_file", "Read") or tname.lower() == "read_file":
                rp = _canonicalize_path(
                    str(
                        call_args.get("Path")
                        or call_args.get("TargetFile")
                        or call_args.get("file_path")
                        or call_args.get("path")
                        or ""
                    )
                )
                if rp and (rp == norm_target or Path(rp).name == target_base):
                    mismatch_streak = 0
                    last_edit_hit_target = False
            elif tname in _ALL_EDIT_TOOLS:
                ep = _canonicalize_path(
                    str(
                        call_args.get("Path")
                        or call_args.get("TargetFile")
                        or call_args.get("file_path")
                        or call_args.get("path")
                        or ""
                    )
                )
                last_edit_hit_target = bool(ep and (ep == norm_target or Path(ep).name == target_base))
        if row_type_up == "GENERIC" or str(obj.get("status") or "").strip().upper() == "ERROR":
            low_c = _flatten_content_text(obj.get("content")).lower()
            is_mismatch = (
                "target content not found" in low_c
                or "no edits were applied" in low_c
                or "old_string not found" in low_c
            )
            if is_mismatch and last_edit_hit_target:
                mismatch_streak += 1
            elif last_edit_hit_target and str(obj.get("status") or "").strip().upper() == "DONE":
                mismatch_streak = 0
                last_edit_hit_target = False

    if mismatch_streak >= max_mismatches:
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [trajectory.edit_mismatch_loop]: {mismatch_streak} consecutive edit "
                f"target-mismatch failures on '{target_base}' (cap: {max_mismatches}). "
                "Call read_file on the exact target line slice (<= 160 lines) to refresh file "
                "contents before retrying edit_file."
            ),
        }
    return None


def check_worker_edit_trajectory(
    args: dict[str, Any],
    model_name: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
) -> dict[str, Any] | None:
    """Deny blind edit retries on edit-mismatch loops or lower-tier verification failure streaks."""
    conf = cfg or RouterConfig.default()
    if not transcript_path:
        return None

    if args.get("ArtifactMetadata") is not None or bool(args.get("IsArtifact")):
        return None

    target_path = str(
        args.get("Path") or args.get("TargetFile") or args.get("file_path") or args.get("path") or ""
    )
    normalized_target = _canonicalize_path(target_path)
    if _is_non_worktree_gemini_state_path(normalized_target):
        return None

    if not is_swarm_or_kernel_transcript(transcript_path):
        return None

    mismatch_deny = _check_worker_edit_mismatch_loop(target_path, transcript_path, conf)
    if mismatch_deny is not None:
        return mismatch_deny

    max_fails = conf.thresholds.max_worker_test_failures
    if max_fails <= 0:
        return None

    m_low = model_name.strip().lower()
    if m_low in ("", "auto"):
        return None

    exempt_models = {
        conf.models.builder_xhigh.lower(),
        conf.models.architect.lower(),
        conf.models.forensic.lower(),
        "gemini-4-neon-xhigh",
        "gemini 4 neon (xhigh)",
        "gemini-4-carbon-high",
        "gemini 4 carbon (high)",
        "claude-opus-5-5-high",
    }
    if m_low in exempt_models:
        return None

    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    target = full_p if full_p.is_file() else p
    if not target.is_file():
        return None

    try:
        size = target.stat().st_size
        if size <= 0:
            return None
        with target.open("rb") as fh:
            offset = max(0, size - 262_144)
            fh.seek(offset)
            chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
    except OSError:
        return None

    lines = chunk.splitlines()
    if offset > 0 and lines:
        lines = lines[1:]

    consecutive_failures = 0
    pending_claude_verify_ids: set[str] = set()
    pending_agy_calls: deque[tuple[str, bool]] = deque()

    for line in lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue

        row_type = str(obj.get("type") or "").strip()
        row_type_upper = row_type.upper()
        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()

        if role == "user" or row_type == "user":
            content = msg.get("content")
            if isinstance(content, str):
                if "@" in content:
                    consecutive_failures = 0
                    pending_claude_verify_ids.clear()
                    pending_agy_calls.clear()
            elif isinstance(content, list):
                has_tool_result = any(
                    isinstance(blk, dict)
                    and str(blk.get("type") or "").strip().lower() == "tool_result"
                    for blk in content
                )
                for blk in content:
                    if not isinstance(blk, dict):
                        continue
                    btype = str(blk.get("type") or "").strip().lower()
                    if btype == "tool_result":
                        tid = str(blk.get("tool_use_id") or "").strip()
                        if tid and tid in pending_claude_verify_ids:
                            pending_claude_verify_ids.discard(tid)
                            out_txt = _flatten_content_text(blk.get("content"))
                            if bool(blk.get("is_error")) or bool(_VERIFY_FAIL_RE.search(out_txt)):
                                consecutive_failures += 1
                            else:
                                consecutive_failures = 0
                    elif btype == "text" and not has_tool_result:
                        txt = str(blk.get("text") or "")
                        if "@" in txt:
                            consecutive_failures = 0
                            pending_claude_verify_ids.clear()
                            pending_agy_calls.clear()
            continue

        if role == "assistant" or row_type == "assistant":
            content = msg.get("content")
            if isinstance(content, list):
                for blk in content:
                    if not isinstance(blk, dict):
                        continue
                    if str(blk.get("type") or "").strip().lower() == "tool_use":
                        tname = str(blk.get("name") or "").strip().lower()
                        if _is_post_message_tool(tname):
                            consecutive_failures = 0
                            pending_claude_verify_ids.clear()
                        elif _is_command_tool(tname):
                            cmd = _extract_cmd_from_args(blk.get("input") or blk.get("args"))
                            if cmd and _VERIFY_CMD_RE.search(cmd):
                                tid = str(blk.get("id") or "").strip()
                                if tid:
                                    pending_claude_verify_ids.add(tid)
                                else:
                                    pending_agy_calls.append(("", True))
            continue

        if row_type_upper in ("USER_INPUT", "SYSTEM_MESSAGE"):
            txt = _flatten_content_text(obj.get("content"))
            if "@" in txt:
                consecutive_failures = 0
                pending_agy_calls.clear()
                pending_claude_verify_ids.clear()
            continue

        if row_type_upper == "POST_MESSAGE":
            consecutive_failures = 0
            pending_agy_calls.clear()
            continue

        if row_type_upper in ("PLANNER_RESPONSE", "TOOL_CALL"):
            if row_type_upper == "PLANNER_RESPONSE":
                pending_agy_calls.clear()
            raw_calls = obj.get("tool_calls") or obj.get("toolCalls")
            calls: list[Any]
            if isinstance(raw_calls, list):
                calls = raw_calls
            elif row_type_upper == "TOOL_CALL":
                calls = [obj]
            else:
                calls = []
            for tc in calls:
                if not isinstance(tc, dict):
                    continue
                raw_fn = tc.get("function")
                fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else tc
                tname = str(fn.get("name") or tc.get("tool_name") or "").strip().lower()
                if "args" in fn:
                    raw_a = fn.get("args")
                elif "arguments" in fn:
                    raw_a = fn.get("arguments")
                else:
                    raw_a = fn.get("input")
                tid = str(tc.get("id") or tc.get("tool_call_id") or tc.get("call_id") or "").strip()
                if _is_post_message_tool(tname):
                    consecutive_failures = 0
                    pending_agy_calls.append((tid, False))
                else:
                    is_verify = False
                    if _is_command_tool(tname):
                        cmd = _extract_cmd_from_args(raw_a)
                        is_verify = bool(cmd and _VERIFY_CMD_RE.search(cmd))
                    pending_agy_calls.append((tid, is_verify))
            continue

        step_tname = str(obj.get("tool_name") or obj.get("name") or "").strip().lower()
        if _is_post_message_tool(step_tname):
            consecutive_failures = 0
            pending_agy_calls.clear()
            continue

        step_cmd = _extract_cmd_from_args(obj) or _extract_cmd_from_args(obj.get("args"))
        is_self_verify = bool(step_cmd and _VERIFY_CMD_RE.search(step_cmd))
        step_tid = str(obj.get("tool_call_id") or obj.get("tool_use_id") or obj.get("call_id") or "").strip()
        observed_output = row_type_upper in (
            "GENERIC",
            "TOOL_RESULT",
            "TOOL_OUTPUT",
            "COMMAND_OUTPUT",
            "RUN_COMMAND",
            "COMMAND_STATUS",
        ) or any(
            k in obj for k in ("content", "output", "stdout", "stderr", "exit_code", "exitCode")
        )
        if not observed_output and not step_tid and not is_self_verify:
            continue

        matched_verify: bool | None = None
        if step_tid:
            for idx, (pt_id, pt_verify) in enumerate(pending_agy_calls):
                if pt_id == step_tid:
                    del pending_agy_calls[idx]
                    matched_verify = pt_verify
                    break
        if matched_verify is None:
            if step_tid and any(pt_id for pt_id, _ in pending_agy_calls):
                matched_verify = False
            elif pending_agy_calls:
                _, matched_verify = pending_agy_calls.popleft()
            elif is_self_verify:
                matched_verify = True
        elif is_self_verify and not matched_verify:
            matched_verify = True

        if matched_verify:
            out_parts = [
                _flatten_content_text(obj.get(k))
                for k in ("content", "output", "stdout", "stderr", "error")
                if obj.get(k) is not None
            ]
            out_txt = "\n".join(part for part in out_parts if part)
            raw_exit = obj.get("exit_code") if "exit_code" in obj else obj.get("exitCode")
            bad_exit = isinstance(raw_exit, int) and not isinstance(raw_exit, bool) and raw_exit != 0
            if bad_exit or bool(obj.get("is_error")) or bool(_VERIFY_FAIL_RE.search(out_txt)):
                consecutive_failures += 1
            elif observed_output:
                consecutive_failures = 0

    if consecutive_failures >= max_fails:
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [trajectory.escalate_to_xhigh]: {consecutive_failures} consecutive "
                f"verification/build failures on lower-tier worker ({model_name}) without convergence. "
                "Stop blind edit retries and report the failure via post_message to @coordinator so "
                f'this worker can be escalated to {conf.models.builder_xhigh} via swarm(action="model") '
                "or reviewed via [cross-audit]."
            ),
        }
    return None


def check_worker_context_horizon(
    args: dict[str, Any],
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
    *,
    tool_name: str = "",
) -> dict[str, Any] | None:
    """Deny further edits, reads, or non-handoff shell commands once a worker reaches its role turn cap."""
    conf = cfg or RouterConfig.default()
    if conf.thresholds.max_worker_turns <= 0 or not transcript_path:
        return None

    if extract_turn_flags(last_input) & (BYPASS_TURN_FLAGS | LONG_WORKER_OVERRIDE_FLAGS):
        return None

    is_shell_tool = tool_name in _ALL_SHELL_TOOLS or (bool(tool_name) and _is_command_tool(tool_name))
    is_read_tool = not is_shell_tool and (tool_name in _ALL_READ_TOOLS)
    if is_shell_tool:
        cmd = _extract_cmd_from_args(args)
        if is_handoff_git_command(cmd):
            return None
    else:
        if not is_read_tool and (args.get("ArtifactMetadata") is not None or bool(args.get("IsArtifact"))):
            return None

        target_path = str(
            args.get("Path")
            or args.get("TargetFile")
            or args.get("SearchPath")
            or args.get("DirectoryPath")
            or args.get("file_path")
            or args.get("path")
            or ""
        )
        normalized_target = _canonicalize_path(target_path)
        if _is_non_worktree_gemini_state_path(normalized_target):
            return None

    if not is_swarm_or_kernel_transcript(transcript_path):
        return None

    head_text = _read_worker_header_text(transcript_path)
    role_max_turns = _infer_worker_role_max_turns(head_text, conf)
    if role_max_turns <= 0:
        return None

    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    target = full_p if full_p.is_file() else p
    if not target.is_file():
        return None

    turn_count = 0
    latest_allow_long = False
    try:
        with target.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue

                row_type = str(obj.get("type") or "").strip()
                row_type_upper = row_type.upper()
                raw_msg = obj.get("message")
                msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
                role = str(msg.get("role") or "").strip().lower()

                if row_type_upper == "PLANNER_RESPONSE" or role == "assistant" or row_type == "assistant":
                    turn_count += 1
                    continue

                if role == "user" or row_type == "user":
                    content = msg.get("content")
                    if isinstance(content, str):
                        if "@" in content or turn_count == 0:
                            latest_allow_long = bool(
                                _extract_message_header_tags(content) & LONG_WORKER_OVERRIDE_FLAGS
                            )
                    elif isinstance(content, list):
                        has_tool_result = any(
                            isinstance(blk, dict)
                            and str(blk.get("type") or "").strip().lower() == "tool_result"
                            for blk in content
                        )
                        if not has_tool_result:
                            txt_parts = [
                                str(blk.get("text") or "")
                                for blk in content
                                if isinstance(blk, dict)
                                and str(blk.get("type") or "").strip().lower() == "text"
                            ]
                            joined = "\n".join(txt_parts)
                            if joined and ("@" in joined or turn_count == 0):
                                latest_allow_long = bool(
                                    _extract_message_header_tags(joined) & LONG_WORKER_OVERRIDE_FLAGS
                                )
                    continue

                if row_type_upper in ("USER_INPUT", "SYSTEM_MESSAGE"):
                    txt = _flatten_content_text(obj.get("content"))
                    if not txt:
                        continue
                    if "@" in txt:
                        latest_allow_long = bool(
                            _extract_message_header_tags(txt) & LONG_WORKER_OVERRIDE_FLAGS
                        )
                    elif turn_count == 0 and (
                        _extract_message_header_tags(txt) & LONG_WORKER_OVERRIDE_FLAGS
                    ):
                        latest_allow_long = True
    except OSError:
        return None

    max_bytes = conf.thresholds.max_worker_transcript_bytes
    transcript_bytes = 0
    try:
        transcript_bytes = target.stat().st_size
    except OSError:
        transcript_bytes = 0

    bytes_exceeded = max_bytes > 0 and transcript_bytes >= max_bytes
    if (turn_count >= role_max_turns or bytes_exceeded) and not latest_allow_long:
        if is_shell_tool:
            action_note = (
                "Stop non-handoff shell commands (only clean git status/diff/log/add/commit "
                "handoff commands are allowed)"
            )
        elif is_read_tool:
            action_note = "Stop reading"
        else:
            action_note = "Stop editing"
        if turn_count >= role_max_turns:
            limit_desc = f"worker reached {turn_count} turns (cap: {role_max_turns})"
        else:
            limit_desc = (
                f"worker transcript reached {transcript_bytes // 1024} KB "
                f"(cap: {max_bytes // 1024} KB; {turn_count} turns)"
            )
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [worker.context_horizon_exceeded]: {limit_desc}. {action_note}, "
                "commit any verified branch changes if needed, send a compact <= 4 KB checkpoint "
                "via post_message explicitly addressing @coordinator (verified files, remaining "
                "spec items, exact target file:line slice), and call "
                "swarm_wait for a fresh clean-slate wave (or pass [allow-long-worker])."
            ),
        }
    return None


def check_worker_readonly_pola(
    args: dict[str, Any],
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
    *,
    tool_name: str = "",
) -> dict[str, Any] | None:
    """Enforce read-only least-privilege (POLA) on scout and clean-room auditor workers."""
    del cfg
    if not transcript_path:
        return None
    if extract_turn_flags(last_input) & (BYPASS_TURN_FLAGS | WORKER_EDIT_OVERRIDE_FLAGS):
        return None
    if not is_swarm_or_kernel_transcript(transcript_path):
        return None

    head_text = _read_worker_header_text(transcript_path)
    header_tags, _ = _extract_header_role_tags(head_text)
    if header_tags & WORKER_EDIT_OVERRIDE_FLAGS:
        return None

    role_label = _is_readonly_worker_header(head_text)
    if not role_label:
        return None

    is_shell_tool = tool_name in _ALL_SHELL_TOOLS or (bool(tool_name) and _is_command_tool(tool_name))
    is_edit_tool = tool_name in _ALL_EDIT_TOOLS
    if not tool_name:
        has_path = any(
            args.get(k) for k in ("Path", "TargetFile", "file_path", "notebook_path", "path")
        )
        if _extract_cmd_from_args(args) and not has_path:
            is_shell_tool = True
        else:
            is_edit_tool = True

    if is_edit_tool:
        if args.get("ArtifactMetadata") is not None or bool(args.get("IsArtifact")):
            return None
        target_path = str(
            args.get("Path")
            or args.get("TargetFile")
            or args.get("file_path")
            or args.get("notebook_path")
            or args.get("path")
            or ""
        )
        normalized_target = _canonicalize_path(target_path)
        if _is_non_worktree_gemini_state_path(normalized_target):
            return None
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [worker.readonly_pola_denied]: read-only {role_label} worker "
                "cannot edit workspace files. Report findings via post_message to @coordinator "
                "so a Builder worker can apply edits (or pass [allow-worker-edit])."
            ),
        }

    if is_shell_tool:
        cmd = _extract_cmd_from_args(args)
        if _is_mutating_shell_command(cmd):
            return {
                "decision": "deny",
                "reason": (
                    f"Eutectic [worker.readonly_pola_denied]: read-only {role_label} worker "
                    "cannot run mutating shell commands or workspace redirections. Restrict shell "
                    "usage to read-only inspection (or pass [allow-worker-edit])."
                ),
            }
    return None


def check_worker_test_lock(
    args: dict[str, Any],
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
) -> dict[str, Any] | None:
    """Deny edits to tests/benchmarks/eval harness files when [locked-tests]/[ratchet] is active."""
    del cfg
    turn_flags = extract_turn_flags(last_input)
    if turn_flags & (BYPASS_TURN_FLAGS | TEST_EDIT_OVERRIDE_FLAGS):
        return None

    if args.get("ArtifactMetadata") is not None or bool(args.get("IsArtifact")):
        return None

    target_path = str(
        args.get("Path")
        or args.get("TargetFile")
        or args.get("file_path")
        or args.get("notebook_path")
        or args.get("path")
        or ""
    )
    normalized_target = _canonicalize_path(target_path)
    if _is_non_worktree_gemini_state_path(normalized_target):
        return None

    header_tags: set[str] = set()
    if transcript_path and is_swarm_or_kernel_transcript(transcript_path):
        head_text = _read_worker_header_text(transcript_path)
        header_tags, _ = _extract_header_role_tags(head_text)
        if header_tags & TEST_EDIT_OVERRIDE_FLAGS:
            return None

    lock_active = bool((turn_flags | header_tags) & TEST_LOCK_TAGS)
    if not lock_active:
        return None

    if _is_locked_test_path(normalized_target):
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [worker.test_lock_denied]: locked evaluation/test path "
                f"'{target_path}' cannot be modified under [locked-tests]/[ratchet] mode. "
                "Fix the implementation under src/ rather than altering test or benchmark files "
                "(or pass [allow-test-edit])."
            ),
        }
    return None


def check_unchanged_duplicate_read(
    args: dict[str, Any],
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
) -> dict[str, Any] | None:
    """Deny unchanged duplicate full/wide file reads (>= 8 KB) within the recent turn window."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    if th.min_duplicate_read_bytes <= 0 or th.duplicate_read_window_turns <= 0 or not transcript_path:
        return None

    if extract_turn_flags(last_input) & (BYPASS_TURN_FLAGS | REREAD_OVERRIDE_FLAGS):
        return None

    raw_target = str(
        args.get("Path") or args.get("TargetFile") or args.get("file_path") or args.get("path") or ""
    ).strip()
    if not raw_target:
        return None

    cur_start, cur_end = _extract_read_span(args)
    eff_cur_start = 1 if (cur_start is None and cur_end is not None) else cur_start
    if (
        th.max_narrow_read_lines > 0
        and eff_cur_start is not None
        and cur_end is not None
        and cur_end >= eff_cur_start
        and (cur_end - eff_cur_start + 1) <= th.max_narrow_read_lines
    ):
        return None

    target_p = Path(raw_target).expanduser()
    try:
        if not target_p.is_file():
            return None
        st = target_p.stat()
    except OSError:
        return None
    if st.st_size < th.min_duplicate_read_bytes:
        return None

    try:
        resolved_target = str(target_p.resolve())
    except OSError:
        resolved_target = str(target_p)
    target_basename = target_p.name

    def _same_path(cand_raw: str) -> bool:
        if not cand_raw:
            return False
        cp = Path(cand_raw).expanduser()
        try:
            return str(cp.resolve()) == resolved_target
        except OSError:
            return str(cp) == resolved_target

    def _touches_target(cand_raw: str) -> bool:
        if not cand_raw:
            return False
        if _same_path(cand_raw):
            return True
        norm_cand = cand_raw.replace("\\", "/").strip()
        # Only fall back to bare basename matching when the candidate itself has no directory component.
        return "/" not in norm_cand and norm_cand == target_basename

    tp = Path(transcript_path).expanduser()
    full_tp = tp.with_name("transcript_full.jsonl")
    scan_candidates: list[Path] = [full_tp, tp] if full_tp != tp else [tp]

    lines: list[str] = []
    for cand in scan_candidates:
        if not cand.is_file():
            continue
        try:
            size = cand.stat().st_size
            if size <= 0:
                continue
            with cand.open("rb") as fh:
                offset = max(0, size - 262_144)
                fh.seek(offset)
                chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
        except OSError:
            continue
        cand_lines = chunk.splitlines()
        if offset > 0 and cand_lines:
            cand_lines = cand_lines[1:]
        if any(ln.lstrip().startswith("{") for ln in cand_lines):
            lines = cand_lines
            break

    if not lines:
        return None

    parsed_rows: list[dict[str, Any]] = []
    has_generic_rows = False
    for line in lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if str(obj.get("type") or "").strip().upper() == "GENERIC":
            has_generic_rows = True
        parsed_rows.append(obj)

    if not parsed_rows:
        return None

    planner_turn = 0
    prior_reads: list[tuple[int, float | None, int | None, int | None]] = []

    for row_idx, obj in enumerate(parsed_rows):
        row_type = str(obj.get("type") or "").strip()
        row_type_up = row_type.upper()
        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()

        if row_type_up == "PLANNER_RESPONSE" or role == "assistant" or row_type == "assistant":
            planner_turn += 1

        # Skip a trailing in-flight Antigravity PLANNER_RESPONSE so a tool call never matches itself
        # or sibling parallel calls emitted before any of their results were returned to the model.
        if _is_inflight_antigravity_planner_row(parsed_rows, row_idx, has_generic_rows):
            continue

        # For completed Antigravity PLANNER_RESPONSE rows with matched GENERIC results, ignore
        # read_file calls whose result row errored or was denied (file content never entered context).
        failed_call_indices: set[int] = set()
        if row_type_up == "PLANNER_RESPONSE" and has_generic_rows:
            tcs_raw = obj.get("tool_calls")
            if isinstance(tcs_raw, list) and tcs_raw:
                gen_rows: list[dict[str, Any]] = []
                for nxt in parsed_rows[row_idx + 1 :]:
                    ntype = str(nxt.get("type") or "").strip().upper()
                    if ntype in ("PLANNER_RESPONSE", "USER_INPUT", "SYSTEM_MESSAGE"):
                        break
                    if ntype == "GENERIC":
                        gen_rows.append(nxt)
                if len(gen_rows) == len(tcs_raw):
                    for g_idx, g_obj in enumerate(gen_rows):
                        g_status = str(g_obj.get("status") or "").strip().upper()
                        g_content = _flatten_content_text(g_obj.get("content"))
                        if (
                            g_status == "ERROR"
                            or "tool call denied by pre-tool hook:" in g_content
                            or "Encountered error in" in g_content
                        ):
                            failed_call_indices.add(g_idx)

        row_ts = parse_iso_utc(str(obj.get("created_at") or obj.get("timestamp") or ""))
        for call_idx, (tname, call_args) in enumerate(_extract_row_tool_calls(obj)):
            if call_idx in failed_call_indices:
                continue
            if tname in ("read_file", "Read") or tname.lower() == "read_file":
                p_path = str(
                    call_args.get("Path")
                    or call_args.get("TargetFile")
                    or call_args.get("file_path")
                    or call_args.get("path")
                    or ""
                ).strip()
                if _same_path(p_path):
                    p_start, p_end = _extract_read_span(call_args)
                    prior_reads.append((planner_turn, row_ts, p_start, p_end))
            elif tname in _ALL_EDIT_TOOLS:
                e_path = str(
                    call_args.get("Path")
                    or call_args.get("TargetFile")
                    or call_args.get("file_path")
                    or call_args.get("notebook_path")
                    or call_args.get("path")
                    or ""
                ).strip()
                if _touches_target(e_path):
                    prior_reads.clear()
            elif tname in _ALL_SHELL_TOOLS or _is_command_tool(tname):
                cmd = _extract_cmd_from_args(call_args)
                if target_basename and target_basename in cmd:
                    prior_reads.clear()

    for p_turn, p_ts, p_start, p_end in reversed(prior_reads):
        if (planner_turn - p_turn) > th.duplicate_read_window_turns:
            continue
        if not _range_covers(p_start, p_end, cur_start, cur_end):
            continue
        if p_ts is not None and st.st_mtime > p_ts:
            continue
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [read.unchanged_duplicate_denied]: '{target_basename}' "
                f"({st.st_size // 1024} KB >= {th.min_duplicate_read_bytes // 1024} KB) was already "
                f"read unchanged within the last {th.duplicate_read_window_turns} turns. "
                f"Request a narrow <= {th.max_narrow_read_lines}-line slice (StartLine/EndLine) "
                "or reuse the earlier read (or pass [allow-reread])."
            ),
        }
    return None


def handle_manage_task(
    args: dict[str, Any],
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
) -> dict[str, Any]:
    """Block consecutive or sliding-window manage_task(Action='status') polling loops on a TaskId."""
    conf = cfg or RouterConfig.default()
    max_polls = conf.thresholds.max_consecutive_task_polls
    max_window_polls = conf.thresholds.max_window_task_polls
    poll_window_turns = conf.thresholds.task_poll_window_turns
    if (max_polls <= 0 and max_window_polls <= 0) or not transcript_path:
        return ALLOW

    action = str(args.get("Action") or args.get("action") or "").strip().lower()
    task_id = str(args.get("TaskId") or args.get("task_id") or "").strip()
    if action != "status" or not task_id:
        return ALLOW

    if extract_turn_flags(last_input) & (BYPASS_TURN_FLAGS | SCHEDULE_OVERRIDE_FLAGS):
        return ALLOW

    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    target = full_p if full_p.is_file() else p
    if not target.is_file():
        return ALLOW

    try:
        size = target.stat().st_size
        if size <= 0:
            return ALLOW
        with target.open("rb") as fh:
            offset = max(0, size - 131_072)
            fh.seek(offset)
            chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
    except OSError:
        return ALLOW

    lines = chunk.splitlines()
    if offset > 0 and lines:
        lines = lines[1:]

    parsed_rows: list[dict[str, Any]] = []
    has_generic_rows = False
    for line in lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if str(obj.get("type") or "").strip().upper() == "GENERIC":
            has_generic_rows = True
        parsed_rows.append(obj)

    consecutive_polls = 0
    planner_turn = 0
    window_poll_turns: list[int] = []

    for row_idx, obj in enumerate(parsed_rows):
        row_type = str(obj.get("type") or "").strip()
        row_type_up = row_type.upper()
        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()

        if row_type_up == "PLANNER_RESPONSE" or role == "assistant" or row_type == "assistant":
            planner_turn += 1

        if _is_inflight_antigravity_planner_row(parsed_rows, row_idx, has_generic_rows):
            continue

        if row_type_up == "USER_INPUT":
            consecutive_polls = 0
            window_poll_turns.clear()
            continue
        if row_type_up == "SYSTEM_MESSAGE":
            consecutive_polls = 0
            if task_id in _flatten_content_text(obj.get("content")):
                window_poll_turns.clear()
            continue
        if role == "user" or row_type == "user":
            if _extract_claude_user_prompt_text(msg.get("content")) is not None:
                consecutive_polls = 0
                window_poll_turns.clear()
            continue

        for tname, parsed_a in _extract_row_tool_calls(obj):
            low_t = tname.lower()
            is_mt = low_t == "manage_task" or low_t.endswith(
                ("__manage_task", "/manage_task", ".manage_task")
            )
            if not is_mt:
                consecutive_polls = 0
                continue
            c_act = str(parsed_a.get("Action") or parsed_a.get("action") or "").strip().lower()
            c_tid = str(parsed_a.get("TaskId") or parsed_a.get("task_id") or "").strip()
            if c_act == "status" and c_tid == task_id:
                consecutive_polls += 1
                window_poll_turns.append(planner_turn)
            else:
                consecutive_polls = 0
                if c_tid == task_id and c_act in ("send_input", "kill"):
                    window_poll_turns.clear()

    if max_polls > 0 and consecutive_polls >= max_polls:
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [executor.task_status_poll_denied]: {consecutive_polls} consecutive "
                f"manage_task(Action='status') polls on TaskId '{task_id}' (cap: {max_polls}). "
                "Stop polling background tasks in a loop; wait reactively for completion or rely "
                "on NotificationTimeoutSeconds instead (or pass [allow-schedule])."
            ),
        }

    if max_window_polls > 0 and poll_window_turns > 0:
        recent_polls = [t for t in window_poll_turns if (planner_turn - t) <= poll_window_turns]
        if len(recent_polls) >= max_window_polls:
            return {
                "decision": "deny",
                "reason": (
                    f"Eutectic [executor.task_status_poll_denied]: {len(recent_polls)} "
                    f"manage_task(Action='status') polls on TaskId '{task_id}' within the last "
                    f"{poll_window_turns} turns (window cap: {max_window_polls}). "
                    "Interleaving reads/commands does not reset task polling limits; wait reactively "
                    "for completion or rely on NotificationTimeoutSeconds (or pass [allow-schedule])."
                ),
            }
    return ALLOW


def is_parent_executor(model_name: str, cfg: RouterConfig | None = None) -> bool:
    """Return True when the active parent session is running a lightweight Executor model."""
    m_low = model_name.strip().lower()
    if not m_low:
        return False
    conf = cfg or RouterConfig.default()
    protected_exact = {
        conf.models.architect.lower(),
        conf.models.builder_xhigh.lower(),
        conf.models.forensic.lower(),
    }
    if m_low in protected_exact or any(
        tok in m_low for tok in ("carbon", "opus", "o3", "neon-xhigh", "orchestrator")
    ):
        return False
    exec_exact = {
        conf.models.failover_grunt_high.lower(),
        conf.models.failover_grunt_low.lower(),
    }
    return m_low in exec_exact or any(tok in m_low for tok in ("hydrogen", "flash", "haiku"))


def _is_architect_or_gemini_parent(model_name: str, conf: RouterConfig) -> bool:
    """Return True for Gemini parent sessions or explicit Architect-tier parent models."""
    if is_gemini_parent(model_name):
        return True
    m_low = model_name.strip().lower()
    if not m_low:
        return False
    return (
        m_low == conf.models.architect.lower()
        or "carbon" in m_low
        or "opus" in m_low
        or "orchestrator" in m_low
        or m_low.startswith("o3")
    )


def handle_read_or_executor_op(
    args: dict[str, Any],
    model_name: str,
    conv_id: str,
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
    now: float | None = None,
    *,
    tool_name: str = "read_file",
) -> dict[str, Any]:
    """Gate worker read horizons, duplicate reads, heavy parent reads, and heavy Executor drift."""
    turn_flags = extract_turn_flags(last_input)
    if turn_flags & BYPASS_TURN_FLAGS:
        return ALLOW

    conf = cfg or RouterConfig.default()
    is_worker = is_swarm_or_kernel_transcript(transcript_path)
    if is_worker and (tool_name in _ALL_READ_TOOLS or tool_name in _ALL_SHELL_TOOLS):
        horizon_deny = check_worker_context_horizon(
            args,
            last_input,
            transcript_path,
            conf,
            tool_name=tool_name,
        )
        if horizon_deny is not None:
            return horizon_deny

    if tool_name in ("read_file", "Read"):
        dup_deny = check_unchanged_duplicate_read(args, last_input, transcript_path, conf)
        if dup_deny is not None:
            return dup_deny

    if is_worker:
        return ALLOW

    if turn_flags & PARENT_READ_OVERRIDE_FLAGS:
        return ALLOW

    target_path = str(
        args.get("Path")
        or args.get("TargetFile")
        or args.get("SearchPath")
        or args.get("DirectoryPath")
        or args.get("file_path")
        or args.get("path")
        or ""
    )
    normalized_target = _canonicalize_path(target_path)
    if (
        _is_non_worktree_gemini_state_path(normalized_target)
        or _is_exempt_agent_config_path(normalized_target)
        or "/.claude/" in normalized_target
        or "/.agents/" in normalized_target
        or normalized_target.startswith((".claude/", ".agents/"))
    ):
        return ALLOW

    is_exec = is_parent_executor(model_name, conf)
    if tool_name == "run_command" and not is_exec:
        return ALLOW
    if tool_name not in EXECUTOR_OP_TOOLS:
        return ALLOW

    th = conf.thresholds
    if th.scout_offload_transcript_bytes <= 0:
        return ALLOW

    t_bytes = transcript_bytes(transcript_path)
    if t_bytes < th.scout_offload_transcript_bytes:
        return ALLOW

    if is_exec:
        if th.max_executor_ops_heavy <= 0 or th.max_executor_ops_batches_heavy <= 0:
            return ALLOW
        count_field = "exec_count"
        batch_field = "exec_batches"
        max_ops = th.max_executor_ops_heavy
        max_batches = th.max_executor_ops_batches_heavy
        deny_rule_id = "executor.parent_drift_denied"
    elif tool_name in READ_TOOLS and _is_architect_or_gemini_parent(model_name, conf):
        if _is_exempt_parent_status_read(args, normalized_target, th.max_status_read_lines):
            return ALLOW
        if th.max_parent_reads_heavy <= 0 or th.max_parent_read_batches_heavy <= 0:
            return ALLOW
        count_field = "read_count"
        batch_field = "read_batches"
        max_ops = th.max_parent_reads_heavy
        max_batches = th.max_parent_read_batches_heavy
        deny_rule_id = "parent.scout_offload_required"
    else:
        return ALLOW

    turn_salt, batch_id = latest_turn_and_batch_context(transcript_path)
    state_file = turn_edits_state_path()
    cur_now = time.time() if now is None else now
    try:
        state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}

    pruned: dict[str, dict[str, Any]] = {}
    for k, v in state.items():
        if isinstance(v, dict):
            ts = v.get("ts")
            if (
                isinstance(ts, (int, float))
                and not isinstance(ts, bool)
                and (cur_now - float(ts)) <= th.state_ttl_seconds
            ):
                pruned[str(k)] = v

    key_material = f"{last_input}\0{turn_salt}" if turn_salt else last_input
    digest = hashlib.sha1(key_material.encode("utf-8", "ignore")).hexdigest()[:12]
    turn_key = f"{conv_id}:{digest}"
    raw_entry = pruned.get(turn_key)
    entry: dict[str, Any] = dict(raw_entry) if isinstance(raw_entry, dict) else {}

    prev_count = int(entry.get(count_field, 0))
    raw_batches = entry.get(batch_field, [])
    prev_batches = (
        [str(b) for b in raw_batches if b] if isinstance(raw_batches, list) else []
    )
    new_count = prev_count + 1
    new_batches = (
        [*prev_batches, batch_id]
        if batch_id and batch_id not in prev_batches
        else prev_batches
    )
    batch_ok = (len(new_batches) <= max_batches) if batch_id else True
    if new_count <= max_ops and batch_ok:
        entry[count_field] = new_count
        entry[batch_field] = new_batches
        entry["ts"] = cur_now
        pruned[turn_key] = entry
        atomic_write_json(state_file, pruned)
        return ALLOW

    if deny_rule_id == "executor.parent_drift_denied":
        reason = (
            f"Eutectic [executor.parent_drift_denied]: heavy parent Executor ({t_bytes // 1024} KB >= "
            f"{th.scout_offload_transcript_bytes // 1024} KB) exceeded local op budget "
            f"({max_batches} batches / {max_ops} ops max). Stop local shell/read investigation loops "
            f'and dispatch a [scout] ("{conf.models.builder_high}"), [builder], or [grunt] worker '
            "(or pass [allow-parent-reads])."
        )
    else:
        reason = (
            f"Eutectic [parent.scout_offload_required]: heavy parent thread ({t_bytes // 1024} KB >= "
            f"{th.scout_offload_transcript_bytes // 1024} KB) exceeded inline read budget "
            f"({max_batches} batches / {max_ops} reads max). Dispatch a disposable [scout] worker "
            f'("{conf.models.builder_high}") for a 1M-context structural digest instead of bloating '
            "parent context (or pass [allow-parent-reads])."
        )
    return {
        "decision": "deny",
        "reason": reason,
    }


def handle_schedule(
    args: dict[str, Any],
    model_name: str,
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
) -> dict[str, Any]:
    """Block one-shot polling schedule timers unless user requested a timer/cron or passed [allow-schedule]."""
    del model_name, transcript_path, cfg
    if bool(args.get("IsDaemon")):
        return ALLOW
    if str(args.get("CronExpression") or "").strip():
        return ALLOW
    if extract_turn_flags(last_input) & (BYPASS_TURN_FLAGS | SCHEDULE_OVERRIDE_FLAGS):
        return ALLOW
    clean_input = strip_code_spans(last_input)
    if clean_input and _EXPLICIT_SCHEDULE_REQUEST_RE.search(clean_input):
        return ALLOW

    dur = args.get("DurationSeconds")
    has_duration = False
    if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur > 0:
        has_duration = True
    elif isinstance(dur, str) and dur.strip():
        try:
            has_duration = float(dur.strip()) > 0
        except ValueError:
            has_duration = False

    if has_duration:
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [executor.polling_schedule_denied]: one-shot polling schedule "
                f"(DurationSeconds={dur}) denied. Do not use schedule timers to poll workers or commands; "
                "rely on reactive swarm_wait and NotificationTimeoutSeconds instead (or pass [allow-schedule])."
            ),
        }
    return ALLOW


def handle_edit(
    args: dict[str, Any],
    model_name: str,
    conv_id: str,
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Enforce worker horizon/POLA/test-lock/trajectory guards and parent inline code/doc edit caps."""
    turn_flags = extract_turn_flags(last_input)
    if turn_flags & BYPASS_TURN_FLAGS:
        return ALLOW

    if args.get("ArtifactMetadata") is not None or bool(args.get("IsArtifact")):
        return ALLOW

    target_path = str(
        args.get("Path")
        or args.get("TargetFile")
        or args.get("file_path")
        or args.get("notebook_path")
        or args.get("path")
        or ""
    )
    normalized_target = _canonicalize_path(target_path)
    if _is_non_worktree_gemini_state_path(normalized_target):
        return ALLOW

    horizon_deny = check_worker_context_horizon(args, last_input, transcript_path, cfg)
    if horizon_deny is not None:
        return horizon_deny

    pola_deny = check_worker_readonly_pola(args, last_input, transcript_path, cfg, tool_name="edit_file")
    if pola_deny is not None:
        return pola_deny

    test_lock_deny = check_worker_test_lock(args, last_input, transcript_path, cfg)
    if test_lock_deny is not None:
        return test_lock_deny

    traj_deny = check_worker_edit_trajectory(args, model_name, transcript_path, cfg)
    if traj_deny is not None:
        return traj_deny

    if turn_flags & INLINE_EDIT_TURN_FLAGS:
        return ALLOW

    if not is_gemini_parent(model_name):
        return ALLOW

    if is_swarm_or_kernel_transcript(transcript_path):
        return ALLOW

    if _is_exempt_agent_config_path(normalized_target):
        return ALLOW

    conf = cfg or RouterConfig.default()
    th = conf.thresholds

    t_bytes = transcript_bytes(transcript_path)
    is_heavy = t_bytes >= th.heavy_transcript_bytes
    turn_salt, batch_id = latest_turn_and_batch_context(transcript_path)

    target_ext = Path(normalized_target).suffix.lower() if normalized_target else ""
    is_doc_target = target_ext in DOC_EXTENSIONS

    if is_doc_target:
        max_edits = th.max_inline_doc_edits
        max_batches = th.max_inline_doc_batches
    elif is_heavy:
        max_edits = th.max_inline_edits_heavy if batch_id else 1
        max_batches = th.max_inline_batches_heavy
    else:
        max_edits = th.max_inline_edits_lean
        max_batches = th.max_inline_batches_lean

    state_file = turn_edits_state_path()
    cur_now = time.time() if now is None else now
    try:
        state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}

    pruned: dict[str, dict[str, Any]] = {}
    for k, v in state.items():
        if isinstance(v, dict):
            ts = v.get("ts")
            if isinstance(ts, (int, float)) and not isinstance(ts, bool) and (cur_now - float(ts)) <= th.state_ttl_seconds:
                pruned[str(k)] = v

    key_material = f"{last_input}\0{turn_salt}" if turn_salt else last_input
    digest = hashlib.sha1(key_material.encode("utf-8", "ignore")).hexdigest()[:12]
    turn_key = f"{conv_id}:{digest}"
    raw_entry = pruned.get(turn_key)
    entry: dict[str, Any] = raw_entry if isinstance(raw_entry, dict) else {}
    prev_code_count = int(entry.get("count", 0))
    raw_code_batches = entry.get("batches", [])
    prev_code_batches = (
        [str(b) for b in raw_code_batches if b] if isinstance(raw_code_batches, list) else []
    )
    prev_doc_count = int(entry.get("doc_count", 0))
    raw_doc_batches = entry.get("doc_batches", [])
    prev_doc_batches = (
        [str(b) for b in raw_doc_batches if b] if isinstance(raw_doc_batches, list) else []
    )

    if is_doc_target:
        new_count = prev_doc_count + 1
        new_batches = (
            [*prev_doc_batches, batch_id]
            if batch_id and batch_id not in prev_doc_batches
            else prev_doc_batches
        )
    else:
        new_count = prev_code_count + 1
        new_batches = (
            [*prev_code_batches, batch_id]
            if batch_id and batch_id not in prev_code_batches
            else prev_code_batches
        )

    batch_ok = (len(new_batches) <= max_batches) if batch_id else True
    if new_count <= max_edits and batch_ok:
        updated_entry = dict(entry)
        updated_entry.update(
            {
                "count": prev_code_count if is_doc_target else new_count,
                "batches": prev_code_batches if is_doc_target else new_batches,
                "doc_count": new_count if is_doc_target else prev_doc_count,
                "doc_batches": new_batches if is_doc_target else prev_doc_batches,
                "ts": cur_now,
            }
        )
        pruned[turn_key] = updated_entry
        atomic_write_json(state_file, pruned)
        return ALLOW

    if len(pruned) != len(state):
        atomic_write_json(state_file, pruned)

    if is_doc_target:
        tier_note = (
            f"documentation/governance edit budget ({max_batches} batches / {max_edits} doc files max)"
        )
    elif is_heavy:
        tier_note = (
            f"heavy >=1 MB thread ({t_bytes // 1024} KB; "
            f"{max_batches} parallel surgical batch / {max_edits} files max)"
        )
    else:
        tier_note = f"lean <1 MB thread ({max_batches} batches / {max_edits} files max)"
    if conf.models.builder_xhigh == conf.models.grunt_high:
        delegation_note = (
            f'Write the exact spec, dispatch code building to Builder ("{conf.models.builder_xhigh}"), '
            f'and route light mechanical or commit work to Grunt ("[grunt-low]", "{conf.models.grunt_low}").'
        )
    else:
        delegation_note = (
            f'Write the exact spec, dispatch code building to Builder ("{conf.models.builder_xhigh}"), '
            f'and route mechanical or verification work to Grunt ("[grunt]", "{conf.models.grunt_high}").'
        )
    return {
        "decision": "deny",
        "reason": (
            f"Eutectic (Alloy policy): inline Architect edit limit ({tier_note}) reached. "
            "Architect owns specs, briefs, research, and adversarial review, never multi-turn edit-test loops. "
            f"{delegation_note}"
        ),
    }
