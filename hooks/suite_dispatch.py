#!/usr/bin/env python3
"""Single-interpreter in-process hook suite dispatcher across installed control-plane plugins."""
from __future__ import annotations

import contextlib
import importlib
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SUITE_PARENT = Path(__file__).resolve().parents[2]

_SUITE_REPO_NAMES: tuple[str, ...] = (
    "git-ledger-rotate",
    "ast-merge-gate",
    "execution-governor",
    "epistemic-hooks",
    "eutectic",
    "model-router",
)

_GEMINI_CLI_EVENTS: frozenset[str] = frozenset(
    {
        "BeforeTool",
        "AfterTool",
        "BeforeToolSelection",
        "BeforeAgent",
        "AfterAgent",
    }
)

_PRE_TOOL_EVENTS: frozenset[str] = frozenset({"PreToolUse", "BeforeTool"})
_POST_TOOL_EVENTS: frozenset[str] = frozenset({"PostToolUse", "AfterTool"})
_STOP_EVENTS: frozenset[str] = frozenset({"Stop", "SubagentStop", "AfterAgent"})
_PROMPT_EVENTS: frozenset[str] = frozenset({"PreInvocation", "UserPromptSubmit", "BeforeAgent"})

FILE_MUTATION_TOOLS: frozenset[str] = frozenset(
    {
        "edit_file",
        "write_file",
        "replace",
        "replace_file_content",
        "multi_replace_file_content",
        "write_to_file",
        "Edit",
        "MultiEdit",
        "Write",
        "NotebookEdit",
    }
)

SHELL_TOOLS: frozenset[str] = frozenset(
    {
        "run_command",
        "execute_command",
        "run_shell_command",
        "Bash",
        "bash",
        "shell",
        "terminal",
    }
)

_SAFETY_STAGE_CONFIG_FILES: dict[str, tuple[str, ...]] = {
    "git_ledger_rotate": (
        ".agents/git-ledger-rotate.json",
        ".agents/ledger-rotate.json",
        ".agents/ledger.json",
        ".git-ledger-rotate.json",
    ),
    "ledger": (
        ".agents/git-ledger-rotate.json",
        ".agents/ledger-rotate.json",
        ".agents/ledger.json",
        ".git-ledger-rotate.json",
    ),
    "ast_merge_gate": (
        ".agents/ast-merge-gate.json",
        ".agents/merge-gate.json",
        ".agents/merge.json",
        ".ast-merge-gate.json",
    ),
    "merge": (
        ".agents/ast-merge-gate.json",
        ".agents/merge-gate.json",
        ".agents/merge.json",
        ".ast-merge-gate.json",
    ),
    "vault": (
        ".agents/vault.json",
        ".agents/vault-guard.json",
        ".vault-guard.json",
    ),
}

_EMPTY_FAILOPEN_MARKERS: tuple[str, ...] = (
    '"PostToolUse"',
    '"AfterTool"',
    '"BeforeTool"',
    '"BeforeToolSelection"',
    '"BeforeAgent"',
    '"AfterAgent"',
    '"Stop"',
    '"SubagentStop"',
    '"PreInvocation"',
    '"UserPromptSubmit"',
    '"hook_event_name"',
    '"tool_name"',
    '"tool_input"',
    '"stop_hook_active"',
)


@dataclass(frozen=True)
class StageSpec:
    """Deterministic dispatch metadata for one installed control-plane plugin stage."""

    name: str
    module_name: str
    attr_name: str
    events: frozenset[str] | None = None
    tools: frozenset[str] | None = None
    native_gemini_cli: bool = False
    fallback_modules: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()


_STAGE_NAME_ALIASES: dict[str, tuple[str, ...]] = {
    "eutectic": ("model_router",),
    "model_router": ("eutectic",),
}


SUITE_STAGES: tuple[StageSpec, ...] = (
    StageSpec(
        name="git_ledger_rotate",
        module_name="git_ledger_rotate.adapters",
        attr_name="decide_hook",
        events=_PRE_TOOL_EVENTS,
        tools=FILE_MUTATION_TOOLS | SHELL_TOOLS,
        native_gemini_cli=True,
    ),
    StageSpec(
        name="ast_merge_gate",
        module_name="ast_merge_gate.adapters",
        attr_name="evaluate_hook_payload",
        events=_PRE_TOOL_EVENTS,
        tools=SHELL_TOOLS,
        native_gemini_cli=True,
    ),
    StageSpec(
        name="execution_governor",
        module_name="execution_governor.adapters",
        attr_name="decide",
        events=None,
        tools=None,
        native_gemini_cli=True,
    ),
    StageSpec(
        name="epistemic_hooks",
        module_name="epistemic_hooks.adapters",
        attr_name="decide",
        events=None,
        tools=None,
        native_gemini_cli=True,
    ),
    StageSpec(
        name="eutectic",
        module_name="eutectic.cli",
        attr_name="decide",
        events=None,
        tools=None,
        native_gemini_cli=True,
        fallback_modules=("model_router.cli",),
        aliases=("model_router",),
    ),
)

StageCallable = Callable[[dict[str, Any]], dict[str, Any]]


def discover_suite_src_roots(env_roots: str | None = None) -> list[Path]:
    """Discover installed suite plugin ``src/`` roots from env override or sibling directories."""
    if env_roots is None:
        raw_env = (
            os.environ.get("EUTECTIC_SUITE_ROOTS", "").strip()
            or os.environ.get("MODEL_ROUTER_SUITE_ROOTS", "").strip()
        )
    else:
        raw_env = env_roots
    roots: list[Path] = []
    seen: set[Path] = set()

    def _add(candidate: Path) -> None:
        resolved = candidate.resolve()
        if resolved.is_dir() and resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)

    if raw_env.strip():
        for entry in raw_env.split(os.pathsep):
            cleaned = entry.strip()
            if not cleaned:
                continue
            path = Path(cleaned).expanduser()
            src_child = path / "src"
            _add(src_child if src_child.is_dir() else path)
        _add(_REPO_ROOT / "src")
        return roots

    for repo_name in _SUITE_REPO_NAMES:
        _add(_SUITE_PARENT / repo_name / "src")
    _add(_REPO_ROOT / "src")
    return roots


def ensure_suite_sys_path(env_roots: str | None = None) -> list[Path]:
    """Ensure discovered suite ``src/`` roots are available on ``sys.path``."""
    roots = discover_suite_src_roots(env_roots=env_roots)
    for root in reversed(roots):
        root_str = str(root)
        if root_str in sys.path:
            sys.path.remove(root_str)
        sys.path.insert(0, root_str)
    return roots


def detect_harness(payload: Mapping[str, Any]) -> str:
    """Detect whether a hook JSON payload uses Antigravity, Claude Code, or Gemini CLI schema."""
    event_name = str(
        payload.get("hook_event_name") or payload.get("hookEventName") or payload.get("event") or ""
    ).strip()
    if event_name in _GEMINI_CLI_EVENTS:
        return "gemini-cli"
    if (
        "toolCall" in payload
        or "hookEventName" in payload
        or "workspacePaths" in payload
        or "continuationActive" in payload
        or "lastUserInput" in payload
    ):
        return "antigravity"
    if (
        "tool_name" in payload
        or "hook_event_name" in payload
        or "tool_input" in payload
        or "stop_hook_active" in payload
    ):
        return "claude-code"
    return "antigravity"


def extract_event_name(payload: Mapping[str, Any]) -> str:
    """Extract the lifecycle event name from a cross-harness payload."""
    raw = payload.get("hookEventName") or payload.get("hook_event_name") or payload.get("event")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if "toolCall" in payload or "tool_name" in payload or "toolName" in payload:
        return "PreToolUse"
    if (
        "lastAssistantMessage" in payload
        or "last_assistant_message" in payload
        or "continuationActive" in payload
        or "stop_hook_active" in payload
    ):
        return "Stop"
    return "PreToolUse"


def extract_tool_name(payload: Mapping[str, Any], harness: str) -> str:
    """Extract the tool name for a PreToolUse/PostToolUse/BeforeTool/AfterTool payload."""
    if harness in ("claude-code", "gemini-cli"):
        raw = payload.get("tool_name") or payload.get("toolName")
        return raw.strip() if isinstance(raw, str) else ""
    tc = payload.get("toolCall")
    if isinstance(tc, Mapping):
        raw = tc.get("name") or payload.get("toolName")
        return raw.strip() if isinstance(raw, str) else ""
    raw = payload.get("toolName")
    return raw.strip() if isinstance(raw, str) else ""


def _fail_open_for_raw(raw: str) -> dict[str, Any]:
    """Return a harness-appropriate fail-open response for empty or invalid stdin JSON."""
    if any(marker in raw for marker in _EMPTY_FAILOPEN_MARKERS):
        return {}
    return {"decision": "allow"}


def _decode_mapping(raw_val: Any) -> dict[str, Any]:
    if isinstance(raw_val, str):
        try:
            decoded = json.loads(raw_val)
            return dict(decoded) if isinstance(decoded, Mapping) else {}
        except ValueError:
            return {}
    if isinstance(raw_val, Mapping):
        return dict(raw_val)
    return {}


def _clone_working_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Build a shallow mutable copy of payload and its tool-input mapping."""
    cloned: dict[str, Any] = dict(payload)
    tc = cloned.get("toolCall")
    if isinstance(tc, Mapping):
        tc_copy: dict[str, Any] = dict(tc)
        if isinstance(tc_copy.get("args"), Mapping):
            tc_copy["args"] = dict(tc_copy["args"])
        if isinstance(tc_copy.get("arguments"), Mapping):
            tc_copy["arguments"] = dict(tc_copy["arguments"])
        cloned["toolCall"] = tc_copy
    if isinstance(cloned.get("tool_input"), Mapping):
        cloned["tool_input"] = dict(cloned["tool_input"])
    if isinstance(cloned.get("toolInput"), Mapping):
        cloned["toolInput"] = dict(cloned["toolInput"])
    return cloned


def _merge_antigravity_args(working_payload: dict[str, Any], overwrite: Mapping[str, Any]) -> None:
    """Merge Antigravity ``overwrite`` keys into ``toolCall.args`` (and ``arguments`` if present)."""
    raw_tc = working_payload.get("toolCall")
    tc: dict[str, Any] = dict(raw_tc) if isinstance(raw_tc, Mapping) else {}

    if "args" in tc or "arguments" not in tc:
        merged_args = _decode_mapping(tc.get("args"))
        merged_args.update(overwrite)
        tc["args"] = merged_args

    if "arguments" in tc:
        merged_arguments = _decode_mapping(tc.get("arguments"))
        merged_arguments.update(overwrite)
        tc["arguments"] = merged_arguments

    working_payload["toolCall"] = tc


def _merge_tool_input(working_payload: dict[str, Any], updated_input: Mapping[str, Any]) -> None:
    """Merge ``updatedInput`` or ``tool_input`` keys into ``payload['tool_input']`` for downstream stages."""
    merged = _decode_mapping(
        working_payload.get("tool_input")
        if "tool_input" in working_payload
        else working_payload.get("toolInput")
    )
    merged.update(updated_input)
    working_payload["tool_input"] = merged
    if "toolInput" in working_payload:
        working_payload["toolInput"] = dict(merged)


def _adapt_gemini_payload_for_claude_stage(
    working_payload: Mapping[str, Any],
    event: str,
    tool_name: str,
) -> dict[str, Any] | None:
    """Adapt Gemini CLI payloads for custom stages that expect Claude Code hook schemas."""
    if event == "BeforeToolSelection":
        return None
    adapted: dict[str, Any] = dict(working_payload)
    if event == "BeforeAgent":
        adapted["hook_event_name"] = "UserPromptSubmit"
        return adapted
    if event == "AfterAgent":
        adapted["hook_event_name"] = "Stop"
        return adapted
    if event == "BeforeTool":
        adapted["hook_event_name"] = "PreToolUse"
    elif event == "AfterTool":
        adapted["hook_event_name"] = "PostToolUse"

    tool_input = _decode_mapping(
        adapted.get("tool_input") if "tool_input" in adapted else adapted.get("toolInput")
    )
    for dir_key in ("directory", "dir_path"):
        raw_dir = tool_input.get(dir_key)
        if isinstance(raw_dir, str) and raw_dir.strip():
            cand = Path(os.path.expanduser(raw_dir.strip()))
            if not cand.is_absolute():
                base_cwd = adapted.get("cwd")
                if isinstance(base_cwd, str) and base_cwd.strip():
                    cand = Path(os.path.expanduser(base_cwd.strip())) / cand
            adapted["cwd"] = os.path.normpath(str(cand))
            break

    mapped_tool = tool_name
    if tool_name in ("run_shell_command", "run_command", "execute_command", "bash", "shell"):
        mapped_tool = "Bash"
        if "command" not in tool_input:
            for key in ("CommandLine", "cmd", "Command"):
                val = tool_input.get(key)
                if isinstance(val, str) and val.strip():
                    tool_input["command"] = val
                    break
    elif tool_name == "replace":
        mapped_tool = "Edit"

    adapted["tool_name"] = mapped_tool
    adapted["tool_input"] = tool_input
    return adapted


def _stage_applies(stage: StageSpec, event: str, tool_name: str) -> bool:
    if stage.events is not None and event not in stage.events:
        return False
    return stage.tools is None or tool_name in stage.tools


def _suite_health_log_path() -> Path:
    """Resolve JSONL path for suite dispatcher health diagnostics."""
    custom = os.environ.get("EUTECTIC_HEALTH_LOG_PATH", "").strip()
    if custom:
        return Path(custom).expanduser()
    plugin_data = os.environ.get("PLUGIN_DATA", "").strip()
    if plugin_data:
        return Path(plugin_data).expanduser() / "suite_health.jsonl"
    try:
        cache_dir = Path.home() / ".gemini" / "antigravity" / "cache" / "eutectic"
        cache_dir.mkdir(parents=True, exist_ok=True)
        if os.access(cache_dir, os.W_OK):
            return cache_dir / "suite_health.jsonl"
    except (OSError, RuntimeError):
        pass
    return Path(tempfile.gettempdir()) / "eutectic_suite_health.jsonl"


_RULE_ID_RE = re.compile(r"\[([a-z][a-z0-9_]*\.[a-z0-9_.-]+)\]", re.IGNORECASE)


def _trace_hooks_enabled() -> bool:
    """Return True when EUTECTIC_TRACE_HOOKS enables unconditional hook telemetry logging."""
    return os.environ.get("EUTECTIC_TRACE_HOOKS", "").strip().lower() in ("1", "true", "yes", "on")


def _classify_telemetry_outcome(
    resp: Mapping[str, Any],
    intervening_stages: Sequence[str] = (),
) -> tuple[str, bool, list[str]]:
    """Classify a final composed hook response as (decision, is_intervention, rule_ids)."""
    hso = resp.get("hookSpecificOutput")
    hso_map: Mapping[str, Any] = hso if isinstance(hso, Mapping) else {}

    blobs: list[str] = []
    for key in ("reason", "warning"):
        val = resp.get(key)
        if isinstance(val, str) and val.strip():
            blobs.append(val)
    for key in ("permissionDecisionReason", "additionalContext"):
        val = hso_map.get(key)
        if isinstance(val, str) and val.strip():
            blobs.append(val)

    rule_ids: list[str] = []
    seen_ids: set[str] = set()
    for blob in blobs:
        for match in _RULE_ID_RE.findall(blob):
            low = match.lower()
            if low not in seen_ids:
                seen_ids.add(low)
                rule_ids.append(match)

    raw_dec = str(resp.get("decision") or "").strip().lower()
    hso_dec = str(hso_map.get("permissionDecision") or "").strip().lower()
    if raw_dec in ("deny", "block", "continue") or hso_dec == "deny":
        decision = "deny" if raw_dec != "block" else "block"
        if not rule_ids and intervening_stages:
            rule_ids = [f"{s}.{decision}" for s in intervening_stages]
        return decision, True, rule_ids

    has_modify = (
        (isinstance(resp.get("overwrite"), Mapping) and bool(resp.get("overwrite")))
        or resp.get("overwriteResult") is not None
        or (isinstance(hso_map.get("updatedInput"), Mapping) and bool(hso_map.get("updatedInput")))
        or (isinstance(hso_map.get("tool_input"), Mapping) and bool(hso_map.get("tool_input")))
    )
    if has_modify:
        if not rule_ids and intervening_stages:
            rule_ids = [f"{s}.modify" for s in intervening_stages]
        return "modify", True, rule_ids

    has_context = (
        bool(hso_map.get("additionalContext"))
        or (isinstance(resp.get("injectSteps"), list) and bool(resp.get("injectSteps")))
        or bool(resp.get("reason"))
        or bool(resp.get("warning"))
        or bool(hso_map.get("permissionDecisionReason"))
    )
    if has_context:
        if not rule_ids and intervening_stages:
            rule_ids = [f"{s}.additionalContext" for s in intervening_stages]
        return "additionalContext", True, rule_ids

    return "allow", False, rule_ids


def _record_suite_telemetry(
    *,
    cwd: str,
    is_worker: bool,
    event: str,
    tool: str,
    decision: str,
    rule_ids: Sequence[str],
) -> None:
    """Append a concise JSONL telemetry record to suite_health.jsonl."""
    rec: dict[str, Any] = {
        "ts": round(time.time(), 3),
        "cwd": cwd,
        "is_worker": is_worker,
        "event": event,
        "tool": tool,
        "decision": decision,
        "rule_ids": list(rule_ids),
    }
    try:
        log_path = _suite_health_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.is_file() and log_path.stat().st_size > 1_048_576:
            with contextlib.suppress(OSError):
                log_path.unlink()
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    except OSError:
        pass


def _record_suite_diagnostic(
    stage_name: str,
    phase: str,
    exc: BaseException | str,
    *,
    cwd: str = "",
    fail_closed: bool = False,
) -> None:
    """Emit structured stderr diagnostic note and append JSONL record to suite health log."""
    err_type = type(exc).__name__ if isinstance(exc, BaseException) else "StageError"
    err_msg = str(exc)
    with contextlib.suppress(OSError):
        sys.stderr.write(
            f"eutectic-suite [{phase}] stage={stage_name} fail_closed={fail_closed} "
            f"{err_type}: {err_msg}\n"
        )
    rec = {
        "ts": round(time.time(), 3),
        "stage": stage_name,
        "phase": phase,
        "fail_closed": fail_closed,
        "error_type": err_type,
        "error": err_msg[:400],
        "cwd": cwd,
    }
    try:
        log_path = _suite_health_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.is_file() and log_path.stat().st_size > 1_048_576:
            with contextlib.suppress(OSError):
                log_path.unlink()
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    except OSError:
        pass


def _safety_config_candidates_for_stage(stage_name: str) -> tuple[str, ...]:
    """Return workspace config relative paths indicating an active safety stage."""
    norm = stage_name.strip().lower().replace("-", "_")
    if norm in _SAFETY_STAGE_CONFIG_FILES:
        return _SAFETY_STAGE_CONFIG_FILES[norm]
    if "vault" in norm:
        return _SAFETY_STAGE_CONFIG_FILES["vault"]
    if "ledger" in norm:
        return _SAFETY_STAGE_CONFIG_FILES["ledger"]
    if "merge" in norm:
        return _SAFETY_STAGE_CONFIG_FILES["merge"]
    return ()


def _configured_safety_stage_config(
    stage_name: str,
    cwd: str = "",
    workspace_paths: Sequence[str] = (),
) -> Path | None:
    """Return the workspace config path when a safety stage (vault/ledger/merge) is configured."""
    rel_candidates = _safety_config_candidates_for_stage(stage_name)
    if not rel_candidates:
        return None
    start_raw = cwd.strip() if cwd else ""
    if not start_raw:
        for wp in workspace_paths:
            if isinstance(wp, str) and wp.strip():
                start_raw = wp.strip()
                break
    if not start_raw:
        return None
    try:
        start_path = Path(start_raw).expanduser()
        if not start_path.exists():
            return None
        current = start_path.resolve() if start_path.is_dir() else start_path.parent.resolve()
    except OSError:
        return None

    visited: set[Path] = set()
    while current not in visited:
        visited.add(current)
        for rel in rel_candidates:
            cand = current / rel
            try:
                if cand.is_file():
                    return cand
            except OSError:
                continue
        git_entry = current / ".git"
        try:
            if git_entry.is_file():
                # Follow git worktree pointer to main repository root as well.
                first_ln = git_entry.read_text(encoding="utf-8", errors="ignore").splitlines()
                if first_ln and first_ln[0].lower().startswith("gitdir:"):
                    raw_gd = first_ln[0].split(":", 1)[1].strip()
                    gd_path = Path(raw_gd)
                    gd = gd_path.resolve() if gd_path.is_absolute() else (current / gd_path).resolve()
                    if gd.parent.name == "worktrees":
                        main_repo = gd.parent.parent.parent.resolve()
                        for rel in rel_candidates:
                            mc = main_repo / rel
                            if mc.is_file():
                                return mc
            if git_entry.exists():
                break
        except OSError:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    return None


def _is_env_fail_closed_stage(stage_name: str) -> bool:
    """Return True when EUTECTIC_SUITE_FAIL_CLOSED enables fail-closed mode for stage_name."""
    raw = os.environ.get("EUTECTIC_SUITE_FAIL_CLOSED", "").strip().lower()
    if not raw or raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "all", "*"):
        return True
    norm = stage_name.strip().lower().replace("-", "_")
    requested = _expand_stage_names([raw])
    return norm in requested


def _load_stage_callable_checked(stage: StageSpec) -> tuple[StageCallable | None, BaseException | None]:
    """Import a stage callable and return (callable_or_none, last_exception_or_none)."""
    last_exc: BaseException | None = None
    for mod_name in (stage.module_name, *stage.fallback_modules):
        try:
            mod = importlib.import_module(mod_name)
        except Exception as exc:
            last_exc = exc
            continue
        fn = getattr(mod, stage.attr_name, None)
        if callable(fn):
            return fn, None
        last_exc = AttributeError(f"{mod_name} missing callable '{stage.attr_name}'")
    return None, last_exc


def _load_stage_callable(stage: StageSpec) -> StageCallable | None:
    fn, _ = _load_stage_callable_checked(stage)
    return fn


def _resolve_stage_override(
    stage: StageSpec,
    overrides: Mapping[str, StageCallable],
) -> StageCallable | None:
    if stage.name in overrides:
        return overrides[stage.name]
    for alias in (*stage.aliases, *_STAGE_NAME_ALIASES.get(stage.name, ())):
        if alias in overrides:
            return overrides[alias]
    return None


def load_stage_handlers(
    overrides: Mapping[str, StageCallable] | None = None,
    *,
    stages: Sequence[StageSpec] = SUITE_STAGES,
    env_roots: str | None = None,
) -> dict[str, StageCallable]:
    """Resolve callables per suite stage, mapping both 'eutectic' and legacy 'model_router' keys."""
    if overrides is None:
        ensure_suite_sys_path(env_roots=env_roots)
    handlers: dict[str, StageCallable] = {}
    for stage in stages:
        fn = (
            _resolve_stage_override(stage, overrides)
            if overrides is not None
            else _load_stage_callable(stage)
        )
        if fn is not None:
            handlers[stage.name] = fn
    return handlers


_GUARDS_MOD: Any = None


def build_warm_dispatcher(
    *,
    stages: Sequence[StageSpec] = SUITE_STAGES,
    env_roots: str | None = None,
) -> StageCallable:
    """Pre-bind installed suite stage handlers once for warm sub-2ms daemon dispatch."""
    handlers = load_stage_handlers(stages=stages, env_roots=env_roots)

    def _dispatch(payload: dict[str, Any]) -> dict[str, Any]:
        return dispatch_payload(payload, stages=stages, stage_callables=handlers)

    return _dispatch


def _extract_pretool_deny_reason(resp: Mapping[str, Any]) -> str | None:
    if resp.get("decision") == "deny":
        return str(resp.get("reason") or "Blocked by control-plane guard.")
    hso = resp.get("hookSpecificOutput")
    if isinstance(hso, Mapping) and hso.get("permissionDecision") == "deny":
        return str(hso.get("permissionDecisionReason") or resp.get("reason") or "Blocked by control-plane guard.")
    return None


def _format_deny_response(harness: str, resp: Mapping[str, Any], reason: str) -> dict[str, Any]:
    if harness == "gemini-cli":
        return {"decision": "deny", "reason": reason}
    if harness == "claude-code":
        hso = resp.get("hookSpecificOutput")
        if isinstance(hso, Mapping) and hso.get("permissionDecision") == "deny":
            return dict(resp)
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    if resp.get("decision") == "deny":
        return dict(resp)
    return {"decision": "deny", "reason": reason}


def _format_stop_block_response(harness: str, resp: Mapping[str, Any]) -> dict[str, Any]:
    reason = str(resp.get("reason") or "Blocked by control-plane guard.")
    if harness == "gemini-cli":
        return {"decision": "deny", "reason": reason}
    if harness == "claude-code":
        if resp.get("decision") == "block":
            return dict(resp)
        return {"decision": "block", "reason": reason}
    return dict(resp)


def _extract_hso_tool_input_patch(hso: Mapping[str, Any]) -> dict[str, Any] | None:
    patch: dict[str, Any] | None = None
    for key in ("updatedInput", "tool_input"):
        raw = hso.get(key)
        if isinstance(raw, Mapping):
            if patch is None:
                patch = {}
            patch.update(raw)
        elif isinstance(raw, str) and raw.strip():
            decoded = _decode_mapping(raw)
            if decoded:
                if patch is None:
                    patch = {}
                patch.update(decoded)
    return patch


def _append_unique(items: list[str], value: Any) -> None:
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned and cleaned not in items:
            items.append(cleaned)


def _normalize_workspace_cwd(working_payload: dict[str, Any]) -> None:
    """Resolve repo root when invoked from a workspace ``.agents/`` hook directory."""
    raw_cwd = working_payload.get("cwd")
    if isinstance(raw_cwd, str) and raw_cwd.strip():
        cand = Path(os.path.expanduser(raw_cwd.strip()))
        if cand.name == ".agents" and (cand.parent / ".git").exists():
            working_payload["cwd"] = str(cand.parent)
        return
    try:
        proc_cwd = Path.cwd()
    except OSError:
        return
    if proc_cwd.name == ".agents" and (proc_cwd.parent / ".git").exists():
        working_payload["cwd"] = str(proc_cwd.parent)


def _expand_stage_names(raw_names: Sequence[str] | frozenset[str] | set[str]) -> frozenset[str]:
    """Normalize stage identifiers (hyphens/commas/aliases) into canonical stage names."""
    out: set[str] = set()
    for item in raw_names:
        for part in str(item).split(","):
            norm = part.strip().lower().replace("-", "_")
            if not norm:
                continue
            out.add(norm)
            out.update(_STAGE_NAME_ALIASES.get(norm, ()))
    return frozenset(out)


def _is_worker_session(payload: Mapping[str, Any]) -> bool:
    """Return True when the payload originates from a swarm or subagent worker transcript."""
    try:
        guards_mod = importlib.import_module("eutectic.guards")
        resolve_fn = getattr(guards_mod, "resolve_transcript_path", None)
        is_worker_fn = getattr(guards_mod, "is_swarm_or_kernel_transcript", None)
        if callable(resolve_fn) and callable(is_worker_fn):
            t_path = str(resolve_fn(dict(payload)) or "")
            cwd = str(payload.get("cwd") or "")
            return bool(is_worker_fn(t_path, cwd=cwd))
    except Exception as exc:
        _record_suite_diagnostic(
            "suite_dispatch",
            "worker_check",
            exc,
            cwd=str(payload.get("cwd") or ""),
            fail_closed=False,
        )
    return False


def dispatch_payload(
    payload: Mapping[str, Any],
    *,
    stages: Sequence[StageSpec] = SUITE_STAGES,
    stage_callables: Mapping[str, StageCallable] | None = None,
    env_roots: str | None = None,
    skip_stages: Sequence[str] | frozenset[str] | None = None,
    skip_root_stages: Sequence[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Evaluate all applicable installed suite plugins in-process in deterministic safety order."""
    if stage_callables is None:
        ensure_suite_sys_path(env_roots=env_roots)

    harness = detect_harness(payload)
    event = extract_event_name(payload)
    tool_name = extract_tool_name(payload, harness)
    working_payload = _clone_working_payload(payload)
    _normalize_workspace_cwd(working_payload)

    working_cwd = str(working_payload.get("cwd") or "")
    raw_ws = working_payload.get("workspacePaths")
    working_ws: list[str] = (
        [str(p) for p in raw_ws if isinstance(p, str)] if isinstance(raw_ws, list) else []
    )

    def _enter_dispatch_cache() -> contextlib.AbstractContextManager[Any]:
        global _GUARDS_MOD
        with contextlib.suppress(Exception):
            if _GUARDS_MOD is None:
                _GUARDS_MOD = importlib.import_module("eutectic.guards")
            cache_cm = getattr(_GUARDS_MOD, "dispatch_transcript_cache", None)
            if callable(cache_cm):
                cm = cache_cm()
                if isinstance(cm, contextlib.AbstractContextManager):
                    return cm
        return contextlib.nullcontext()

    with _enter_dispatch_cache():
        return _dispatch_payload_inner(
            payload=payload,
            working_payload=working_payload,
            harness=harness,
            event=event,
            tool_name=tool_name,
            working_cwd=working_cwd,
            working_ws=working_ws,
            stages=stages,
            stage_callables=stage_callables,
            env_roots=env_roots,
            skip_stages=skip_stages,
            skip_root_stages=skip_root_stages,
        )


def _dispatch_payload_inner(
    *,
    payload: Mapping[str, Any],
    working_payload: dict[str, Any],
    harness: str,
    event: str,
    tool_name: str,
    working_cwd: str,
    working_ws: list[str],
    stages: Sequence[StageSpec],
    stage_callables: Mapping[str, StageCallable] | None,
    env_roots: str | None,
    skip_stages: Sequence[str] | frozenset[str] | None,
    skip_root_stages: Sequence[str] | frozenset[str] | None,
) -> dict[str, Any]:
    del payload
    worker_flag_cache: bool | None = None

    def _get_is_worker() -> bool:
        nonlocal worker_flag_cache
        if worker_flag_cache is None:
            if stage_callables is not None:
                ensure_suite_sys_path(env_roots=env_roots)
            worker_flag_cache = _is_worker_session(working_payload)
        return worker_flag_cache

    raw_skip = (
        [os.environ.get("EUTECTIC_SUITE_SKIP_STAGES", "")]
        if skip_stages is None
        else list(skip_stages)
    )
    raw_root_skip = (
        [os.environ.get("EUTECTIC_SUITE_SKIP_ROOT_STAGES", "")]
        if skip_root_stages is None
        else list(skip_root_stages)
    )
    effective_skip = set(_expand_stage_names(raw_skip))
    root_skip_set = _expand_stage_names(raw_root_skip)
    if root_skip_set and not _get_is_worker():
        effective_skip.update(root_skip_set)

    accumulated_overwrite: dict[str, Any] = {}
    accumulated_tool_input: dict[str, Any] | None = None
    accumulated_reasons: list[str] = []
    accumulated_contexts: list[str] = []
    accumulated_inject_steps: list[Any] = []
    accumulated_overwrite_result: str | None = None
    intervening_stages: list[str] = []

    def _note_stage(stage_name: str) -> None:
        if stage_name and stage_name not in intervening_stages:
            intervening_stages.append(stage_name)

    def _finalize(resp: dict[str, Any]) -> dict[str, Any]:
        trace_on = _trace_hooks_enabled()
        decision_label, is_intervention, rule_ids = _classify_telemetry_outcome(
            resp, intervening_stages
        )
        if trace_on or is_intervention:
            is_w = _get_is_worker()
            if trace_on or (is_w and is_intervention):
                _record_suite_telemetry(
                    cwd=working_cwd,
                    is_worker=is_w,
                    event=event,
                    tool=tool_name,
                    decision=decision_label,
                    rule_ids=rule_ids,
                )
        return resp

    def _resolve_fail_closed(stage_name: str) -> tuple[Path | None, bool]:
        safety_cfg = _configured_safety_stage_config(stage_name, working_cwd, working_ws)
        return safety_cfg, (safety_cfg is not None or _is_env_fail_closed_stage(stage_name))

    for stage in stages:
        if stage.name in effective_skip:
            continue
        if not _stage_applies(stage, event, tool_name):
            continue

        if stage_callables is not None:
            fn = _resolve_stage_override(stage, stage_callables)
            if fn is None:
                continue
        else:
            fn, load_exc = _load_stage_callable_checked(stage)
            if fn is None:
                safety_cfg, fail_closed_stage = _resolve_fail_closed(stage.name)
                if load_exc is not None and (
                    fail_closed_stage or not isinstance(load_exc, ModuleNotFoundError)
                ):
                    _record_suite_diagnostic(
                        stage.name,
                        "import",
                        load_exc,
                        cwd=working_cwd,
                        fail_closed=fail_closed_stage,
                    )
                if fail_closed_stage and event in _PRE_TOOL_EVENTS:
                    cfg_note = f" while '{safety_cfg.name}' is active" if safety_cfg else ""
                    deny_msg = (
                        f"Eutectic [suite.safety_stage_failed_closed]: configured safety stage "
                        f"'{stage.name}' failed to load ({load_exc}){cfg_note}; refusing to fail open."
                    )
                    _note_stage(stage.name)
                    return _finalize(_format_deny_response(harness, {}, deny_msg))
                continue

        if harness == "gemini-cli" and not stage.native_gemini_cli:
            stage_payload = _adapt_gemini_payload_for_claude_stage(working_payload, event, tool_name)
            if stage_payload is None:
                continue
        else:
            stage_payload = _clone_working_payload(working_payload)

        try:
            raw_resp = fn(stage_payload)
        except Exception as exc:
            safety_cfg, fail_closed_stage = _resolve_fail_closed(stage.name)
            _record_suite_diagnostic(
                stage.name,
                "runtime",
                exc,
                cwd=working_cwd,
                fail_closed=fail_closed_stage,
            )
            if fail_closed_stage and event in _PRE_TOOL_EVENTS:
                cfg_note = f" while '{safety_cfg.name}' is active" if safety_cfg else ""
                deny_msg = (
                    f"Eutectic [suite.safety_stage_failed_closed]: configured safety stage "
                    f"'{stage.name}' raised {type(exc).__name__} ({exc}){cfg_note}; refusing to fail open."
                )
                _note_stage(stage.name)
                return _finalize(_format_deny_response(harness, {}, deny_msg))
            if fail_closed_stage and event in _STOP_EVENTS:
                cfg_note = f" while '{safety_cfg.name}' is active" if safety_cfg else ""
                deny_msg = (
                    f"Eutectic [suite.safety_stage_failed_closed]: configured safety stage "
                    f"'{stage.name}' raised {type(exc).__name__} ({exc}){cfg_note}; refusing to fail open."
                )
                _note_stage(stage.name)
                return _finalize(_format_stop_block_response(harness, {"decision": "block", "reason": deny_msg}))
            continue

        if not isinstance(raw_resp, Mapping):
            continue

        # 1. Stop / SubagentStop / AfterAgent blocking short-circuits immediately.
        if event in _STOP_EVENTS and raw_resp.get("decision") in ("block", "continue", "deny"):
            _note_stage(stage.name)
            return _finalize(_format_stop_block_response(harness, raw_resp))

        # 2. PreToolUse / BeforeTool deny short-circuits immediately.
        deny_reason = _extract_pretool_deny_reason(raw_resp)
        if deny_reason is not None:
            _note_stage(stage.name)
            return _finalize(_format_deny_response(harness, raw_resp, deny_reason))

        # 3. Propagate Antigravity overwrite mutations into working payload and final output.
        overwrite = raw_resp.get("overwrite")
        if isinstance(overwrite, Mapping) and overwrite:
            _note_stage(stage.name)
            accumulated_overwrite.update(overwrite)
            _merge_antigravity_args(working_payload, overwrite)

        # 4. Propagate Claude Code / Gemini CLI hookSpecificOutput mutations and metadata.
        hso = raw_resp.get("hookSpecificOutput")
        if isinstance(hso, Mapping):
            hso_patch = _extract_hso_tool_input_patch(hso)
            if hso_patch:
                _note_stage(stage.name)
                if accumulated_tool_input is None:
                    raw_base = (
                        working_payload.get("tool_input")
                        if "tool_input" in working_payload
                        else working_payload.get("toolInput")
                    )
                    accumulated_tool_input = _decode_mapping(raw_base)
                accumulated_tool_input.update(hso_patch)
                _merge_tool_input(working_payload, accumulated_tool_input)
            if hso.get("permissionDecisionReason") or hso.get("additionalContext"):
                _note_stage(stage.name)
            _append_unique(accumulated_reasons, hso.get("permissionDecisionReason"))
            _append_unique(accumulated_contexts, hso.get("additionalContext"))
        if raw_resp.get("reason") or raw_resp.get("warning"):
            _note_stage(stage.name)
        _append_unique(accumulated_reasons, raw_resp.get("reason"))
        _append_unique(accumulated_reasons, raw_resp.get("warning"))
        if isinstance(raw_resp.get("overwriteResult"), str):
            _note_stage(stage.name)
            accumulated_overwrite_result = str(raw_resp["overwriteResult"])

        # 5. Preserve Antigravity PreInvocation context injection steps.
        inject_steps = raw_resp.get("injectSteps")
        if isinstance(inject_steps, list) and inject_steps:
            _note_stage(stage.name)
            accumulated_inject_steps.extend(inject_steps)

    # Emit final composed non-deny response for the detected harness and event.
    if event in _POST_TOOL_EVENTS:
        if harness == "claude-code" and accumulated_contexts:
            return _finalize(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": " | ".join(accumulated_contexts),
                    }
                }
            )
        if harness == "gemini-cli" and accumulated_contexts:
            return _finalize(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "AfterTool",
                        "additionalContext": " | ".join(accumulated_contexts),
                    }
                }
            )
        if harness == "antigravity" and accumulated_overwrite_result is not None:
            return _finalize({"overwriteResult": accumulated_overwrite_result})
        return _finalize({})

    if event == "BeforeToolSelection" or event in _STOP_EVENTS:
        return _finalize({})

    if event in _PROMPT_EVENTS:
        if harness == "claude-code" and accumulated_contexts:
            return _finalize(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "UserPromptSubmit",
                        "additionalContext": " | ".join(accumulated_contexts),
                    }
                }
            )
        if harness == "gemini-cli" and accumulated_contexts:
            return _finalize(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "BeforeAgent",
                        "additionalContext": " | ".join(accumulated_contexts),
                    }
                }
            )
        if harness == "antigravity" and accumulated_inject_steps:
            return _finalize({"injectSteps": accumulated_inject_steps})
        return _finalize({})

    if harness == "gemini-cli":
        if (
            accumulated_tool_input is None
            and not accumulated_reasons
            and not accumulated_contexts
        ):
            return _finalize({})
        gem_out: dict[str, Any] = {}
        if accumulated_tool_input is not None or accumulated_reasons:
            gem_out["decision"] = "allow"
        if accumulated_reasons:
            gem_out["reason"] = " | ".join(accumulated_reasons)
        if accumulated_tool_input is not None or accumulated_contexts:
            gem_hso: dict[str, Any] = {"hookEventName": "BeforeTool"}
            if accumulated_tool_input is not None:
                gem_hso["tool_input"] = accumulated_tool_input
            if accumulated_contexts:
                gem_hso["additionalContext"] = " | ".join(accumulated_contexts)
            gem_out["hookSpecificOutput"] = gem_hso
        return _finalize(gem_out)

    if harness == "claude-code":
        if accumulated_tool_input is None and not accumulated_reasons and not accumulated_contexts:
            return _finalize({})
        hso_out: dict[str, Any] = {"hookEventName": "PreToolUse"}
        if accumulated_tool_input is not None or accumulated_reasons:
            hso_out["permissionDecision"] = "allow"
        if accumulated_reasons:
            hso_out["permissionDecisionReason"] = " | ".join(accumulated_reasons)
        if accumulated_tool_input is not None:
            hso_out["updatedInput"] = accumulated_tool_input
        if accumulated_contexts:
            hso_out["additionalContext"] = " | ".join(accumulated_contexts)
        return _finalize({"hookSpecificOutput": hso_out})

    ag_out: dict[str, Any] = {"decision": "allow"}
    if accumulated_overwrite:
        ag_out["overwrite"] = accumulated_overwrite
    if accumulated_reasons:
        ag_out["reason"] = " | ".join(accumulated_reasons)
    return _finalize(ag_out)


_USAGE_SUMMARY = """usage: suite_dispatch.py [-h] [--version] [--self-test]
                         [--skip-stage STAGE] [--skip-root-stage STAGE]

Single-interpreter in-process hook suite dispatcher across installed control-plane plugins.
Reads one hook JSON event from stdin and emits one composed decision JSON on stdout.

options:
  -h, --help                show this help message and exit
  --version                 show dispatcher version and exit
  --self-test               verify suite stage discovery and in-process dispatch without reading stdin
  --skip-stage STAGE        skip STAGE unconditionally (repeatable or comma-separated)
  --skip-root-stage STAGE   skip STAGE on root sessions while still running it in worker sessions
"""


def _suite_version() -> str:
    """Resolve suite version from eutectic package metadata with a static fallback."""
    ensure_suite_sys_path()
    try:
        mod = importlib.import_module("eutectic")
        ver = getattr(mod, "__version__", "")
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    except Exception:
        pass
    return "0.4.2"


def _run_self_test(env_roots: str | None = None) -> int:
    """Verify suite stage discovery and in-process noop dispatch without reading stdin."""
    roots = ensure_suite_sys_path(env_roots=env_roots)
    handlers = load_stage_handlers(env_roots=env_roots)
    stage_order = [stage.name for stage in SUITE_STAGES]
    loaded_stages = [stage.name for stage in SUITE_STAGES if stage.name in handlers]
    missing_stages = [stage.name for stage in SUITE_STAGES if stage.name not in handlers]
    noop = dispatch_payload(
        {
            "hookEventName": "PreToolUse",
            "cwd": "/nonexistent_eutectic_self_test_dir",
            "modelName": "orchestrator (carbon)",
            "toolCall": {"name": "swarm_wait", "args": {"since": 0}},
        },
        stage_callables=handlers,
    )
    ok = "eutectic" in handlers and noop == {"decision": "allow"}
    report: dict[str, Any] = {
        "status": "ok" if ok else "failed",
        "version": _suite_version(),
        "discovered_roots": [str(root) for root in roots],
        "stage_order": stage_order,
        "loaded_stages": loaded_stages,
        "missing_stages": missing_stages,
        "noop": noop,
    }
    sys.stdout.write(json.dumps(report, sort_keys=True) + "\n")
    return 0 if ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    """Read one hook JSON event from stdin or run diagnostic flags (-h/--help, --version, --self-test)."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    cli_skip_stages: list[str] = []
    cli_skip_root_stages: list[str] = []
    if args_list:
        if "-h" in args_list or "--help" in args_list:
            sys.stdout.write(_USAGE_SUMMARY)
            return 0
        if args_list == ["--version"]:
            sys.stdout.write(f"eutectic-suite-dispatch {_suite_version()}\n")
            return 0
        if args_list == ["--self-test"]:
            return _run_self_test()
        idx = 0
        unknown: list[str] = []
        while idx < len(args_list):
            tok = args_list[idx]
            if tok == "--skip-stage" and idx + 1 < len(args_list):
                cli_skip_stages.append(args_list[idx + 1])
                idx += 2
            elif tok.startswith("--skip-stage="):
                cli_skip_stages.append(tok.split("=", 1)[1])
                idx += 1
            elif tok == "--skip-root-stage" and idx + 1 < len(args_list):
                cli_skip_root_stages.append(args_list[idx + 1])
                idx += 2
            elif tok.startswith("--skip-root-stage="):
                cli_skip_root_stages.append(tok.split("=", 1)[1])
                idx += 1
            else:
                unknown.append(tok)
                idx += 1
        if unknown:
            sys.stderr.write(
                f"suite_dispatch.py: unrecognized arguments: {' '.join(unknown)}\n{_USAGE_SUMMARY}"
            )
            return 2

    raw = ""
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            out = _fail_open_for_raw(raw)
        else:
            parsed = json.loads(raw)
            out = (
                dispatch_payload(
                    parsed,
                    skip_stages=cli_skip_stages if cli_skip_stages else None,
                    skip_root_stages=cli_skip_root_stages if cli_skip_root_stages else None,
                )
                if isinstance(parsed, dict)
                else _fail_open_for_raw(raw)
            )
    except Exception as exc:
        _record_suite_diagnostic("suite_dispatch", "stdin", exc, fail_closed=False)
        out = _fail_open_for_raw(raw)
    sys.stdout.write(json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
