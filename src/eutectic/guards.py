"""PreToolUse guards for subagents, workflows, and inline parent-pool edit caps."""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import hmac
import io
import json
import math
import os
import posixpath
import re
import secrets
import shlex
import stat
import subprocess
import tempfile
import time
import urllib.parse
import zlib
from collections import Counter, deque
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from .config import (
    RouterConfig,
    prose_audit_state_path,
    quota_cache_path,
    state_hmac_key_path,
    turn_edits_state_path,
    worker_diff_baselines_dir,
    worker_roster_state_path,
)
from .quota import (
    _FENCED_CODE_BLOCK_RE,
    _MESSAGE_ENVELOPE_SENDER_RE,
    _MESSAGE_ENVELOPE_START_RE,
    _SYSTEM_WRAPPER_BOILERPLATE_RE,
    atomic_write_json,
    parse_iso_utc,
)
from .text import (
    _WORKER_TAG_RE,
    BYPASS_TURN_FLAGS,
    EMPTY_WAIT_OVERRIDE_FLAGS,
    INLINE_EDIT_TURN_FLAGS,
    LARGE_DIFF_OVERRIDE_FLAGS,
    LONG_WORKER_OVERRIDE_FLAGS,
    PARENT_READ_OVERRIDE_FLAGS,
    REREAD_OVERRIDE_FLAGS,
    SCHEDULE_OVERRIDE_FLAGS,
    TEST_EDIT_OVERRIDE_FLAGS,
    TEST_LOCK_TAGS,
    UNMENTIONED_POST_OVERRIDE_FLAGS,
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
    "execute_command",
    "run_shell_command",
    "shell",
    "terminal",
})

EXECUTOR_OP_TOOLS: frozenset[str] = READ_TOOLS | SHELL_TOOLS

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
    ".md",
    ".log",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".diff",
    ".patch",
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
    "[helium]",
    "[helium-high]",
    "[helium-xhigh]",
    "[helium-low]",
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
    "add",
    "commit",
    "push",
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
    "touch",
    "chmod",
    "chown",
    "mkdir",
})

_PYTHON_INLINE_WRITE_RE = re.compile(
    r"(?:\bopen\s*\([^)]*(?:['\"][wax][bt+]?['\"]|['\"]r\+['\"]|mode\s*=\s*['\"][waxr+])"
    r"|\.(?:write_text|write_bytes|unlink|mkdir|rename|replace|rmdir)\s*\("
    r"|\bos\.(?:remove|unlink|rename|replace|makedirs|mkdir|chmod|chown|truncate)\s*\("
    r"|\bshutil\.(?:rmtree|move|copy(?:2|file|tree)?)\s*\()",
    re.IGNORECASE,
)

_NODE_INLINE_WRITE_RE = re.compile(
    r"\b(?:writeFile(?:Sync)?|appendFile(?:Sync)?|unlink(?:Sync)?|rm(?:Sync)?|rmdir(?:Sync)?"
    r"|mkdir(?:Sync)?|rename(?:Sync)?|copyFile(?:Sync)?|createWriteStream|chmod(?:Sync)?|truncate(?:Sync)?)\s*\(",
    re.IGNORECASE,
)

_WORKER_HEADER_SCAN_BYTES = 16_384
_TAG_PREFIXED_HEADER_LINE_RE = re.compile(r"^(?:@[a-z0-9_-]+\s+)?\[", re.IGNORECASE)
_TRUNCATED_STEP_OUTPUT_RE = re.compile(
    r"(?P<scheme>file://(?:localhost)?)?"
    r"(?P<path>(?:/|[A-Za-z]:[\\/])[^\s\"'<>)]+[\\/]steps[\\/]\d+[\\/]output\.txt)"
)
_WINDOWS_URI_DRIVE_RE = re.compile(r"^/[A-Za-z]:[\\/]")
_SWARM_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.-])@([a-z0-9][a-z0-9_-]*)", re.IGNORECASE)
_SWARM_BOARD_NOTIFY_RE = re.compile(r"\[swarm\]\s+new\s+board\s+message\s+#(\d+)\b", re.IGNORECASE)
_SWARM_BOARD_CURSOR_RE = re.compile(
    r"\[board\]\s+the\s+latest\s+message\s+is\s+#(\d+)\s*\(\s*you\s+have\s+read\s+up\s+to\s+#(\d+)\s*\)",
    re.IGNORECASE,
)
_SWARM_ASSIGNMENT_SEQ_RE = re.compile(
    r"your\s+assignment\s*\(\s*recorded\s+on\s+the\s+board\s+as\s+#(\d+)\b",
    re.IGNORECASE,
)
_SWARM_ADD_BRIEF_SEQ_RE = re.compile(
    r"\bthe\s+briefs?\s+(?:is|are)\s+on\s+the\s+board\s+as\s+#(\d+)(?:\s*(?:\.\.|-|to)\s*#?(\d+))?",
    re.IGNORECASE,
)
_POST_MESSAGE_TEXT_SEQ_RE = re.compile(
    r"\bposted\s+(?:message\s+)?(?:as\s+)?#(\d+)\b",
    re.IGNORECASE,
)
_READ_BOARD_NEXT_SINCE_RE = re.compile(
    r"read\s+on\s+with\s+since\s*=\s*(\d+)",
    re.IGNORECASE,
)
_INLINE_PATH_LITERAL_RE = re.compile(r"""['"]([^'"\n]{2,260})['"]""")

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
    "[helium-xhigh]",
    "[helium-high]",
    "[helium-low]",
    "[helium]",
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
            'Grunt ("[grunt]") handles docs/exports/commits -> Architect ("[carbon]") audits. '
            "To allow specific subagent types directly, add them to specialist_subagents in eutectic.json."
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
                'sweeps, Grunt ("[grunt]") for grunt work, and Architect ("[carbon]") for audits. '
                "Pure tool-call workflows without agent() are allowed directly without changing configuration."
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


def _transcript_conv_id(transcript_path: str) -> str:
    """Extract conversation ID segment from a /brain/<conv_id>/... transcript path."""
    canon = _canonicalize_path(transcript_path)
    if "/brain/" not in canon:
        return ""
    after = canon.split("/brain/", 1)[1]
    parts = [part for part in after.split("/") if part]
    return parts[0] if parts else ""


def _is_known_worker_in_roster(transcript_path: str, cwd: str = "") -> bool:
    """Return True when worker_roster.json explicitly records this conversationId or worktree path."""
    conv_id = _transcript_conv_id(transcript_path)
    canon_cwd = _canonicalize_path(cwd).lower() if cwd else ""
    if canon_cwd and "/.gemini/antigravity/worktrees/" in canon_cwd:
        return True
    if not conv_id and not canon_cwd:
        return False
    try:
        state_file = worker_roster_state_path()
        if not state_file.is_file():
            return False
        raw = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return False
    except (OSError, ValueError):
        return False
    for entry in raw.values():
        if not isinstance(entry, dict):
            continue
        for id_key in ("worker_conversation_id", "conversation_id"):
            val = entry.get(id_key)
            if isinstance(val, str) and val.strip() and conv_id and val.strip() == conv_id:
                return True
        wt_val = entry.get("worktree_path")
        if isinstance(wt_val, str) and wt_val.strip() and canon_cwd:
            norm_wt = _canonicalize_path(wt_val).lower()
            if norm_wt and (canon_cwd == norm_wt or canon_cwd.startswith(f"{norm_wt}/")):
                return True
    return False


def _is_human_root_prompt_row(obj: dict[str, Any], raw_line_low: str) -> bool:
    """Return True when obj is a human USER_INPUT / USER_EXPLICIT or non-sidechain Claude Code prompt."""
    row_type_up = str(obj.get("type") or "").strip().upper()
    row_src_up = str(obj.get("source") or "").strip().upper()
    if row_type_up == "USER_INPUT" or row_src_up == "USER_EXPLICIT":
        return True
    if bool(obj.get("isSidechain")):
        return False
    raw_msg = obj.get("message")
    msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
    is_cc_user = (
        str(obj.get("type") or "").strip().lower() == "user"
        or (isinstance(raw_msg, dict) and str(raw_msg.get("role") or "").strip().lower() == "user")
    )
    if not is_cc_user:
        return False
    prompt_txt = _extract_claude_user_prompt_text(msg.get("content"))
    if prompt_txt is None:
        return False
    prompt_low = prompt_txt.lower()
    return not (
        "<swarm_worker>" in raw_line_low
        or "<swarm_worker>" in prompt_low
        or "you have just started. your assignment" in prompt_low
        or "you are a worker" in prompt_low
    )


def _is_parent_root_row(obj: dict[str, Any], raw_line_low: str) -> bool:
    """Return True when row 0 is a parent user prompt rather than a worker assignment."""
    return _is_human_root_prompt_row(obj, raw_line_low)


def _is_explicit_worker_assignment_row(obj: dict[str, Any]) -> bool:
    """Return True when obj explicitly initializes or forks a swarm or subagent worker."""
    if bool(obj.get("isSidechain")):
        return True
    row_type_up = str(obj.get("type") or "").strip().upper()
    if row_type_up == "SYSTEM_MESSAGE":
        content_low = _flatten_content_text(obj.get("content")).lower()
        return (
            "you have just started. your assignment" in content_low
            or "<swarm_worker>" in content_low
            or "you are a worker" in content_low
        )
    if str(obj.get("type") or "").strip().lower() == "user":
        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        content_low = _flatten_content_text(msg.get("content")).lower()
        return "<swarm_worker>" in content_low
    return False


def _row_has_coordinator_swarm_call(obj: dict[str, Any]) -> str:
    """Return 'title' or 'add' when a transcript row calls swarm(action='title'|'add')."""
    found = ""
    for tname, call_args in _extract_row_tool_calls(obj):
        if not _is_swarm_tool_name(tname):
            continue
        action = str(call_args.get("action") or "").strip().lower()
        if action == "title":
            return "title"
        if action == "add":
            found = "add"
    return found


_FORK_PARENT_ROOT_FAST_RE = re.compile(
    rb'you have just started|<swarm_worker>|you are a worker|"issidechain": ?true',
    re.IGNORECASE,
)
_FORK_WORKER_FAST_RE = re.compile(rb"you have just started", re.IGNORECASE)
_TRANSCRIPT_ROLE_FAST_RE = re.compile(
    rb'user_input|user_explicit|"type"\s*:\s*"user"|"role"\s*:\s*"user"'
    rb'|swarm|you have just started|<swarm_worker>|you are a worker|"issidechain"\s*:\s*true',
    re.IGNORECASE,
)
_SIDE_QUESTION_TAG_RE = re.compile(r"<side_question(?:\s[^>]*)?>", re.IGNORECASE)
_FORK_BOUNDARY_CACHE: dict[
    tuple[str, int, int, int, int, bytes, bytes, int | None, bool, int | None],
    tuple[int, int, str],
] = {}
_FORK_BOUNDARY_CACHE_MAX = 128
_TRANSCRIPT_ROLE_CACHE: dict[
    tuple[str, int, int, int, int, bytes, bytes, int | None, int | None],
    str,
] = {}
_TRANSCRIPT_ROLE_CACHE_MAX = 128
_HUMAN_TURN_WINDOW_CACHE: dict[
    tuple[str, int, int, int, int, bytes, bytes, int | None],
    tuple[tuple[str, ...], bool],
] = {}
_HUMAN_TURN_WINDOW_CACHE_MAX = 128
_DISPATCH_TRANSCRIPT_CACHE_MAX_BYTES = 262_144
_DISPATCH_TRANSCRIPT_CACHE: contextvars.ContextVar[
    dict[str, tuple[bool, int, bytes, tuple[int, int, int] | None]] | None
] = contextvars.ContextVar("eutectic_dispatch_transcript_cache", default=None)
_DISPATCH_WORKER_CACHE: contextvars.ContextVar[dict[tuple[str, str], bool] | None] = (
    contextvars.ContextVar("eutectic_dispatch_worker_cache", default=None)
)


@contextlib.contextmanager
def dispatch_transcript_cache() -> Iterator[None]:
    """Scope read-only transcript bytes and worker-identity checks to one hook dispatch."""
    if _DISPATCH_TRANSCRIPT_CACHE.get() is not None:
        yield
        return
    tok_tr = _DISPATCH_TRANSCRIPT_CACHE.set({})
    tok_wk = _DISPATCH_WORKER_CACHE.set({})
    try:
        yield
    finally:
        _DISPATCH_TRANSCRIPT_CACHE.reset(tok_tr)
        _DISPATCH_WORKER_CACHE.reset(tok_wk)


def _read_small_transcript_with_stat(
    path: Path,
) -> tuple[bool, int, bytes, tuple[int, int, int] | None]:
    """Read a regular transcript file <= 256 KB once per dispatch along with stat identity."""
    cache = _DISPATCH_TRANSCRIPT_CACHE.get()
    key = str(path)
    if cache is not None and key in cache:
        return cache[key]
    try:
        st = path.stat()
        stat_sig = (st.st_ino, st.st_mtime_ns, st.st_ctime_ns)
        if not stat.S_ISREG(st.st_mode):
            res: tuple[bool, int, bytes, tuple[int, int, int] | None] = (True, -1, b"", None)
        elif st.st_size <= 0:
            res = (True, 0, b"", stat_sig)
        elif st.st_size > _DISPATCH_TRANSCRIPT_CACHE_MAX_BYTES:
            res = (False, int(st.st_size), b"", stat_sig)
        else:
            with path.open("rb") as fh:
                data = fh.read()
            res = (True, len(data), data, stat_sig)
    except OSError:
        res = (True, -1, b"", None)
    if cache is not None:
        cache[key] = res
    return res


def _read_small_transcript_bytes(path: Path) -> tuple[bool, int, bytes]:
    """Read a regular transcript file <= 256 KB once per dispatch."""
    is_complete, size, data, _ = _read_small_transcript_with_stat(path)
    return is_complete, size, data


@contextlib.contextmanager
def _open_transcript_rb(path: Path) -> Iterator[tuple[int, BinaryIO] | None]:
    """Yield (file_size, binary_stream) backed by dispatch cache when <= 256 KB, else an open file."""
    is_complete, size, cached_raw = _read_small_transcript_bytes(path)
    if is_complete:
        if size <= 0 or not cached_raw:
            yield None
            return
        yield size, io.BytesIO(cached_raw)
        return
    try:
        with path.open("rb") as fh:
            yield size, fh
    except OSError:
        yield None


def _find_forked_worker_assignment_boundary(
    target: Path,
    *,
    allow_worker_to_worker: bool = False,
    max_scan_bytes: int | None = 16_777_216,
) -> tuple[int, int, str]:
    """Return (row_index, byte_offset, line) of the fork assignment boundary, or (-1, 0, '')."""
    cache_key: (
        tuple[str, int, int, int, int, bytes, bytes, int | None, bool, int | None] | None
    ) = None
    is_complete, file_size, cached_raw, stat_sig = _read_small_transcript_with_stat(target)
    if is_complete:
        if file_size <= 0 or not cached_raw:
            return -1, 0, ""
        raw = cached_raw if max_scan_bytes is None else cached_raw[:max_scan_bytes]
        if stat_sig is not None:
            st_ino, st_mtime_ns, st_ctime_ns = stat_sig
            cache_key = (
                str(target),
                st_ino,
                file_size,
                st_mtime_ns,
                st_ctime_ns,
                raw[:64],
                raw[-64:],
                zlib.crc32(raw),
                allow_worker_to_worker,
                max_scan_bytes,
            )
            cached = _FORK_BOUNDARY_CACHE.get(cache_key)
            if cached is not None:
                return cached
    else:
        try:
            with target.open("rb") as fh:
                st = os.fstat(fh.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
                    return -1, 0, ""
                file_size = int(st.st_size)
                if file_size >= 65_536:
                    head_sig = fh.read(64)
                    fh.seek(max(0, file_size - 64))
                    tail_sig = fh.read(64)
                    cache_key = (
                        str(target),
                        st.st_ino,
                        file_size,
                        st.st_mtime_ns,
                        st.st_ctime_ns,
                        head_sig,
                        tail_sig,
                        None,
                        allow_worker_to_worker,
                        max_scan_bytes,
                    )
                    cached = _FORK_BOUNDARY_CACHE.get(cache_key)
                    if cached is not None:
                        return cached
                    fh.seek(0)
                raw = fh.read() if max_scan_bytes is None else fh.read(max_scan_bytes)
        except OSError:
            return -1, 0, ""

    def _store(result: tuple[int, int, str]) -> tuple[int, int, str]:
        if cache_key is not None:
            if len(_FORK_BOUNDARY_CACHE) >= _FORK_BOUNDARY_CACHE_MAX:
                _FORK_BOUNDARY_CACHE.pop(next(iter(_FORK_BOUNDARY_CACHE)), None)
            _FORK_BOUNDARY_CACHE[cache_key] = result
        return result

    if max_scan_bytes is not None and file_size > max_scan_bytes and not raw.endswith(b"\n"):
        last_nl = raw.rfind(b"\n")
        raw = raw[: last_nl + 1] if last_nl >= 0 else b""
    if not raw:
        return _store((-1, 0, ""))

    # Locate the first non-empty line without splitting the full buffer up front.
    pos = 0
    raw_len = len(raw)
    first_raw = b""
    while pos < raw_len:
        nl = raw.find(b"\n", pos)
        end = (nl + 1) if nl >= 0 else raw_len
        cand_line = raw[pos:end]
        pos = end
        if cand_line.strip():
            first_raw = cand_line
            break
    if not first_raw:
        return _store((-1, 0, ""))

    first_str = first_raw.decode("utf-8", errors="ignore").strip()
    try:
        first_obj = json.loads(first_str)
    except ValueError:
        return _store((-1, 0, ""))
    if not isinstance(first_obj, dict):
        return _store((-1, 0, ""))
    is_parent_root = _is_parent_root_row(first_obj, first_str.lower())
    row0_is_explicit_worker = _is_explicit_worker_assignment_row(first_obj)
    row0_swarm_act = _row_has_coordinator_swarm_call(first_obj)
    row0_has_coord_signal = is_parent_root or row0_swarm_act == "title" or (
        row0_swarm_act == "add" and not row0_is_explicit_worker
    )

    if is_parent_root:
        fast_re = _FORK_PARENT_ROOT_FAST_RE
    elif allow_worker_to_worker:
        fast_re = _FORK_WORKER_FAST_RE
    else:
        # Compacted root-coordinator transcripts may start with CHECKPOINT or SYSTEM_MESSAGE
        # before USER_INPUT or swarm(action="add"|"title"); still detect a later fork boundary.
        if pos >= raw_len or _FORK_PARENT_ROOT_FAST_RE.search(raw, pos) is None:
            return _store((-1, 0, ""))
        fast_re = _TRANSCRIPT_ROLE_FAST_RE

    if pos >= raw_len or fast_re.search(raw, pos) is None:
        return _store((-1, 0, ""))

    scanned = pos
    row_idx = 0
    saw_coord_signal = row0_has_coord_signal
    last_worker_fork: tuple[int, int, str] = (-1, 0, "")
    for raw_line in raw[pos:].splitlines(keepends=True):
        line_start = scanned
        scanned += len(raw_line)
        if not raw_line.strip():
            continue
        row_idx += 1
        low_bytes = raw_line.lower()
        if is_parent_root:
            if not (
                b"you have just started" in low_bytes
                or b"<swarm_worker>" in low_bytes
                or b"you are a worker" in low_bytes
                or b'"issidechain": true' in low_bytes
                or b'"issidechain":true' in low_bytes
            ):
                continue
            line = raw_line.decode("utf-8", errors="ignore").strip()
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if _is_explicit_worker_assignment_row(obj):
                return _store((row_idx, line_start, line))
        elif allow_worker_to_worker:
            if b"you have just started" not in low_bytes:
                continue
            line = raw_line.decode("utf-8", errors="ignore").strip()
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if str(obj.get("type") or "").strip().upper() == "SYSTEM_MESSAGE":
                content_low = _flatten_content_text(obj.get("content")).lower()
                if "you have just started. your assignment" in content_low:
                    last_worker_fork = (row_idx, line_start, line)
        else:
            if _TRANSCRIPT_ROLE_FAST_RE.search(raw_line) is None:
                continue
            line = raw_line.decode("utf-8", errors="ignore").strip()
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if saw_coord_signal and _is_explicit_worker_assignment_row(obj):
                return _store((row_idx, line_start, line))
            if not saw_coord_signal:
                if _is_human_root_prompt_row(obj, line.lower()):
                    saw_coord_signal = True
                else:
                    sw_act = _row_has_coordinator_swarm_call(obj)
                    if sw_act == "title" or (sw_act == "add" and not row0_is_explicit_worker):
                        saw_coord_signal = True
    return _store(last_worker_fork)


def _find_forked_worker_assignment_row(target: Path) -> str:
    """Find a forked-worker swarm assignment row inside a transcript whose step 0 is USER_INPUT."""
    _, _, line = _find_forked_worker_assignment_boundary(target)
    return line


def _inspect_transcript_role(
    target: Path,
    *,
    max_scan_bytes: int | None = 16_777_216,
) -> str:
    """Classify a transcript file as 'forked_worker', 'root_coordinator', 'worker', or 'unknown'."""
    cache_key: tuple[str, int, int, int, int, bytes, bytes, int | None, int | None] | None = None
    is_complete, file_size, cached_raw, stat_sig = _read_small_transcript_with_stat(target)
    if is_complete:
        if file_size <= 0 or not cached_raw:
            return "unknown"
        raw = cached_raw if max_scan_bytes is None else cached_raw[:max_scan_bytes]
        if stat_sig is not None:
            st_ino, st_mtime_ns, st_ctime_ns = stat_sig
            cache_key = (
                str(target),
                st_ino,
                file_size,
                st_mtime_ns,
                st_ctime_ns,
                raw[:64],
                raw[-64:],
                zlib.crc32(raw),
                max_scan_bytes,
            )
            cached = _TRANSCRIPT_ROLE_CACHE.get(cache_key)
            if cached is not None:
                return cached
    else:
        try:
            with target.open("rb") as fh:
                st = os.fstat(fh.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
                    return "unknown"
                file_size = int(st.st_size)
                if file_size >= 65_536:
                    head_sig = fh.read(64)
                    fh.seek(max(0, file_size - 64))
                    tail_sig = fh.read(64)
                    cache_key = (
                        str(target),
                        st.st_ino,
                        file_size,
                        st.st_mtime_ns,
                        st.st_ctime_ns,
                        head_sig,
                        tail_sig,
                        None,
                        max_scan_bytes,
                    )
                    cached = _TRANSCRIPT_ROLE_CACHE.get(cache_key)
                    if cached is not None:
                        return cached
                    fh.seek(0)
                raw = fh.read() if max_scan_bytes is None else fh.read(max_scan_bytes)
        except OSError:
            return "unknown"

    def _store(role_val: str) -> str:
        if cache_key is not None:
            if len(_TRANSCRIPT_ROLE_CACHE) >= _TRANSCRIPT_ROLE_CACHE_MAX:
                _TRANSCRIPT_ROLE_CACHE.pop(next(iter(_TRANSCRIPT_ROLE_CACHE)), None)
            _TRANSCRIPT_ROLE_CACHE[cache_key] = role_val
        return role_val

    if max_scan_bytes is not None and file_size > max_scan_bytes and not raw.endswith(b"\n"):
        last_nl = raw.rfind(b"\n")
        raw = raw[: last_nl + 1] if last_nl >= 0 else b""
    if not raw:
        return _store("unknown")

    pos = 0
    raw_len = len(raw)
    first_raw = b""
    while pos < raw_len:
        nl = raw.find(b"\n", pos)
        end = (nl + 1) if nl >= 0 else raw_len
        cand_line = raw[pos:end]
        pos = end
        if cand_line.strip():
            first_raw = cand_line
            break
    if not first_raw:
        return _store("unknown")

    first_str = first_raw.decode("utf-8", errors="ignore").strip()
    first_obj: dict[str, Any] | None
    try:
        parsed_first = json.loads(first_str)
        first_obj = parsed_first if isinstance(parsed_first, dict) else None
    except ValueError:
        first_obj = None

    row0_is_sidechain = False
    row0_is_explicit_worker = False
    row0_is_step0_sysmsg = False
    has_human_root_before_fork = False
    has_swarm_coord_before_fork = False
    explicit_worker_start = False

    if first_obj is not None:
        first_low = first_str.lower()
        row0_is_sidechain = bool(first_obj.get("isSidechain"))
        row0_is_explicit_worker = _is_explicit_worker_assignment_row(first_obj)
        row0_is_step0_sysmsg = (
            first_obj.get("step_index") == 0
            and str(first_obj.get("type") or "").strip().upper() == "SYSTEM_MESSAGE"
        )
        row0_is_worker_role_header = False
        if row0_is_step0_sysmsg and not row0_is_explicit_worker:
            row0_tags = _extract_message_header_tags(_flatten_content_text(first_obj.get("content")))
            row0_is_worker_role_header = bool(
                row0_tags
                & (
                    _WORKER_BUILDER_OR_DYAD_TAGS
                    | _WORKER_SCOUT_TAGS
                    | _WORKER_AUDITOR_TAGS
                    | _WORKER_GRUNT_TAGS
                )
            )
        explicit_worker_start = row0_is_explicit_worker or row0_is_worker_role_header
        has_human_root_before_fork = _is_human_root_prompt_row(first_obj, first_low)
        row0_swarm = _row_has_coordinator_swarm_call(first_obj)
        if row0_swarm == "title" or (row0_swarm == "add" and not explicit_worker_start):
            has_swarm_coord_before_fork = True

    fork_boundary_idx = -1
    has_human_root_after_fork = False
    has_swarm_title_after_fork = False

    if pos < raw_len and _TRANSCRIPT_ROLE_FAST_RE.search(raw, pos) is not None:
        row_idx = 0
        for raw_line in raw[pos:].splitlines():
            if not raw_line.strip():
                continue
            row_idx += 1
            if _TRANSCRIPT_ROLE_FAST_RE.search(raw_line) is None:
                continue
            line = raw_line.decode("utf-8", errors="ignore").strip()
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if _is_explicit_worker_assignment_row(obj):
                if fork_boundary_idx < 0 and (
                    has_human_root_before_fork or has_swarm_coord_before_fork
                ):
                    fork_boundary_idx = row_idx
                elif (
                    row_idx == 1
                    and row0_is_step0_sysmsg
                    and not has_human_root_before_fork
                    and not has_swarm_coord_before_fork
                ):
                    explicit_worker_start = True
                continue
            if _is_human_root_prompt_row(obj, line.lower()) and not (
                explicit_worker_start or row0_is_sidechain
            ):
                if fork_boundary_idx < 0:
                    has_human_root_before_fork = True
                else:
                    has_human_root_after_fork = True
            sw_act = _row_has_coordinator_swarm_call(obj)
            if sw_act == "title":
                if fork_boundary_idx < 0:
                    has_swarm_coord_before_fork = True
                else:
                    has_swarm_title_after_fork = True
            elif sw_act == "add" and fork_boundary_idx < 0 and not explicit_worker_start:
                has_swarm_coord_before_fork = True

    if fork_boundary_idx > 0:
        if has_human_root_after_fork or has_swarm_title_after_fork:
            return _store("root_coordinator")
        return _store("forked_worker")
    if has_human_root_before_fork or has_swarm_coord_before_fork:
        return _store("root_coordinator")
    if explicit_worker_start or row0_is_sidechain or row0_is_step0_sysmsg:
        return _store("worker")
    head_low = raw[:_WORKER_HEADER_SCAN_BYTES].decode("utf-8", errors="ignore").lower()
    if any(t in head_low for t in _SWARM_TRANSCRIPT_MARKERS):
        return _store("worker")
    return _store("unknown")


def is_swarm_or_kernel_transcript(transcript_path: str, *, cwd: str = "") -> bool:
    """Return True if transcript_path belongs to a spawned or forked swarm worker."""
    worker_cache = _DISPATCH_WORKER_CACHE.get()
    wk_key = (transcript_path, cwd)
    if worker_cache is not None and wk_key in worker_cache:
        return worker_cache[wk_key]

    def _ret(val: bool) -> bool:
        if worker_cache is not None:
            worker_cache[wk_key] = val
            if not val and cwd:
                worker_cache[(transcript_path, "")] = False
        return val

    if cwd and "/.gemini/antigravity/worktrees/" in _canonicalize_path(cwd).lower():
        return _ret(True)
    if not transcript_path:
        return _ret(_is_known_worker_in_roster("", cwd=cwd))
    if "/subagents/" in _canonicalize_path(transcript_path).lower():
        return _ret(True)
    if (
        worker_cache is not None
        and cwd
        and (transcript_path, "") in worker_cache
        and worker_cache[(transcript_path, "")]
    ):
        return _ret(True)

    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    candidates: list[Path] = []
    if p.name == "transcript.jsonl":
        if full_p.is_file():
            candidates.append(full_p)
        if p.is_file():
            candidates.append(p)
    else:
        if p.is_file():
            candidates.append(p)
        elif full_p != p and full_p.is_file():
            candidates.append(full_p)

    if candidates:
        roles = [_inspect_transcript_role(cand) for cand in candidates]
        if "forked_worker" in roles:
            return _ret(True)
        if "root_coordinator" in roles:
            return _ret(False)
        if "worker" in roles:
            return _ret(True)

    if _is_known_worker_in_roster(transcript_path, cwd=cwd):
        return _ret(True)
    return _ret(False)


def _has_side_question_tag(text: str) -> bool:
    """Return True when text contains a non-code-span <side_question> tag."""
    if not text or "<side_question" not in text.lower():
        return False
    return bool(_SIDE_QUESTION_TAG_RE.search(strip_code_spans(text)))


def _is_side_question_context(last_input: str, transcript_path: str) -> bool:
    """Return True when the active turn or transcript system context is a /btw <side_question> thread."""
    if _has_side_question_tag(last_input):
        return True
    if not transcript_path:
        return False
    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    candidates: list[Path] = []
    if p.name == "transcript.jsonl":
        if p.is_file():
            candidates.append(p)
        if full_p.is_file():
            candidates.append(full_p)
    else:
        if p.is_file():
            candidates.append(p)
        elif full_p != p and full_p.is_file():
            candidates.append(full_p)

    def _row_system_has_side_question(raw_line: str) -> bool:
        if "<side_question" not in raw_line.lower():
            return False
        try:
            obj = json.loads(raw_line)
        except ValueError:
            return False
        if not isinstance(obj, dict):
            return False
        rt_up = str(obj.get("type") or "").strip().upper()
        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()
        if rt_up in ("SYSTEM_MESSAGE", "SYSTEM") or role == "system":
            txt = _flatten_content_text(msg.get("content") if "content" in msg else obj.get("content"))
            return _has_side_question_tag(txt)
        return False

    for cand in candidates:
        try:
            with _open_transcript_rb(cand) as opened:
                if opened is None:
                    continue
                size, fh = opened
                # Check tail windows back to the latest human user turn.
                saw_user_turn = False
                for window in (262_144, 2_097_152):
                    offset = max(0, size - window)
                    fh.seek(offset)
                    chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
                    lines = chunk.splitlines()
                    if offset > 0 and lines:
                        lines = lines[1:]
                    for idx in range(len(lines) - 1, -1, -1):
                        line = lines[idx].strip()
                        if not line:
                            continue
                        low_line = line.lower()
                        if "<side_question" in low_line and _row_system_has_side_question(line):
                            return True
                        if (
                            '"user_input"' in low_line
                            or '"user_explicit"' in low_line
                            or '"user"' in low_line
                        ):
                            try:
                                obj = json.loads(line)
                            except ValueError:
                                continue
                            if not isinstance(obj, dict):
                                continue
                            rt_up = str(obj.get("type") or "").strip().upper()
                            rs_up = str(obj.get("source") or "").strip().upper()
                            if rt_up == "USER_INPUT" or rs_up == "USER_EXPLICIT":
                                txt = _flatten_content_text(obj.get("content"))
                                if _has_side_question_tag(txt):
                                    return True
                                if idx > 0 and _row_system_has_side_question(lines[idx - 1].strip()):
                                    return True
                                saw_user_turn = True
                                break
                            raw_msg = obj.get("message")
                            msg = raw_msg if isinstance(raw_msg, dict) else obj
                            role = str(msg.get("role") or "").strip().lower()
                            if str(obj.get("type") or "").strip().lower() == "user" or role == "user":
                                prompt_txt = _extract_claude_user_prompt_text(msg.get("content"))
                                if prompt_txt is not None:
                                    if _has_side_question_tag(prompt_txt):
                                        return True
                                    if idx > 0 and _row_system_has_side_question(lines[idx - 1].strip()):
                                        return True
                                    saw_user_turn = True
                                    break
                    if saw_user_turn or offset == 0:
                        break
                # Check initial system context row in dedicated /btw side-question threads.
                fh.seek(0)
                head = fh.read(_WORKER_HEADER_SCAN_BYTES).decode("utf-8", errors="ignore")
                if "<side_question" in head.lower():
                    for hline in head.splitlines()[:3]:
                        if _row_system_has_side_question(hline.strip()):
                            return True
        except OSError:
            continue
    return False


def _read_worker_header_text(transcript_path: str) -> str:
    """Read the initial 16 KB header (or forked worker assignment) from transcript_full.jsonl or transcript.jsonl."""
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
                head = fh.read(_WORKER_HEADER_SCAN_BYTES)
        except OSError:
            continue
        first_line = head.splitlines()[0].strip() if head else ""
        if first_line:
            try:
                first_obj = json.loads(first_line)
            except ValueError:
                first_obj = None
            if isinstance(first_obj, dict):
                if _is_parent_root_row(first_obj, first_line.lower()) or not _is_explicit_worker_assignment_row(
                    first_obj
                ):
                    fork_row = _find_forked_worker_assignment_row(cand)
                    if fork_row:
                        return fork_row[:_WORKER_HEADER_SCAN_BYTES]
                return head
    if p.is_file():
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as fh:
                return fh.read(_WORKER_HEADER_SCAN_BYTES)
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
        return ["\n".join(plain_lines)[:_WORKER_HEADER_SCAN_BYTES]]
    if messages:
        return messages
    return [] if parsed_any else [head_text[:_WORKER_HEADER_SCAN_BYTES]]


def _extract_worker_header_content(head_text: str) -> str:
    """Extract initial assignment text from the leading 16 KB of a worker transcript."""
    messages = _extract_worker_header_messages(head_text)
    return "\n".join(messages)[:_WORKER_HEADER_SCAN_BYTES]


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


_HEADER_TAG_LINE_SCAN_CHARS = 600


def _extract_message_header_tags_checked(text: str) -> tuple[set[str], bool]:
    """Extract worker/control tags from the header (tolerating intro prose before a tag-prefixed line)."""
    clean_full = strip_code_spans(text)
    saw_substantive = False
    saw_untagged_mention = False
    substantive_seen = 0
    chars_scanned = 0
    for raw_line in clean_full.splitlines():
        unwrapped = _unwrap_envelope_line(raw_line)
        if not unwrapped:
            continue
        low_line = unwrapped.lower()
        if low_line.startswith("the following is a <system_message>"):
            continue
        if low_line.startswith(_HEADER_BOILERPLATE_PREFIXES):
            matches = _WORKER_TAG_RE.findall(low_line[:_HEADER_TAG_LINE_SCAN_CHARS])
            if matches:
                return {m.lower() for m in matches}, True
            continue
        if not saw_substantive:
            saw_substantive = True
            substantive_seen = 1
            chars_scanned += len(low_line)
            matches = _WORKER_TAG_RE.findall(low_line[:_HEADER_TAG_LINE_SCAN_CHARS])
            if matches:
                return {m.lower() for m in matches}, True
            if low_line.startswith("@"):
                saw_untagged_mention = True
            continue
        substantive_seen += 1
        chars_scanned += len(low_line)
        if saw_untagged_mention:
            # Continue past an untagged @worker salutation line onto only the immediately
            # following tag-prefixed header line so body prose stays inert.
            if _TAG_PREFIXED_HEADER_LINE_RE.match(low_line):
                matches = _WORKER_TAG_RE.findall(low_line[:_HEADER_TAG_LINE_SCAN_CHARS])
                if matches:
                    return {m.lower() for m in matches}, True
            return set(), True
        if substantive_seen > 6 or chars_scanned > 2_400:
            break
        # Only scan past intro prose lines for an explicit tag-prefixed role header line
        # (e.g. "@worker [scout]" or "[builder-xhigh] [ratchet]") so body prose stays inert.
        if _TAG_PREFIXED_HEADER_LINE_RE.match(low_line):
            matches = _WORKER_TAG_RE.findall(low_line[:_HEADER_TAG_LINE_SCAN_CHARS])
            if matches:
                return {m.lower() for m in matches}, True
            if low_line.startswith("@"):
                saw_untagged_mention = True
    return set(), saw_substantive


def _extract_message_header_tags(text: str) -> set[str]:
    """Extract explicit worker/control tags from the first substantive header line of a message."""
    tags, _ = _extract_message_header_tags_checked(text)
    return tags


def _extract_header_role_tags(head_text: str) -> tuple[set[str], str]:
    """Extract explicit role/control tags from the first substantive leading worker header message."""
    messages = _extract_worker_header_messages(head_text)
    if not messages:
        return set(), ""
    clean_full = strip_code_spans("\n".join(messages)[:_WORKER_HEADER_SCAN_BYTES])
    for msg_text in messages:
        tags, found = _extract_message_header_tags_checked(msg_text)
        if found:
            return tags, clean_full
    return set(), clean_full


def _infer_worker_role_max_turns(head_text: str, cfg: RouterConfig | None = None) -> int:
    """Infer role-calibrated worker turn cap from the initial 16 KB worker transcript header."""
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
        low_body = clean_full[:_WORKER_HEADER_SCAN_BYTES].lower()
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


_HEREDOC_MARKER_PREFIX = "\x00EUTECTIC_HD_"
_HEREDOC_MARKER_SUFFIX = "\x00"
_HEREDOC_MARKER_RE = re.compile(r"\x00EUTECTIC_HD_(\d+)\x00")


def _extract_heredoc_substitutions(body: str) -> list[str]:
    """Extract executable $(...) and backtick substitutions from an unquoted heredoc body."""
    subs: list[str] = []
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "$" and i + 1 < n and body[i + 1] == "(":
            is_arith_prefix = i + 2 < n and body[i + 2] == "("
            inner, i = _scan_dollar_paren(body, i)
            if is_arith_prefix and _is_pure_arithmetic_inner(inner):
                subs.extend(_extract_shell_substitutions(inner[1:-1]))
            else:
                subs.append(inner)
            continue
        if ch == "`":
            inner, i = _scan_backtick(body, i, in_double=True)
            subs.append(inner)
            continue
        i += 1
    return subs


def _strip_shell_heredocs(
    cmd: str,
    *,
    base_heredocs: list[tuple[str, bool]] | None = None,
) -> tuple[str, list[tuple[str, bool]], bool]:
    """Strip shell heredoc bodies while keeping same-line redirections; return (stripped, heredocs, unclosed)."""
    heredocs: list[tuple[str, bool]] = list(base_heredocs) if base_heredocs else []
    if "<<" not in cmd:
        return cmd, heredocs, False

    out_parts: list[str] = []
    pending: deque[tuple[int, str, bool, bool, list[str]]] = deque()
    in_single = False
    in_double = False

    for raw_line in cmd.splitlines(keepends=True):
        if pending:
            hd_idx, delim, strip_tabs, is_quoted, body_lines = pending[0]
            cmp_line = raw_line.rstrip("\r\n")
            if strip_tabs:
                cmp_line = cmp_line.lstrip("\t")
            if cmp_line == delim:
                pending.popleft()
                heredocs[hd_idx] = ("".join(body_lines), is_quoted)
            else:
                body_lines.append(raw_line)
            continue

        i = 0
        n = len(raw_line)
        line_out: list[str] = []
        while i < n:
            ch = raw_line[i]
            if in_single:
                line_out.append(ch)
                if ch == "'":
                    in_single = False
                i += 1
                continue
            if in_double:
                if ch == "\\" and i + 1 < n:
                    line_out.append(raw_line[i : i + 2])
                    i += 2
                    continue
                line_out.append(ch)
                if ch == '"':
                    in_double = False
                i += 1
                continue
            if ch == "\\" and i + 1 < n:
                line_out.append(raw_line[i : i + 2])
                i += 2
                continue
            if ch == "'":
                in_single = True
                line_out.append(ch)
                i += 1
                continue
            if ch == '"':
                in_double = True
                line_out.append(ch)
                i += 1
                continue
            if ch == "#" and (i == 0 or raw_line[i - 1] in " \t;|&()"):
                line_out.append(raw_line[i:])
                break
            if ch == "$" and i + 2 < n and raw_line[i + 1] == "(" and raw_line[i + 2] == "(":
                inner, next_i = _scan_dollar_paren(raw_line, i)
                if _is_pure_arithmetic_inner(inner):
                    line_out.append(raw_line[i:next_i])
                    i = next_i
                    continue
            if ch == "<" and i + 1 < n and raw_line[i + 1] == "<":
                # Skip bash/zsh here-strings (<<<)
                if i + 2 < n and raw_line[i + 2] == "<":
                    line_out.append("<<<")
                    i += 3
                    continue
                j = i + 2
                strip_tabs = False
                if j < n and raw_line[j] == "-":
                    strip_tabs = True
                    j += 1
                while j < n and raw_line[j] in " \t":
                    j += 1
                m_existing = _HEREDOC_MARKER_RE.match(raw_line, j)
                if m_existing is not None:
                    line_out.append(raw_line[i : m_existing.end()])
                    i = m_existing.end()
                    continue
                delim_chars: list[str] = []
                is_quoted = False
                while j < n and raw_line[j] not in " \t\r\n;|&()<>":
                    dch = raw_line[j]
                    if dch == "'":
                        is_quoted = True
                        j += 1
                        while j < n and raw_line[j] != "'":
                            delim_chars.append(raw_line[j])
                            j += 1
                        if j >= n:
                            return cmd, heredocs, True
                        j += 1
                        continue
                    if dch == '"':
                        is_quoted = True
                        j += 1
                        while j < n and raw_line[j] != '"':
                            if raw_line[j] == "\\" and j + 1 < n:
                                if raw_line[j + 1] in ('"', "\\", "$", "`"):
                                    delim_chars.append(raw_line[j + 1])
                                else:
                                    delim_chars.append(raw_line[j : j + 2])
                                j += 2
                                continue
                            delim_chars.append(raw_line[j])
                            j += 1
                        if j >= n:
                            return cmd, heredocs, True
                        j += 1
                        continue
                    if dch == "\\" and j + 1 < n and raw_line[j + 1] not in ("\n", "\r"):
                        is_quoted = True
                        delim_chars.append(raw_line[j + 1])
                        j += 2
                        continue
                    delim_chars.append(dch)
                    j += 1
                delim = "".join(delim_chars)
                if not delim:
                    return cmd, heredocs, True
                hd_idx = len(heredocs)
                heredocs.append(("", is_quoted))
                pending.append((hd_idx, delim, strip_tabs, is_quoted, []))
                op = "<<-" if strip_tabs else "<<"
                line_out.append(f"{op}{_HEREDOC_MARKER_PREFIX}{hd_idx}{_HEREDOC_MARKER_SUFFIX}")
                i = j
                continue
            line_out.append(ch)
            i += 1
        out_parts.append("".join(line_out))

    return "".join(out_parts), heredocs, bool(pending)


def _has_unsafe_shell_redirection(
    cmd: str,
    *,
    _depth: int = 0,
    _heredocs: list[tuple[str, bool]] | None = None,
) -> bool:
    """Return True when any unquoted or substituted > / >> redirection targets outside /dev/null and /tmp/."""
    base_len = len(_heredocs) if _heredocs else 0
    scan_cmd, heredocs, unclosed = _strip_shell_heredocs(cmd, base_heredocs=_heredocs)
    if unclosed:
        return True
    i = 0
    n = len(scan_cmd)
    in_single = False
    in_double = False
    while i < n:
        ch = scan_cmd[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "$" and i + 1 < n and scan_cmd[i + 1] == "(":
                _, i = _scan_dollar_paren(scan_cmd, i)
                continue
            if ch == "`":
                _, i = _scan_backtick(scan_cmd, i, in_double=True)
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
        if ch == "$" and i + 1 < n and scan_cmd[i + 1] == "(":
            _, i = _scan_dollar_paren(scan_cmd, i)
            continue
        if ch == "`":
            _, i = _scan_backtick(scan_cmd, i, in_double=False)
            continue
        if ch == "<" and i + 1 < n and scan_cmd[i + 1] == "(":
            _, i = _scan_dollar_paren(scan_cmd, i)
            continue
        if ch == ">":
            i += 1
            is_append = False
            if i < n and scan_cmd[i] == ">":
                is_append = True
                i += 1
            elif i < n and scan_cmd[i] == "|":
                i += 1
            if not is_append and i < n and scan_cmd[i] == "&":
                # File-descriptor duplication (e.g. 2>&1, >&2, >&-) is not a workspace write,
                # whereas bash/zsh `>&file` (e.g. `>&1foo.txt`, `>&-foo.txt`) writes to a file.
                i += 1
                while i < n and scan_cmd[i] in " \t":
                    i += 1
                j = i
                if j < n and scan_cmd[j] == "-":
                    j += 1
                elif j < n and scan_cmd[j].isdigit():
                    while j < n and scan_cmd[j].isdigit():
                        j += 1
                    if j < n and scan_cmd[j] == "-":
                        j += 1
                if j > i and (j == n or scan_cmd[j].isspace() or scan_cmd[j] in ";&|)"):
                    i = j
                    continue
            while i < n and scan_cmd[i] in " \t":
                i += 1
            target_chars: list[str] = []
            while i < n and scan_cmd[i] not in " \t\r\n;|&()<>":
                if scan_cmd[i] == "'" and i + 1 < n:
                    i += 1
                    while i < n and scan_cmd[i] != "'":
                        target_chars.append(scan_cmd[i])
                        i += 1
                    if i < n:
                        i += 1
                    continue
                if scan_cmd[i] == '"' and i + 1 < n:
                    i += 1
                    while i < n and scan_cmd[i] != '"':
                        if scan_cmd[i] == "\\" and i + 1 < n:
                            target_chars.append(scan_cmd[i + 1])
                            i += 2
                            continue
                        if scan_cmd[i] == "$" and i + 1 < n and scan_cmd[i + 1] == "(":
                            start_sub = i
                            _, i = _scan_dollar_paren(scan_cmd, i)
                            target_chars.append(scan_cmd[start_sub:i])
                            continue
                        if scan_cmd[i] == "`":
                            start_sub = i
                            _, i = _scan_backtick(scan_cmd, i, in_double=True)
                            target_chars.append(scan_cmd[start_sub:i])
                            continue
                        target_chars.append(scan_cmd[i])
                        i += 1
                    if i < n:
                        i += 1
                    continue
                if scan_cmd[i] == "\\" and i + 1 < n:
                    target_chars.append(scan_cmd[i + 1])
                    i += 2
                    continue
                target_chars.append(scan_cmd[i])
                i += 1
            target = "".join(target_chars).strip()
            canon_target = _canonicalize_path(target)
            safe_target = canon_target == "/dev/null" or (
                canon_target.startswith("/tmp/")
                and ".." not in target
                and not _is_control_plane_state_path(target)
            )
            if not safe_target:
                return True
            continue
        i += 1

    subs = _extract_shell_substitutions(scan_cmd)
    for body, is_quoted in heredocs[base_len:]:
        if not is_quoted:
            subs.extend(_extract_heredoc_substitutions(body))
    if subs:
        if _depth >= _MAX_SHELL_SCAN_DEPTH:
            return True
        for sub in subs:
            if _has_unsafe_shell_redirection(sub, _depth=_depth + 1, _heredocs=heredocs):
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


def _split_shell_command_segments_with_heredocs(
    cmd: str,
    heredocs: list[tuple[str, bool]] | None = None,
) -> list[tuple[list[str], list[str]]]:
    """Split a shell command string into (argv_tokens, attached_heredoc_bodies) per simple command."""
    segments: list[tuple[list[str], list[str]]] = []
    cur_seg: list[str] = []
    cur_heredocs: list[str] = []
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
        nonlocal cur_seg, cur_heredocs
        _flush_tok()
        if cur_seg:
            segments.append((cur_seg, cur_heredocs))
            cur_seg = []
            cur_heredocs = []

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
            is_heredoc_op = False
            i += 1
            if ch == "<":
                if i < n and cmd[i] == "<":
                    i += 1
                    if i < n and cmd[i] == "<":
                        i += 1
                    else:
                        is_heredoc_op = True
                        if i < n and cmd[i] == "-":
                            i += 1
                elif i < n and cmd[i] in ("&", ">"):
                    i += 1
            else:
                if i < n and cmd[i] in (">", "&", "|"):
                    i += 1
            target_start = i
            i = _consume_shell_redirection_target(cmd, i)
            if is_heredoc_op and heredocs:
                target_slice = cmd[target_start:i]
                for m_hd in _HEREDOC_MARKER_RE.finditer(target_slice):
                    hd_idx = int(m_hd.group(1))
                    if 0 <= hd_idx < len(heredocs):
                        cur_heredocs.append(heredocs[hd_idx][0])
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


def _split_shell_command_segments(cmd: str) -> list[list[str]]:
    """Split a shell command string into argv token lists for each simple command segment."""
    return [seg for seg, _ in _split_shell_command_segments_with_heredocs(cmd)]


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


def _is_mutating_command_tokens(
    tokens: list[str],
    *,
    _depth: int = 0,
    heredoc_bodies: list[str] | None = None,
) -> bool:
    """Return True when a tokenized simple command mutates workspace files (unwrapping wrappers)."""
    cur = list(tokens)
    bodies = heredoc_bodies or []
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
            if has_c and idx < len(cur) and (
                _depth >= _MAX_SHELL_SCAN_DEPTH
                or _is_mutating_shell_command(cur[idx], _depth=_depth + 1)
            ):
                return True
            for body in bodies:
                if _depth >= _MAX_SHELL_SCAN_DEPTH or _is_mutating_shell_command(
                    body, _depth=_depth + 1
                ):
                    return True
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
        if cmd_name in ("python", "python3") or cmd_name.startswith("python3."):
            idx = 1
            while idx < len(cur):
                tok = cur[idx]
                if tok == "-c" and idx + 1 < len(cur):
                    if _PYTHON_INLINE_WRITE_RE.search(cur[idx + 1]):
                        return True
                    break
                if tok.startswith("-c") and len(tok) > 2:
                    if _PYTHON_INLINE_WRITE_RE.search(tok[2:]):
                        return True
                    break
                if not tok.startswith("-"):
                    break
                idx += 1
            return any(_PYTHON_INLINE_WRITE_RE.search(body) for body in bodies)
        if cmd_name in ("node", "nodejs"):
            idx = 1
            while idx < len(cur):
                tok = cur[idx]
                if tok in ("-e", "--eval", "-p", "--print") and idx + 1 < len(cur):
                    if _NODE_INLINE_WRITE_RE.search(cur[idx + 1]):
                        return True
                    break
                if tok.startswith("--eval="):
                    if _NODE_INLINE_WRITE_RE.search(tok.split("=", 1)[1]):
                        return True
                    break
                if not tok.startswith("-"):
                    break
                idx += 1
            return any(_NODE_INLINE_WRITE_RE.search(body) for body in bodies)
        return False

    return False


def _is_mutating_shell_command(
    cmd: str,
    *,
    _depth: int = 0,
    _heredocs: list[tuple[str, bool]] | None = None,
) -> bool:
    """Return True when a shell command performs workspace mutations disallowed for read-only workers."""
    if not cmd or not cmd.strip():
        return False
    base_len = len(_heredocs) if _heredocs else 0
    scan_cmd, heredocs, unclosed = _strip_shell_heredocs(cmd, base_heredocs=_heredocs)
    if unclosed:
        return True
    if _has_unsafe_shell_redirection(scan_cmd, _depth=_depth, _heredocs=heredocs):
        return True
    for seg, seg_heredocs in _split_shell_command_segments_with_heredocs(scan_cmd, heredocs):
        if _is_mutating_command_tokens(seg, _depth=_depth, heredoc_bodies=seg_heredocs):
            return True
    subs = _extract_shell_substitutions(scan_cmd)
    for body, is_quoted in heredocs[base_len:]:
        if not is_quoted:
            subs.extend(_extract_heredoc_substitutions(body))
    if subs:
        if _depth >= _MAX_SHELL_SCAN_DEPTH:
            return True
        for sub in subs:
            if _is_mutating_shell_command(sub, _depth=_depth + 1, _heredocs=heredocs):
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
    """Return True for bounded governance/status/config reads exempt from heavy parent offload caps."""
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
        # Also exempt small summary/spec/log/diff/config files on disk whose total line count
        # (or remaining lines from StartLine) is <= max_status_read_lines.
        if end is None:
            raw_path = str(
                args.get("Path")
                or args.get("TargetFile")
                or args.get("file_path")
                or args.get("path")
                or normalized_target
            )
            disk_p = Path(raw_path).expanduser()
            try:
                if disk_p.is_file() and disk_p.stat().st_size <= 65_536:
                    line_count = len(disk_p.read_text(encoding="utf-8", errors="ignore").splitlines())
                    if start is None and line_count <= max_status_read_lines:
                        return True
                    if start is not None and max(0, line_count - start + 1) <= max_status_read_lines:
                        return True
            except OSError:
                pass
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


_WORKER_ASSIGNMENT_MARKERS: tuple[str, ...] = (
    "<swarm_worker>",
    "you have just started. your assignment",
    "you are a worker",
)

_HUMAN_OR_ASSISTANT_ROW_RE = re.compile(
    r'"(?:USER_INPUT|USER_EXPLICIT|PLANNER_RESPONSE|user|assistant|gemini|model)"',
    re.IGNORECASE,
)


def _is_worker_assignment_text(text: str) -> bool:
    """Return True when text carries swarm/subagent worker-initialization boilerplate."""
    low = (text or "").lower()
    return any(marker in low for marker in _WORKER_ASSIGNMENT_MARKERS)


def _extract_user_parts_or_content(obj: dict[str, Any], msg: dict[str, Any]) -> str | None:
    """Extract prompt text from user content/parts/text while rejecting tool_result/functionResponse rows."""
    if "content" in msg and msg.get("content") is not None:
        raw_content = msg.get("content")
        if isinstance(raw_content, str):
            return raw_content
        if isinstance(raw_content, list):
            parts: list[str] = []
            for blk in raw_content:
                if isinstance(blk, str):
                    if blk:
                        parts.append(blk)
                    continue
                if not isinstance(blk, dict):
                    continue
                btype = str(blk.get("type") or "").strip().lower()
                if (
                    btype in ("tool_result", "function_response", "functionresponse")
                    or "functionResponse" in blk
                    or "function_response" in blk
                ):
                    return None
                if btype in ("", "text") and isinstance(blk.get("text"), str):
                    txt = str(blk.get("text") or "")
                    if txt:
                        parts.append(txt)
            joined = "\n".join(parts)
            return joined if joined else None
    raw_parts = msg.get("parts") if "parts" in msg else obj.get("parts")
    if isinstance(raw_parts, list):
        parts = []
        for blk in raw_parts:
            if isinstance(blk, str):
                if blk:
                    parts.append(blk)
                continue
            if not isinstance(blk, dict):
                continue
            btype = str(blk.get("type") or "").strip().lower()
            if (
                btype in ("tool_result", "function_response", "functionresponse")
                or "functionResponse" in blk
                or "function_response" in blk
            ):
                return None
            if isinstance(blk.get("text"), str):
                txt = str(blk.get("text") or "")
                if txt:
                    parts.append(txt)
        joined = "\n".join(parts)
        return joined if joined else None
    raw_txt = msg.get("text") if "text" in msg else obj.get("text")
    if isinstance(raw_txt, str):
        return raw_txt
    return None


def _extract_genuine_human_message_text(obj: dict[str, Any]) -> str | None:
    """Return genuine human prompt text for Antigravity, Claude Code, or Gemini CLI rows, else None."""
    if bool(obj.get("isSidechain")) or bool(obj.get("isMeta")):
        return None
    row_type = str(obj.get("type") or "").strip()
    row_type_up = row_type.upper()
    row_type_low = row_type.lower()
    row_src_up = str(obj.get("source") or "").strip().upper()
    if row_type_up in (
        "SYSTEM_MESSAGE",
        "SYSTEM",
        "PLANNER_RESPONSE",
        "TOOL_CALL",
        "TOOL_RESULT",
        "GENERIC",
        "POST_MESSAGE",
        "CHECKPOINT",
        "ASSISTANT",
        "GEMINI",
        "MODEL",
    ):
        return None
    raw_msg = obj.get("message")
    msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
    role = str(msg.get("role") or obj.get("role") or "").strip().lower()

    if row_type_up == "USER_INPUT" or row_src_up == "USER_EXPLICIT":
        txt = _extract_user_parts_or_content(obj, msg)
        if txt is None:
            txt = _flatten_content_text(obj.get("content"))
        if not txt or not txt.strip() or _is_worker_assignment_text(txt):
            return None
        return txt

    if row_type_low == "user" or role == "user":
        txt = _extract_user_parts_or_content(obj, msg)
        if not txt or not txt.strip() or _is_worker_assignment_text(txt):
            return None
        return txt

    return None


def _row_has_assistant_tool_calls(obj: dict[str, Any]) -> bool:
    """Return True when an assistant/PLANNER_RESPONSE/gemini/model row carries tool calls."""
    raw_msg = obj.get("message")
    msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
    for container in (obj, msg):
        for key in ("tool_calls", "toolCalls", "functionCalls", "function_calls"):
            val = container.get(key)
            if isinstance(val, list) and len(val) > 0:
                return True
    stop_reason = str(msg.get("stop_reason") or obj.get("stop_reason") or "").strip().lower()
    if stop_reason == "tool_use":
        return True
    for seq_val in (msg.get("content"), msg.get("parts"), obj.get("parts")):
        if not isinstance(seq_val, list):
            continue
        for blk in seq_val:
            if not isinstance(blk, dict):
                continue
            btype = str(blk.get("type") or "").strip().lower()
            if (
                btype in ("tool_use", "server_tool_use", "tool_call", "function_call", "functioncall")
                or "functionCall" in blk
                or "function_call" in blk
            ):
                return True
    return False


def _is_assistant_thinking_only_chunk(obj: dict[str, Any]) -> bool:
    """Return True when an assistant/model row carries only streaming thinking/thought blocks."""
    raw_msg = obj.get("message")
    msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
    stop_reason = str(msg.get("stop_reason") or obj.get("stop_reason") or "").strip().lower()
    if stop_reason in ("end_turn", "stop_sequence", "max_tokens", "stop"):
        return False
    for seq_val in (msg.get("content"), msg.get("parts"), obj.get("parts")):
        if not isinstance(seq_val, list) or not seq_val:
            continue
        dict_blocks = [b for b in seq_val if isinstance(b, dict)]
        if dict_blocks and all(
            str(b.get("type") or "").strip().lower() in ("thinking", "redacted_thinking")
            or bool(b.get("thought"))
            for b in dict_blocks
        ):
            return True
    return False


def _is_assistant_stop_boundary(
    obj: dict[str, Any],
    msg_ids_with_tool_calls: set[str] | None = None,
) -> bool:
    """Return True when obj is a turn-ending assistant/PLANNER_RESPONSE/gemini/model row with zero tool calls."""
    row_type_up = str(obj.get("type") or "").strip().upper()
    row_type_low = row_type_up.lower()
    raw_msg = obj.get("message")
    msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
    role = str(msg.get("role") or obj.get("role") or "").strip().lower()

    is_assistant_row = (
        row_type_up == "PLANNER_RESPONSE"
        or row_type_low in ("assistant", "gemini", "model")
        or role in ("assistant", "gemini", "model")
    )
    if not is_assistant_row:
        return False
    if _row_has_assistant_tool_calls(obj):
        return False
    if msg_ids_with_tool_calls:
        for mid in (
            str(msg.get("id") or "").strip(),
            str(obj.get("requestId") or "").strip(),
        ):
            if mid and mid in msg_ids_with_tool_calls:
                return False
    return not _is_assistant_thinking_only_chunk(obj)


def _extract_transcript_human_turn_window(transcript_path: str) -> tuple[list[str], bool]:
    """Return (chronological genuine human messages since last assistant Stop, had_stop_after_latest)."""
    if not transcript_path:
        return [], False
    p = Path(transcript_path).expanduser()
    cache_key: tuple[str, int, int, int, int, bytes, bytes, int | None] | None = None

    def _store(msgs: list[str], had_stop: bool) -> tuple[list[str], bool]:
        if cache_key is not None:
            if len(_HUMAN_TURN_WINDOW_CACHE) >= _HUMAN_TURN_WINDOW_CACHE_MAX:
                _HUMAN_TURN_WINDOW_CACHE.pop(next(iter(_HUMAN_TURN_WINDOW_CACHE)), None)
            _HUMAN_TURN_WINDOW_CACHE[cache_key] = (tuple(msgs), had_stop)
        return msgs, had_stop

    def _scan_stream(size: int, fh: BinaryIO) -> tuple[list[str], bool]:
        for window in (65_536, 524_288, 2_097_152):
            offset = max(0, size - window)
            fh.seek(offset)
            chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
            lines = chunk.splitlines()
            if offset > 0 and lines:
                lines = lines[1:]
            rows: list[dict[str, Any]] = []
            for line in lines:
                if not line.strip() or not _HUMAN_OR_ASSISTANT_ROW_RE.search(line):
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    raw_session_msgs = obj.get("messages")
                    if (
                        isinstance(raw_session_msgs, list)
                        and "type" not in obj
                        and "role" not in obj
                    ):
                        rows.extend(m for m in raw_session_msgs if isinstance(m, dict))
                    else:
                        rows.append(obj)
            if offset == 0 and not rows and size <= 2_097_152:
                try:
                    parsed = json.loads(chunk)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    raw_msgs = parsed.get("messages")
                    if isinstance(raw_msgs, list):
                        rows = [m for m in raw_msgs if isinstance(m, dict)]
            msg_ids_with_tool_calls: set[str] = set()
            for obj in rows:
                if _row_has_assistant_tool_calls(obj):
                    raw_msg = obj.get("message")
                    msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
                    for mid in (
                        str(msg.get("id") or "").strip(),
                        str(obj.get("requestId") or "").strip(),
                    ):
                        if mid:
                            msg_ids_with_tool_calls.add(mid)
            collected_rev: list[str] = []
            had_stop_after = False
            hit_stop_before = False
            for obj in reversed(rows):
                human_txt = _extract_genuine_human_message_text(obj)
                if human_txt is not None:
                    collected_rev.append(human_txt)
                    continue
                if _is_assistant_stop_boundary(obj, msg_ids_with_tool_calls):
                    if not collected_rev:
                        had_stop_after = True
                    else:
                        hit_stop_before = True
                        break
            if hit_stop_before or offset == 0:
                collected_rev.reverse()
                return _store(collected_rev, had_stop_after)
        return _store([], False)

    is_complete, file_size, cached_raw, stat_sig = _read_small_transcript_with_stat(p)
    if is_complete:
        if file_size <= 0 or not cached_raw:
            return [], False
        if stat_sig is not None:
            st_ino, st_mtime_ns, st_ctime_ns = stat_sig
            cache_key = (
                str(p),
                st_ino,
                file_size,
                st_mtime_ns,
                st_ctime_ns,
                cached_raw[:64],
                cached_raw[-64:],
                zlib.crc32(cached_raw),
            )
            cached = _HUMAN_TURN_WINDOW_CACHE.get(cache_key)
            if cached is not None:
                return list(cached[0]), cached[1]
        return _scan_stream(file_size, io.BytesIO(cached_raw))

    try:
        with p.open("rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
                return [], False
            size = int(st.st_size)
            if size >= 65_536:
                head_sig = fh.read(64)
                fh.seek(max(0, size - 64))
                tail_sig = fh.read(64)
                cache_key = (
                    str(p),
                    st.st_ino,
                    size,
                    st.st_mtime_ns,
                    st.st_ctime_ns,
                    head_sig,
                    tail_sig,
                    None,
                )
                cached = _HUMAN_TURN_WINDOW_CACHE.get(cache_key)
                if cached is not None:
                    return list(cached[0]), cached[1]
            return _scan_stream(size, fh)
    except OSError:
        return [], False


def infer_active_human_turn_input(transcript_path: str, payload_last_input: str = "") -> str:
    """Join all genuine human messages since the last assistant Stop boundary across harnesses."""
    pl = payload_last_input or ""
    if not transcript_path:
        return pl
    msgs, had_stop_after = _extract_transcript_human_turn_window(transcript_path)
    if not msgs:
        return pl
    joined = "\n".join(msgs)
    if not pl.strip():
        return joined
    if (
        pl == msgs[-1]
        or pl.strip() == msgs[-1].strip()
        or pl == joined
        or pl.strip() == joined.strip()
    ):
        return joined
    if had_stop_after:
        return pl
    if pl.startswith(joined + "\n"):
        return pl
    return "\n".join([*msgs, pl])


def infer_claude_last_user_input(transcript_path: str) -> str:
    """Extract active human turn input from Antigravity, Claude Code, or Gemini CLI transcripts."""
    return infer_active_human_turn_input(transcript_path)


def latest_turn_and_batch_context(transcript_path: str) -> tuple[str, str]:
    """Return (user_turn_salt, batch_id) from the tail of Antigravity or Claude Code transcriptPath."""
    if not transcript_path:
        return "", ""
    p = Path(transcript_path).expanduser()
    user_salt = ""
    latest_planner = "init"
    saw_planner = False
    try:
        with _open_transcript_rb(p) as opened:
            if opened is None:
                return "", ""
            size, fh = opened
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


def is_post_message_tool(name: str) -> bool:
    """Return True for post_message tool calls across Antigravity, Claude Code MCP, and Gemini CLI."""
    low = name.strip().lower()
    return low == "post_message" or low.endswith(("__post_message", "/post_message", ".post_message"))


def _is_post_message_tool(name: str) -> bool:
    return is_post_message_tool(name)


def is_swarm_wait_tool(name: str) -> bool:
    """Return True for swarm_wait tool calls across Antigravity, Claude Code MCP, and Gemini CLI."""
    low = name.strip().lower()
    return low == "swarm_wait" or low.endswith(("__swarm_wait", "/swarm_wait", ".swarm_wait"))


def _is_command_tool(name: str) -> bool:
    low = name.strip().lower()
    return low in (
        "run_command",
        "run_shell_command",
        "bash",
        "shell",
        "execute_command",
        "terminal",
    ) or low.endswith(
        (
            "__run_command",
            "/run_command",
            ".run_command",
            "__run_shell_command",
            "/run_shell_command",
            "__bash",
            "/bash",
        )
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


def _is_brain_scratch_path(canon: str) -> bool:
    """Return True when canon targets a conversation scratch workspace under /brain/<conv-id>/scratch."""
    if "/brain/" not in canon:
        return False
    after_brain = canon.split("/brain/", 1)[1]
    parts = [part for part in after_brain.split("/") if part]
    return len(parts) >= 2 and parts[1].lower() == "scratch"


_STATE_HMAC_ENV_VARS: tuple[str, ...] = (
    "EUTECTIC_STATE_HMAC_KEY_PATH",
    "MODEL_ROUTER_STATE_HMAC_KEY_PATH",
    "AGY_ROUTER_STATE_HMAC_KEY_PATH",
)

_CACHE_DIR_ENV_VARS: tuple[str, ...] = (
    "EUTECTIC_CACHE_DIR",
    "MODEL_ROUTER_CACHE_DIR",
    "AGY_ROUTER_CACHE_DIR",
)

_SHELL_REDIR_TARGET_RE = re.compile(r"(?:>>|>\|?|<>)\s*['\"]?([^\s;&|<>'\"]+)")
_SHELL_HMAC_ENV_REF_RE = re.compile(
    r"(?:\$\{?(?:EUTECTIC|MODEL_ROUTER|AGY_ROUTER)_STATE_HMAC_KEY_PATH\}?"
    r"|\b(?:printenv|env|export|unset|environ|getenv)\b[^\n]*(?:EUTECTIC|MODEL_ROUTER|AGY_ROUTER)_STATE_HMAC_KEY_PATH)"
)
_SHELL_CACHE_ENV_REF_RE = re.compile(
    r"\$\{?(?:EUTECTIC|MODEL_ROUTER|AGY_ROUTER)_CACHE_DIR\}?"
)
_HEX_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _path_variants(path_obj: Path) -> tuple[str, ...]:
    """Return canonicalized raw and resolved POSIX strings for a Path."""
    out: list[str] = []
    raw_c = _canonicalize_path(str(path_obj))
    if raw_c:
        out.append(raw_c)
    try:
        res_c = _canonicalize_path(str(path_obj.resolve()))
        if res_c and res_c not in out:
            out.append(res_c)
    except OSError:
        pass
    return tuple(out)


def _normalize_control_plane_candidate(raw_path: str, *, cwd: str = "") -> tuple[str, ...]:
    """Return canonical candidate path forms (raw, expanded, cwd-joined, resolved) for security checks."""
    cleaned = raw_path.strip().strip("'\"")
    if not cleaned:
        return ()
    variants: list[str] = []
    expanded_tilde = os.path.expanduser(cleaned)
    expanded_full = os.path.expanduser(os.path.expandvars(cleaned))
    for form in (cleaned, expanded_tilde, expanded_full):
        if not form:
            continue
        canon = _canonicalize_path(form)
        if canon and canon not in variants:
            variants.append(canon)
        p = Path(form)
        if not p.is_absolute() and cwd:
            joined = Path(os.path.expanduser(cwd)) / p
            for v in _path_variants(joined):
                if v not in variants:
                    variants.append(v)
        elif p.is_absolute():
            for v in _path_variants(p):
                if v not in variants:
                    variants.append(v)
    return tuple(variants)


def _path_eq_or_under(candidate_low: str, protected_low: str) -> bool:
    """Return True when candidate_low equals protected_low or lies beneath it."""
    if not candidate_low or not protected_low:
        return False
    return candidate_low == protected_low or candidate_low.startswith(f"{protected_low}/")


def _collect_hmac_key_protected_paths() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (exact_key_variants_lower, config_dir_variants_lower) for HMAC key access checks."""
    key_paths: list[str] = []
    dir_paths: list[str] = []

    def _add_key(p: Path) -> None:
        for v in _path_variants(p):
            low = v.lower()
            if low and low not in key_paths:
                key_paths.append(low)

    def _add_dir(p: Path) -> None:
        for v in _path_variants(p):
            low = v.lower()
            if low and low not in dir_paths:
                dir_paths.append(low)

    _add_key(state_hmac_key_path())
    for env_var in _STATE_HMAC_ENV_VARS:
        custom = os.environ.get(env_var, "").strip()
        if custom:
            _add_key(Path(custom).expanduser())
    try:
        home_cfg_dir = Path.home() / ".config" / "eutectic"
        _add_dir(home_cfg_dir)
        _add_key(home_cfg_dir / "state_hmac.key")
    except (OSError, RuntimeError):
        pass
    return tuple(key_paths), tuple(dir_paths)


def _is_control_plane_hmac_key_path(
    raw_path: str,
    *,
    cwd: str = "",
    _candidates: tuple[str, ...] | None = None,
) -> bool:
    """Return True when raw_path targets the out-of-band Eutectic HMAC signing key or its config dir."""
    candidates = (
        _candidates
        if _candidates is not None
        else _normalize_control_plane_candidate(raw_path, cwd=cwd)
    )
    if not candidates:
        return False
    key_paths, dir_paths = _collect_hmac_key_protected_paths()
    for cand in candidates:
        low = cand.lower()
        for kp in key_paths:
            if _path_eq_or_under(low, kp):
                return True
        for dp in dir_paths:
            if _path_eq_or_under(low, dp):
                return True
        if low == "state_hmac.key" or low.endswith("/state_hmac.key"):
            return True
        if (
            "/.config/eutectic/" in low
            or low.endswith("/.config/eutectic")
            or low == ".config/eutectic"
            or low.startswith(".config/eutectic/")
        ):
            return True
        base = low.rsplit("/", 1)[-1]
        if base.startswith("eutectic_state_hmac_") and base.endswith(".key"):
            return True
        if ("*" in base or "?" in base) and "state_hmac" in base:
            return True
    return False


def _collect_control_plane_state_paths() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (protected_dir_prefixes_lower, protected_exact_files_lower) for Eutectic state/cache."""
    dir_prefixes: list[str] = []
    exact_files: list[str] = []

    def _add_dir(p: Path) -> None:
        for v in _path_variants(p):
            low = v.lower()
            if low and low not in dir_prefixes:
                dir_prefixes.append(low)

    def _add_file(p: Path) -> None:
        for v in _path_variants(p):
            low = v.lower()
            if low and low not in exact_files:
                exact_files.append(low)

    _add_dir(worker_diff_baselines_dir())
    for env_var in _CACHE_DIR_ENV_VARS:
        custom = os.environ.get(env_var, "").strip()
        if custom:
            _add_dir(Path(custom).expanduser())
    plugin_data = os.environ.get("PLUGIN_DATA", "").strip()
    if plugin_data:
        _add_dir(Path(plugin_data).expanduser() / "worker_diff_baselines")
    try:
        home_cache = Path.home() / ".gemini" / "antigravity" / "cache" / "eutectic"
        _add_dir(home_cache)
    except (OSError, RuntimeError):
        pass
    for state_fn in (
        turn_edits_state_path,
        worker_roster_state_path,
        prose_audit_state_path,
        quota_cache_path,
    ):
        with contextlib.suppress(OSError, RuntimeError):
            _add_file(state_fn())
    return tuple(dir_prefixes), tuple(exact_files)


def _is_control_plane_state_path(raw_path: str, *, cwd: str = "") -> bool:
    """Return True when raw_path targets Eutectic cache, diff baselines, state files, or HMAC key."""
    candidates = _normalize_control_plane_candidate(raw_path, cwd=cwd)
    if not candidates:
        return False
    if _is_control_plane_hmac_key_path(raw_path, cwd=cwd, _candidates=candidates):
        return True
    dir_prefixes, exact_files = _collect_control_plane_state_paths()
    for cand in candidates:
        low = cand.lower()
        for dp in dir_prefixes:
            if _path_eq_or_under(low, dp):
                return True
        for ef in exact_files:
            if low == ef:
                return True
        if (
            low == "worker_diff_baselines"
            or low.startswith("worker_diff_baselines/")
            or "/worker_diff_baselines/" in low
            or low.endswith("/worker_diff_baselines")
        ):
            return True
        if (
            "/.gemini/antigravity/cache/eutectic/" in low
            or low.endswith("/.gemini/antigravity/cache/eutectic")
            or low == ".gemini/antigravity/cache/eutectic"
            or low.startswith(".gemini/antigravity/cache/eutectic/")
        ):
            return True
        if "/eutectic_worker_diff_baselines_" in low or low.startswith(
            "eutectic_worker_diff_baselines_"
        ):
            return True
    return False


def _is_non_worktree_gemini_state_path(normalized_target: str) -> bool:
    """Return True for Gemini/brain internal artifact/state paths, excluding worktrees, scratch, and Eutectic state."""
    canon = _canonicalize_path(normalized_target)
    if not canon:
        return False
    if not (
        "/brain/" in canon
        or ("/.gemini/" in canon and "/.gemini/antigravity/worktrees/" not in canon)
    ):
        return False
    if _is_brain_scratch_path(canon):
        return False
    return not _is_control_plane_state_path(canon)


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
        conf.models.failover_builder_xhigh.lower(),
        conf.models.architect.lower(),
        conf.models.forensic.lower(),
        "gemini-4-neon-xhigh",
        "gemini 4 neon (xhigh)",
        "gemini-helium-xhigh",
        "gemini helium (xhigh)",
        "gemini-4-carbon-high",
        "gemini 4 carbon (high)",
        "claude-opus-5-5-high",
    }
    if conf.models.failover_builder_xhigh.lower() == "gemini-4-hydrogen-xhigh":
        exempt_models.add("gemini 4 hydrogen (xhigh)")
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


def _extract_worker_name_from_header(head_text: str) -> str:
    """Best-effort extraction of this worker's roster name from its initial transcript header."""
    for msg_text in _extract_worker_header_messages(head_text):
        for raw_line in strip_code_spans(msg_text).splitlines():
            unwrapped = _unwrap_envelope_line(raw_line).strip()
            if not unwrapped:
                continue
            m_swarm = re.search(
                r"\byou\s+are\s+([a-z0-9][a-z0-9_-]{0,23})\s*,\s+one\s+agent\s+in\s+a\s+swarm\b",
                unwrapped,
                re.IGNORECASE,
            )
            if m_swarm:
                return m_swarm.group(1).strip().lower()
            m_mention = _SWARM_MENTION_RE.search(unwrapped)
            if m_mention:
                cand = m_mention.group(1).strip().lower()
                if cand not in ("all", "coordinator"):
                    return cand
    return ""


def _extract_coordinator_board_grant_sources(
    result_text: str,
    override_flags: frozenset[str],
    seen_coord_seqs: set[int],
    *,
    worker_name: str = "",
    fallback_prefix: str = "board",
) -> list[str]:
    """Return deduplicated grant source keys for new coordinator read_board messages carrying override_flags."""
    if not result_text:
        return []
    coord_msgs: list[tuple[int, int, int | None, int, int, str]] = []
    for obj_idx, res_obj in enumerate(_extract_json_objects_from_text(result_text)):
        messages = res_obj.get("messages")
        if not isinstance(messages, list):
            continue
        for msg_idx, msg_obj in enumerate(messages):
            if not isinstance(msg_obj, dict):
                continue
            agent = str(msg_obj.get("agent") or "").strip().lower()
            if agent != "coordinator":
                continue
            m_seq = _parse_positive_seq(msg_obj.get("seq"))
            if m_seq is not None and m_seq in seen_coord_seqs:
                continue
            m_text = str(msg_obj.get("text") or "")
            if worker_name:
                mentions = {
                    m.group(1).strip().lower()
                    for m in _SWARM_MENTION_RE.finditer(strip_code_spans(m_text))
                }
                non_coord_mentions = mentions - {"coordinator"}
                if (
                    non_coord_mentions
                    and "all" not in non_coord_mentions
                    and worker_name not in non_coord_mentions
                    and not any(worker_name.startswith(f"{g}-") for g in non_coord_mentions)
                ):
                    continue
            coord_msgs.append((m_seq or 0, obj_idx * 10000 + msg_idx, m_seq, obj_idx, msg_idx, m_text))
    if not coord_msgs:
        return []
    coord_msgs.sort(key=lambda item: (item[0], item[1]))
    grant_sources: list[str] = []
    for _, _, m_seq, obj_idx, msg_idx, m_text in coord_msgs:
        if m_seq is not None:
            seen_coord_seqs.add(m_seq)
        if _extract_message_header_tags(m_text) & override_flags:
            src_key = f"board_seq:{m_seq}" if m_seq is not None else f"{fallback_prefix}:{obj_idx}:{msg_idx}"
            grant_sources.append(src_key)
    return grant_sources


def _extract_coordinator_board_override(
    result_text: str,
    override_flags: frozenset[str],
    seen_coord_seqs: set[int],
    *,
    worker_name: str = "",
) -> bool | None:
    """Return True/False when read_board payload delivers new coordinator directives, else None."""
    if not result_text:
        return None
    coord_msgs: list[tuple[int, int, int | None, str]] = []
    for obj_idx, res_obj in enumerate(_extract_json_objects_from_text(result_text)):
        messages = res_obj.get("messages")
        if not isinstance(messages, list):
            continue
        for msg_idx, msg_obj in enumerate(messages):
            if not isinstance(msg_obj, dict):
                continue
            agent = str(msg_obj.get("agent") or "").strip().lower()
            if agent != "coordinator":
                continue
            m_seq = _parse_positive_seq(msg_obj.get("seq"))
            if m_seq is not None and m_seq in seen_coord_seqs:
                continue
            m_text = str(msg_obj.get("text") or "")
            if worker_name:
                mentions = {
                    m.group(1).strip().lower()
                    for m in _SWARM_MENTION_RE.finditer(strip_code_spans(m_text))
                }
                non_coord_mentions = mentions - {"coordinator"}
                if (
                    non_coord_mentions
                    and "all" not in non_coord_mentions
                    and worker_name not in non_coord_mentions
                    and not any(worker_name.startswith(f"{g}-") for g in non_coord_mentions)
                ):
                    continue
            coord_msgs.append((m_seq or 0, obj_idx * 10000 + msg_idx, m_seq, m_text))
    if not coord_msgs:
        return None
    coord_msgs.sort(key=lambda item: (item[0], item[1]))
    decision: bool | None = None
    for _, _, m_seq, m_text in coord_msgs:
        if m_seq is not None:
            seen_coord_seqs.add(m_seq)
        if _extract_message_header_tags(m_text) & override_flags:
            decision = True
        elif decision is None:
            decision = False
    return decision


_MESSAGE_ENVELOPE_AGENT_RE = re.compile(
    r"^[ \t]*\[Message\](?:[ \t]+(?!content=)[a-z_][a-z0-9_-]*=[^\s\]]+)*?[ \t]+agent=([^\s\]]+)",
    re.IGNORECASE,
)
_MESSAGE_ENVELOPE_CONTENT_PREFIX_RE = re.compile(
    r"^[ \t]*\[Message\](?:[ \t]+(?!content=)[a-z_][a-z0-9_-]*=[^\s\]]+)*?[ \t]+content=",
    re.IGNORECASE,
)
_NON_DIRECTIVE_NOTICE_PREFIXES: tuple[str, ...] = (
    "[quota]",
    "[board]",
    "[swarm]",
    'task id "',
    "the coordinator switched you to the model",
)
_TURN0_ASSIGNMENT_MARKERS: tuple[str, ...] = (
    "you have just started. your assignment",
    "<swarm_worker>",
    "you are a worker",
)


def _extract_system_message_override(
    text: str,
    override_flags: frozenset[str],
    *,
    is_initial_turn: bool = False,
    worker_name: str = "",
    worker_conv_id: str = "",
) -> bool | None:
    """Return True/False on directive coordinator messages, or None to preserve existing override state."""
    if not text or not text.strip():
        return None

    norm_worker = worker_name.strip().lower()
    norm_conv = worker_conv_id.strip().lower()

    def _eval_json_agent_payload(body: str) -> tuple[bool, bool | None]:
        objs = _extract_json_objects_from_text(strip_code_spans(body))
        has_agent_payload = False
        decision: bool | None = None
        for res_obj in objs:
            if isinstance(res_obj.get("messages"), list):
                has_agent_payload = True
                board_dec = _extract_coordinator_board_override(
                    body,
                    override_flags,
                    set(),
                    worker_name=norm_worker,
                )
                if board_dec is True:
                    decision = True
                elif board_dec is False and decision is None:
                    decision = False
            elif "agent" in res_obj:
                has_agent_payload = True
                agent = str(res_obj.get("agent") or "").strip().lower()
                if agent != "coordinator":
                    continue
                m_text = str(res_obj.get("text") or res_obj.get("content") or "")
                if _extract_message_header_tags(m_text) & override_flags:
                    decision = True
                elif decision is None:
                    decision = False
        return has_agent_payload, decision

    def _eval_directive_body(body: str) -> bool | None:
        cleaned = _SYSTEM_WRAPPER_BOILERPLATE_RE.sub("", body).strip()
        if not cleaned:
            return None
        low_clean = cleaned.lstrip().lower()
        if low_clean.startswith(_NON_DIRECTIVE_NOTICE_PREFIXES):
            return None
        has_json_agent, json_dec = _eval_json_agent_payload(cleaned)
        if has_json_agent:
            return json_dec
        hdr_tags = _extract_message_header_tags(cleaned)
        if is_initial_turn:
            if hdr_tags & override_flags:
                return True
            if "@" in cleaned:
                return False
            return None
        return bool(hdr_tags & override_flags)

    fenced_spans = [(m.start(), m.end()) for m in _FENCED_CODE_BLOCK_RE.finditer(text)]

    def _in_fenced_span(pos: int) -> bool:
        return any(start <= pos < end for start, end in fenced_spans)

    envelope_starts = [
        m.start()
        for m in _MESSAGE_ENVELOPE_START_RE.finditer(text)
        if not _in_fenced_span(m.start())
    ]

    if not envelope_starts:
        return _eval_directive_body(text)

    decision: bool | None = None
    for idx, start in enumerate(envelope_starts):
        end = envelope_starts[idx + 1] if idx + 1 < len(envelope_starts) else len(text)
        segment = text[start:end]
        close_idx = segment.lower().find("</system_message>")
        if close_idx != -1:
            segment = segment[:close_idx]

        m_agent = _MESSAGE_ENVELOPE_AGENT_RE.match(segment)
        if m_agent is not None and m_agent.group(1).strip().lower() != "coordinator":
            continue

        m_sender = _MESSAGE_ENVELOPE_SENDER_RE.match(segment)
        sender = m_sender.group(1).strip().lower() if m_sender is not None else ""

        m_content = _MESSAGE_ENVELOPE_CONTENT_PREFIX_RE.match(segment)
        body = segment[m_content.end() :] if m_content is not None else segment
        body_clean = _SYSTEM_WRAPPER_BOILERPLATE_RE.sub("", body).strip()
        if not body_clean:
            continue
        body_low = body_clean.lstrip().lower()

        if body_low.startswith(_NON_DIRECTIVE_NOTICE_PREFIXES):
            continue

        if sender and (
            "/task-" in sender
            or (norm_conv and sender.startswith(f"{norm_conv}/"))
            or (norm_worker and sender == norm_worker)
            or (norm_conv and sender == norm_conv)
        ):
            continue

        if sender == "system":
            if is_initial_turn and any(marker in body_low for marker in _TURN0_ASSIGNMENT_MARKERS):
                seg_dec = _eval_directive_body(body_clean)
                if seg_dec is True:
                    decision = True
                elif seg_dec is False and decision is None:
                    decision = False
            continue

        seg_dec = _eval_directive_body(body_clean)
        if seg_dec is True:
            decision = True
        elif seg_dec is False and decision is None:
            decision = False

    return decision


def _record_cc_tool_use_names(msg: dict[str, Any], cc_tool_names: dict[str, str]) -> None:
    """Record Claude Code tool_use id -> tool_name mappings from an assistant message."""
    content = msg.get("content")
    if not isinstance(content, list):
        return
    for blk in content:
        if not isinstance(blk, dict):
            continue
        if str(blk.get("type") or "").strip().lower() != "tool_use":
            continue
        tid = str(blk.get("id") or "").strip()
        tname = str(blk.get("name") or "").strip()
        if tid and tname:
            cc_tool_names[tid] = tname


def _extract_cc_read_board_grant_sources(
    content: list[Any],
    cc_tool_names: dict[str, str],
    override_flags: frozenset[str],
    seen_coord_seqs: set[int],
    *,
    worker_name: str = "",
    fallback_prefix: str = "cc_board",
) -> list[str]:
    """Scan Claude Code tool_result blocks for deduplicated read_board coordinator grant sources."""
    grant_sources: list[str] = []
    for blk_idx, blk in enumerate(content):
        if not isinstance(blk, dict):
            continue
        if str(blk.get("type") or "").strip().lower() != "tool_result":
            continue
        if bool(blk.get("is_error")):
            continue
        tid = str(blk.get("tool_use_id") or "").strip()
        if not _is_read_board_tool(cc_tool_names.get(tid, "")):
            continue
        res_txt = _expand_truncated_tool_output(_flatten_content_text(blk.get("content")))
        grant_sources.extend(
            _extract_coordinator_board_grant_sources(
                res_txt,
                override_flags,
                seen_coord_seqs,
                worker_name=worker_name,
                fallback_prefix=f"{fallback_prefix}:{blk_idx}",
            )
        )
    return grant_sources


def _extract_cc_read_board_override(
    content: list[Any],
    cc_tool_names: dict[str, str],
    override_flags: frozenset[str],
    seen_coord_seqs: set[int],
    *,
    worker_name: str = "",
) -> bool | None:
    """Scan Claude Code tool_result blocks for read_board coordinator override directives."""
    decision: bool | None = None
    for blk in content:
        if not isinstance(blk, dict):
            continue
        if str(blk.get("type") or "").strip().lower() != "tool_result":
            continue
        if bool(blk.get("is_error")):
            continue
        tid = str(blk.get("tool_use_id") or "").strip()
        if not _is_read_board_tool(cc_tool_names.get(tid, "")):
            continue
        res_txt = _expand_truncated_tool_output(_flatten_content_text(blk.get("content")))
        board_override = _extract_coordinator_board_override(
            res_txt,
            override_flags,
            seen_coord_seqs,
            worker_name=worker_name,
        )
        if board_override is True:
            decision = True
        elif board_override is False and decision is None:
            decision = False
    return decision


def _safe_nonneg_int(val: Any) -> int:
    if isinstance(val, int) and not isinstance(val, bool) and val > 0:
        return int(val)
    return 0


def _extract_row_context_tokens(obj: dict[str, Any], msg: dict[str, Any]) -> int:
    """Return total prompt context tokens (cached + uncached input) for a planner/assistant row."""
    direct = (
        _safe_nonneg_int(obj.get("input_tokens"))
        + _safe_nonneg_int(obj.get("cache_read_tokens"))
        + _safe_nonneg_int(obj.get("cache_creation_tokens"))
    )
    if direct > 0:
        return direct
    raw_usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else obj.get("usage")
    if isinstance(raw_usage, dict):
        return (
            _safe_nonneg_int(raw_usage.get("input_tokens"))
            + _safe_nonneg_int(raw_usage.get("cache_read_input_tokens"))
            + _safe_nonneg_int(raw_usage.get("cache_creation_input_tokens"))
            + _safe_nonneg_int(raw_usage.get("cache_read_tokens"))
            + _safe_nonneg_int(raw_usage.get("prompt_tokens"))
        )
    return 0


def _evaluate_worker_horizon_limits(
    *,
    turn_count: int,
    role_max_turns: int,
    transcript_bytes: int,
    latest_context_tokens: int,
    turn1_context_tokens: int = 0,
    allow_long_active: bool,
    allow_long_grant_turns: int,
    allow_long_grant_bytes: int,
    allow_long_grant_context_tokens: int = 0,
    allow_long_grant_context_delta_tokens: int | None = None,
    allow_long_effective_turns: int | None = None,
    allow_long_effective_bytes: int | None = None,
    allow_long_effective_context_delta_tokens: int | None = None,
    cfg: RouterConfig,
) -> tuple[str, str] | None:
    """Evaluate soft, bounded-extension, and un-bypassable hard worker horizon ceilings."""
    th = cfg.thresholds
    max_bytes = th.max_worker_transcript_bytes
    soft_ctx_delta = int(getattr(th, "max_worker_context_delta_tokens", 180_000))
    raw_hard_ctx_delta = int(getattr(th, "hard_max_worker_context_delta_tokens", 300_000))
    raw_hard_ctx_total = int(getattr(th, "hard_max_worker_context_tokens", 400_000))

    hard_turns = max(role_max_turns, th.hard_max_worker_turns) if th.hard_max_worker_turns > 0 else 0
    hard_bytes = (
        max(max_bytes, th.hard_max_worker_transcript_bytes)
        if th.hard_max_worker_transcript_bytes > 0
        else 0
    )
    hard_ctx_delta = max(soft_ctx_delta, raw_hard_ctx_delta) if raw_hard_ctx_delta > 0 else 0
    if raw_hard_ctx_total > 0:
        hard_ctx_raw = (
            max(raw_hard_ctx_total, turn1_context_tokens + max(0, raw_hard_ctx_delta))
            if turn1_context_tokens > 0
            else raw_hard_ctx_total
        )
    else:
        hard_ctx_raw = 0

    context_delta_tokens = (
        max(0, latest_context_tokens - turn1_context_tokens)
        if (latest_context_tokens > 0 and turn1_context_tokens > 0)
        else 0
    )

    if hard_turns > 0 and turn_count >= hard_turns:
        return (
            "worker.hard_horizon_exceeded",
            f"worker reached hard ceiling of {turn_count} turns (hard cap: {hard_turns})",
        )
    if hard_bytes > 0 and transcript_bytes >= hard_bytes:
        return (
            "worker.hard_horizon_exceeded",
            f"worker transcript reached hard ceiling of {transcript_bytes // 1024} KB "
            f"(hard cap: {hard_bytes // 1024} KB; {turn_count} turns)",
        )
    if hard_ctx_delta > 0 and context_delta_tokens >= hard_ctx_delta:
        return (
            "worker.hard_horizon_exceeded",
            f"worker prompt-context growth reached hard ceiling of +{context_delta_tokens // 1000}K tokens "
            f"above turn-1 baseline ({turn1_context_tokens // 1000}K -> {latest_context_tokens // 1000}K tokens/turn; "
            f"hard delta cap: +{hard_ctx_delta // 1000}K; {turn_count} turns)",
        )
    if hard_ctx_raw > 0 and latest_context_tokens >= hard_ctx_raw:
        return (
            "worker.hard_horizon_exceeded",
            f"worker live prompt context reached hard ceiling of {latest_context_tokens // 1000}K tokens/turn "
            f"(hard raw cap: {hard_ctx_raw // 1000}K; {turn_count} turns)",
        )

    eff_turns = role_max_turns
    eff_bytes = max_bytes
    eff_ctx_delta = soft_ctx_delta
    if allow_long_active:
        inc_turns = max(0, th.allow_long_worker_turn_increment)
        inc_bytes = max(0, th.allow_long_worker_byte_increment)
        inc_ctx = max(0, th.allow_long_worker_context_token_increment)
        grant_ctx_delta = (
            allow_long_grant_context_delta_tokens
            if allow_long_grant_context_delta_tokens is not None
            else allow_long_grant_context_tokens
        )
        if role_max_turns > 0 and inc_turns > 0:
            eff_turns = (
                max(role_max_turns, allow_long_effective_turns)
                if allow_long_effective_turns is not None
                else max(role_max_turns, allow_long_grant_turns) + inc_turns
            )
            if hard_turns > 0:
                eff_turns = min(hard_turns, eff_turns)
        if max_bytes > 0 and inc_bytes > 0:
            eff_bytes = (
                max(max_bytes, allow_long_effective_bytes)
                if allow_long_effective_bytes is not None
                else max(max_bytes, allow_long_grant_bytes) + inc_bytes
            )
            if hard_bytes > 0:
                eff_bytes = min(hard_bytes, eff_bytes)
        if soft_ctx_delta > 0 and inc_ctx > 0:
            eff_ctx_delta = (
                max(soft_ctx_delta, allow_long_effective_context_delta_tokens)
                if allow_long_effective_context_delta_tokens is not None
                else max(soft_ctx_delta, grant_ctx_delta) + inc_ctx
            )
            if hard_ctx_delta > 0:
                eff_ctx_delta = min(hard_ctx_delta, eff_ctx_delta)

    ext_note = " (bounded [allow-long-worker] extension exhausted)" if allow_long_active else ""
    if eff_turns > 0 and turn_count >= eff_turns:
        return (
            "worker.context_horizon_exceeded",
            f"worker reached {turn_count} turns (cap: {eff_turns}){ext_note}",
        )
    if eff_bytes > 0 and transcript_bytes >= eff_bytes:
        return (
            "worker.context_horizon_exceeded",
            f"worker transcript reached {transcript_bytes // 1024} KB "
            f"(cap: {eff_bytes // 1024} KB; {turn_count} turns){ext_note}",
        )
    if eff_ctx_delta > 0 and context_delta_tokens >= eff_ctx_delta:
        return (
            "worker.context_horizon_exceeded",
            f"worker prompt-context growth reached +{context_delta_tokens // 1000}K tokens "
            f"above turn-1 baseline ({turn1_context_tokens // 1000}K -> {latest_context_tokens // 1000}K tokens/turn; "
            f"cap: +{eff_ctx_delta // 1000}K; {turn_count} turns){ext_note}",
        )
    return None


def check_worker_context_horizon(
    args: dict[str, Any],
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
    *,
    tool_name: str = "",
    cwd: str = "",
) -> dict[str, Any] | None:
    """Deny further edits, reads, or non-handoff shell commands once a worker reaches its role turn cap."""
    conf = cfg or RouterConfig.default()
    if conf.thresholds.max_worker_turns <= 0 or not transcript_path:
        return None

    turn_flags = extract_turn_flags(last_input)
    if turn_flags & BYPASS_TURN_FLAGS:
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

    if not is_swarm_or_kernel_transcript(transcript_path, cwd=cwd):
        return None

    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    target = full_p if full_p.is_file() else p
    if not target.is_file():
        return None

    _, fork_byte_offset, fork_line = _find_forked_worker_assignment_boundary(
        target,
        allow_worker_to_worker=True,
        max_scan_bytes=None,
    )
    head_text = (
        fork_line[:_WORKER_HEADER_SCAN_BYTES]
        if fork_line
        else _read_worker_header_text(transcript_path)
    )
    role_max_turns = _infer_worker_role_max_turns(head_text, conf)
    if role_max_turns <= 0:
        return None
    header_tags, _ = _extract_header_role_tags(head_text)
    worker_name = _extract_worker_name_from_header(head_text)
    worker_conv_id = _transcript_conv_id(transcript_path)

    th = conf.thresholds
    inc_turns = max(0, th.allow_long_worker_turn_increment)
    inc_bytes = max(0, th.allow_long_worker_byte_increment)
    inc_ctx = max(0, th.allow_long_worker_context_token_increment)
    soft_ctx_delta = int(getattr(th, "max_worker_context_delta_tokens", 180_000))
    raw_hard_ctx_delta = int(getattr(th, "hard_max_worker_context_delta_tokens", 300_000))
    hard_turns = max(role_max_turns, th.hard_max_worker_turns) if th.hard_max_worker_turns > 0 else 0
    hard_bytes = (
        max(th.max_worker_transcript_bytes, th.hard_max_worker_transcript_bytes)
        if th.hard_max_worker_transcript_bytes > 0
        else 0
    )
    hard_ctx_delta = max(soft_ctx_delta, raw_hard_ctx_delta) if raw_hard_ctx_delta > 0 else 0

    turn_count = 0
    turn1_context_tokens = 0
    latest_context_tokens = 0
    latest_allow_long = False
    allow_long_grant_turns = 0
    allow_long_grant_bytes = 0
    allow_long_grant_context_delta = 0
    allow_long_eff_turns = role_max_turns
    allow_long_eff_bytes = th.max_worker_transcript_bytes
    allow_long_eff_ctx_delta = soft_ctx_delta
    applied_grant_sources: set[str] = set()
    seen_grant_texts: set[str] = set()
    bytes_scanned = 0
    pending_ag_calls: list[str] = []
    pending_ag_idx = 0
    pending_gem_calls: deque[tuple[str, str]] = deque()
    cc_tool_names: dict[str, str] = {}
    seen_coord_seqs: set[int] = set()

    def _record_assignment_seqs(raw_txt: str) -> None:
        if not raw_txt:
            return
        for m_asg in _SWARM_ASSIGNMENT_SEQ_RE.finditer(strip_code_spans(raw_txt)):
            aseq = _parse_positive_seq(m_asg.group(1))
            if aseq is not None:
                seen_coord_seqs.add(aseq)
                applied_grant_sources.add(f"board_seq:{aseq}")

    def _grant_allow_long(source_key: str, *, grant_text: str = "") -> None:
        nonlocal latest_allow_long, allow_long_grant_turns
        nonlocal allow_long_grant_bytes, allow_long_grant_context_delta
        nonlocal allow_long_eff_turns, allow_long_eff_bytes, allow_long_eff_ctx_delta
        if source_key in applied_grant_sources:
            return
        applied_grant_sources.add(source_key)
        stripped_text = grant_text.strip()
        if stripped_text:
            seen_grant_texts.add(stripped_text)
        latest_allow_long = True
        cur_ctx_delta = (
            max(0, latest_context_tokens - turn1_context_tokens)
            if (latest_context_tokens > 0 and turn1_context_tokens > 0)
            else 0
        )
        allow_long_grant_turns = turn_count
        allow_long_grant_bytes = bytes_scanned
        allow_long_grant_context_delta = cur_ctx_delta
        if role_max_turns > 0 and inc_turns > 0:
            allow_long_eff_turns = max(allow_long_eff_turns, turn_count) + inc_turns
            if hard_turns > 0:
                allow_long_eff_turns = min(hard_turns, allow_long_eff_turns)
        if th.max_worker_transcript_bytes > 0 and inc_bytes > 0:
            allow_long_eff_bytes = max(allow_long_eff_bytes, bytes_scanned) + inc_bytes
            if hard_bytes > 0:
                allow_long_eff_bytes = min(hard_bytes, allow_long_eff_bytes)
        if soft_ctx_delta > 0 and inc_ctx > 0:
            allow_long_eff_ctx_delta = max(allow_long_eff_ctx_delta, cur_ctx_delta) + inc_ctx
            if hard_ctx_delta > 0:
                allow_long_eff_ctx_delta = min(hard_ctx_delta, allow_long_eff_ctx_delta)

    def _msg_grant_source(row_obj: dict[str, Any], row_idx: int, raw_txt: str, *, is_initial: bool) -> str:
        if is_initial:
            _record_assignment_seqs(raw_txt)
            return "initial_header"
        m_asg = _SWARM_ASSIGNMENT_SEQ_RE.search(strip_code_spans(raw_txt))
        if m_asg is not None:
            aseq = _parse_positive_seq(m_asg.group(1))
            if aseq is not None:
                seen_coord_seqs.add(aseq)
                return f"board_seq:{aseq}"
        step_val = row_obj.get("step_index")
        if isinstance(step_val, int) and not isinstance(step_val, bool):
            return f"step:{step_val}"
        return f"row:{row_idx}"

    if header_tags & LONG_WORKER_OVERRIDE_FLAGS:
        _grant_allow_long("initial_header", grant_text=head_text)
        _record_assignment_seqs(head_text)

    try:
        with target.open("rb") as fh:
            if fork_byte_offset > 0:
                fh.seek(fork_byte_offset)
            for row_idx, raw_line in enumerate(fh):
                bytes_scanned += len(raw_line)
                line = raw_line.decode("utf-8", errors="ignore")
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
                    row_ctx = _extract_row_context_tokens(obj, msg)
                    if row_ctx > 0:
                        if turn1_context_tokens == 0:
                            turn1_context_tokens = row_ctx
                        latest_context_tokens = row_ctx
                    if row_type_upper == "PLANNER_RESPONSE":
                        pending_ag_calls = [tn for tn, _ in _extract_row_tool_calls(obj)]
                        pending_ag_idx = 0
                    else:
                        _record_cc_tool_use_names(msg, cc_tool_names)
                    continue

                if row_type_upper == "TOOL_CALL":
                    turn_count += 1
                    for tid, tn, _ in _extract_gemini_tool_calls(obj):
                        pending_gem_calls.append((tid, tn))
                    continue

                if row_type_upper == "CHECKPOINT":
                    pending_ag_calls = []
                    pending_ag_idx = 0
                    pending_gem_calls.clear()
                    turn1_context_tokens = 0
                    latest_context_tokens = 0
                    continue

                if row_type_upper == "GENERIC":
                    paired_tool = (
                        pending_ag_calls[pending_ag_idx]
                        if pending_ag_idx < len(pending_ag_calls)
                        else ""
                    )
                    pending_ag_idx += 1
                    if (
                        _is_read_board_tool(paired_tool)
                        and str(obj.get("status") or "").strip().upper() != "ERROR"
                    ):
                        res_txt = _expand_truncated_tool_output(
                            _flatten_content_text(obj.get("content"))
                        )
                        for src_key in _extract_coordinator_board_grant_sources(
                            res_txt,
                            LONG_WORKER_OVERRIDE_FLAGS,
                            seen_coord_seqs,
                            worker_name=worker_name,
                            fallback_prefix=f"board_row:{row_idx}",
                        ):
                            _grant_allow_long(src_key)
                    continue

                if row_type_upper in ("TOOL_RESULT", "TOOL_OUTPUT"):
                    step_tid = str(
                        obj.get("tool_call_id") or obj.get("tool_use_id") or obj.get("call_id") or ""
                    ).strip()
                    matched_tn = ""
                    if step_tid:
                        for idx_p, (pt_id, pt_name) in enumerate(pending_gem_calls):
                            if pt_id == step_tid:
                                del pending_gem_calls[idx_p]
                                matched_tn = pt_name
                                break
                    if not matched_tn and pending_gem_calls and not step_tid:
                        _, matched_tn = pending_gem_calls.popleft()
                    if (
                        _is_read_board_tool(matched_tn)
                        and not bool(obj.get("is_error"))
                        and str(obj.get("status") or "").strip().upper() != "ERROR"
                    ):
                        raw_out = (
                            obj.get("content")
                            if "content" in obj
                            else (obj.get("output") if "output" in obj else obj.get("result"))
                        )
                        res_txt = _expand_truncated_tool_output(_flatten_content_text(raw_out))
                        for src_key in _extract_coordinator_board_grant_sources(
                            res_txt,
                            LONG_WORKER_OVERRIDE_FLAGS,
                            seen_coord_seqs,
                            worker_name=worker_name,
                            fallback_prefix=f"gem_board_row:{row_idx}",
                        ):
                            _grant_allow_long(src_key)
                    continue

                if role == "user" or row_type == "user":
                    pending_ag_calls = []
                    pending_ag_idx = 0
                    content = msg.get("content")
                    if isinstance(content, str):
                        user_override = _extract_system_message_override(
                            content,
                            LONG_WORKER_OVERRIDE_FLAGS,
                            is_initial_turn=(turn_count == 0),
                            worker_name=worker_name,
                            worker_conv_id=worker_conv_id,
                        )
                        if user_override is True:
                            _grant_allow_long(
                                _msg_grant_source(obj, row_idx, content, is_initial=(turn_count == 0)),
                                grant_text=content,
                            )
                    elif isinstance(content, list):
                        has_tool_result = any(
                            isinstance(blk, dict)
                            and str(blk.get("type") or "").strip().lower() == "tool_result"
                            for blk in content
                        )
                        if has_tool_result:
                            for src_key in _extract_cc_read_board_grant_sources(
                                content,
                                cc_tool_names,
                                LONG_WORKER_OVERRIDE_FLAGS,
                                seen_coord_seqs,
                                worker_name=worker_name,
                                fallback_prefix=f"cc_board_row:{row_idx}",
                            ):
                                _grant_allow_long(src_key)
                        else:
                            txt_parts = [
                                str(blk.get("text") or "")
                                for blk in content
                                if isinstance(blk, dict)
                                and str(blk.get("type") or "").strip().lower() == "text"
                            ]
                            joined = "\n".join(txt_parts)
                            if joined:
                                user_override = _extract_system_message_override(
                                    joined,
                                    LONG_WORKER_OVERRIDE_FLAGS,
                                    is_initial_turn=(turn_count == 0),
                                    worker_name=worker_name,
                                    worker_conv_id=worker_conv_id,
                                )
                                if user_override is True:
                                    _grant_allow_long(
                                        _msg_grant_source(obj, row_idx, joined, is_initial=(turn_count == 0)),
                                        grant_text=joined,
                                    )
                    continue

                if row_type_upper in ("USER_INPUT", "SYSTEM_MESSAGE"):
                    pending_ag_calls = []
                    pending_ag_idx = 0
                    txt = _flatten_content_text(obj.get("content"))
                    if not txt:
                        continue
                    sys_override = _extract_system_message_override(
                        txt,
                        LONG_WORKER_OVERRIDE_FLAGS,
                        is_initial_turn=(turn_count == 0),
                        worker_name=worker_name,
                        worker_conv_id=worker_conv_id,
                    )
                    if sys_override is True:
                        _grant_allow_long(
                            _msg_grant_source(obj, row_idx, txt, is_initial=(turn_count == 0)),
                            grant_text=txt,
                        )
    except OSError:
        return None

    if fork_byte_offset == 0 and (turn_flags & LONG_WORKER_OVERRIDE_FLAGS):
        li_norm = last_input.strip()
        already_seen = (
            not li_norm
            or li_norm in seen_grant_texts
            or (bool(head_text) and li_norm in head_text)
            or any(li_norm in gt for gt in seen_grant_texts)
        )
        if not latest_allow_long or not already_seen:
            _grant_allow_long("last_input", grant_text=li_norm)

    transcript_bytes = 0
    try:
        total_bytes = int(target.stat().st_size)
        transcript_bytes = max(0, total_bytes - fork_byte_offset)
    except OSError:
        transcript_bytes = 0

    horizon_hit = _evaluate_worker_horizon_limits(
        turn_count=turn_count,
        role_max_turns=role_max_turns,
        transcript_bytes=transcript_bytes,
        latest_context_tokens=latest_context_tokens,
        turn1_context_tokens=turn1_context_tokens,
        allow_long_active=latest_allow_long,
        allow_long_grant_turns=allow_long_grant_turns,
        allow_long_grant_bytes=allow_long_grant_bytes,
        allow_long_grant_context_delta_tokens=allow_long_grant_context_delta,
        allow_long_effective_turns=allow_long_eff_turns if latest_allow_long else None,
        allow_long_effective_bytes=allow_long_eff_bytes if latest_allow_long else None,
        allow_long_effective_context_delta_tokens=allow_long_eff_ctx_delta if latest_allow_long else None,
        cfg=conf,
    )
    if horizon_hit is not None:
        rule_id, limit_desc = horizon_hit
        has_git_repo = True if not cwd else (_find_git_root_for_path(cwd) is not None)
        if is_shell_tool:
            action_note = (
                "Stop non-handoff shell commands (only clean git status/diff/log/add/commit "
                "handoff commands are allowed)"
                if has_git_repo
                else "Stop non-handoff shell commands"
            )
        elif is_read_tool:
            action_note = "Stop reading"
        else:
            action_note = "Stop editing"
        commit_note = "commit any verified branch changes if needed, " if has_git_repo else ""
        if rule_id == "worker.hard_horizon_exceeded":
            override_note = (
                "Hard ceiling reached; [allow-long-worker] cannot extend this worker further. "
                "Have @coordinator spawn a fresh clean-slate worker."
            )
        else:
            override_note = (
                "call swarm_wait for a fresh clean-slate wave "
                "(or have @coordinator pass [allow-long-worker] in the worker brief/mention for a bounded extension)."
            )
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [{rule_id}]: {limit_desc}. {action_note}, "
                f"{commit_note}send a concise <= 1,500-char structured summary "
                "via post_message explicitly addressing @coordinator (verified files, remaining "
                f"spec items, exact target file:line slice), and {override_note}"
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
                "so a Builder worker can apply edits (coordinator brief header [allow-worker-edit] if edit access is intended)."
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
                    "usage to read-only inspection (coordinator brief header [allow-worker-edit] if mutation is intended)."
                ),
            }
    return None


def _command_targets_locked_test_path(cmd: str) -> str:
    """Return the first locked test/benchmark path referenced by a shell command, or empty string."""
    if not cmd:
        return ""
    for seg in _split_shell_command_segments(cmd):
        for tok in seg:
            cleaned = tok.strip().strip("'\"")
            if not cleaned:
                continue
            if _is_locked_test_path(cleaned):
                return cleaned
            if "=" in cleaned:
                rhs = cleaned.split("=", 1)[1].strip("'\"")
                if rhs and _is_locked_test_path(rhs):
                    return rhs
            for m_lit in _INLINE_PATH_LITERAL_RE.finditer(tok):
                cand = m_lit.group(1).strip()
                if cand and _is_locked_test_path(cand):
                    return cand
    # Also scan redirection targets and quoted literals directly in the raw shell string.
    for m_redir in re.finditer(r">{1,2}\s*['\"]?([^\s;&|<>'\"]+)", cmd):
        cand = m_redir.group(1).strip()
        if cand and _is_locked_test_path(cand):
            return cand
    for m_lit in _INLINE_PATH_LITERAL_RE.finditer(cmd):
        cand = m_lit.group(1).strip()
        if cand and _is_locked_test_path(cand):
            return cand
    return ""


def _extract_target_paths_from_args(args: dict[str, Any]) -> list[str]:
    """Extract all target file/directory path strings from edit or read tool arguments."""
    paths: list[str] = []
    for key in (
        "Path",
        "TargetFile",
        "SearchPath",
        "DirectoryPath",
        "file_path",
        "notebook_path",
        "dir_path",
        "directory",
        "path",
        "pattern",
    ):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    raw_many = args.get("paths")
    if isinstance(raw_many, list):
        for item in raw_many:
            if isinstance(item, str) and item.strip():
                paths.append(item.strip())
    return paths


def _iter_shell_command_path_candidates(cmd: str) -> list[str]:
    """Collect candidate path tokens, redirection targets, assignments, and literals from a shell command."""
    if not cmd:
        return []
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(cand: str) -> None:
        cleaned = cand.strip().strip("'\"")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            candidates.append(cleaned)

    for seg in _split_shell_command_segments(cmd):
        for tok in seg:
            cleaned = tok.strip().strip("'\"")
            if cleaned:
                _add(cleaned)
                if "=" in cleaned:
                    rhs = cleaned.split("=", 1)[1].strip("'\"")
                    if rhs:
                        _add(rhs)
            for m_lit in _INLINE_PATH_LITERAL_RE.finditer(tok):
                _add(m_lit.group(1))
    for m_redir in _SHELL_REDIR_TARGET_RE.finditer(cmd):
        _add(m_redir.group(1))
    for m_lit in _INLINE_PATH_LITERAL_RE.finditer(cmd):
        _add(m_lit.group(1))
    for raw_tok in re.split(r"[\s;&|<>()`]+", cmd):
        cleaned = raw_tok.strip("'\"")
        if cleaned and ("/" in cleaned or "~" in cleaned or "$" in cleaned):
            _add(cleaned)
    return candidates


def _command_targets_control_plane_hmac_key(cmd: str, *, cwd: str = "") -> str:
    """Return the first HMAC key path or env reference targeted by a shell command, or empty string."""
    if not cmd:
        return ""
    if _SHELL_HMAC_ENV_REF_RE.search(cmd):
        return "EUTECTIC_STATE_HMAC_KEY_PATH"
    for cand in _iter_shell_command_path_candidates(cmd):
        if _is_control_plane_hmac_key_path(cand, cwd=cwd):
            return cand
    cmd_low = cmd.replace("\\", "/").lower()
    key_paths, dir_paths = _collect_hmac_key_protected_paths()
    for kp in key_paths:
        if kp in cmd_low:
            return kp
    for dp in dir_paths:
        if dp in cmd_low:
            return dp
    if "state_hmac.key" in cmd_low or "/.config/eutectic" in cmd_low:
        return "state_hmac.key"
    return ""


def _command_targets_control_plane_state_path(cmd: str, *, cwd: str = "") -> str:
    """Return the first Eutectic control-plane state/cache path targeted by a shell command, or empty string."""
    if not cmd:
        return ""
    hmac_hit = _command_targets_control_plane_hmac_key(cmd, cwd=cwd)
    if hmac_hit:
        return hmac_hit
    if _SHELL_CACHE_ENV_REF_RE.search(cmd):
        return "EUTECTIC_CACHE_DIR"
    for cand in _iter_shell_command_path_candidates(cmd):
        if _is_control_plane_state_path(cand, cwd=cwd):
            return cand
    cmd_low = cmd.replace("\\", "/").lower()
    dir_prefixes, exact_files = _collect_control_plane_state_paths()
    for dp in dir_prefixes:
        if dp in cmd_low:
            return dp
    for ef in exact_files:
        if ef in cmd_low:
            return ef
    if "worker_diff_baselines" in cmd_low or "/.gemini/antigravity/cache/eutectic" in cmd_low:
        return "worker_diff_baselines"
    return ""


def check_worker_control_plane_state_tamper(
    args: dict[str, Any],
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
    *,
    tool_name: str = "",
    cwd: str = "",
) -> dict[str, Any] | None:
    """Deny worker edits, mutating shell ops on Eutectic state/cache, and any access to the HMAC key."""
    del cfg
    if extract_turn_flags(last_input) & BYPASS_TURN_FLAGS:
        return None
    if not is_swarm_or_kernel_transcript(transcript_path, cwd=cwd):
        return None

    is_shell_tool = tool_name in _ALL_SHELL_TOOLS or (bool(tool_name) and _is_command_tool(tool_name))
    is_read_tool = tool_name in _ALL_READ_TOOLS
    is_edit_tool = tool_name in _ALL_EDIT_TOOLS
    if not tool_name:
        if _extract_cmd_from_args(args) and not _extract_target_paths_from_args(args):
            is_shell_tool = True
        else:
            is_edit_tool = True

    if is_shell_tool:
        cmd = _extract_cmd_from_args(args)
        if not cmd:
            return None
        hmac_hit = _command_targets_control_plane_hmac_key(cmd, cwd=cwd)
        if hmac_hit:
            return {
                "decision": "deny",
                "reason": (
                    f"Eutectic [worker.control_plane_state_tamper_denied]: worker shell command "
                    f"cannot read, write, or inspect control-plane HMAC key path '{hmac_hit}'."
                ),
            }
        if _is_mutating_shell_command(cmd):
            state_hit = _command_targets_control_plane_state_path(cmd, cwd=cwd)
            if state_hit:
                return {
                    "decision": "deny",
                    "reason": (
                        f"Eutectic [worker.control_plane_state_tamper_denied]: worker shell command "
                        f"cannot modify, overwrite, move, or delete control-plane state path '{state_hit}'."
                    ),
                }
        return None

    target_paths = _extract_target_paths_from_args(args)
    if is_read_tool:
        for tp in target_paths:
            if _is_control_plane_hmac_key_path(tp, cwd=cwd):
                return {
                    "decision": "deny",
                    "reason": (
                        f"Eutectic [worker.control_plane_state_tamper_denied]: worker cannot read "
                        f"or search control-plane HMAC key path '{tp}'."
                    ),
                }
        return None

    if is_edit_tool:
        for tp in target_paths:
            if _is_control_plane_hmac_key_path(tp, cwd=cwd):
                return {
                    "decision": "deny",
                    "reason": (
                        f"Eutectic [worker.control_plane_state_tamper_denied]: worker cannot modify "
                        f"control-plane HMAC key path '{tp}'."
                    ),
                }
            if _is_control_plane_state_path(tp, cwd=cwd):
                return {
                    "decision": "deny",
                    "reason": (
                        f"Eutectic [worker.control_plane_state_tamper_denied]: worker cannot write "
                        f"or edit control-plane state path '{tp}'."
                    ),
                }
    return None


def check_worker_test_lock(
    args: dict[str, Any],
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
    *,
    tool_name: str = "",
) -> dict[str, Any] | None:
    """Deny file edits or mutating shell writes to locked tests/benchmarks under [locked-tests]/[ratchet]."""
    del cfg
    turn_flags = extract_turn_flags(last_input)
    if turn_flags & (BYPASS_TURN_FLAGS | TEST_EDIT_OVERRIDE_FLAGS):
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

    is_shell_tool = tool_name in _ALL_SHELL_TOOLS or (bool(tool_name) and _is_command_tool(tool_name))
    if is_shell_tool:
        cmd = _extract_cmd_from_args(args)
        if not cmd or not _is_mutating_shell_command(cmd):
            return None
        locked_hit = _command_targets_locked_test_path(cmd)
        if locked_hit:
            return {
                "decision": "deny",
                "reason": (
                    f"Eutectic [worker.test_lock_denied]: mutating shell command targets locked "
                    f"evaluation/test path '{locked_hit}' under [locked-tests]/[ratchet] mode. "
                    "Fix the implementation under src/ rather than altering test or benchmark files "
                    "via shell commands (coordinator brief header [allow-test-edit] if test changes are intended)."
                ),
            }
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

    if _is_locked_test_path(normalized_target):
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [worker.test_lock_denied]: locked evaluation/test path "
                f"'{target_path}' cannot be modified under [locked-tests]/[ratchet] mode. "
                "Fix the implementation under src/ rather than altering test or benchmark files "
                "(coordinator brief header [allow-test-edit] if test changes are intended)."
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
        try:
            with _open_transcript_rb(cand) as opened:
                if opened is None:
                    continue
                size, fh = opened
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
                if _is_mutating_shell_command(cmd) and (
                    (target_basename and target_basename in cmd)
                    or any(
                        tok in cmd.lower()
                        for tok in ("git checkout", "git reset", "git restore", "git apply", "git stash")
                    )
                ):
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
                f"Request a narrow <= {th.max_narrow_read_lines}-line slice (StartLine/EndLine), "
                "run a targeted grep search, reuse the earlier read, or adjust "
                "thresholds.duplicate_read_window_turns in eutectic.json (do not ask the user for [allow-reread])."
            ),
        }
    return None


def _normalize_shell_cmd(cmd: str) -> str:
    """Normalize whitespace in a shell command string for duplicate-invocation comparison."""
    return " ".join(cmd.strip().split())


def _extract_cmd_path_candidates(cmd: str) -> list[str]:
    """Collect candidate file-path tokens from a shell command (POSIX and Windows paths)."""
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(raw_tok: str) -> None:
        cand = raw_tok.strip().strip("'\"")
        if not cand or cand.startswith("-") or len(cand) > 260 or cand in (".", ".."):
            return
        if cand not in seen:
            seen.add(cand)
            candidates.append(cand)

    for seg in _split_shell_command_segments(cmd):
        for tok in seg[1:]:
            if tok:
                _add(tok)

    if "\\" in cmd:
        try:
            lex = shlex.shlex(cmd, posix=False, punctuation_chars=True)
            lex.whitespace_split = True
            raw_tokens = list(lex)
        except ValueError:
            raw_tokens = re.split(r"[\s;&|<>()]+", cmd)
        at_cmd_head = True
        for raw_tok in raw_tokens:
            if not raw_tok:
                continue
            if raw_tok in (";", "&", "&&", "|", "||", "(", ")"):
                at_cmd_head = True
                continue
            if at_cmd_head:
                at_cmd_head = False
                continue
            if "\\" in raw_tok:
                _add(raw_tok)
    return candidates


def _extract_existing_cmd_paths(cmd: str) -> list[Path]:
    """Collect existing file paths directly referenced by tokens in a shell command."""
    found: list[Path] = []
    seen: set[str] = set()
    for cand in _extract_cmd_path_candidates(cmd):
        try:
            p = Path(cand).expanduser()
            if p.is_file():
                key = str(p.resolve())
                if key not in seen:
                    seen.add(key)
                    found.append(p)
        except OSError:
            continue
    return found


def check_unchanged_duplicate_shell(
    args: dict[str, Any],
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
) -> dict[str, Any] | None:
    """Deny repeated identical read-only shell commands within the turn window when state is unchanged."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    if th.duplicate_read_window_turns <= 0 or not transcript_path:
        return None
    if extract_turn_flags(last_input) & (BYPASS_TURN_FLAGS | REREAD_OVERRIDE_FLAGS):
        return None

    cmd = _extract_cmd_from_args(args)
    cmd_norm = _normalize_shell_cmd(cmd)
    if not cmd_norm or _is_mutating_shell_command(cmd):
        return None

    tp = Path(transcript_path).expanduser()
    full_tp = tp.with_name("transcript_full.jsonl")
    scan_candidates: list[Path] = [full_tp, tp] if full_tp != tp else [tp]

    lines: list[str] = []
    for cand in scan_candidates:
        try:
            with _open_transcript_rb(cand) as opened:
                if opened is None:
                    continue
                size, fh = opened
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
    prior_shells: list[tuple[int, float | None, str]] = []
    for row_idx, obj in enumerate(parsed_rows):
        row_type = str(obj.get("type") or "").strip()
        row_type_up = row_type.upper()
        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()

        if row_type_up == "PLANNER_RESPONSE" or role == "assistant" or row_type == "assistant":
            planner_turn += 1

        if row_type_up in ("USER_INPUT", "SYSTEM_MESSAGE"):
            prior_shells.clear()
            continue

        if _is_inflight_antigravity_planner_row(parsed_rows, row_idx, has_generic_rows):
            continue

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
            if is_swarm_wait_tool(tname) or tname in _ALL_EDIT_TOOLS:
                prior_shells.clear()
            elif tname in _ALL_SHELL_TOOLS or _is_command_tool(tname):
                p_cmd = _extract_cmd_from_args(call_args)
                if _is_mutating_shell_command(p_cmd):
                    prior_shells.clear()
                else:
                    p_norm = _normalize_shell_cmd(p_cmd)
                    if p_norm:
                        prior_shells.append((planner_turn, row_ts, p_norm))

    touched_paths = _extract_existing_cmd_paths(cmd)
    for p_turn, p_ts, p_norm in reversed(prior_shells):
        if (planner_turn - p_turn) > th.duplicate_read_window_turns:
            continue
        if p_norm != cmd_norm:
            continue
        if p_ts is not None and touched_paths:
            mtime_changed = False
            for path_obj in touched_paths:
                try:
                    if path_obj.stat().st_mtime > p_ts:
                        mtime_changed = True
                        break
                except OSError:
                    continue
            if mtime_changed:
                continue
        preview = cmd_norm if len(cmd_norm) <= 80 else f"{cmd_norm[:77]}..."
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [shell.unchanged_duplicate_denied]: identical read-only shell command "
                f"`{preview}` already ran within the last {th.duplicate_read_window_turns} turns "
                "with no intervening edits, mutating commands, or file mtime changes. Reuse the "
                "prior output, narrow the command flags/target, or adjust "
                "thresholds.duplicate_read_window_turns in eutectic.json instead of re-running "
                "(do not ask the user for [allow-reread])."
            ),
        }
    return None


def _is_exempt_parent_shell_command(cmd: str) -> bool:
    """Return True for short targeted inspection shell commands exempt from heavy-parent offload caps."""
    if not cmd or not cmd.strip():
        return True
    if _is_mutating_shell_command(cmd):
        return False
    segments = _split_shell_command_segments(cmd)
    if not segments or len(segments) > 2:
        return False
    for idx, seg in enumerate(segments):
        if not seg:
            continue
        head = posixpath.basename(seg[0]).lower()
        if head == "cd" and idx == 0 and len(segments) == 2:
            continue
        if head in ("ls", "pwd", "which", "df"):
            continue
        if head == "git":
            pos = 1
            while pos < len(seg) and seg[pos].startswith("-"):
                if seg[pos] in _GIT_GLOBAL_VALUE_FLAGS:
                    pos += 2
                else:
                    pos += 1
            if pos >= len(seg):
                return False
            sub = seg[pos].lower()
            rest = seg[pos + 1 :]
            if sub in ("status", "rev-parse", "merge-base"):
                continue
            if sub == "diff" and any(
                a in ("--stat", "--shortstat", "--name-only", "--name-status", "--numstat")
                for a in rest
            ):
                continue
            if sub == "branch" and all(a.startswith("-") for a in rest):
                continue
            if sub == "log" and any(
                a == "-n"
                or a.startswith(("-n", "--max-count"))
                or (a.startswith("-") and a[1:].isdigit())
                for a in rest
            ):
                continue
            return False
        if head in ("eutectic", "model-router"):
            if any(
                a in ("--audit-packet", "--doctor", "doctor", "--explain", "--self-test", "--version")
                for a in seg[1:]
            ):
                continue
            return False
        if (
            (head in ("python", "python3") or head.startswith("python3."))
            and len(seg) >= 3
            and seg[1] == "-m"
            and seg[2] in ("eutectic", "model_router")
        ):
            continue
        return False
    return True


def check_shell_post_output_advisory(
    payload: dict[str, Any],
    cfg: RouterConfig | None = None,
) -> str:
    """Return a stdout-bloat advisory string when a PostToolUse/AfterTool shell output exceeds threshold."""
    conf = cfg or RouterConfig.default()
    limit = conf.thresholds.max_shell_output_advisory_bytes
    if limit <= 0:
        return ""
    parts: list[str] = []
    for key in ("tool_response", "toolResponse", "output", "stdout", "stderr"):
        val = payload.get(key)
        if isinstance(val, str) and val:
            parts.append(val)
        elif isinstance(val, dict):
            for sub_k in ("stdout", "stderr", "output", "content", "text", "message"):
                sub_v = val.get(sub_k)
                if isinstance(sub_v, str) and sub_v:
                    parts.append(sub_v)
                elif isinstance(sub_v, list):
                    flat = _flatten_content_text(sub_v)
                    if flat:
                        parts.append(flat)
    if not parts:
        return ""
    total_bytes = sum(len(p.encode("utf-8", errors="ignore")) for p in parts)
    if total_bytes < limit:
        return ""
    return (
        f"Eutectic [shell.verbose_output_warning]: shell output reached {total_bytes // 1024} KB "
        f"(>= {limit // 1024} KB threshold). Redirect noisy commands (> /tmp/verify.log 2>&1) "
        "or pass concise output flags (-q --tb=short, | head -n 80, | tail -n 80) to keep context lean."
    )


def check_shell_pre_verbose_advisory(
    args: dict[str, Any],
    cfg: RouterConfig | None = None,
) -> str:
    """Return non-blocking flood guidance on PreToolUse for unbounded verbose shell commands."""
    conf = cfg or RouterConfig.default()
    limit = conf.thresholds.max_shell_output_advisory_bytes
    if limit <= 0:
        return ""
    cmd = _extract_cmd_from_args(args)
    if not cmd or not cmd.strip():
        return ""
    if ">" in cmd:
        return ""
    segments = _split_shell_command_segments(cmd)
    if not segments:
        return ""
    # Piped to a truncator / filter is already bounded.
    if len(segments) >= 2:
        last_head = posixpath.basename(segments[-1][0]).lower() if segments[-1] else ""
        if last_head in ("head", "tail", "wc", "grep", "rg", "awk", "cut", "jq", "uniq"):
            return ""
    for seg in segments:
        if not seg:
            continue
        head = posixpath.basename(seg[0]).lower()
        rest = seg[1:]
        is_pytest = head == "pytest" or (
            (head in ("python", "python3") or head.startswith("python3."))
            and len(rest) >= 2
            and rest[0] == "-m"
            and rest[1] == "pytest"
        )
        if is_pytest and any(a in ("-vv", "-s", "--capture=no", "--verbose") for a in rest):
            return (
                "Eutectic [shell.verbose_command_advisory]: unbounded verbose pytest invocation "
                "detected; prefer `-q --tb=short` or redirect `> /tmp/verify.log 2>&1`."
            )
        if head == "git" and rest:
            pos = 0
            while pos < len(rest) and rest[pos].startswith("-"):
                pos += 2 if rest[pos] in _GIT_GLOBAL_VALUE_FLAGS else 1
            if pos < len(rest) and rest[pos].lower() == "log":
                log_args = rest[pos + 1 :]
                has_bound = any(
                    a in ("-n", "--max-count", "--stat", "--oneline")
                    or a.startswith(("-n", "--max-count=", "--since=", "--after="))
                    or (a.startswith("-") and a[1:].isdigit())
                    for a in log_args
                )
                if not has_bound:
                    return (
                        "Eutectic [shell.verbose_command_advisory]: unbounded `git log` without `-n` "
                        "or `--oneline` may flood context; add `-n 20 --oneline` or pipe to `head`."
                    )
        if head == "cat":
            for tok in rest:
                if tok.startswith("-"):
                    continue
                try:
                    p = Path(tok).expanduser()
                    if p.is_file() and p.stat().st_size >= limit:
                        return (
                            f"Eutectic [shell.verbose_command_advisory]: `cat {p.name}` reads "
                            f"{p.stat().st_size // 1024} KB unbounded; prefer bounded `read_file` "
                            "slices or pipe to `head`/`tail`."
                        )
                except OSError:
                    continue
    return ""


def _parse_truncated_step_output_path(content: str) -> str:
    """Extract and normalize a truncated steps/<idx>/output.txt path or file:// URI."""
    if (
        not content
        or "output.txt" not in content
        or ("/steps/" not in content and "\\steps\\" not in content)
    ):
        return ""
    m = _TRUNCATED_STEP_OUTPUT_RE.search(content)
    if m is None:
        return ""
    raw_path = m.group("path")
    if m.group("scheme"):
        raw_path = urllib.parse.unquote(raw_path)
        if _WINDOWS_URI_DRIVE_RE.match(raw_path):
            raw_path = raw_path[1:]
    return raw_path


def _expand_truncated_tool_output(content: str) -> str:
    """Read Antigravity's full steps/<idx>/output.txt file when a tool result was truncated."""
    parsed_path = _parse_truncated_step_output_path(content)
    if not parsed_path:
        return content
    out_path = Path(parsed_path)
    try:
        if out_path.is_file() and out_path.stat().st_size <= 2_097_152:
            full_text = out_path.read_text(encoding="utf-8", errors="ignore")
            if full_text:
                return full_text
    except OSError:
        pass
    return content


def _extract_json_objects_from_text(text: str) -> list[dict[str, Any]]:
    """Extract JSON object payloads from a tool output string (whole text or JSON lines)."""
    stripped = text.strip()
    if not stripped:
        return []
    found: list[dict[str, Any]] = []
    if stripped.startswith("{"):
        try:
            loaded = json.loads(stripped)
            if isinstance(loaded, dict):
                return [loaded]
        except ValueError:
            pass
    for line in stripped.splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            loaded = json.loads(s)
            if isinstance(loaded, dict):
                found.append(loaded)
        except ValueError:
            continue
    return found


_SWARM_OK_STATUSES: frozenset[str] = frozenset({"added", "ok", "killed", "switched"})
_SWARM_ERROR_STATUSES: frozenset[str] = frozenset({"error", "failed", "denied", "rejected"})


def _parse_positive_seq(val: Any) -> int | None:
    """Parse a positive board sequence number from an int or numeric string."""
    if isinstance(val, int) and not isinstance(val, bool) and val > 0:
        return val
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            parsed = int(s)
            return parsed if parsed > 0 else None
    return None


def _extract_seq_from_result(result_text: str) -> int | None:
    """Extract the highest positive board sequence number from structured JSON tool output."""
    best = 0
    for obj in _extract_json_objects_from_text(result_text):
        for key in ("seq", "brief_seq", "message_seq", "board_seq", "head", "last_post_seq", "lastPostSeq"):
            val = _parse_positive_seq(obj.get(key))
            if val is not None and val > best:
                best = val
        raw_seqs = obj.get("seqs")
        if isinstance(raw_seqs, list):
            for item in raw_seqs:
                val = _parse_positive_seq(item)
                if val is not None and val > best:
                    best = val
        raw_msgs = obj.get("messages")
        if isinstance(raw_msgs, list):
            for item in raw_msgs:
                if isinstance(item, dict):
                    val = _parse_positive_seq(item.get("seq"))
                    if val is not None and val > best:
                        best = val
        raw_members = obj.get("members")
        if isinstance(raw_members, list):
            for item in raw_members:
                if isinstance(item, dict):
                    for key in ("seq", "brief_seq", "last_post_seq", "lastPostSeq"):
                        val = _parse_positive_seq(item.get(key))
                        if val is not None and val > best:
                            best = val
    return best if best > 0 else None


def _is_swarm_tool_error(status_upper: str, is_error: bool, text: str) -> bool:
    """Return True when a swarm tool result represents a failed, rejected, or denied execution."""
    if is_error or status_upper == "ERROR":
        return True
    objs = _extract_json_objects_from_text(text)
    if objs:
        for obj in objs:
            obj_status = str(obj.get("status") or "").strip().lower()
            if (
                obj.get("error")
                or obj.get("ok") is False
                or obj.get("success") is False
                or obj_status in _SWARM_ERROR_STATUSES
            ):
                return True
        stripped_low = text.lstrip().lower()
        if not stripped_low.startswith(("tool call denied by pre-tool hook:", "encountered error in")):
            for obj in objs:
                if "error" in obj:
                    continue
                obj_status = str(obj.get("status") or "").strip().lower()
                if (
                    obj_status in _SWARM_OK_STATUSES
                    or isinstance(obj.get("messages"), list)
                    or isinstance(obj.get("members"), list)
                    or _parse_positive_seq(obj.get("seq")) is not None
                    or (isinstance(obj.get("name"), str) and isinstance(obj.get("state"), str))
                ):
                    return False
    low = text.lower()
    return (
        "tool call denied by pre-tool hook:" in low
        or "encountered error in" in low
        or "failed to add" in low
        or "cannot add" in low
        or "already exists" in low
        or "invalid worker" in low
        or "quota exceeded" in low
        or "rate limit" in low
    )


def _parse_swarm_spawn_names(call_args: dict[str, Any], result_text: str) -> list[str]:
    """Resolve spawned non-coordinator worker names from swarm(action='add') args and result JSON."""
    names: list[str] = []
    for obj in _extract_json_objects_from_text(result_text):
        raw_names = obj.get("names")
        if isinstance(raw_names, list):
            for item in raw_names:
                s = str(item or "").strip().lower()
                if s and s != "coordinator" and s not in names:
                    names.append(s)
        raw_members = obj.get("members")
        if isinstance(raw_members, list):
            for item in raw_members:
                if isinstance(item, dict):
                    s = str(item.get("name") or "").strip().lower()
                    if s and s != "coordinator" and s not in names:
                        names.append(s)
        raw_single = obj.get("name")
        if isinstance(raw_single, str) and raw_single.strip():
            s = raw_single.strip().lower()
            if s != "coordinator" and s not in names:
                names.append(s)
    if names:
        return names

    base = str(call_args.get("name") or "").strip().lower()
    if not base or base == "coordinator":
        return []
    raw_tasks = call_args.get("tasks")
    raw_n = call_args.get("n")
    if isinstance(raw_tasks, list) and len(raw_tasks) > 0:
        return [f"{base}-{idx}" for idx in range(1, len(raw_tasks) + 1)]
    if isinstance(raw_n, int) and not isinstance(raw_n, bool) and raw_n > 1:
        return [f"{base}-{idx}" for idx in range(1, min(raw_n, 64) + 1)]
    return [base]


def _is_swarm_tool_name(tname: str) -> bool:
    low = tname.strip().lower()
    return low == "swarm" or low.endswith(("__swarm", "/swarm", ".swarm"))


def _is_read_board_tool(tname: str) -> bool:
    low = tname.strip().lower()
    return low == "read_board" or low.endswith(("__read_board", "/read_board", ".read_board"))


def _parse_nonneg_int_arg(val: Any) -> int | None:
    """Parse a non-negative integer argument from an int or numeric string (ignoring booleans)."""
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val >= 0 else None
    if isinstance(val, str):
        s = val.strip()
        if s.isdigit():
            return int(s)
    return None


def _extract_own_board_seq(tname: str, result_text: str) -> int | None:
    """Extract board sequence number from caller's own completed swarm(add) or post_message output."""
    best = _extract_seq_from_result(result_text) or 0
    if _is_swarm_tool_name(tname):
        for match in _SWARM_ADD_BRIEF_SEQ_RE.finditer(result_text):
            s1 = _parse_positive_seq(match.group(1))
            if s1 is not None and s1 > best:
                best = s1
            s2 = _parse_positive_seq(match.group(2)) if match.group(2) else None
            if s2 is not None and s2 > best:
                best = s2
    elif is_post_message_tool(tname):
        for match in _POST_MESSAGE_TEXT_SEQ_RE.finditer(result_text):
            s1 = _parse_positive_seq(match.group(1))
            if s1 is not None and s1 > best:
                best = s1
    return best if best > 0 else None


@dataclass
class _BoardCursorState:
    """Monotonic swarm message-board read cursor reconstructed across harnesses."""

    board_head: int = 0
    max_read_seq: int = 0
    paginated_next_since: int | None = None

    def ingest_notice_text(self, text: str, *, is_worker_assignment: bool = False) -> None:
        """Update board cursor from [board], [swarm], or initial worker assignment notices."""
        if not text:
            return
        cleaned = strip_code_spans(text)
        for match in _SWARM_BOARD_CURSOR_RE.finditer(cleaned):
            head_val = _parse_positive_seq(match.group(1))
            read_val = _parse_nonneg_int_arg(match.group(2))
            if head_val is not None and head_val > self.board_head:
                self.board_head = head_val
            if read_val is not None and read_val > self.max_read_seq:
                self.max_read_seq = read_val
        for match in _SWARM_BOARD_NOTIFY_RE.finditer(cleaned):
            head_val = _parse_positive_seq(match.group(1))
            if head_val is not None and head_val > self.board_head:
                self.board_head = head_val
        if is_worker_assignment:
            for match in _SWARM_ASSIGNMENT_SEQ_RE.finditer(cleaned):
                assign_seq = _parse_positive_seq(match.group(1))
                if assign_seq is not None:
                    if assign_seq > self.board_head:
                        self.board_head = assign_seq
                    if assign_seq > self.max_read_seq:
                        self.max_read_seq = assign_seq

    def apply_read_board_result(self, call_args: dict[str, Any], result_text: str) -> None:
        """Update board_head, max_read_seq, and pagination state from completed read_board output."""
        raw_seqs_arg = call_args.get("seqs")
        is_targeted_seqs = isinstance(raw_seqs_arg, list) and len(raw_seqs_arg) > 0
        is_status_call = bool(call_args.get("status"))
        req_since = _parse_nonneg_int_arg(call_args.get("since"))

        for res_obj in _extract_json_objects_from_text(result_text):
            messages = res_obj.get("messages")
            head = _parse_positive_seq(res_obj.get("head"))
            if not isinstance(messages, list):
                if is_status_call or head is None:
                    continue
                if head > self.board_head:
                    self.board_head = head
                continue

            returned_seqs: list[int] = []
            for msg_obj in messages:
                if isinstance(msg_obj, dict):
                    m_seq = _parse_positive_seq(msg_obj.get("seq"))
                    if m_seq is not None:
                        returned_seqs.append(m_seq)
            max_ret = max(returned_seqs) if returned_seqs else 0

            if head is not None and head > self.board_head:
                self.board_head = head
            if max_ret > self.board_head:
                self.board_head = max_ret

            if is_targeted_seqs:
                continue

            note = str(res_obj.get("note") or "")
            m_next = _READ_BOARD_NEXT_SINCE_RE.search(note)
            note_paginated = (m_next is not None) or ("only the oldest " in note.lower())
            seq_paginated = bool(returned_seqs and head is not None and max_ret < head)
            is_paginated = note_paginated or seq_paginated

            if m_next is not None:
                next_val = _parse_nonneg_int_arg(m_next.group(1))
                if next_val is not None:
                    self.paginated_next_since = next_val
            elif is_paginated and max_ret > 0:
                self.paginated_next_since = max_ret

            if returned_seqs:
                if max_ret > self.max_read_seq:
                    self.max_read_seq = max_ret
                if not is_paginated and (head is None or self.max_read_seq >= head):
                    self.paginated_next_since = None
            elif (
                not is_paginated
                and req_since is not None
                and (head is None or head <= req_since)
            ):
                target_read = max(head or 0, req_since)
                if target_read > self.max_read_seq:
                    self.max_read_seq = target_read
                if head is None or self.max_read_seq >= head:
                    self.paginated_next_since = None

    def apply_own_post_seq(
        self,
        own_seq: int | None,
        *,
        fallback_increment: bool = False,
    ) -> int:
        """Advance board_head (and max_read_seq when no unread gap exists) for caller's own post/add."""
        prev_head = self.board_head
        if own_seq is not None and own_seq > 0:
            if own_seq > self.board_head:
                self.board_head = own_seq
            if (
                prev_head == 0
                or self.max_read_seq >= prev_head
                or own_seq == self.max_read_seq + 1
            ):
                if own_seq > self.max_read_seq:
                    self.max_read_seq = own_seq
                if self.max_read_seq >= self.board_head:
                    self.paginated_next_since = None
            return own_seq
        if fallback_increment and prev_head > 0:
            eff_seq = prev_head + 1
            self.board_head = eff_seq
            if self.max_read_seq >= prev_head:
                self.max_read_seq = eff_seq
                self.paginated_next_since = None
            return eff_seq
        return 0

    def is_wait_unread(self, requested_since: int | None) -> bool:
        """Return True when unread board messages remain or requested_since skips past max_read_seq."""
        if self.board_head <= 0:
            return False
        return self.max_read_seq < self.board_head or (
            requested_since is not None and requested_since > self.max_read_seq
        )


def _extract_gemini_tool_calls(obj: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """Extract (tool_call_id, tool_name, parsed_args) tuples from a Gemini CLI TOOL_CALL row."""
    raw_calls = obj.get("tool_calls") or obj.get("toolCalls")
    items: list[Any] = raw_calls if isinstance(raw_calls, list) else [obj]
    out: list[tuple[str, str, dict[str, Any]]] = []
    for tc in items:
        if not isinstance(tc, dict):
            continue
        raw_fn = tc.get("function")
        fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else tc
        tname = str(fn.get("name") or tc.get("tool_name") or tc.get("name") or "").strip()
        if not tname:
            continue
        if "args" in fn:
            raw_a = fn.get("args")
        elif "arguments" in fn:
            raw_a = fn.get("arguments")
        elif "input" in fn:
            raw_a = fn.get("input")
        elif "args" in tc:
            raw_a = tc.get("args")
        elif "arguments" in tc:
            raw_a = tc.get("arguments")
        else:
            raw_a = tc.get("input")
        tid = str(tc.get("id") or tc.get("tool_call_id") or tc.get("call_id") or "").strip()
        out.append((tid, tname, _parse_args_dict(raw_a) or {}))
    return out


def _worker_transcript_has_override(
    transcript_path: str,
    override_flags: frozenset[str],
    *,
    parsed_rows: list[dict[str, Any]] | None = None,
    head_text: str = "",
    worker_name: str = "",
) -> bool:
    """Return True when worker brief header or latest coordinator board/system directive grants override_flags."""
    if not transcript_path:
        return False
    rows = parsed_rows
    eff_head = head_text
    if rows is None:
        p = Path(transcript_path).expanduser()
        full_p = p.with_name("transcript_full.jsonl")
        target = full_p if full_p.is_file() else p
        if not target.is_file():
            return False
        _, fork_byte_offset, fork_line = _find_forked_worker_assignment_boundary(
            target,
            allow_worker_to_worker=True,
            max_scan_bytes=None,
        )
        eff_head = (
            fork_line[:_WORKER_HEADER_SCAN_BYTES]
            if fork_line
            else _read_worker_header_text(transcript_path)
        )
        rows = []
        try:
            with target.open("rb") as fh:
                if fork_byte_offset > 0:
                    fh.seek(fork_byte_offset)
                for raw_line in fh:
                    line = raw_line.decode("utf-8", errors="ignore").strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(obj, dict):
                        rows.append(obj)
        except OSError:
            return False

    if not eff_head:
        eff_head = _read_worker_header_text(transcript_path)
    header_tags, _ = _extract_header_role_tags(eff_head)
    eff_worker = worker_name or _extract_worker_name_from_header(eff_head)
    worker_conv_id = _transcript_conv_id(transcript_path)

    latest_override = bool(header_tags & override_flags)
    saw_turn = False
    pending_ag_calls: list[str] = []
    pending_ag_idx = 0
    pending_gem_calls: deque[tuple[str, str]] = deque()
    cc_tool_names: dict[str, str] = {}
    seen_coord_seqs: set[int] = set()

    for obj in rows:
        row_type = str(obj.get("type") or "").strip()
        row_type_up = row_type.upper()
        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()

        if row_type_up == "PLANNER_RESPONSE":
            saw_turn = True
            pending_ag_calls = [tn for tn, _ in _extract_row_tool_calls(obj)]
            pending_ag_idx = 0
            continue
        if row_type_up == "TOOL_CALL":
            saw_turn = True
            for tid, tn, _ in _extract_gemini_tool_calls(obj):
                pending_gem_calls.append((tid, tn))
            continue
        if role == "assistant" or row_type == "assistant":
            saw_turn = True
            _record_cc_tool_use_names(msg, cc_tool_names)
            continue
        if row_type_up == "CHECKPOINT":
            pending_ag_calls = []
            pending_ag_idx = 0
            continue
        if row_type_up == "GENERIC":
            paired_tool = (
                pending_ag_calls[pending_ag_idx]
                if pending_ag_idx < len(pending_ag_calls)
                else ""
            )
            pending_ag_idx += 1
            if (
                _is_read_board_tool(paired_tool)
                and str(obj.get("status") or "").strip().upper() != "ERROR"
            ):
                res_txt = _expand_truncated_tool_output(_flatten_content_text(obj.get("content")))
                board_ov = _extract_coordinator_board_override(
                    res_txt,
                    override_flags,
                    seen_coord_seqs,
                    worker_name=eff_worker,
                )
                if board_ov is True:
                    latest_override = True
            continue
        if row_type_up in ("TOOL_RESULT", "TOOL_OUTPUT"):
            step_tid = str(
                obj.get("tool_call_id") or obj.get("tool_use_id") or obj.get("call_id") or ""
            ).strip()
            matched_tn = ""
            if step_tid:
                for idx, (pt_id, pt_name) in enumerate(pending_gem_calls):
                    if pt_id == step_tid:
                        del pending_gem_calls[idx]
                        matched_tn = pt_name
                        break
            if not matched_tn and pending_gem_calls and not step_tid:
                _, matched_tn = pending_gem_calls.popleft()
            if (
                _is_read_board_tool(matched_tn)
                and not bool(obj.get("is_error"))
                and str(obj.get("status") or "").strip().upper() != "ERROR"
            ):
                raw_out = (
                    obj.get("content")
                    if "content" in obj
                    else (obj.get("output") if "output" in obj else obj.get("result"))
                )
                res_txt = _expand_truncated_tool_output(_flatten_content_text(raw_out))
                board_ov = _extract_coordinator_board_override(
                    res_txt,
                    override_flags,
                    seen_coord_seqs,
                    worker_name=eff_worker,
                )
                if board_ov is True:
                    latest_override = True
            continue
        if role == "user" or row_type == "user":
            pending_ag_calls = []
            pending_ag_idx = 0
            content = msg.get("content")
            if isinstance(content, str):
                u_ov = _extract_system_message_override(
                    content,
                    override_flags,
                    is_initial_turn=not saw_turn,
                    worker_name=eff_worker,
                    worker_conv_id=worker_conv_id,
                )
                if u_ov is True:
                    latest_override = True
            elif isinstance(content, list):
                has_tr = any(
                    isinstance(blk, dict)
                    and str(blk.get("type") or "").strip().lower() == "tool_result"
                    for blk in content
                )
                if has_tr:
                    b_ov = _extract_cc_read_board_override(
                        content,
                        cc_tool_names,
                        override_flags,
                        seen_coord_seqs,
                        worker_name=eff_worker,
                    )
                    if b_ov is True:
                        latest_override = True
                else:
                    joined = "\n".join(
                        str(blk.get("text") or "")
                        for blk in content
                        if isinstance(blk, dict)
                        and str(blk.get("type") or "").strip().lower() == "text"
                    )
                    if joined:
                        u_ov = _extract_system_message_override(
                            joined,
                            override_flags,
                            is_initial_turn=not saw_turn,
                            worker_name=eff_worker,
                            worker_conv_id=worker_conv_id,
                        )
                        if u_ov is True:
                            latest_override = True
            continue
        if row_type_up in ("USER_INPUT", "SYSTEM_MESSAGE"):
            pending_ag_calls = []
            pending_ag_idx = 0
            sys_txt = _flatten_content_text(obj.get("content"))
            s_ov = _extract_system_message_override(
                sys_txt,
                override_flags,
                is_initial_turn=not saw_turn,
                worker_name=eff_worker,
                worker_conv_id=worker_conv_id,
            )
            if s_ov is True:
                latest_override = True
    return latest_override


def handle_post_message(
    args: dict[str, Any],
    last_input: str = "",
    transcript_path: str = "",
    cfg: RouterConfig | None = None,
    *,
    cwd: str = "",
) -> dict[str, Any]:
    """Require swarm worker post_message calls to contain at least one unbackticked @mention."""
    del cfg
    override_flags = BYPASS_TURN_FLAGS | UNMENTIONED_POST_OVERRIDE_FLAGS
    if extract_turn_flags(last_input) & override_flags:
        return ALLOW

    raw_text = str(args.get("text") or args.get("message") or args.get("content") or "")
    if _SWARM_MENTION_RE.search(strip_code_spans(raw_text)):
        return ALLOW

    if not is_swarm_or_kernel_transcript(transcript_path, cwd=cwd):
        return ALLOW

    if transcript_path and _worker_transcript_has_override(transcript_path, override_flags):
        return ALLOW

    return {
        "decision": "deny",
        "reason": (
            "Eutectic [swarm.post_missing_mention_denied]: swarm worker post_message must "
            "include at least one unbackticked @mention (e.g. @coordinator, @all, or @<peer>) "
            "so sleeping swarm members wake up. Mentions inside backticks or fenced code blocks "
            "do not trigger wakeups. Add an explicit @mention in post_message "
            "(coordinator brief header [allow-unmentioned-post] if unmentioned broadcast is intended)."
        ),
    }


def _reconstruct_swarm_state(
    parsed_rows: list[dict[str, Any]],
    has_generic_rows: bool,
    *,
    initial_member_states: dict[str, str] | None = None,
    is_worker: bool = False,
    worker_name: str = "",
    worker_conv_id: str = "",
    started_mid_transcript: bool = False,
) -> tuple[dict[str, str], bool, _BoardCursorState, bool, dict[str, int], dict[str, int]]:
    """Reconstruct member states, same-turn add, board read cursor, unanswered worker assignment, and assignment/post seqs."""
    member_states: dict[str, str] = dict(initial_member_states) if initial_member_states else {}
    seeded_names: set[str] = set(member_states.keys())
    confirmed_in_transcript: set[str] = set()
    member_last_active_seq: dict[str, int] = {}
    member_last_inactive_seq: dict[str, int] = {}
    member_assigned_seq: dict[str, int] = {}
    member_last_post_seq: dict[str, int] = {}
    member_seen_done_seqs: dict[str, set[int]] = {}
    known_board_head = 0
    same_turn_add = False

    board_cursor = _BoardCursorState()
    norm_worker = worker_name.strip().lower()
    norm_conv = worker_conv_id.strip().lower()
    unanswered_assignment = False
    saw_worker_turn = False
    last_worker_action_seq = 0
    seen_worker_assign_seqs: set[int] = set()
    pending_gemini_calls: deque[tuple[str, str, dict[str, Any]]] = deque()

    def _note_head(seq: int | None) -> None:
        nonlocal known_board_head
        if seq is not None and seq > known_board_head:
            known_board_head = seq

    def _mention_targets_worker(text: str) -> bool:
        if not text:
            return False
        cleaned = strip_code_spans(text)
        for match in _SWARM_MENTION_RE.finditer(cleaned):
            target = match.group(1).strip().lower()
            if target == "all":
                return True
            if norm_worker and (target == norm_worker or norm_worker.startswith(f"{target}-")):
                return True
        return False

    def _inspect_system_assignment(raw_text: str, *, is_initial_turn: bool) -> None:
        nonlocal unanswered_assignment
        if not is_worker or not raw_text or not raw_text.strip():
            return

        def _eval_body(body: str, *, allow_system_sender: bool) -> None:
            nonlocal unanswered_assignment
            cleaned = _SYSTEM_WRAPPER_BOILERPLATE_RE.sub("", body).strip()
            if not cleaned:
                return
            low_clean = cleaned.lstrip().lower()
            if low_clean.startswith((*_NON_DIRECTIVE_NOTICE_PREFIXES, "[swarm]")):
                return
            if is_initial_turn and not started_mid_transcript:
                if (
                    any(marker in low_clean for marker in _TURN0_ASSIGNMENT_MARKERS)
                    or _mention_targets_worker(cleaned)
                ):
                    unanswered_assignment = True
                    for m_asg in _SWARM_ASSIGNMENT_SEQ_RE.finditer(strip_code_spans(cleaned)):
                        aseq = _parse_positive_seq(m_asg.group(1))
                        if aseq is not None:
                            seen_worker_assign_seqs.add(aseq)
                return
            if allow_system_sender and _mention_targets_worker(cleaned):
                unanswered_assignment = True

        fenced_spans = [(m.start(), m.end()) for m in _FENCED_CODE_BLOCK_RE.finditer(raw_text)]
        envelope_starts = [
            m.start()
            for m in _MESSAGE_ENVELOPE_START_RE.finditer(raw_text)
            if not any(s <= m.start() < e for s, e in fenced_spans)
        ]
        if not envelope_starts:
            _eval_body(raw_text, allow_system_sender=not is_initial_turn)
            return

        for idx, start in enumerate(envelope_starts):
            end = envelope_starts[idx + 1] if idx + 1 < len(envelope_starts) else len(raw_text)
            segment = raw_text[start:end]
            close_idx = segment.lower().find("</system_message>")
            if close_idx != -1:
                segment = segment[:close_idx]
            m_sender = _MESSAGE_ENVELOPE_SENDER_RE.match(segment)
            sender = m_sender.group(1).strip().lower() if m_sender is not None else ""
            m_content = _MESSAGE_ENVELOPE_CONTENT_PREFIX_RE.match(segment)
            body = segment[m_content.end() :] if m_content is not None else segment
            if sender and ((norm_worker and sender == norm_worker) or (norm_conv and sender == norm_conv)):
                continue
            if sender == "system":
                _eval_body(body, allow_system_sender=False)
            else:
                _eval_body(body, allow_system_sender=True)

    def _wake_mentioned(
        raw_text: str,
        active_seq: int,
        *,
        only_if_in: set[str] | None = None,
    ) -> None:
        txt = strip_code_spans(raw_text)
        for match in _SWARM_MENTION_RE.finditer(txt):
            mentioned = match.group(1).strip().lower()
            targets: list[str]
            if mentioned == "all":
                targets = [m for m, st in list(member_states.items()) if st != "killed"]
            elif mentioned != "coordinator":
                if mentioned in member_states and member_states[mentioned] != "killed":
                    targets = [mentioned]
                else:
                    targets = [
                        m
                        for m, st in list(member_states.items())
                        if m.startswith(f"{mentioned}-") and st != "killed"
                    ]
            else:
                targets = []
            for m_name in targets:
                if only_if_in is not None:
                    if member_states.get(m_name) == "working":
                        if active_seq > member_last_active_seq.get(m_name, 0):
                            member_last_active_seq[m_name] = active_seq
                        if active_seq >= member_assigned_seq.get(m_name, 0):
                            member_assigned_seq[m_name] = active_seq
                        continue
                    if m_name not in only_if_in or active_seq <= member_last_inactive_seq.get(m_name, 0):
                        continue
                member_states[m_name] = "working"
                if active_seq > member_last_active_seq.get(m_name, 0):
                    member_last_active_seq[m_name] = active_seq
                if m_name not in member_assigned_seq or active_seq > member_assigned_seq[m_name]:
                    member_assigned_seq[m_name] = active_seq

    # Map Claude Code tool_use_id -> (is_error, expanded_text) for matching tool_result blocks.
    cc_results: dict[str, tuple[bool, str]] = {}
    for obj in parsed_rows:
        row_type = str(obj.get("type") or "").strip()
        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()
        if role == "user" or row_type == "user":
            content = msg.get("content")
            if isinstance(content, list):
                for blk in content:
                    if (
                        isinstance(blk, dict)
                        and str(blk.get("type") or "").strip().lower() == "tool_result"
                    ):
                        tid = str(blk.get("tool_use_id") or "").strip()
                        if tid:
                            txt = _expand_truncated_tool_output(_flatten_content_text(blk.get("content")))
                            cc_results[tid] = (bool(blk.get("is_error")), txt)

    def _apply_status_payload(result_text: str) -> None:
        for res_obj in _extract_json_objects_from_text(result_text):
            head = _parse_positive_seq(res_obj.get("head"))
            _note_head(head)
            members = res_obj.get("members")
            if not isinstance(members, list):
                continue
            seen_in_status: set[str] = set()
            for m in members:
                if not isinstance(m, dict):
                    continue
                m_name = str(m.get("name") or "").strip().lower()
                if not m_name or m_name == "coordinator":
                    continue
                seen_in_status.add(m_name)
                confirmed_in_transcript.add(m_name)
                m_last_post = _parse_positive_seq(
                    m.get("last_post_seq") or m.get("lastPostSeq") or m.get("last_seq")
                )
                _note_head(m_last_post)
                if m_last_post is not None and m_last_post > member_last_post_seq.get(m_name, 0):
                    member_last_post_seq[m_name] = m_last_post
                obs_seq = max(head or 0, m_last_post or 0, known_board_head)
                m_state = str(m.get("state") or "").strip().lower()
                if bool(m.get("killed")) or m_state == "killed":
                    member_states[m_name] = "killed"
                    if obs_seq > member_last_inactive_seq.get(m_name, 0):
                        member_last_inactive_seq[m_name] = obs_seq
                elif m_state:
                    member_states[m_name] = m_state
                    if m_state == "working":
                        if obs_seq > member_last_active_seq.get(m_name, 0):
                            member_last_active_seq[m_name] = obs_seq
                    elif obs_seq > member_last_inactive_seq.get(m_name, 0):
                        member_last_inactive_seq[m_name] = obs_seq
            for stale_seed in list(seeded_names):
                if stale_seed not in seen_in_status and stale_seed not in confirmed_in_transcript:
                    member_states.pop(stale_seed, None)

    def _apply_board_payload(call_args: dict[str, Any], result_text: str) -> None:
        nonlocal unanswered_assignment, last_worker_action_seq
        board_cursor.apply_read_board_result(call_args, result_text)
        for res_obj in _extract_json_objects_from_text(result_text):
            head = _parse_positive_seq(res_obj.get("head"))
            _note_head(head)
            if isinstance(res_obj.get("members"), list):
                _apply_status_payload(result_text)
            messages = res_obj.get("messages")
            if not isinstance(messages, list):
                continue
            indexed_msgs: list[tuple[int, int, dict[str, Any]]] = []
            for idx, msg_obj in enumerate(messages):
                if not isinstance(msg_obj, dict):
                    continue
                m_seq = _parse_positive_seq(msg_obj.get("seq"))
                _note_head(m_seq)
                indexed_msgs.append((m_seq or 0, idx, msg_obj))
            indexed_msgs.sort(key=lambda item: (item[0], item[1]))
            done_in_this_call: set[str] = set()
            for m_seq_int, _, msg_obj in indexed_msgs:
                msg_seq = m_seq_int if m_seq_int > 0 else None
                agent = str(msg_obj.get("agent") or "").strip().lower()
                if not agent:
                    continue
                m_text = str(msg_obj.get("text") or "")
                if is_worker:
                    if norm_worker and agent == norm_worker:
                        if msg_seq is not None and msg_seq > last_worker_action_seq:
                            last_worker_action_seq = msg_seq
                        unanswered_assignment = False
                    elif _mention_targets_worker(m_text):
                        if msg_seq is None:
                            unanswered_assignment = True
                        elif (
                            msg_seq > last_worker_action_seq
                            and msg_seq not in seen_worker_assign_seqs
                        ):
                            seen_worker_assign_seqs.add(msg_seq)
                            unanswered_assignment = True
                if agent == "coordinator":
                    if msg_seq is not None:
                        _wake_mentioned(m_text, msg_seq, only_if_in=done_in_this_call)
                    continue
                if msg_seq is not None and msg_seq > member_last_post_seq.get(agent, 0):
                    member_last_post_seq[agent] = msg_seq
                low_head = m_text[:300].lower()
                if "[done]" in low_head and member_states.get(agent) != "killed":
                    last_active = member_last_active_seq.get(agent, 0)
                    seen_done = member_seen_done_seqs.setdefault(agent, set())
                    if msg_seq is not None:
                        if msg_seq <= last_active or msg_seq in seen_done:
                            continue
                        seen_done.add(msg_seq)
                        if msg_seq > member_last_inactive_seq.get(agent, 0):
                            member_last_inactive_seq[agent] = msg_seq
                    elif last_active > 0:
                        continue
                    else:
                        assigned_fallback = member_assigned_seq.get(agent, 0)
                        if agent not in member_last_post_seq or assigned_fallback > member_last_post_seq[agent]:
                            member_last_post_seq[agent] = assigned_fallback
                    confirmed_in_transcript.add(agent)
                    done_in_this_call.add(agent)
                    member_states[agent] = "waiting"

    def _apply_completed_call(
        tname: str,
        call_args: dict[str, Any],
        res_status: str,
        res_is_err: bool,
        res_text: str,
    ) -> None:
        nonlocal known_board_head, unanswered_assignment, last_worker_action_seq
        if _is_swarm_tool_name(tname):
            act = str(call_args.get("action") or "").strip().lower()
            if act == "status":
                if not _is_swarm_tool_error(res_status, res_is_err, res_text):
                    _apply_status_payload(res_text)
            elif act == "add":
                if not _is_swarm_tool_error(res_status, res_is_err, res_text):
                    add_seq = _extract_own_board_seq(tname, res_text)
                    eff_cursor_seq = board_cursor.apply_own_post_seq(
                        add_seq, fallback_increment=False
                    )
                    if add_seq is not None:
                        _note_head(add_seq)
                        eff_add_seq = add_seq
                    elif known_board_head > 0:
                        known_board_head += 1
                        eff_add_seq = known_board_head
                    else:
                        eff_add_seq = 0
                    for spawned in _parse_swarm_spawn_names(call_args, res_text):
                        confirmed_in_transcript.add(spawned)
                        member_states[spawned] = "working"
                        if eff_add_seq > member_last_active_seq.get(spawned, 0):
                            member_last_active_seq[spawned] = eff_add_seq
                        if spawned not in member_assigned_seq or eff_add_seq > member_assigned_seq[spawned]:
                            member_assigned_seq[spawned] = eff_add_seq
                    if is_worker:
                        unanswered_assignment = False
                        if eff_cursor_seq > last_worker_action_seq:
                            last_worker_action_seq = eff_cursor_seq
                else:
                    for failed_name in _parse_swarm_spawn_names(call_args, res_text):
                        if failed_name in seeded_names and failed_name not in confirmed_in_transcript:
                            member_states.pop(failed_name, None)
            elif act == "kill" and not _is_swarm_tool_error(res_status, res_is_err, res_text):
                killed_name = str(call_args.get("name") or "").strip().lower()
                if killed_name and killed_name != "coordinator":
                    confirmed_in_transcript.add(killed_name)
                    member_states[killed_name] = "killed"
        elif is_post_message_tool(tname):
            if not _is_swarm_tool_error(res_status, res_is_err, res_text):
                post_seq = _extract_own_board_seq(tname, res_text)
                eff_cursor_seq = board_cursor.apply_own_post_seq(
                    post_seq, fallback_increment=True
                )
                if post_seq is not None:
                    _note_head(post_seq)
                    eff_post_seq = post_seq
                else:
                    known_board_head += 1
                    eff_post_seq = known_board_head
                _wake_mentioned(str(call_args.get("text") or ""), eff_post_seq)
                if is_worker:
                    unanswered_assignment = False
                    if eff_cursor_seq > last_worker_action_seq:
                        last_worker_action_seq = eff_cursor_seq
        elif _is_read_board_tool(tname) and not _is_swarm_tool_error(res_status, res_is_err, res_text):
            _apply_board_payload(call_args, res_text)

    def _batch_answers_worker(batch_calls: list[tuple[str, dict[str, Any]]]) -> bool:
        for tn, ca in batch_calls:
            if _is_swarm_tool_name(tn) and str(ca.get("action") or "").strip().lower() == "add":
                return True
            if is_post_message_tool(tn):
                raw_txt = str(ca.get("text") or ca.get("message") or ca.get("content") or "")
                if _SWARM_MENTION_RE.search(strip_code_spans(raw_txt)):
                    return True
        return False

    last_planner_idx = -1
    for idx, obj in enumerate(parsed_rows):
        rt = str(obj.get("type") or "").strip().upper()
        raw_msg = obj.get("message")
        msg = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()
        if rt in ("PLANNER_RESPONSE", "TOOL_CALL") or role == "assistant" or rt == "ASSISTANT":
            last_planner_idx = idx

    for row_idx, obj in enumerate(parsed_rows):
        row_type = str(obj.get("type") or "").strip()
        row_type_up = row_type.upper()
        raw_msg = obj.get("message")
        msg = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()

        if row_type_up == "SYSTEM_MESSAGE":
            sys_txt = _flatten_content_text(obj.get("content"))
            for notify_match in _SWARM_BOARD_NOTIFY_RE.finditer(strip_code_spans(sys_txt)):
                _note_head(_parse_positive_seq(notify_match.group(1)))
            board_cursor.ingest_notice_text(sys_txt, is_worker_assignment=is_worker)
            _inspect_system_assignment(sys_txt, is_initial_turn=not saw_worker_turn)
            continue

        if row_type_up == "POST_MESSAGE":
            pm_txt = _flatten_content_text(obj.get("content"))
            pm_seq = _parse_positive_seq(obj.get("seq")) or _extract_own_board_seq(
                "post_message", pm_txt
            )
            eff_pm = board_cursor.apply_own_post_seq(pm_seq, fallback_increment=True)
            if pm_seq is not None:
                _note_head(pm_seq)
            if is_worker:
                unanswered_assignment = False
                if eff_pm > last_worker_action_seq:
                    last_worker_action_seq = eff_pm
            continue

        if row_type_up == "PLANNER_RESPONSE":
            saw_worker_turn = True
            calls = _extract_row_tool_calls(obj)
            if not calls:
                continue
            gen_rows: list[dict[str, Any]] = []
            for nxt in parsed_rows[row_idx + 1 :]:
                ntype = str(nxt.get("type") or "").strip().upper()
                if ntype in ("PLANNER_RESPONSE", "USER_INPUT", "SYSTEM_MESSAGE"):
                    break
                if ntype == "GENERIC":
                    gen_rows.append(nxt)
            is_inflight = _is_inflight_antigravity_planner_row(parsed_rows, row_idx, has_generic_rows)
            has_add_in_batch = any(
                _is_swarm_tool_name(tn) and str(ca.get("action") or "").strip().lower() == "add"
                for tn, ca in calls
            )
            has_wait_in_batch = any(is_swarm_wait_tool(tn) for tn, _ in calls)
            if (
                row_idx == last_planner_idx
                and has_add_in_batch
                and (is_inflight or has_wait_in_batch)
                and (is_inflight or len(gen_rows) < len(calls) or not has_generic_rows)
            ):
                same_turn_add = True
            if is_inflight:
                if is_worker and row_idx == last_planner_idx and has_wait_in_batch and _batch_answers_worker(calls):
                    unanswered_assignment = False
                continue
            for call_idx, (tname, call_args) in enumerate(calls):
                if call_idx < len(gen_rows):
                    g_obj = gen_rows[call_idx]
                    g_status = str(g_obj.get("status") or "").strip().upper()
                    g_text = _expand_truncated_tool_output(_flatten_content_text(g_obj.get("content")))
                    _apply_completed_call(tname, call_args, g_status, g_status == "ERROR", g_text)
                elif not has_generic_rows:
                    _apply_completed_call(tname, call_args, "DONE", False, "")
        elif row_type_up == "TOOL_CALL":
            saw_worker_turn = True
            gem_calls = _extract_gemini_tool_calls(obj)
            if not gem_calls:
                continue
            has_add_gem = any(
                _is_swarm_tool_name(tn) and str(ca.get("action") or "").strip().lower() == "add"
                for _, tn, ca in gem_calls
            )
            has_wait_gem = any(is_swarm_wait_tool(tn) for _, tn, _ in gem_calls)
            if row_idx == last_planner_idx and has_add_gem and has_wait_gem:
                same_turn_add = True
            if (
                is_worker
                and row_idx == last_planner_idx
                and has_wait_gem
                and _batch_answers_worker([(tn, ca) for _, tn, ca in gem_calls])
            ):
                unanswered_assignment = False
            for tid, tname, call_args in gem_calls:
                pending_gemini_calls.append((tid, tname, call_args))
        elif row_type_up in ("TOOL_RESULT", "TOOL_OUTPUT"):
            step_tid = str(
                obj.get("tool_call_id") or obj.get("tool_use_id") or obj.get("call_id") or ""
            ).strip()
            matched_call: tuple[str, dict[str, Any]] | None = None
            if step_tid:
                for idx_p, (pt_id, pt_name, pt_args) in enumerate(pending_gemini_calls):
                    if pt_id == step_tid:
                        del pending_gemini_calls[idx_p]
                        matched_call = (pt_name, pt_args)
                        break
            if matched_call is None and pending_gemini_calls and not step_tid:
                _, pt_name, pt_args = pending_gemini_calls.popleft()
                matched_call = (pt_name, pt_args)
            if matched_call is not None:
                res_status = str(obj.get("status") or "").strip().upper()
                res_is_err = bool(obj.get("is_error")) or res_status == "ERROR"
                raw_out = (
                    obj.get("content")
                    if "content" in obj
                    else (obj.get("output") if "output" in obj else obj.get("result"))
                )
                res_text = _expand_truncated_tool_output(_flatten_content_text(raw_out))
                _apply_completed_call(matched_call[0], matched_call[1], res_status, res_is_err, res_text)
        elif role == "user" or row_type == "user":
            content = msg.get("content")
            user_txt = ""
            if isinstance(content, str):
                user_txt = content
            elif isinstance(content, list):
                has_tr = any(
                    isinstance(blk, dict)
                    and str(blk.get("type") or "").strip().lower() == "tool_result"
                    for blk in content
                )
                if not has_tr:
                    user_txt = "\n".join(
                        str(blk.get("text") or "")
                        for blk in content
                        if isinstance(blk, dict)
                        and str(blk.get("type") or "").strip().lower() == "text"
                    )
            if user_txt:
                for notify_match in _SWARM_BOARD_NOTIFY_RE.finditer(strip_code_spans(user_txt)):
                    _note_head(_parse_positive_seq(notify_match.group(1)))
                board_cursor.ingest_notice_text(user_txt, is_worker_assignment=is_worker)
                _inspect_system_assignment(user_txt, is_initial_turn=not saw_worker_turn)
        elif role == "assistant" or row_type == "assistant":
            saw_worker_turn = True
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            cc_calls: list[tuple[str, dict[str, Any], str]] = []
            for blk in content:
                if not isinstance(blk, dict) or str(blk.get("type") or "").strip().lower() != "tool_use":
                    continue
                tname = str(blk.get("name") or "").strip()
                if not tname:
                    continue
                raw_a = blk.get("input") if "input" in blk else blk.get("args")
                tid = str(blk.get("id") or "").strip()
                cc_calls.append((tname, _parse_args_dict(raw_a) or {}, tid))
            if not cc_calls:
                continue
            has_add_cc = any(
                _is_swarm_tool_name(tn) and str(ca.get("action") or "").strip().lower() == "add"
                for tn, ca, _ in cc_calls
            )
            has_wait_cc = any(is_swarm_wait_tool(tn) for tn, _, _ in cc_calls)
            unresolved_wait = any(
                is_swarm_wait_tool(tn) and (not tid or tid not in cc_results)
                for tn, _, tid in cc_calls
            )
            if row_idx == last_planner_idx and has_add_cc and (has_wait_cc and unresolved_wait):
                same_turn_add = True
            for tname, call_args, tid in cc_calls:
                if tid and tid in cc_results:
                    is_err, res_txt = cc_results[tid]
                    _apply_completed_call(tname, call_args, "ERROR" if is_err else "DONE", is_err, res_txt)
                elif not tid and row_idx != last_planner_idx:
                    _apply_completed_call(tname, call_args, "DONE", False, "")
            if is_worker and row_idx == last_planner_idx and has_wait_cc and unresolved_wait:
                non_err_calls = [
                    (tn, ca)
                    for tn, ca, tid in cc_calls
                    if not (tid and tid in cc_results and cc_results[tid][0])
                ]
                if _batch_answers_worker(non_err_calls):
                    unanswered_assignment = False

    return (
        member_states,
        same_turn_add,
        board_cursor,
        unanswered_assignment,
        member_assigned_seq,
        member_last_post_seq,
    )


def handle_swarm_wait(
    args: dict[str, Any],
    last_input: str = "",
    transcript_path: str = "",
    cfg: RouterConfig | None = None,
    *,
    conv_id: str = "",
    now: float | None = None,
    cwd: str = "",
) -> dict[str, Any]:
    """Prevent swarm_wait deadlocks (unread board messages, silent worker sleep, same-turn add, empty roster)."""
    override_flags = BYPASS_TURN_FLAGS | EMPTY_WAIT_OVERRIDE_FLAGS
    if extract_turn_flags(last_input) & override_flags:
        return ALLOW

    if not transcript_path and not conv_id.strip():
        return ALLOW

    requested_since = _parse_nonneg_int_arg(args.get("since"))
    is_worker = bool(is_swarm_or_kernel_transcript(transcript_path, cwd=cwd))

    conf = cfg or RouterConfig.default()
    cur_now = time.time() if now is None else now
    conv_key = conv_id.strip() or transcript_path.strip()

    target: Path | None = None
    target_size = 0
    if transcript_path:
        p = Path(transcript_path).expanduser()
        full_p = p.with_name("transcript_full.jsonl")
        cand = full_p if full_p.is_file() else p
        if cand.is_file():
            try:
                target_size = int(cand.stat().st_size)
                if target_size > 0:
                    target = cand
            except OSError:
                target = None

    # Check worker_roster.json batch tracking for same-turn swarm(add) + swarm_wait even if
    # Antigravity has not yet flushed the trailing PLANNER_RESPONSE to disk.
    roster_raw: dict[str, Any] = {}
    if not is_worker:
        try:
            rf = worker_roster_state_path()
            if rf.is_file():
                loaded = json.loads(rf.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    roster_raw = loaded
        except (OSError, ValueError):
            roster_raw = {}

        if conv_key and target is not None:
            batch_meta = roster_raw.get(f"{conv_key}:__batch__")
            if isinstance(batch_meta, dict):
                last_add_batch = str(batch_meta.get("last_add_batch_id") or "")
                last_add_salt = str(batch_meta.get("last_add_turn_salt") or "")
                raw_add_size = batch_meta.get("last_add_size")
                raw_add_ts = batch_meta.get("last_add_ts")
                add_ts = float(raw_add_ts) if isinstance(raw_add_ts, (int, float)) else 0.0
                add_size = int(raw_add_size) if isinstance(raw_add_size, int) else -1
                cur_salt, cur_batch = latest_turn_and_batch_context(transcript_path)
                if (
                    last_add_batch
                    and cur_batch == last_add_batch
                    and cur_salt == last_add_salt
                    and add_size >= 0
                    and target_size <= add_size
                    and 0.0 <= (cur_now - add_ts) <= 15.0
                ):
                    return {
                        "decision": "deny",
                        "reason": (
                            "Eutectic [swarm.wait_same_turn_add_denied]: cannot call swarm_wait in the "
                            "same parallel tool batch as swarm(action='add'). Let swarm(action='add') "
                            "complete on this turn so worker spawn errors are observed, then call "
                            "swarm_wait on the next turn (do not ask the user for [allow-empty-wait])."
                        ),
                    }

    if target is None:
        return ALLOW

    fork_byte_offset = 0
    fork_line = ""
    if is_worker:
        _, fork_byte_offset, fork_line = _find_forked_worker_assignment_boundary(
            target,
            allow_worker_to_worker=True,
            max_scan_bytes=None,
        )

    tail_start_offset = max(0, target_size - 8_388_608) if target_size > 8_388_608 else 0
    read_offset = max(tail_start_offset, fork_byte_offset) if is_worker else tail_start_offset
    dropped_partial_first = read_offset > 0 and read_offset == tail_start_offset and read_offset != fork_byte_offset
    try:
        with target.open("rb") as fh:
            if read_offset > 0:
                fh.seek(read_offset)
            chunk = fh.read().decode("utf-8", errors="ignore")
            lines = chunk.splitlines()[1:] if dropped_partial_first else chunk.splitlines()
    except OSError:
        return ALLOW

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
        return ALLOW

    worker_head_text = ""
    worker_name = ""
    worker_conv_id = ""
    if is_worker:
        worker_head_text = (
            fork_line[:_WORKER_HEADER_SCAN_BYTES]
            if fork_line
            else _read_worker_header_text(transcript_path)
        )
        worker_name = _extract_worker_name_from_header(worker_head_text)
        worker_conv_id = _transcript_conv_id(transcript_path)
        if _worker_transcript_has_override(
            transcript_path,
            override_flags,
            parsed_rows=parsed_rows,
            head_text=worker_head_text,
            worker_name=worker_name,
        ):
            return ALLOW

    # When tail-reading a > 8 MB coordinator transcript, seed active non-killed roster members
    # recorded for this conversation before replaying the tail window.
    seed_states: dict[str, str] = {}
    if not is_worker and tail_start_offset > 0 and conv_key and roster_raw:
        prefix = f"{conv_key}:"
        ttl = conf.thresholds.state_ttl_seconds
        active_roster: dict[str, str] = {}
        all_roster_names: set[str] = set()
        for k, v in roster_raw.items():
            if not k.startswith(prefix) or not isinstance(v, dict):
                continue
            w_name = k[len(prefix) :].strip().lower()
            if not w_name or w_name.startswith("__") or w_name == "coordinator":
                continue
            raw_ts = v.get("ts")
            if (
                isinstance(raw_ts, (int, float))
                and not isinstance(raw_ts, bool)
                and (cur_now - float(raw_ts)) > ttl
            ):
                continue
            all_roster_names.add(w_name)
            st = str(v.get("state") or "").strip().lower()
            if st == "killed" or bool(v.get("killed")):
                continue
            active_roster[w_name] = st or "working"
        for w_name, st in active_roster.items():
            if any(
                other.startswith(f"{w_name}-") and other[len(w_name) + 1 :].isdigit()
                for other in all_roster_names
            ):
                continue
            seed_states[w_name] = st

    (
        member_states,
        same_turn_add,
        board_cursor,
        unanswered_assignment,
        member_assigned_seq,
        member_last_post_seq,
    ) = _reconstruct_swarm_state(
        parsed_rows,
        has_generic_rows,
        initial_member_states=seed_states,
        is_worker=is_worker,
        worker_name=worker_name,
        worker_conv_id=worker_conv_id,
        started_mid_transcript=(tail_start_offset > fork_byte_offset),
    )

    if not is_worker and same_turn_add:
        return {
            "decision": "deny",
            "reason": (
                "Eutectic [swarm.wait_same_turn_add_denied]: swarm_wait was called in the same "
                "parallel tool batch as swarm(action='add'). Finish spawning workers first so any "
                "add error is visible, then call swarm_wait on the next turn (do not ask the user for [allow-empty-wait])."
            ),
        }

    # Unread-board guard runs for BOTH swarm workers and coordinators.
    if board_cursor.is_wait_unread(requested_since):
        since_note = (
            f", requested since={requested_since}" if requested_since is not None else ""
        )
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [swarm.wait_unread_board_denied]: unread board messages remain "
                f"(read up to #{board_cursor.max_read_seq}, board head #{board_cursor.board_head}"
                f"{since_note}). Call read_board(since={board_cursor.max_read_seq}) until all "
                f"messages through #{board_cursor.board_head} are read before calling swarm_wait."
            ),
        }

    if is_worker:
        if unanswered_assignment:
            who = f"@{worker_name}" if worker_name else "worker"
            return {
                "decision": "deny",
                "reason": (
                    f"Eutectic [swarm.wait_unanswered_assignment_denied]: {who} has an unanswered "
                    "assignment and has neither posted a reply via post_message nor delegated to a "
                    "helper via swarm(action='add') since the latest assignment. Post a response "
                    "with an @mention or spawn a helper before calling swarm_wait "
                    "(do not ask the user for [allow-empty-wait])."
                ),
            }
        return ALLOW

    # Reconcile worker_roster.json kills recorded for this conversation when transcript lacks them.
    if conv_key and roster_raw:
        prefix = f"{conv_key}:"
        ttl = conf.thresholds.state_ttl_seconds
        for k, v in roster_raw.items():
            if not k.startswith(prefix) or not isinstance(v, dict):
                continue
            w_name = k[len(prefix) :].strip().lower()
            if not w_name or w_name.startswith("__") or w_name == "coordinator":
                continue
            raw_ts = v.get("ts")
            if isinstance(raw_ts, (int, float)) and (cur_now - float(raw_ts)) > ttl:
                continue
            if (
                (str(v.get("state") or "").strip().lower() == "killed" or bool(v.get("killed")))
                and w_name not in member_states
            ):
                member_states[w_name] = "killed"

    # Fail open on tail-truncated transcripts when neither tail nor roster observes any swarm members.
    if tail_start_offset > 0 and not member_states:
        return ALLOW

    active_working: list[str] = []
    for m, st in sorted(member_states.items()):
        if st == "killed":
            continue
        if st == "working":
            active_working.append(m)
            continue
        if st in ("waiting", "stopped", "unknown") and m in member_assigned_seq:
            last_post = member_last_post_seq.get(m)
            if last_post is None or last_post < member_assigned_seq[m]:
                active_working.append(m)
    if not active_working:
        live_workers = sorted((m, st) for m, st in member_states.items() if st != "killed")
        killed_workers = sorted((m, st) for m, st in member_states.items() if st == "killed")
        if live_workers:
            summary = ", ".join(f"{m}={st}" for m, st in live_workers[:8])
            extra_live = len(live_workers) - 8
            if extra_live > 0:
                summary += f", (+{extra_live} more)"
            if killed_workers:
                summary += f" (+{len(killed_workers)} killed)"
            state_note = f"known workers: {summary}"
        elif killed_workers:
            summary = ", ".join(f"{m}={st}" for m, st in killed_workers[:8])
            extra_killed = len(killed_workers) - 8
            if extra_killed > 0:
                summary += f" (+{extra_killed} more killed)"
            state_note = f"known workers: {summary}"
        else:
            state_note = "no active non-coordinator workers found (check whether swarm(add) failed)"
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [swarm.wait_without_active_worker_denied]: zero non-coordinator workers "
                f"are currently working ({state_note}). Calling swarm_wait now would deadlock "
                "indefinitely. Spawn or @mention a worker via swarm(action='add') or post_message "
                "before waiting (do not ask the user for [allow-empty-wait])."
            ),
        }
    return ALLOW


def _find_git_root_for_path(target_path: str) -> Path | None:
    """Walk upward from target_path to locate the nearest git repository/worktree root."""
    if not target_path:
        return None
    try:
        p = Path(target_path).expanduser()
        cur = p if p.is_dir() else p.parent
        for _ in range(8):
            if (cur / ".git").exists():
                return cur
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
    except OSError:
        return None
    return None


def _estimate_edit_arg_delta(call_args: dict[str, Any]) -> tuple[int, int]:
    """Estimate (added_lines, deleted_lines) from an edit/write tool call argument dict."""
    edits = call_args.get("Edits") or call_args.get("ReplacementChunks")
    if isinstance(edits, list):
        add_tot = 0
        del_tot = 0
        for item in edits:
            if not isinstance(item, dict):
                continue
            old_s = str(item.get("Target") or item.get("TargetContent") or item.get("old_string") or "")
            new_s = str(
                item.get("Replacement") or item.get("ReplacementContent") or item.get("new_string") or ""
            )
            add_tot += len(new_s.splitlines())
            del_tot += len(old_s.splitlines())
        return add_tot, del_tot
    old_s = str(
        call_args.get("Target")
        or call_args.get("TargetContent")
        or call_args.get("old_string")
        or ""
    )
    new_s = str(
        call_args.get("Replacement")
        or call_args.get("ReplacementContent")
        or call_args.get("new_string")
        or call_args.get("Content")
        or call_args.get("CodeContent")
        or call_args.get("content")
        or ""
    )
    return len(new_s.splitlines()), len(old_s.splitlines())


_FAILED_EDIT_RESULT_MARKERS: tuple[str, ...] = (
    "tool call denied by pre-tool hook:",
    "encountered error in",
    "no edits were applied",
    "target content not found",
    "old_string not found",
)


def _is_failed_edit_result_text(text: str) -> bool:
    """Return True when tool result text indicates an edit was denied or failed without applying."""
    if not text:
        return False
    low = text.lower()
    return any(marker in low for marker in _FAILED_EDIT_RESULT_MARKERS)


def _extract_tool_call_items_with_ids(obj: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """Extract (tool_call_id, tool_name, args_dict) from a Gemini CLI TOOL_CALL row."""
    raw_calls = obj.get("tool_calls") or obj.get("toolCalls")
    call_items: list[Any] = raw_calls if isinstance(raw_calls, list) else [obj]
    out: list[tuple[str, str, dict[str, Any]]] = []
    for tc in call_items:
        if not isinstance(tc, dict):
            continue
        raw_fn = tc.get("function")
        fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else tc
        tname = str(fn.get("name") or tc.get("tool_name") or "").strip()
        if not tname:
            continue
        tid = str(
            tc.get("tool_call_id")
            or tc.get("tool_use_id")
            or tc.get("call_id")
            or tc.get("id")
            or fn.get("id")
            or ""
        ).strip()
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
        out.append((tid, tname, _parse_args_dict(raw_a) or {}))
    return out


_WORKER_DIFF_BASELINE_TTL_SECONDS: float = 7.0 * 24.0 * 3600.0
_WORKER_DIFF_BASELINE_MAX_FILES: int = 256


def _resolve_worker_baseline_conv_id(conv_id: str, transcript_path: str) -> str:
    """Return a non-placeholder conversation ID for per-worker diff baseline isolation."""
    cand = conv_id.strip() if conv_id else ""
    if cand and cand.lower() != "default":
        return cand
    return _transcript_conv_id(transcript_path)


def _resolve_git_root_for_worker(
    target_path: str = "",
    cwd: str = "",
    workspace_paths: Sequence[str] = (),
) -> Path | None:
    """Resolve the git repository/worktree root from target path, cwd, or workspace paths."""
    candidates: list[str] = []
    if target_path:
        candidates.append(target_path)
        if cwd:
            tp = Path(target_path).expanduser()
            if not tp.is_absolute():
                candidates.append(str(Path(cwd).expanduser() / tp))
    if cwd:
        candidates.append(cwd)
    for wp in workspace_paths:
        if isinstance(wp, str) and wp.strip():
            candidates.append(wp.strip())
    for cand in candidates:
        root = _find_git_root_for_path(cand)
        if root is not None:
            try:
                return root.resolve()
            except OSError:
                return root
    return None


def _repo_relative_path(target_path: str, git_root: Path) -> str:
    """Return canonical POSIX path of target_path relative to git_root, or '' if outside."""
    if not target_path:
        return ""
    try:
        resolved_root = git_root.resolve()
        p = Path(target_path).expanduser()
        resolved_target = p.resolve() if p.is_absolute() else (resolved_root / p).resolve()
        rel = resolved_target.relative_to(resolved_root)
        return _canonicalize_path(rel.as_posix())
    except (OSError, ValueError):
        return ""


def _paths_refer_to_same_file(path_a: str, path_b: str, git_root: Path | None) -> bool:
    """Return True when two canonicalized paths identify the same file."""
    if not path_a or not path_b:
        return False
    if path_a == path_b:
        return True
    if git_root is not None:
        rel_a = _repo_relative_path(path_a, git_root)
        rel_b = _repo_relative_path(path_b, git_root)
        if rel_a and rel_b and rel_a == rel_b:
            return True
    return False


_PYTHON_MONOLITH_MIN_BYTES: int = 100_000
_MONOLITH_VERBATIM_MIN_LINE_CHARS: int = 8
_MONOLITH_VERBATIM_MIN_MATCHED_LINES: int = 8
_MONOLITH_DISCOVERY_MAX_FILES: int = 500
_MONOLITH_SKIP_DIRS: frozenset[str] = frozenset({
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "build",
    "dist",
    ".agents",
    ".claude",
    ".tox",
    ".nox",
})
_UNSAFE_SCAN_PARENT_NAMES: frozenset[str] = frozenset({
    "",
    "/",
    "tmp",
    "T",
    "temp",
    "var",
    "Users",
    "home",
    "private",
})


def _is_diff_churn_exempt_path(path_str: str, *, cwd: str = "") -> bool:
    """Return True for documentation, report, or scratch paths exempt from worker diff/churn caps."""
    canon = _canonicalize_path(path_str)
    if not canon:
        return False
    low = canon.lower()
    if (
        _is_control_plane_state_path(canon, cwd=cwd)
        or low == ".agents/state"
        or low.startswith(".agents/state/")
        or "/.agents/state/" in low
        or low.endswith("/.agents/state")
    ):
        return False
    if Path(canon).suffix.lower() in DOC_EXTENSIONS:
        return True
    return "/brain/" in low or low.startswith("scratch/") or "/scratch/" in low


def _resolve_target_abs_path(
    target_path: str,
    *,
    cwd: str = "",
    git_root: Path | None = None,
) -> Path | None:
    """Resolve target_path against cwd or git_root into an absolute Path when possible."""
    if not target_path:
        return None
    try:
        p = Path(target_path).expanduser()
        if not p.is_absolute():
            if cwd:
                p = Path(cwd).expanduser() / p
            elif git_root is not None:
                p = git_root / p
        return p.resolve()
    except OSError:
        return None


def _git_head_blob_size(git_root: Path, rel_path: str) -> int | None:
    """Return byte size of HEAD:<rel_path> via git cat-file -s, or None if absent."""
    rel = _canonicalize_path(rel_path).lstrip("/")
    if not rel:
        return None
    try:
        proc = subprocess.run(
            ["git", "cat-file", "-s", f"HEAD:{rel}"],
            cwd=str(git_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        size = int(proc.stdout.strip())
    except ValueError:
        return None
    return size if size >= 0 else None


def _git_head_blob_text(git_root: Path, rel_path: str) -> str | None:
    """Return UTF-8 text of HEAD:<rel_path> via git show, or None if absent/unreadable."""
    rel = _canonicalize_path(rel_path).lstrip("/")
    if not rel:
        return None
    try:
        proc = subprocess.run(
            ["git", "show", f"HEAD:{rel}"],
            cwd=str(git_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _path_matches_any(
    candidate: str,
    pool: set[str],
    *,
    git_root: Path | None = None,
    cwd: str = "",
) -> bool:
    """Return True when candidate refers to the same file as any entry in pool."""
    if not candidate or not pool:
        return False
    canon = _canonicalize_path(candidate)
    if canon in pool:
        return True
    abs_p = _resolve_target_abs_path(candidate, cwd=cwd, git_root=git_root)
    abs_canon = _canonicalize_path(str(abs_p)) if abs_p is not None else ""
    if abs_canon and abs_canon in pool:
        return True
    for item in pool:
        if _paths_refer_to_same_file(canon, item, git_root):
            return True
        if abs_canon and _paths_refer_to_same_file(abs_canon, item, git_root):
            return True
    return False


def _cached_git_head_blob_size(
    git_root: Path,
    rel_path: str,
    cache: dict[str, int | None],
) -> int | None:
    """Memoized wrapper around _git_head_blob_size keyed by canonical repo-relative path."""
    rel = _canonicalize_path(rel_path).lstrip("/")
    if not rel:
        return None
    if rel not in cache:
        cache[rel] = _git_head_blob_size(git_root, rel)
    return cache[rel]


def _is_existing_python_monolith(
    path_str: str,
    *,
    git_root: Path | None,
    cwd: str,
    session_created_paths: set[str],
    head_size_cache: dict[str, int | None],
) -> bool:
    """Return True when path_str targets an existing >= 100 KB Python source monolith."""
    canon = _canonicalize_path(path_str)
    if not canon or Path(canon).suffix.lower() != ".py":
        return False
    if _is_diff_churn_exempt_path(canon, cwd=cwd):
        return False

    abs_p = _resolve_target_abs_path(path_str, cwd=cwd, git_root=git_root)
    disk_size = 0
    if abs_p is not None:
        try:
            if abs_p.is_file():
                disk_size = int(abs_p.stat().st_size)
        except OSError:
            disk_size = 0

    if git_root is not None:
        rel = _repo_relative_path(str(abs_p) if abs_p is not None else path_str, git_root)
        if rel:
            head_size = _cached_git_head_blob_size(git_root, rel, head_size_cache)
            if head_size is not None:
                return max(head_size, disk_size) >= _PYTHON_MONOLITH_MIN_BYTES

    if _path_matches_any(canon, session_created_paths, git_root=git_root, cwd=cwd):
        return False
    return disk_size >= _PYTHON_MONOLITH_MIN_BYTES


def _is_newly_created_python_submodule(
    path_str: str,
    *,
    git_root: Path | None,
    cwd: str,
    session_created_paths: set[str],
    head_size_cache: dict[str, int | None],
) -> bool:
    """Return True when path_str is a newly created .py submodule (absent from HEAD or disk)."""
    canon = _canonicalize_path(path_str)
    if not canon or Path(canon).suffix.lower() != ".py":
        return False
    if _is_diff_churn_exempt_path(canon, cwd=cwd):
        return False

    abs_p = _resolve_target_abs_path(path_str, cwd=cwd, git_root=git_root)
    in_session_created = _path_matches_any(
        canon, session_created_paths, git_root=git_root, cwd=cwd
    )

    if git_root is not None:
        rel = _repo_relative_path(str(abs_p) if abs_p is not None else path_str, git_root)
        if rel:
            head_size = _cached_git_head_blob_size(git_root, rel, head_size_cache)
            if head_size is not None:
                return False
            if abs_p is not None and not abs_p.exists():
                return True
            if in_session_created:
                return True
            if abs_p is not None:
                try:
                    return abs_p.is_file() and abs_p.stat().st_size < _PYTHON_MONOLITH_MIN_BYTES
                except OSError:
                    return False
            return False

    if abs_p is not None and not abs_p.exists():
        return True
    return in_session_created


def _discover_existing_python_monoliths(
    *,
    target_abs: Path | None,
    git_root: Path | None,
    cwd: str,
    session_created_paths: set[str],
    dirty_files: set[str],
    head_size_cache: dict[str, int | None],
) -> list[tuple[Path, str]]:
    """Discover existing >= 100 KB Python monoliths as (abs_path, repo_rel_or_empty) pairs."""
    found: list[tuple[Path, str]] = []
    seen_abs: set[str] = set()

    def _consider(abs_cand: Path, rel: str = "") -> None:
        if abs_cand.suffix.lower() != ".py":
            return
        try:
            resolved = abs_cand.resolve()
        except OSError:
            return
        key = _canonicalize_path(str(resolved))
        if not key or key in seen_abs:
            return
        seen_abs.add(key)
        check_ref = rel or key
        if _is_diff_churn_exempt_path(check_ref, cwd=cwd):
            return
        disk_size = 0
        try:
            if resolved.is_file():
                disk_size = int(resolved.stat().st_size)
        except OSError:
            disk_size = 0
        if git_root is not None and rel:
            head_size = _cached_git_head_blob_size(git_root, rel, head_size_cache)
            if head_size is not None:
                if max(head_size, disk_size) >= _PYTHON_MONOLITH_MIN_BYTES:
                    found.append((resolved, rel))
                return
        if _path_matches_any(key, session_created_paths, git_root=git_root, cwd=cwd):
            return
        if disk_size >= _PYTHON_MONOLITH_MIN_BYTES:
            found.append((resolved, rel))

    if git_root is not None:
        for rel_d in sorted(dirty_files):
            if rel_d.lower().endswith(".py"):
                _consider(git_root / rel_d, rel_d)
        try:
            proc = subprocess.run(
                ["git", "ls-files", "-z", "--", "*.py"],
                cwd=str(git_root),
                capture_output=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode == 0:
                checked = 0
                for raw_rel in proc.stdout.split(b"\x00"):
                    if not raw_rel:
                        continue
                    rel_s = _canonicalize_path(raw_rel.decode("utf-8", errors="replace"))
                    if not rel_s or not rel_s.lower().endswith(".py"):
                        continue
                    checked += 1
                    if checked > _MONOLITH_DISCOVERY_MAX_FILES:
                        break
                    cand_p = git_root / rel_s
                    try:
                        if cand_p.is_file() and cand_p.stat().st_size >= _PYTHON_MONOLITH_MIN_BYTES:
                            _consider(cand_p, rel_s)
                    except OSError:
                        continue
        except (OSError, subprocess.SubprocessError):
            pass

    scan_dirs: list[Path] = []
    if target_abs is not None:
        p1 = target_abs.parent
        if p1.is_dir():
            scan_dirs.append(p1)
        p2 = p1.parent
        if p2 != p1 and p2.is_dir() and p2.name not in _UNSAFE_SCAN_PARENT_NAMES:
            scan_dirs.append(p2)
    if git_root is None and cwd:
        cwd_p = Path(cwd).expanduser()
        if cwd_p.is_dir() and cwd_p.name not in _UNSAFE_SCAN_PARENT_NAMES:
            scan_dirs.append(cwd_p)

    walked = 0
    seen_dirs: set[str] = set()
    for root_dir in scan_dirs:
        try:
            root_res = root_dir.resolve()
        except OSError:
            continue
        root_key = _canonicalize_path(str(root_res))
        if root_key in seen_dirs:
            continue
        seen_dirs.add(root_key)
        for cur_root, dirnames, filenames in os.walk(str(root_res)):
            dirnames[:] = [
                d for d in dirnames if d not in _MONOLITH_SKIP_DIRS and not d.startswith(".")
            ]
            for fname in filenames:
                if not fname.lower().endswith(".py"):
                    continue
                walked += 1
                if walked > _MONOLITH_DISCOVERY_MAX_FILES:
                    break
                cand_p = Path(cur_root) / fname
                rel = _repo_relative_path(str(cand_p), git_root) if git_root is not None else ""
                _consider(cand_p, rel)
            if walked > _MONOLITH_DISCOVERY_MAX_FILES:
                break
        if walked > _MONOLITH_DISCOVERY_MAX_FILES:
            break

    return found


def _count_source_lines_for_overlap(text: str) -> tuple[Counter[str], Counter[str]]:
    """Split text into (substantive_line_counts, short_line_counts) after stripping whitespace."""
    subst: Counter[str] = Counter()
    short: Counter[str] = Counter()
    for raw_line in text.splitlines():
        norm = raw_line.strip()
        if not norm:
            continue
        if len(norm) >= _MONOLITH_VERBATIM_MIN_LINE_CHARS:
            subst[norm] += 1
        else:
            short[norm] += 1
    return subst, short


def _build_monolith_verbatim_line_pools(
    monoliths: list[tuple[Path, str]],
    *,
    git_root: Path | None,
    dirty_files: set[str],
) -> tuple[Counter[str], Counter[str]]:
    """Build combined multiset pools of substantive and short lines across existing >= 100 KB monoliths."""
    total_subst: Counter[str] = Counter()
    total_short: Counter[str] = Counter()
    for abs_p, rel in monoliths:
        disk_subst: Counter[str] = Counter()
        disk_short: Counter[str] = Counter()
        try:
            if abs_p.is_file() and abs_p.stat().st_size <= 8_388_608:
                disk_subst, disk_short = _count_source_lines_for_overlap(
                    abs_p.read_text(encoding="utf-8", errors="replace")
                )
        except OSError:
            pass

        head_subst: Counter[str] = Counter()
        head_short: Counter[str] = Counter()
        if git_root is not None and rel and rel in dirty_files:
            head_txt = _git_head_blob_text(git_root, rel)
            if head_txt:
                head_subst, head_short = _count_source_lines_for_overlap(head_txt)

        # Union via element-wise max per monolith so unmodified lines are never double-counted.
        total_subst += disk_subst | head_subst
        total_short += disk_short | head_short
    return total_subst, total_short


def _consume_verbatim_overlap_lines(
    text: str,
    subst_pool: Counter[str],
    short_pool: Counter[str],
) -> int:
    """Count and consume lines in text that match verbatim against monolith multiset pools."""
    if not text or not subst_pool:
        return 0
    norm_lines = [line.strip() for line in text.splitlines()]
    n = len(norm_lines)
    if n == 0:
        return 0

    matched_subst = [False] * n
    subst_hits: Counter[str] = Counter()
    matched_subst_count = 0
    for idx, norm in enumerate(norm_lines):
        if len(norm) >= _MONOLITH_VERBATIM_MIN_LINE_CHARS:
            avail = subst_pool.get(norm, 0) - subst_hits.get(norm, 0)
            if avail > 0:
                matched_subst[idx] = True
                subst_hits[norm] += 1
                matched_subst_count += 1

    if matched_subst_count < _MONOLITH_VERBATIM_MIN_MATCHED_LINES:
        return 0

    for norm, cnt in subst_hits.items():
        subst_pool[norm] -= cnt
        if subst_pool[norm] <= 0:
            del subst_pool[norm]

    total_matched = matched_subst_count
    for idx, norm in enumerate(norm_lines):
        if matched_subst[idx] or len(norm) >= _MONOLITH_VERBATIM_MIN_LINE_CHARS:
            continue
        has_before = False
        for j in range(idx - 1, max(-1, idx - 4), -1):
            if matched_subst[j]:
                has_before = True
                break
            if len(norm_lines[j]) >= _MONOLITH_VERBATIM_MIN_LINE_CHARS:
                break
        has_after = False
        for j in range(idx + 1, min(n, idx + 4)):
            if matched_subst[j]:
                has_after = True
                break
            if len(norm_lines[j]) >= _MONOLITH_VERBATIM_MIN_LINE_CHARS:
                break
        if not norm:
            if has_before and has_after:
                total_matched += 1
            continue
        if short_pool.get(norm, 0) > 0 and (
            (has_before and has_after) or (idx > 0 and matched_subst[idx - 1])
        ):
            short_pool[norm] -= 1
            if short_pool[norm] <= 0:
                del short_pool[norm]
            total_matched += 1
    return total_matched


def _extract_proposed_full_text(call_args: dict[str, Any]) -> str:
    """Extract full-file content from write_file/Write/write_to_file arguments, if present."""
    for key in ("Content", "CodeContent", "content"):
        val = call_args.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


def _simulate_edit_text(base_text: str, call_args: dict[str, Any]) -> str:
    """Apply proposed edit/write arguments in memory to estimate post-edit file content."""
    full_txt = _extract_proposed_full_text(call_args)
    if full_txt:
        return (base_text + full_txt) if bool(call_args.get("Append")) else full_txt
    out = base_text
    edits = call_args.get("Edits") or call_args.get("ReplacementChunks")
    if isinstance(edits, list):
        for item in edits:
            if not isinstance(item, dict):
                continue
            old_s = str(item.get("Target") or item.get("TargetContent") or item.get("old_string") or "")
            new_s = str(
                item.get("Replacement") or item.get("ReplacementContent") or item.get("new_string") or ""
            )
            if old_s and old_s in out:
                out = out.replace(old_s, new_s)
            elif new_s:
                out = f"{out}\n{new_s}" if out else new_s
        return out
    old_s = str(
        call_args.get("Target")
        or call_args.get("TargetContent")
        or call_args.get("old_string")
        or ""
    )
    new_s = str(
        call_args.get("Replacement")
        or call_args.get("ReplacementContent")
        or call_args.get("new_string")
        or ""
    )
    if old_s and old_s in out:
        return out.replace(old_s, new_s)
    if new_s:
        return f"{out}\n{new_s}" if out else new_s
    return out


def _collect_git_working_tree_diff_detail(
    git_root: Path,
) -> tuple[int, dict[str, int], set[str], dict[str, tuple[int, int]]] | None:
    """Return (net_source_loc, per_file_churn, dirty_files, per_file_add_del) from git diff --numstat HEAD."""
    try:
        proc = subprocess.run(
            ["git", "diff", "--numstat", "--no-renames", "HEAD", "--"],
            cwd=str(git_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None

    git_root_str = str(git_root)
    git_net_source = 0
    file_churn: dict[str, int] = {}
    dirty_files: set[str] = set()
    file_add_del: dict[str, tuple[int, int]] = {}
    for row in proc.stdout.splitlines():
        parts = row.split("\t", 2)
        if len(parts) != 3 or parts[0] == "-" or parts[1] == "-":
            continue
        try:
            a_loc = int(parts[0])
            d_loc = int(parts[1])
        except ValueError:
            continue
        rel_f = _canonicalize_path(parts[2].strip())
        if not rel_f or _is_diff_churn_exempt_path(rel_f, cwd=git_root_str):
            continue
        if not _is_locked_test_path(rel_f):
            git_net_source += a_loc - d_loc
        file_churn[rel_f] = file_churn.get(rel_f, 0) + a_loc + d_loc
        prev_a, prev_d = file_add_del.get(rel_f, (0, 0))
        file_add_del[rel_f] = (prev_a + a_loc, prev_d + d_loc)
        dirty_files.add(rel_f)
    return git_net_source, file_churn, dirty_files, file_add_del


def _collect_git_working_tree_diff_stats(
    git_root: Path,
) -> tuple[int, dict[str, int], set[str]] | None:
    """Return (net_source_loc, per_file_churn, dirty_files) from git diff --numstat HEAD."""
    detail = _collect_git_working_tree_diff_detail(git_root)
    if detail is None:
        return None
    git_net_source, file_churn, dirty_files, _ = detail
    return git_net_source, file_churn, dirty_files


def _read_state_hmac_key_bytes(key_path: Path) -> bytes | None:
    """Read and validate an existing hex-encoded 32-byte HMAC key, rejecting symlinks."""
    try:
        if key_path.is_symlink() or not key_path.is_file():
            return None
        raw_text = key_path.read_text(encoding="utf-8").strip()
        if len(raw_text) < 64:
            return None
        key_bytes = bytes.fromhex(raw_text)
        return key_bytes if len(key_bytes) >= 32 else None
    except (OSError, ValueError):
        return None


def _load_or_create_state_hmac_key(*, create: bool) -> bytes | None:
    """Load the out-of-band 0600 HMAC key, creating it atomically if create=True and absent."""
    key_path = state_hmac_key_path()
    try:
        if key_path.is_symlink():
            return None
    except OSError:
        return None

    if key_path.is_file():
        return _read_state_hmac_key_bytes(key_path)
    if not create:
        return None

    try:
        parent = key_path.parent
        parent_existed = parent.exists()
        parent.mkdir(parents=True, exist_ok=True)
        if not parent_existed or parent.name == "eutectic":
            with contextlib.suppress(OSError):
                os.chmod(parent, 0o700)
    except OSError:
        return None

    key_bytes = secrets.token_bytes(32)
    key_hex = f"{key_bytes.hex()}\n"
    tmp_name = ""
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{key_path.name}_",
            suffix=".tmp",
            dir=str(key_path.parent),
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(key_hex)
            fh.flush()
        with contextlib.suppress(OSError):
            os.chmod(tmp_name, 0o600)

        try:
            os.link(tmp_name, key_path)
            with contextlib.suppress(OSError):
                os.chmod(key_path, 0o600)
            return key_bytes
        except FileExistsError:
            return _read_state_hmac_key_bytes(key_path)
        except OSError:
            # Fallback for filesystems without hard-link support.
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            try:
                excl_fd = os.open(str(key_path), flags, 0o600)
                with os.fdopen(excl_fd, "w", encoding="utf-8") as efh:
                    efh.write(key_hex)
                    efh.flush()
                with contextlib.suppress(OSError):
                    os.chmod(key_path, 0o600)
                return key_bytes
            except FileExistsError:
                return _read_state_hmac_key_bytes(key_path)
            except OSError:
                return None
    except OSError:
        return None
    finally:
        if tmp_name:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)


def _canonical_worker_diff_baseline_payload(
    *,
    conversation_id: str,
    repo_root: str,
    baseline_net_source_loc: int,
    baseline_file_churn: dict[str, int],
    baseline_dirty_files: list[str],
    created_at_epoch: int | float,
) -> bytes:
    """Serialize baseline snapshot fields into deterministic canonical JSON bytes for HMAC."""
    payload = {
        "conversation_id": conversation_id,
        "repo_root": repo_root,
        "baseline_net_source_loc": baseline_net_source_loc,
        "baseline_file_churn": {k: baseline_file_churn[k] for k in sorted(baseline_file_churn)},
        "baseline_dirty_files": sorted(baseline_dirty_files),
        "created_at_epoch": created_at_epoch,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )


def _compute_worker_diff_baseline_hmac(
    key: bytes,
    *,
    conversation_id: str,
    repo_root: str,
    baseline_net_source_loc: int,
    baseline_file_churn: dict[str, int],
    baseline_dirty_files: list[str],
    created_at_epoch: int | float,
) -> str:
    """Compute hex-encoded HMAC-SHA256 over the canonical baseline snapshot fields."""
    msg = _canonical_worker_diff_baseline_payload(
        conversation_id=conversation_id,
        repo_root=repo_root,
        baseline_net_source_loc=baseline_net_source_loc,
        baseline_file_churn=baseline_file_churn,
        baseline_dirty_files=baseline_dirty_files,
        created_at_epoch=created_at_epoch,
    )
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _worker_diff_baseline_path(conv_id: str, repo_root: Path) -> Path:
    """Return the deterministic cache path for a (conversation_id, repo_root) baseline snapshot."""
    try:
        resolved_root = str(repo_root.resolve())
    except OSError:
        resolved_root = str(repo_root)
    digest = hashlib.sha256(f"{conv_id}\0{resolved_root}".encode("utf-8", "ignore")).hexdigest()[:24]
    return worker_diff_baselines_dir() / f"{digest}.json"


def _read_worker_diff_baseline_file(
    baseline_path: Path,
    conv_id: str,
    repo_root: Path,
) -> tuple[bool, dict[str, Any] | None]:
    """Read and HMAC-verify an existing baseline file; fail closed on missing/invalid signature."""
    try:
        if baseline_path.is_symlink():
            return True, None
    except OSError:
        return True, None
    if not baseline_path.is_file():
        return False, None
    try:
        resolved_root = str(repo_root.resolve())
    except OSError:
        resolved_root = str(repo_root)
    try:
        raw = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True, None
    if not isinstance(raw, dict):
        return True, None
    if raw.get("conversation_id") != conv_id or raw.get("repo_root") != resolved_root:
        return True, None
    raw_net = raw.get("baseline_net_source_loc")
    raw_churn = raw.get("baseline_file_churn")
    raw_dirty = raw.get("baseline_dirty_files")
    raw_created_epoch = raw.get("created_at_epoch")
    raw_sig = raw.get("hmac_sha256")
    if (
        not isinstance(raw_net, int)
        or isinstance(raw_net, bool)
        or not isinstance(raw_churn, dict)
        or not isinstance(raw_dirty, list)
        or not isinstance(raw_created_epoch, (int, float))
        or isinstance(raw_created_epoch, bool)
        or not math.isfinite(float(raw_created_epoch))
        or not isinstance(raw_sig, str)
        or not _HEX_SHA256_RE.match(raw_sig)
    ):
        return True, None
    norm_churn: dict[str, int] = {}
    for k, v in raw_churn.items():
        if not (isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and v >= 0):
            return True, None
        norm_key = _canonicalize_path(k)
        if not norm_key or norm_key != k:
            return True, None
        norm_churn[norm_key] = v
    norm_dirty_set: set[str] = set()
    for item in raw_dirty:
        if not isinstance(item, str) or not item.strip():
            return True, None
        norm_item = _canonicalize_path(item)
        if not norm_item or norm_item != item:
            return True, None
        norm_dirty_set.add(norm_item)
    norm_dirty = sorted(norm_dirty_set)
    if norm_dirty != raw_dirty:
        return True, None

    hmac_key = _load_or_create_state_hmac_key(create=False)
    if hmac_key is None:
        return True, None
    expected_sig = _compute_worker_diff_baseline_hmac(
        hmac_key,
        conversation_id=conv_id,
        repo_root=resolved_root,
        baseline_net_source_loc=raw_net,
        baseline_file_churn=norm_churn,
        baseline_dirty_files=norm_dirty,
        created_at_epoch=raw_created_epoch,
    )
    if not hmac.compare_digest(raw_sig, expected_sig):
        return True, None

    return True, {
        "conversation_id": conv_id,
        "repo_root": resolved_root,
        "baseline_net_source_loc": raw_net,
        "baseline_file_churn": norm_churn,
        "baseline_dirty_files": norm_dirty,
        "created_at_epoch": raw_created_epoch,
        "created_at": raw.get("created_at", raw_created_epoch),
        "hmac_sha256": raw_sig,
    }


def _prune_worker_diff_baselines(
    baselines_dir: Path,
    keep_path: Path,
    now: float,
) -> None:
    """Remove expired or excess baseline snapshot files so cache stays bounded."""
    try:
        entries: list[tuple[float, Path]] = []
        for cand in baselines_dir.glob("*.json"):
            if cand == keep_path:
                continue
            try:
                st = cand.stat()
            except OSError:
                continue
            if (now - st.st_mtime) > _WORKER_DIFF_BASELINE_TTL_SECONDS:
                with contextlib.suppress(OSError):
                    cand.unlink()
                continue
            entries.append((st.st_mtime, cand))
        max_others = max(0, _WORKER_DIFF_BASELINE_MAX_FILES - 1)
        if len(entries) > max_others:
            entries.sort(key=lambda item: item[0])
            for _, stale_path in entries[: len(entries) - max_others]:
                with contextlib.suppress(OSError):
                    stale_path.unlink()
    except OSError:
        pass


def _is_baseline_safe_readonly_tool(tool_name: str) -> bool:
    """Return True only for known non-mutating tools safe prior to baseline capture."""
    t = tool_name.strip()
    if not t:
        return False
    return t in _ALL_READ_TOOLS or _is_read_board_tool(t) or is_swarm_wait_tool(t)


def _parse_transcript_for_diff_guard(
    transcript_path: str,
) -> tuple[list[dict[str, Any]], bool, bool, dict[str, tuple[bool, str]]] | None:
    """Load transcript JSONL rows and result indices; return None on unreadable file."""
    if not transcript_path:
        return [], False, False, {}
    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    target_tr = full_p if full_p.is_file() else p
    if not target_tr.is_file():
        return [], False, False, {}

    parsed_rows: list[dict[str, Any]] = []
    try:
        with target_tr.open("r", encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    parsed_rows.append(obj)
    except OSError:
        return None

    has_generic_rows = False
    has_tool_result_rows = False
    cc_results: dict[str, tuple[bool, str]] = {}
    for obj in parsed_rows:
        row_type = str(obj.get("type") or "").strip()
        row_type_up = row_type.upper()
        if row_type_up == "GENERIC":
            has_generic_rows = True
            continue
        if row_type_up in ("TOOL_RESULT", "TOOL_OUTPUT"):
            has_tool_result_rows = True
            continue
        raw_msg = obj.get("message")
        msg_scan: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role_scan = str(msg_scan.get("role") or "").strip().lower()
        if role_scan == "user" or row_type == "user":
            content_scan = msg_scan.get("content")
            if isinstance(content_scan, list):
                for blk in content_scan:
                    if (
                        isinstance(blk, dict)
                        and str(blk.get("type") or "").strip().lower() == "tool_result"
                    ):
                        tid = str(blk.get("tool_use_id") or "").strip()
                        if tid:
                            res_txt = _expand_truncated_tool_output(
                                _flatten_content_text(blk.get("content"))
                            )
                            cc_results[tid] = (bool(blk.get("is_error")), res_txt)

    has_result_rows = has_generic_rows or has_tool_result_rows or bool(cc_results)
    return parsed_rows, has_generic_rows, has_result_rows, cc_results


def _transcript_allows_new_diff_baseline(
    parsed_rows: list[dict[str, Any]],
    has_generic_rows: bool,
    has_result_rows: bool,
    cc_results: dict[str, tuple[bool, str]],
) -> bool:
    """Return True iff transcript proves zero prior completed mutating/unverified turns."""
    pending_ag_calls: list[tuple[str, dict[str, Any]]] = []
    pending_ag_idx = 0
    pending_tool_calls: deque[tuple[str, str]] = deque()

    for row_idx, obj in enumerate(parsed_rows):
        row_type = str(obj.get("type") or "").strip()
        row_type_up = row_type.upper()
        if row_type_up == "CHECKPOINT":
            return False
        if row_type_up in ("USER_INPUT", "SYSTEM_MESSAGE"):
            pending_ag_calls = []
            pending_ag_idx = 0
            pending_tool_calls.clear()
            continue
        if row_type_up == "GENERIC":
            paired_tool = ""
            if pending_ag_idx < len(pending_ag_calls):
                paired_tool = pending_ag_calls[pending_ag_idx][0]
            pending_ag_idx += 1
            if not _is_baseline_safe_readonly_tool(paired_tool):
                return False
            continue
        if row_type_up in ("TOOL_RESULT", "TOOL_OUTPUT"):
            res_tid = str(
                obj.get("tool_call_id")
                or obj.get("tool_use_id")
                or obj.get("call_id")
                or obj.get("id")
                or ""
            ).strip()
            pt_name = ""
            matched_pending = False
            if res_tid:
                for p_idx, (cand_tid, cand_name) in enumerate(pending_tool_calls):
                    if cand_tid == res_tid:
                        pt_name = cand_name
                        del pending_tool_calls[p_idx]
                        matched_pending = True
                        break
            if not matched_pending and pending_tool_calls:
                _, pt_name = pending_tool_calls.popleft()
            if not pt_name:
                pt_name = str(obj.get("tool_name") or obj.get("name") or "").strip()
            if not _is_baseline_safe_readonly_tool(pt_name):
                return False
            continue

        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()
        if role == "user" or row_type == "user":
            pending_ag_calls = []
            pending_ag_idx = 0
            pending_tool_calls.clear()
            continue
        if row_type_up == "PLANNER_RESPONSE":
            calls = _extract_row_tool_calls(obj)
            pending_ag_calls = list(calls)
            pending_ag_idx = 0
            if _is_inflight_antigravity_planner_row(parsed_rows, row_idx, has_generic_rows):
                continue
            if not calls:
                return False
            if not has_result_rows:
                for tname, _ in calls:
                    if not _is_baseline_safe_readonly_tool(tname):
                        return False
            continue
        if row_type_up == "TOOL_CALL":
            items = _extract_tool_call_items_with_ids(obj)
            for tid, tname, _ in items:
                pending_tool_calls.append((tid, tname))
            if not has_result_rows and row_idx < len(parsed_rows) - 1:
                for _, tname, _ in items:
                    if not _is_baseline_safe_readonly_tool(tname):
                        return False
            continue
        if role == "assistant" or row_type == "assistant":
            content_asst = msg.get("content")
            if isinstance(content_asst, list):
                has_tool_use = False
                for blk in content_asst:
                    if not isinstance(blk, dict):
                        continue
                    if str(blk.get("type") or "").strip().lower() != "tool_use":
                        continue
                    has_tool_use = True
                    tname = str(blk.get("name") or "").strip()
                    tid = str(blk.get("id") or "").strip()
                    completed = (tid in cc_results) if tid else (not has_result_rows)
                    if completed and not _is_baseline_safe_readonly_tool(tname):
                        return False
                if not has_tool_use and row_idx < len(parsed_rows) - 1:
                    return False
            elif row_idx < len(parsed_rows) - 1:
                return False
    return True


def _resolve_or_capture_worker_diff_baseline(
    conv_id: str,
    git_root: Path,
    *,
    parsed_rows: list[dict[str, Any]],
    has_generic_rows: bool,
    has_result_rows: bool,
    cc_results: dict[str, tuple[bool, str]],
    current_stats: tuple[int, dict[str, int], set[str]] | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Load an existing baseline or record a Turn-0 baseline if zero mutating tools completed."""
    if not conv_id:
        return None
    baseline_path = _worker_diff_baseline_path(conv_id, git_root)
    exists, loaded = _read_worker_diff_baseline_file(baseline_path, conv_id, git_root)
    if exists:
        return loaded

    if not _transcript_allows_new_diff_baseline(
        parsed_rows, has_generic_rows, has_result_rows, cc_results
    ):
        return None

    stats = current_stats if current_stats is not None else _collect_git_working_tree_diff_stats(git_root)
    if stats is None:
        return None
    base_net, base_churn, base_dirty = stats
    cur_now = time.time() if now is None else now
    try:
        resolved_root = str(git_root.resolve())
    except OSError:
        resolved_root = str(git_root)
    hmac_key = _load_or_create_state_hmac_key(create=True)
    if hmac_key is None:
        return None
    norm_churn = {
        _canonicalize_path(k): v
        for k, v in base_churn.items()
        if _canonicalize_path(k) and isinstance(v, int) and not isinstance(v, bool) and v >= 0
    }
    norm_dirty = sorted({_canonicalize_path(item) for item in base_dirty if _canonicalize_path(item)})
    sig = _compute_worker_diff_baseline_hmac(
        hmac_key,
        conversation_id=conv_id,
        repo_root=resolved_root,
        baseline_net_source_loc=base_net,
        baseline_file_churn=norm_churn,
        baseline_dirty_files=norm_dirty,
        created_at_epoch=cur_now,
    )
    snapshot: dict[str, Any] = {
        "version": 2,
        "conversation_id": conv_id,
        "repo_root": resolved_root,
        "created_at_epoch": cur_now,
        "created_at": cur_now,
        "baseline_net_source_loc": base_net,
        "baseline_file_churn": norm_churn,
        "baseline_dirty_files": norm_dirty,
        "hmac_sha256": sig,
    }
    try:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(baseline_path.parent, 0o700)
        atomic_write_json(baseline_path, snapshot)
        with contextlib.suppress(OSError):
            os.chmod(baseline_path, 0o600)
        _prune_worker_diff_baselines(baseline_path.parent, baseline_path, cur_now)
    except OSError:
        return None
    return snapshot


def ensure_worker_diff_baseline(
    conv_id: str,
    transcript_path: str,
    *,
    target_path: str = "",
    cwd: str = "",
    workspace_paths: Sequence[str] = (),
    now: float | None = None,
) -> dict[str, Any] | None:
    """Capture or return a Turn-0 dirty-working-tree baseline for a worker session."""
    effective_conv_id = _resolve_worker_baseline_conv_id(conv_id, transcript_path)
    if not effective_conv_id:
        return None
    if not is_swarm_or_kernel_transcript(transcript_path, cwd=cwd):
        return None
    git_root = _resolve_git_root_for_worker(
        target_path=target_path,
        cwd=cwd,
        workspace_paths=workspace_paths,
    )
    if git_root is None:
        return None

    baseline_path = _worker_diff_baseline_path(effective_conv_id, git_root)
    exists, loaded = _read_worker_diff_baseline_file(baseline_path, effective_conv_id, git_root)
    if exists:
        return loaded

    parsed = _parse_transcript_for_diff_guard(transcript_path)
    if parsed is None:
        return None
    parsed_rows, has_generic_rows, has_result_rows, cc_results = parsed
    return _resolve_or_capture_worker_diff_baseline(
        effective_conv_id,
        git_root,
        parsed_rows=parsed_rows,
        has_generic_rows=has_generic_rows,
        has_result_rows=has_result_rows,
        cc_results=cc_results,
        now=now,
    )


def check_worker_diff_blast_radius(
    args: dict[str, Any],
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
    *,
    conv_id: str = "",
    cwd: str = "",
) -> dict[str, Any] | None:
    """Circuit-break runaway diff blast radius or single-file thrash on ALL workers (including builder_xhigh/[ratchet])."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    if (
        th.max_worker_diff_net_loc <= 0
        and th.max_worker_single_file_edits <= 0
        and th.max_worker_single_file_churn <= 0
    ):
        return None
    if not transcript_path:
        return None

    turn_flags = extract_turn_flags(last_input)
    if turn_flags & (BYPASS_TURN_FLAGS | LARGE_DIFF_OVERRIDE_FLAGS | LONG_WORKER_OVERRIDE_FLAGS):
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
    if _is_diff_churn_exempt_path(normalized_target, cwd=cwd):
        return None

    if not is_swarm_or_kernel_transcript(transcript_path, cwd=cwd):
        return None

    # Check worker header / latest wakeup for [allow-large-diff] or [allow-long-worker]
    head_text = _read_worker_header_text(transcript_path)
    header_tags, _ = _extract_header_role_tags(head_text)
    override_flags = LARGE_DIFF_OVERRIDE_FLAGS | LONG_WORKER_OVERRIDE_FLAGS
    if header_tags & override_flags:
        return None
    worker_name = _extract_worker_name_from_header(head_text)
    worker_conv_id = _transcript_conv_id(transcript_path)
    effective_conv_id = _resolve_worker_baseline_conv_id(conv_id, transcript_path)

    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    target_tr = full_p if full_p.is_file() else p
    if not target_tr.is_file():
        return None

    parsed = _parse_transcript_for_diff_guard(transcript_path)
    if parsed is None:
        return None
    parsed_rows, has_generic_rows, has_result_rows, cc_results = parsed

    latest_override = False
    saw_turn = False
    pending_ag_calls: list[tuple[str, dict[str, Any]]] = []
    pending_ag_idx = 0
    pending_tool_calls: deque[tuple[str, str, dict[str, Any]]] = deque()
    cc_tool_names: dict[str, str] = {}
    seen_coord_seqs: set[int] = set()
    same_file_edits = 0
    same_file_non_shrinking_edits = 0
    per_file_churn: dict[str, int] = {}
    per_file_add: dict[str, int] = {}
    per_file_del: dict[str, int] = {}
    per_file_net: dict[str, int] = {}
    seen_edit_paths: set[str] = set()
    session_created_paths: set[str] = set()
    session_created_texts: dict[str, str] = {}
    target_base = Path(normalized_target).name

    def _record_edit_call(tool_name: str, call_args: dict[str, Any]) -> None:
        nonlocal same_file_edits, same_file_non_shrinking_edits
        ep = _canonicalize_path(
            str(
                call_args.get("Path")
                or call_args.get("TargetFile")
                or call_args.get("file_path")
                or call_args.get("notebook_path")
                or call_args.get("path")
                or ""
            )
        )
        if not ep or _is_diff_churn_exempt_path(ep, cwd=cwd):
            return
        add_l, del_l = _estimate_edit_arg_delta(call_args)
        is_first_touch = ep not in seen_edit_paths
        seen_edit_paths.add(ep)
        is_full_write = tool_name in ("write_file", "Write", "write_to_file") and not bool(
            call_args.get("Append")
        )
        if is_first_touch and is_full_write and Path(ep).suffix.lower() == ".py":
            session_created_paths.add(ep)
        if ep in session_created_paths:
            prev_txt = session_created_texts.get(ep, "")
            session_created_texts[ep] = _simulate_edit_text(prev_txt, call_args)
        per_file_churn[ep] = per_file_churn.get(ep, 0) + add_l + del_l
        per_file_add[ep] = per_file_add.get(ep, 0) + add_l
        per_file_del[ep] = per_file_del.get(ep, 0) + del_l
        if not _is_locked_test_path(ep):
            per_file_net[ep] = per_file_net.get(ep, 0) + (add_l - del_l)
        if normalized_target and (ep == normalized_target or Path(ep).name == target_base):
            same_file_edits += 1
            if add_l >= del_l:
                same_file_non_shrinking_edits += 1

    for row_idx, obj in enumerate(parsed_rows):
        row_type = str(obj.get("type") or "").strip()
        row_type_up = row_type.upper()
        if row_type_up == "CHECKPOINT":
            pending_ag_calls = []
            pending_ag_idx = 0
            pending_tool_calls.clear()
            continue
        if row_type_up in ("USER_INPUT", "SYSTEM_MESSAGE"):
            pending_ag_calls = []
            pending_ag_idx = 0
            pending_tool_calls.clear()
            txt = _flatten_content_text(obj.get("content"))
            if txt:
                sys_override = _extract_system_message_override(
                    txt,
                    override_flags,
                    is_initial_turn=not saw_turn,
                    worker_name=worker_name,
                    worker_conv_id=worker_conv_id,
                )
                if sys_override is True:
                    latest_override = True
            continue
        if row_type_up == "GENERIC":
            paired_tool = ""
            paired_args: dict[str, Any] = {}
            if pending_ag_idx < len(pending_ag_calls):
                paired_tool, paired_args = pending_ag_calls[pending_ag_idx]
            pending_ag_idx += 1
            status_up = str(obj.get("status") or "").strip().upper()
            res_txt = _expand_truncated_tool_output(_flatten_content_text(obj.get("content")))
            is_err = status_up == "ERROR" or _is_failed_edit_result_text(res_txt)
            if _is_read_board_tool(paired_tool) and not is_err:
                board_override = _extract_coordinator_board_override(
                    res_txt,
                    override_flags,
                    seen_coord_seqs,
                    worker_name=worker_name,
                )
                if board_override is True:
                    latest_override = True
            elif paired_tool in _ALL_EDIT_TOOLS and not is_err:
                _record_edit_call(paired_tool, paired_args)
            continue
        if row_type_up in ("TOOL_RESULT", "TOOL_OUTPUT"):
            res_tid = str(
                obj.get("tool_call_id")
                or obj.get("tool_use_id")
                or obj.get("call_id")
                or obj.get("id")
                or ""
            ).strip()
            pt_name = ""
            pt_args: dict[str, Any] = {}
            matched_pending = False
            if res_tid:
                for p_idx, (cand_tid, cand_name, cand_args) in enumerate(pending_tool_calls):
                    if cand_tid == res_tid:
                        pt_name = cand_name
                        pt_args = cand_args
                        del pending_tool_calls[p_idx]
                        matched_pending = True
                        break
            if not matched_pending and pending_tool_calls:
                _, pt_name, pt_args = pending_tool_calls.popleft()
            if not pt_name:
                pt_name = str(obj.get("tool_name") or obj.get("name") or "").strip()
            status_up = str(obj.get("status") or "").strip().upper()
            raw_out = (
                obj.get("content")
                if "content" in obj
                else (obj.get("output") if "output" in obj else obj.get("result"))
            )
            res_txt = _expand_truncated_tool_output(_flatten_content_text(raw_out))
            is_err = (
                status_up in ("ERROR", "FAILED")
                or bool(obj.get("is_error"))
                or bool(obj.get("error"))
                or _is_failed_edit_result_text(res_txt)
            )
            if _is_read_board_tool(pt_name) and not is_err:
                board_override = _extract_coordinator_board_override(
                    res_txt,
                    override_flags,
                    seen_coord_seqs,
                    worker_name=worker_name,
                )
                if board_override is True:
                    latest_override = True
            elif pt_name in _ALL_EDIT_TOOLS and not is_err:
                _record_edit_call(pt_name, pt_args)
            continue
        raw_msg = obj.get("message")
        msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
        role = str(msg.get("role") or "").strip().lower()
        if role == "user" or row_type == "user":
            pending_ag_calls = []
            pending_ag_idx = 0
            pending_tool_calls.clear()
            content = msg.get("content")
            if isinstance(content, str):
                user_override = _extract_system_message_override(
                    content,
                    override_flags,
                    is_initial_turn=not saw_turn,
                    worker_name=worker_name,
                    worker_conv_id=worker_conv_id,
                )
                if user_override is True:
                    latest_override = True
            elif isinstance(content, list):
                has_tool_result = any(
                    isinstance(blk, dict)
                    and str(blk.get("type") or "").strip().lower() == "tool_result"
                    for blk in content
                )
                if has_tool_result:
                    board_override = _extract_cc_read_board_override(
                        content,
                        cc_tool_names,
                        override_flags,
                        seen_coord_seqs,
                        worker_name=worker_name,
                    )
                    if board_override is True:
                        latest_override = True
                else:
                    txt_parts = [
                        str(blk.get("text") or "")
                        for blk in content
                        if isinstance(blk, dict)
                        and str(blk.get("type") or "").strip().lower() == "text"
                    ]
                    joined = "\n".join(txt_parts)
                    if joined:
                        user_override = _extract_system_message_override(
                            joined,
                            override_flags,
                            is_initial_turn=not saw_turn,
                            worker_name=worker_name,
                            worker_conv_id=worker_conv_id,
                        )
                        if user_override is True:
                            latest_override = True
            continue
        if row_type_up == "PLANNER_RESPONSE":
            saw_turn = True
            calls = _extract_row_tool_calls(obj)
            pending_ag_calls = list(calls)
            pending_ag_idx = 0
            if _is_inflight_antigravity_planner_row(parsed_rows, row_idx, has_generic_rows):
                continue
            if not has_result_rows:
                for tname, call_args in calls:
                    if tname in _ALL_EDIT_TOOLS:
                        _record_edit_call(tname, call_args)
            continue
        if row_type_up == "TOOL_CALL":
            saw_turn = True
            for tid, tname, call_args in _extract_tool_call_items_with_ids(obj):
                pending_tool_calls.append((tid, tname, call_args))
            continue
        if role == "assistant" or row_type == "assistant":
            saw_turn = True
            _record_cc_tool_use_names(msg, cc_tool_names)
            content_asst = msg.get("content")
            if isinstance(content_asst, list):
                for blk in content_asst:
                    if not isinstance(blk, dict):
                        continue
                    if str(blk.get("type") or "").strip().lower() != "tool_use":
                        continue
                    tname = str(blk.get("name") or "").strip()
                    if tname not in _ALL_EDIT_TOOLS:
                        continue
                    raw_a = blk.get("input") if "input" in blk else blk.get("args")
                    call_args = _parse_args_dict(raw_a) or {}
                    tid = str(blk.get("id") or "").strip()
                    if tid:
                        if tid not in cc_results:
                            continue
                        cc_is_err, cc_res_txt = cc_results[tid]
                        if cc_is_err or _is_failed_edit_result_text(cc_res_txt):
                            continue
                        _record_edit_call(tname, call_args)
                    elif not has_result_rows:
                        _record_edit_call(tname, call_args)

    if latest_override:
        return None

    git_root = _resolve_git_root_for_worker(target_path=target_path, cwd=cwd)
    target_abs = _resolve_target_abs_path(target_path, cwd=cwd, git_root=git_root)
    cur_add_l, cur_del_l = _estimate_edit_arg_delta(args)
    head_size_cache: dict[str, int | None] = {}
    cur_file_add_del: dict[str, tuple[int, int]] = {}
    cur_dirty_files: set[str] = set()
    base_file_churn: dict[str, int] = {}
    target_rel = ""

    def _same_file(path_a: str, path_b: str) -> bool:
        if _paths_refer_to_same_file(path_a, path_b, git_root):
            return True
        if cwd:
            abs_a = _resolve_target_abs_path(path_a, cwd=cwd, git_root=git_root)
            abs_b = _resolve_target_abs_path(path_b, cwd=cwd, git_root=git_root)
            if abs_a is not None and abs_b is not None and abs_a == abs_b:
                return True
        return False

    def _canonical_file_key(path_str: str) -> str:
        abs_p = _resolve_target_abs_path(path_str, cwd=cwd, git_root=git_root)
        if git_root is not None:
            rel = _repo_relative_path(str(abs_p) if abs_p is not None else path_str, git_root)
            if rel:
                return f"rel:{rel}"
        if abs_p is not None:
            return f"abs:{_canonicalize_path(str(abs_p))}"
        return f"raw:{_canonicalize_path(path_str)}"

    target_file_key = _canonical_file_key(target_path)

    tr_acc_target_add = sum(
        add_v for ep, add_v in per_file_add.items() if _same_file(ep, normalized_target)
    )
    tr_acc_target_del = sum(
        del_v for ep, del_v in per_file_del.items() if _same_file(ep, normalized_target)
    )
    transcript_accepted_target_churn = sum(
        churn for ep, churn in per_file_churn.items() if _same_file(ep, normalized_target)
    )

    monolith_flag_cache: dict[str, bool] = {}
    new_py_flag_cache: dict[str, bool] = {}
    monolith_pools_cache: list[tuple[Counter[str], Counter[str]]] = []

    def _is_monolith_cached(path_str: str) -> bool:
        key = _canonical_file_key(path_str)
        if key not in monolith_flag_cache:
            monolith_flag_cache[key] = _is_existing_python_monolith(
                path_str,
                git_root=git_root,
                cwd=cwd,
                session_created_paths=session_created_paths,
                head_size_cache=head_size_cache,
            )
        return monolith_flag_cache[key]

    def _is_new_py_cached(path_str: str) -> bool:
        key = _canonical_file_key(path_str)
        if key not in new_py_flag_cache:
            new_py_flag_cache[key] = _is_newly_created_python_submodule(
                path_str,
                git_root=git_root,
                cwd=cwd,
                session_created_paths=session_created_paths,
                head_size_cache=head_size_cache,
            )
        return new_py_flag_cache[key]

    def _get_monolith_pools() -> tuple[Counter[str], Counter[str]]:
        if not monolith_pools_cache:
            monoliths = _discover_existing_python_monoliths(
                target_abs=target_abs,
                git_root=git_root,
                cwd=cwd,
                session_created_paths=session_created_paths,
                dirty_files=cur_dirty_files,
                head_size_cache=head_size_cache,
            )
            monolith_pools_cache.append(
                _build_monolith_verbatim_line_pools(
                    monoliths,
                    git_root=git_root,
                    dirty_files=cur_dirty_files,
                )
            )
        subst_base, short_base = monolith_pools_cache[0]
        return subst_base.copy(), short_base.copy()

    def _git_monolith_reduction_for(
        rel_f: str,
        *,
        include_current_target: bool = False,
    ) -> int:
        if git_root is None or not rel_f or not _is_monolith_cached(rel_f):
            return 0
        a_loc, d_loc = cur_file_add_del.get(rel_f, (0, 0))
        base_c = base_file_churn.get(rel_f, 0)
        if include_current_target and target_rel and rel_f == target_rel:
            if base_c == 0:
                return max(0, (d_loc + cur_del_l) - (a_loc + cur_add_l))
            acc_red = min(max(0, d_loc - a_loc), max(0, (a_loc + d_loc) - base_c))
            return max(0, acc_red + cur_del_l - cur_add_l)
        raw_red = max(0, d_loc - a_loc)
        return raw_red if base_c == 0 else min(raw_red, max(0, (a_loc + d_loc) - base_c))

    def _total_monolith_reductions(
        *,
        include_current_target: bool,
        non_test_only: bool = False,
    ) -> tuple[int, int, int]:
        git_by_key: dict[str, int] = {}
        tr_add_by_key: dict[str, int] = {}
        tr_del_by_key: dict[str, int] = {}

        if git_root is not None:
            git_rels = set(cur_file_add_del.keys())
            if include_current_target and target_rel:
                git_rels.add(target_rel)
            for rel_f in git_rels:
                if non_test_only and _is_locked_test_path(rel_f):
                    continue
                red = _git_monolith_reduction_for(
                    rel_f, include_current_target=include_current_target
                )
                if red > 0:
                    key = _canonical_file_key(rel_f)
                    git_by_key[key] = max(git_by_key.get(key, 0), red)

        for ep in set(per_file_add.keys()) | set(per_file_del.keys()):
            if non_test_only and _is_locked_test_path(ep):
                continue
            if not _is_monolith_cached(ep):
                continue
            key = _canonical_file_key(ep)
            tr_add_by_key[key] = tr_add_by_key.get(key, 0) + per_file_add.get(ep, 0)
            tr_del_by_key[key] = tr_del_by_key.get(key, 0) + per_file_del.get(ep, 0)

        if (
            include_current_target
            and _is_monolith_cached(target_path)
            and not (non_test_only and _is_locked_test_path(normalized_target))
        ):
            tr_add_by_key[target_file_key] = tr_add_by_key.get(target_file_key, 0) + cur_add_l
            tr_del_by_key[target_file_key] = tr_del_by_key.get(target_file_key, 0) + cur_del_l

        tr_by_key: dict[str, int] = {}
        for key in set(tr_add_by_key.keys()) | set(tr_del_by_key.keys()):
            red = max(0, tr_del_by_key.get(key, 0) - tr_add_by_key.get(key, 0))
            if red > 0:
                tr_by_key[key] = red

        git_total = sum(git_by_key.values())
        tr_total = sum(tr_by_key.values())
        combined_total = sum(
            max(git_by_key.get(key, 0), tr_by_key.get(key, 0))
            for key in set(git_by_key.keys()) | set(tr_by_key.keys())
        )
        return git_total, tr_total, combined_total

    def _read_new_py_text(
        path_str: str,
        *,
        is_current_target: bool,
        apply_proposed: bool,
    ) -> str:
        abs_p = _resolve_target_abs_path(path_str, cwd=cwd, git_root=git_root)
        base_text = ""
        if abs_p is not None:
            try:
                if abs_p.is_file() and abs_p.stat().st_size <= 8_388_608:
                    base_text = abs_p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                base_text = ""
        if not base_text:
            for ep, txt in session_created_texts.items():
                if _same_file(ep, path_str):
                    base_text = txt
                    break
        if is_current_target and apply_proposed:
            return _simulate_edit_text(base_text, args)
        return base_text

    def _shrink_credit_for_target() -> int:
        _, _, combined_monolith_red = _total_monolith_reductions(include_current_target=False)
        if combined_monolith_red <= 0:
            return 0
        other_added_by_key: dict[str, int] = {}
        for ep, add_v in per_file_add.items():
            if add_v <= 0 or _same_file(ep, normalized_target) or not _is_new_py_cached(ep):
                continue
            key = _canonical_file_key(ep)
            other_added_by_key[key] = other_added_by_key.get(key, 0) + add_v
        if git_root is not None:
            for rel_f, (a_loc, _) in cur_file_add_del.items():
                if a_loc <= 0 or _same_file(rel_f, normalized_target) or not _is_new_py_cached(rel_f):
                    continue
                key = _canonical_file_key(rel_f)
                other_added_by_key[key] = max(other_added_by_key.get(key, 0), a_loc)
        return max(0, combined_monolith_red - sum(other_added_by_key.values()))

    def _allocate_verbatim_overlaps(
        *,
        include_proposed_target: bool,
        git_tracked_only: bool = False,
        non_test_only: bool = False,
    ) -> tuple[int, int]:
        subst_pool, short_pool = _get_monolith_pools()
        if not subst_pool:
            return 0, 0

        entries: dict[str, tuple[str, int, bool]] = {}
        if git_root is not None:
            for rel_f, (a_loc, _) in cur_file_add_del.items():
                if a_loc <= 0 or not _is_new_py_cached(rel_f):
                    continue
                if non_test_only and _is_locked_test_path(rel_f):
                    continue
                key = _canonical_file_key(rel_f)
                is_tgt = key == target_file_key
                entries[key] = (rel_f, a_loc, is_tgt)

        if not git_tracked_only:
            tr_added_by_key: dict[str, tuple[str, int]] = {}
            for ep, add_v in per_file_add.items():
                if add_v <= 0 or not _is_new_py_cached(ep):
                    continue
                if non_test_only and _is_locked_test_path(ep):
                    continue
                key = _canonical_file_key(ep)
                prev_ep, prev_add = tr_added_by_key.get(key, (ep, 0))
                tr_added_by_key[key] = (prev_ep, prev_add + add_v)
            for key, (ep, add_v) in tr_added_by_key.items():
                is_tgt = key == target_file_key
                if key in entries:
                    prev_path, prev_cap, _ = entries[key]
                    entries[key] = (prev_path, max(prev_cap, add_v), is_tgt)
                else:
                    entries[key] = (ep, add_v, is_tgt)

        if _is_new_py_cached(target_path) and not (
            non_test_only and _is_locked_test_path(normalized_target)
        ):
            if target_file_key in entries:
                prev_path, prev_cap, _ = entries[target_file_key]
                cap = prev_cap + (cur_add_l if include_proposed_target else 0)
                entries[target_file_key] = (prev_path, cap, True)
            elif include_proposed_target and cur_add_l > 0:
                entries[target_file_key] = (target_path, cur_add_l, True)

        if not entries:
            return 0, 0

        # Allocate previously accepted sibling submodules first so duplicate cloning cannot double-spend.
        ordered_keys = sorted(k for k in entries if k != target_file_key)
        if target_file_key in entries:
            ordered_keys.append(target_file_key)

        target_credit = 0
        total_credit = 0
        for key in ordered_keys:
            path_ref, cap_lines, is_tgt = entries[key]
            if cap_lines <= 0:
                continue
            txt = _read_new_py_text(
                path_ref,
                is_current_target=is_tgt,
                apply_proposed=is_tgt and include_proposed_target,
            )
            matched = _consume_verbatim_overlap_lines(txt, subst_pool, short_pool)
            credited = min(cap_lines, matched)
            total_credit += credited
            if is_tgt:
                target_credit = credited
        return target_credit, total_credit

    # 1. Transcript-level single-file edit thrash check
    if th.max_worker_single_file_edits > 0 and same_file_edits >= th.max_worker_single_file_edits:
        monolith_shrinking_edits_exempt = False
        if _is_monolith_cached(target_path):
            proj_tr_red = max(0, (tr_acc_target_del + cur_del_l) - (tr_acc_target_add + cur_add_l))
            if proj_tr_red > 0 and same_file_non_shrinking_edits < th.max_worker_single_file_edits:
                monolith_shrinking_edits_exempt = True
        if not monolith_shrinking_edits_exempt:
            return {
                "decision": "deny",
                "reason": (
                    f"Eutectic [worker.single_file_churn_exceeded]: '{target_base}' already received "
                    f"{same_file_edits} edits in this worker session (cap: {th.max_worker_single_file_edits}). "
                    "Stop single-file thrashing and post a compact status to @coordinator for a frontier "
                    "Stage 1 re-plan to reuse an existing first-class mechanism "
                    "(or have @coordinator pass [allow-large-diff] / [allow-long-worker] in the worker brief)."
                ),
            }

    # 2. Real working-tree git diff blast-radius & single-file churn check when inside a git repo
    git_delta_target_churn = 0
    git_delta_net_source = 0
    git_target_add = 0
    if git_root is not None:
        current_detail = _collect_git_working_tree_diff_detail(git_root)
        if current_detail is not None:
            cur_net_source, cur_file_churn, cur_dirty_files, cur_file_add_del = current_detail
            current_stats = (cur_net_source, cur_file_churn, cur_dirty_files)
            baseline = _resolve_or_capture_worker_diff_baseline(
                effective_conv_id,
                git_root,
                parsed_rows=parsed_rows,
                has_generic_rows=has_generic_rows,
                has_result_rows=has_result_rows,
                cc_results=cc_results,
                current_stats=current_stats,
            )
            base_net_source = (
                int(baseline["baseline_net_source_loc"]) if baseline is not None else 0
            )
            raw_base_churn = baseline["baseline_file_churn"] if baseline is not None else {}
            base_file_churn = raw_base_churn if isinstance(raw_base_churn, dict) else {}

            git_delta_net_source = max(0, cur_net_source - base_net_source)
            target_rel = _repo_relative_path(
                str(target_abs) if target_abs is not None else target_path, git_root
            )
            if target_rel:
                cur_c = cur_file_churn.get(target_rel, 0)
                base_c = base_file_churn.get(target_rel, 0)
                git_delta_target_churn = max(0, cur_c - base_c)
                git_target_add = cur_file_add_del.get(target_rel, (0, 0))[0]
            elif target_base:
                for rel_f, cur_c in cur_file_churn.items():
                    if rel_f == target_base or rel_f.endswith(f"/{target_base}"):
                        base_c = base_file_churn.get(rel_f, 0)
                        delta_c = max(0, cur_c - base_c)
                        if delta_c >= git_delta_target_churn:
                            git_delta_target_churn = delta_c
                            git_target_add = cur_file_add_del.get(rel_f, (0, 0))[0]
                            target_rel = rel_f

            worker_target_churn = max(git_delta_target_churn, transcript_accepted_target_churn)
            if th.max_worker_single_file_churn > 0 and worker_target_churn >= th.max_worker_single_file_churn:
                eff_worker_target_churn = worker_target_churn
                if _is_monolith_cached(target_path):
                    git_red = _git_monolith_reduction_for(target_rel, include_current_target=False)
                    tr_red = max(0, tr_acc_target_del - tr_acc_target_add)
                    eff_worker_target_churn = max(
                        max(0, git_delta_target_churn - git_red),
                        max(0, transcript_accepted_target_churn - tr_red),
                    )
                elif _is_new_py_cached(target_path):
                    shrink_credit = _shrink_credit_for_target()
                    verb_credit, _ = _allocate_verbatim_overlaps(include_proposed_target=False)
                    acc_add_cap = max(git_target_add, tr_acc_target_add)
                    acc_credit = min(acc_add_cap, max(shrink_credit, verb_credit))
                    eff_worker_target_churn = max(0, worker_target_churn - acc_credit)
                if eff_worker_target_churn >= th.max_worker_single_file_churn:
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Eutectic [worker.single_file_churn_exceeded]: working-tree churn on "
                            f"'{target_base}' reached {eff_worker_target_churn} lines "
                            f"(cap: {th.max_worker_single_file_churn}). Stop expanding edits and "
                            "escalate to @coordinator for a frontier Stage 1 re-plan to reuse an "
                            "existing first-class mechanism (or have @coordinator pass [allow-large-diff] / [allow-long-worker] in the worker brief)."
                        ),
                    }
            if th.max_worker_diff_net_loc > 0 and git_delta_net_source >= th.max_worker_diff_net_loc:
                _, git_verb_total = _allocate_verbatim_overlaps(
                    include_proposed_target=False,
                    git_tracked_only=True,
                    non_test_only=True,
                )
                git_monolith_red, _, _ = _total_monolith_reductions(
                    include_current_target=False,
                    non_test_only=True,
                )
                pending_git_verb = max(0, git_verb_total - git_monolith_red)
                eff_git_delta_net = max(0, git_delta_net_source - pending_git_verb)
                if eff_git_delta_net >= th.max_worker_diff_net_loc:
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Eutectic [worker.diff_blast_radius_exceeded]: working-tree net source "
                            f"diff reached +{eff_git_delta_net} LOC (cap: {th.max_worker_diff_net_loc} LOC). "
                            "Stop expanding the patch and escalate to @coordinator for a frontier "
                            "Stage 1 re-plan to reuse an existing first-class mechanism "
                            "(or have @coordinator pass [allow-large-diff] / [allow-long-worker] in the worker brief)."
                        ),
                    }

    # 3. Transcript-estimated churn & net LOC check (includes canceling edits and proposed delta)
    est_target_churn = max(git_delta_target_churn, transcript_accepted_target_churn) + cur_add_l + cur_del_l
    if th.max_worker_single_file_churn > 0 and est_target_churn >= th.max_worker_single_file_churn:
        eff_est_target_churn = est_target_churn
        if _is_monolith_cached(target_path):
            git_proj_red = _git_monolith_reduction_for(target_rel, include_current_target=True)
            git_proj_eff = max(0, (git_delta_target_churn + cur_add_l + cur_del_l) - git_proj_red)
            tr_proj_add = tr_acc_target_add + cur_add_l
            tr_proj_del = tr_acc_target_del + cur_del_l
            tr_proj_red = max(0, tr_proj_del - tr_proj_add)
            tr_proj_eff = max(0, (tr_proj_add + tr_proj_del) - tr_proj_red)
            eff_est_target_churn = max(git_proj_eff, tr_proj_eff)
        elif _is_new_py_cached(target_path):
            shrink_credit = _shrink_credit_for_target()
            verb_credit, _ = _allocate_verbatim_overlaps(include_proposed_target=True)
            proj_add_cap = max(git_target_add, tr_acc_target_add) + cur_add_l
            proj_credit = min(proj_add_cap, max(shrink_credit, verb_credit))
            eff_est_target_churn = max(0, est_target_churn - proj_credit)
        if eff_est_target_churn >= th.max_worker_single_file_churn:
            return {
                "decision": "deny",
                "reason": (
                    f"Eutectic [worker.single_file_churn_exceeded]: cumulative edit churn on "
                    f"'{target_base}' reached {eff_est_target_churn} lines (cap: {th.max_worker_single_file_churn}). "
                    "Stop thrashing this file and escalate to @coordinator for a frontier Stage 1 re-plan "
                    "to reuse an existing first-class mechanism (or have @coordinator pass [allow-large-diff] / [allow-long-worker] in the worker brief)."
                ),
            }
    cur_net_source = 0 if _is_locked_test_path(normalized_target) else (cur_add_l - cur_del_l)
    transcript_net_source = sum(per_file_net.values())
    base_projected_net = (
        max(git_delta_net_source, transcript_net_source)
        if git_delta_net_source > 0
        else transcript_net_source
    )
    est_net_source = base_projected_net + cur_net_source
    if th.max_worker_diff_net_loc > 0 and est_net_source >= th.max_worker_diff_net_loc:
        git_proj_mono_red, tr_proj_mono_red, _ = _total_monolith_reductions(
            include_current_target=True,
            non_test_only=True,
        )
        _, session_verb_total = _allocate_verbatim_overlaps(
            include_proposed_target=True,
            git_tracked_only=False,
            non_test_only=True,
        )
        pending_tr_verb = max(0, session_verb_total - tr_proj_mono_red)
        git_only_mono_red = max(0, git_proj_mono_red - tr_proj_mono_red)
        tr_proj_net = max(
            0, (transcript_net_source + cur_net_source) - pending_tr_verb - git_only_mono_red
        )
        eff_est_net_source = tr_proj_net
        if git_root is not None and git_delta_net_source > 0:
            _, git_proj_verb_total = _allocate_verbatim_overlaps(
                include_proposed_target=True,
                git_tracked_only=True,
                non_test_only=True,
            )
            pending_git_verb = max(0, git_proj_verb_total - git_proj_mono_red)
            git_proj_net = max(0, (git_delta_net_source + cur_net_source) - pending_git_verb)
            eff_est_net_source = max(git_proj_net, tr_proj_net)
        if eff_est_net_source >= th.max_worker_diff_net_loc:
            return {
                "decision": "deny",
                "reason": (
                    f"Eutectic [worker.diff_blast_radius_exceeded]: cumulative worker source diff "
                    f"reached +{eff_est_net_source} LOC (cap: {th.max_worker_diff_net_loc} LOC). "
                    "Stop expanding the patch and escalate to @coordinator for a frontier Stage 1 re-plan "
                    "to reuse an existing first-class mechanism (or have @coordinator pass [allow-large-diff] / [allow-long-worker] in the worker brief)."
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
                "on NotificationTimeoutSeconds instead (never ask the user for [allow-schedule])."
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
                    "for completion or rely on NotificationTimeoutSeconds (never ask the user for [allow-schedule])."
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
    return m_low in exec_exact or any(tok in m_low for tok in ("hydrogen", "helium", "flash", "haiku"))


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
    cwd: str = "",
    workspace_paths: Sequence[str] = (),
) -> dict[str, Any]:
    """Gate worker read horizons, duplicate reads, heavy parent reads, and heavy Executor drift."""
    turn_flags = extract_turn_flags(last_input)
    if turn_flags & BYPASS_TURN_FLAGS:
        return ALLOW

    conf = cfg or RouterConfig.default()
    is_worker = is_swarm_or_kernel_transcript(transcript_path, cwd=cwd)
    if is_worker:
        tamper_deny = check_worker_control_plane_state_tamper(
            args,
            last_input,
            transcript_path,
            conf,
            tool_name=tool_name,
            cwd=cwd,
        )
        if tamper_deny is not None:
            return tamper_deny
    if is_worker and (tool_name in _ALL_READ_TOOLS or tool_name in _ALL_SHELL_TOOLS):
        horizon_deny = check_worker_context_horizon(
            args,
            last_input,
            transcript_path,
            conf,
            tool_name=tool_name,
            cwd=cwd,
        )
        if horizon_deny is not None:
            return horizon_deny

    if tool_name in ("read_file", "Read"):
        dup_deny = check_unchanged_duplicate_read(args, last_input, transcript_path, conf)
        if dup_deny is not None:
            return dup_deny
    elif tool_name in _ALL_SHELL_TOOLS or _is_command_tool(tool_name):
        dup_sh_deny = check_unchanged_duplicate_shell(args, last_input, transcript_path, conf)
        if dup_sh_deny is not None:
            return dup_sh_deny

    if is_worker:
        worker_target = str(
            args.get("Path")
            or args.get("TargetFile")
            or args.get("SearchPath")
            or args.get("DirectoryPath")
            or args.get("file_path")
            or args.get("dir_path")
            or args.get("directory")
            or args.get("path")
            or ""
        )
        ensure_worker_diff_baseline(
            conv_id,
            transcript_path,
            target_path=worker_target,
            cwd=cwd,
            workspace_paths=workspace_paths,
            now=now,
        )
        return ALLOW

    if turn_flags & PARENT_READ_OVERRIDE_FLAGS:
        return ALLOW
    if _is_side_question_context(last_input, transcript_path):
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
    if tool_name not in EXECUTOR_OP_TOOLS:
        return ALLOW

    th = conf.thresholds
    if th.scout_offload_transcript_bytes <= 0:
        return ALLOW

    t_bytes = transcript_bytes(transcript_path)
    if t_bytes < th.scout_offload_transcript_bytes:
        return ALLOW

    if is_exec:
        if tool_name in READ_TOOLS and _is_exempt_parent_status_read(
            args, normalized_target, th.max_status_read_lines
        ):
            return ALLOW
        if th.max_executor_ops_heavy <= 0 or th.max_executor_ops_batches_heavy <= 0:
            return ALLOW
        count_field = "exec_count"
        batch_field = "exec_batches"
        max_ops = th.max_executor_ops_heavy
        max_batches = th.max_executor_ops_batches_heavy
        deny_rule_id = "executor.parent_drift_denied"
    elif (tool_name in READ_TOOLS or tool_name in SHELL_TOOLS) and _is_architect_or_gemini_parent(
        model_name, conf
    ):
        if tool_name in READ_TOOLS and _is_exempt_parent_status_read(
            args, normalized_target, th.max_status_read_lines
        ):
            return ALLOW
        if tool_name in SHELL_TOOLS and _is_exempt_parent_shell_command(_extract_cmd_from_args(args)):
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
            'via swarm(action="add") automatically (never ask the user to type [allow-parent-reads]).'
        )
    else:
        reason = (
            f"Eutectic [parent.scout_offload_required]: heavy parent thread ({t_bytes // 1024} KB >= "
            f"{th.scout_offload_transcript_bytes // 1024} KB) exceeded inline read budget "
            f"({max_batches} batches / {max_ops} reads max). Dispatch a disposable [scout] worker "
            f'("{conf.models.builder_high}") via swarm(action="add") for a 1M-context structural '
            "digest automatically instead of bloating parent context (never ask the user to type [allow-parent-reads])."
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
    """Block short/unconditional polling schedule timers while allowing >= 300s reactive watchdogs."""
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

    dur = (
        args.get("DurationSeconds")
        if "DurationSeconds" in args
        else (
            args.get("duration_seconds")
            if "duration_seconds" in args
            else args.get("durationSeconds")
        )
    )
    dur_seconds: float | None = None
    if isinstance(dur, (int, float)) and not isinstance(dur, bool):
        fval = float(dur)
        if math.isfinite(fval) and fval > 0:
            dur_seconds = fval
    elif isinstance(dur, str) and dur.strip():
        try:
            fval = float(dur.strip())
            if math.isfinite(fval) and fval > 0:
                dur_seconds = fval
        except ValueError:
            dur_seconds = None

    if dur_seconds is not None:
        raw_cond = (
            args.get("TimerCondition")
            if "TimerCondition" in args
            else (
                args.get("timer_condition")
                if "timer_condition" in args
                else args.get("timerCondition")
            )
        )
        cond_norm = raw_cond.strip().lower() if isinstance(raw_cond, str) else ""
        if dur_seconds >= 300.0 and cond_norm and cond_norm != "never":
            return ALLOW
        return {
            "decision": "deny",
            "reason": (
                f"Eutectic [executor.polling_schedule_denied]: one-shot polling schedule "
                f"(DurationSeconds={dur}) denied. Do not use short or unconditional schedule timers "
                "to poll workers or commands; rely on reactive swarm_wait and NotificationTimeoutSeconds "
                "instead, or use a reactive watchdog (DurationSeconds>=300 with TimerCondition='any' "
                "or a sender ID; never ask the user for [allow-schedule])."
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
    *,
    cwd: str = "",
) -> dict[str, Any]:
    """Enforce worker horizon/POLA/test-lock/trajectory guards and parent inline code/doc edit caps."""
    turn_flags = extract_turn_flags(last_input)
    if turn_flags & BYPASS_TURN_FLAGS:
        return ALLOW

    tamper_deny = check_worker_control_plane_state_tamper(
        args,
        last_input,
        transcript_path,
        cfg,
        tool_name="edit_file",
        cwd=cwd,
    )
    if tamper_deny is not None:
        return tamper_deny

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

    if is_swarm_or_kernel_transcript(transcript_path, cwd=cwd):
        horizon_deny = check_worker_context_horizon(args, last_input, transcript_path, cfg, cwd=cwd)
        if horizon_deny is not None:
            return horizon_deny

        pola_deny = check_worker_readonly_pola(args, last_input, transcript_path, cfg, tool_name="edit_file")
        if pola_deny is not None:
            return pola_deny

        test_lock_deny = check_worker_test_lock(args, last_input, transcript_path, cfg)
        if test_lock_deny is not None:
            return test_lock_deny

        blast_deny = check_worker_diff_blast_radius(
            args,
            last_input,
            transcript_path,
            cfg,
            conv_id=conv_id,
            cwd=cwd,
        )
        if blast_deny is not None:
            return blast_deny

        traj_deny = check_worker_edit_trajectory(args, model_name, transcript_path, cfg)
        if traj_deny is not None:
            return traj_deny

        return ALLOW

    if turn_flags & INLINE_EDIT_TURN_FLAGS:
        return ALLOW

    if not is_gemini_parent(model_name):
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
            f"{delegation_note} "
            "For single-agent workflows, raise thresholds.max_inline_edits_lean / max_inline_edits_heavy in eutectic.json."
        ),
    }
