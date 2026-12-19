"""Multi-harness wire protocol adapter for Claude Code, Google Antigravity, and Gemini CLI."""
from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .alloy import RouteExplanation, explain_swarm_route, is_swarm_control_tool
from .config import RouterConfig
from .guards import (
    _is_command_tool,
    _read_small_transcript_bytes,
    check_shell_post_output_advisory,
    check_shell_pre_verbose_advisory,
    check_unchanged_duplicate_read,
    check_unchanged_duplicate_shell,
    check_worker_context_horizon,
    check_worker_control_plane_state_tamper,
    check_worker_diff_blast_radius,
    check_worker_edit_trajectory,
    check_worker_readonly_pola,
    check_worker_test_lock,
    ensure_worker_diff_baseline,
    handle_edit,
    handle_manage_task,
    handle_post_message,
    handle_read_or_executor_op,
    handle_schedule,
    handle_swarm_wait,
    infer_active_human_turn_input,
    is_parent_executor,
    is_post_message_tool,
    is_swarm_or_kernel_transcript,
    is_swarm_wait_tool,
    resolve_transcript_path,
)
from .quota import QUOTA_ERROR_MARKERS, handle_post_tool_use
from .text import BYPASS_TURN_FLAGS, INLINE_EDIT_TURN_FLAGS, extract_turn_flags

CLAUDE_CODE_EDIT_TOOLS: frozenset[str] = frozenset({
    "Edit",
    "MultiEdit",
    "Write",
    "NotebookEdit",
})

CLAUDE_CODE_READ_TOOLS: frozenset[str] = frozenset({
    "Read",
    "Grep",
    "Glob",
})

CLAUDE_CODE_SHELL_TOOLS: frozenset[str] = frozenset({
    "Bash",
})

_GEMINI_CLI_EVENTS: frozenset[str] = frozenset({
    "BeforeTool",
    "AfterTool",
    "BeforeToolSelection",
    "BeforeAgent",
    "AfterAgent",
})

_GEMINI_CLI_EDIT_TOOLS: frozenset[str] = frozenset({
    "write_file",
    "replace",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
    "Edit",
    "Write",
})

_GEMINI_CLI_READ_TOOLS: frozenset[str] = frozenset({
    "read_file",
    "read_many_files",
    "grep_search",
    "search_file_content",
    "glob",
    "list_directory",
    "find_by_name",
    "list_dir",
    "Read",
    "Grep",
    "Glob",
})

_GEMINI_CLI_SHELL_TOOLS: frozenset[str] = frozenset({
    "run_shell_command",
    "run_command",
    "execute_command",
    "Bash",
    "shell",
    "terminal",
})


def infer_transcript_model(transcript_path: str) -> str:
    """Infer the newest non-synthetic model string from the tail of a JSONL transcript."""
    if not transcript_path:
        return ""
    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")

    def _scan_lines(lines: list[str]) -> str:
        for line in reversed(lines):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            raw_msg = obj.get("message")
            msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else {}
            for candidate in (
                msg.get("model"),
                obj.get("model"),
                obj.get("modelName"),
                obj.get("model_name"),
            ):
                if isinstance(candidate, str):
                    norm = candidate.strip().lower()
                    if norm and norm != "<synthetic>":
                        return norm
        return ""

    target = p
    is_complete = True
    size = -1
    cached_raw = b""
    for cand in (full_p, p) if full_p != p else (p,):
        c_complete, c_size, c_raw = _read_small_transcript_bytes(cand)
        if not c_complete or c_size >= 0:
            target = cand
            is_complete, size, cached_raw = c_complete, c_size, c_raw
            break
    if is_complete:
        if size <= 0 or not cached_raw:
            return ""
        return _scan_lines(cached_raw.decode("utf-8", errors="ignore").splitlines())

    try:
        with target.open("rb") as fh:
            for window in (32_768, 524_288):
                offset = max(0, size - window)
                fh.seek(offset)
                chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
                lines = chunk.splitlines()
                if offset > 0 and lines:
                    lines = lines[1:]
                found = _scan_lines(lines)
                if found:
                    return found
                if offset == 0:
                    break
    except OSError:
        return ""
    return ""


def detect_harness(payload: dict[str, Any], harness_override: str = "auto") -> str:
    """Detect whether a hook JSON payload uses Claude Code, Google Antigravity, or Gemini CLI wire schema."""
    override = (harness_override or "auto").strip().lower()
    if override in ("antigravity", "claude-code", "gemini-cli"):
        return override
    event_name = str(payload.get("hook_event_name") or payload.get("event") or "").strip()
    if event_name in _GEMINI_CLI_EVENTS:
        return "gemini-cli"
    if "toolCall" in payload or "hookEventName" in payload:
        return "antigravity"
    if "tool_name" in payload or "hook_event_name" in payload or "tool_input" in payload:
        return "claude-code"
    return "antigravity"


def format_claude_code_pre_tool_output(
    explanation: RouteExplanation,
    tool_input: dict[str, Any],
) -> dict[str, Any]:
    """Translate a RouteExplanation into a Claude Code PreToolUse hookSpecificOutput response."""
    if explanation.decision != "allow":
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny" if explanation.decision == "deny" else explanation.decision,
                "permissionDecisionReason": f"Eutectic [{explanation.rule_id}]: {explanation.reason}",
            }
        }
    req_model = str(tool_input.get("model") or "")
    if explanation.overwrite_model and explanation.overwrite_model != req_model:
        updated = dict(tool_input)
        updated["model"] = explanation.overwrite_model
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": f"Eutectic [{explanation.rule_id}]: {explanation.reason}",
                "updatedInput": updated,
            }
        }
    return {}


def _is_claude_code_architect_parent(parent_model: str, cfg: RouterConfig) -> bool:
    """Return True when a Claude Code parent model is explicitly running an Architect-tier model."""
    pm = parent_model.strip().lower()
    if not pm:
        return False
    return (
        pm == cfg.models.architect.lower()
        or "opus" in pm
        or "carbon" in pm
        or "orchestrator" in pm
        or pm.startswith("o3")
    )


def _extract_claude_code_post_error(payload: dict[str, Any]) -> str:
    """Extract quota/rate-limit error text from Claude Code or Gemini CLI post-tool payload fields."""
    raw_err = payload.get("error")
    if raw_err:
        return str(raw_err)
    tool_resp = (
        payload.get("tool_response") if "tool_response" in payload else payload.get("toolResponse")
    )
    if isinstance(tool_resp, dict):
        nested = tool_resp.get("error")
        if nested:
            return str(nested)
        nested_msg = tool_resp.get("message") or tool_resp.get("output") or tool_resp.get("stderr")
        if isinstance(nested_msg, str):
            low = nested_msg.lower()
            if any(marker in low for marker in QUOTA_ERROR_MARKERS):
                return nested_msg
    elif isinstance(tool_resp, str):
        low = tool_resp.lower()
        if any(marker in low for marker in QUOTA_ERROR_MARKERS):
            return tool_resp
    return ""


def _claude_code_deny(reason: str) -> dict[str, Any]:
    """Build a Claude Code PreToolUse deny response."""
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def session_memory_context(session_id: str, cwd: str, workspace_paths: Sequence[str] = ()) -> str:
    """Return the once-per-session Cumulative Memory brief, or "" on every later turn (cache-safe)."""
    from .store import session_memory_brief_once

    for start in (*workspace_paths, cwd):
        if start and (brief := session_memory_brief_once(start, session_id)):
            return brief
    return ""


def handle_claude_code_payload(payload: dict[str, Any], cfg: RouterConfig) -> dict[str, Any]:
    """Handle a Claude Code PreToolUse or PostToolUse hook payload."""
    event = str(payload.get("hook_event_name") or "PreToolUse").strip()
    tool_name = str(payload.get("tool_name") or "").strip()
    tool_input = payload.get("tool_input")
    transcript_path = resolve_transcript_path(payload)
    cwd = str(payload.get("cwd") or "")
    conv_id = str(payload.get("session_id") or "")

    if event in ("UserPromptSubmit", "SessionStart"):
        ensure_worker_diff_baseline(conv_id, transcript_path, cwd=cwd)
        if event == "UserPromptSubmit" and (brief := session_memory_context(conv_id, cwd)):
            return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": brief}}
        return {}

    if event == "PostToolUse":
        err_str = _extract_claude_code_post_error(payload)
        norm_post: dict[str, Any] = {
            "hookEventName": "PostToolUse",
            "transcriptPath": transcript_path,
            "toolCall": {
                "name": tool_name,
                "args": tool_input if isinstance(tool_input, dict) else {},
            },
            "error": err_str,
        }
        handle_post_tool_use(norm_post, cfg)
        if tool_name in CLAUDE_CODE_SHELL_TOOLS or _is_command_tool(tool_name):
            advisory = check_shell_post_output_advisory(payload, cfg)
            if advisory:
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": advisory,
                    }
                }
        return {}

    raw_last_input = str(payload.get("last_user_input") or "")
    last_input = (
        infer_active_human_turn_input(transcript_path, raw_last_input)
        if transcript_path
        else raw_last_input
    )
    turn_flags = extract_turn_flags(last_input)
    if turn_flags & BYPASS_TURN_FLAGS:
        return {}

    if not isinstance(tool_input, dict):
        return {}

    # Case A: Claude Code Task / Agent subagent dispatch
    if tool_name in ("Task", "Agent"):
        sub_type = str(tool_input.get("subagent_type") or "").strip().lower()
        if sub_type and sub_type in {s.lower() for s in cfg.specialist_subagents}:
            return {}
        name = str(
            tool_input.get("description")
            or tool_input.get("name")
            or tool_input.get("subagent_type")
            or "task-worker"
        )
        brief = str(tool_input.get("prompt") or tool_input.get("brief") or "")
        req_model = str(tool_input.get("model") or "")
        swarm_args: dict[str, Any] = {
            "action": "add",
            "name": name,
            "brief": brief,
            "model": req_model,
        }
        fork_val = str(tool_input.get("fork") or "").strip()
        if fork_val:
            swarm_args["fork"] = fork_val
        resume_val = str(tool_input.get("resume") or "").strip()
        if resume_val:
            swarm_args["resume"] = resume_val
        exp = explain_swarm_route(
            swarm_args,
            last_input=last_input,
            transcript_path=transcript_path,
            cfg=cfg,
            conv_id=conv_id,
        )
        return format_claude_code_pre_tool_output(exp, tool_input)

    # Case B: MCP or native swarm tool calls inside Claude Code (including swarm_wait & post_message guards)
    if is_swarm_wait_tool(tool_name):
        wait_res = handle_swarm_wait(
            tool_input, last_input, transcript_path, cfg, conv_id=conv_id, cwd=cwd
        )
        if wait_res.get("decision") == "deny":
            return _claude_code_deny(str(wait_res.get("reason") or "Swarm wait denied."))
        return {}

    if is_post_message_tool(tool_name):
        post_res = handle_post_message(
            tool_input, last_input, transcript_path, cfg, cwd=cwd
        )
        if post_res.get("decision") == "deny":
            return _claude_code_deny(str(post_res.get("reason") or "Worker post_message denied."))
        return {}

    if is_swarm_control_tool(tool_name):
        exp = explain_swarm_route(
            tool_input,
            last_input=last_input,
            transcript_path=transcript_path,
            cfg=cfg,
            conv_id=conv_id,
        )
        return format_claude_code_pre_tool_output(exp, tool_input)

    if tool_name == "schedule" or tool_name.lower().endswith(("__schedule", "/schedule", ".schedule")):
        parent_model = (
            str(payload.get("model") or os.environ.get("CLAUDE_MODEL") or "").strip().lower()
            or infer_transcript_model(transcript_path)
        )
        sched_res = handle_schedule(tool_input, parent_model, last_input, transcript_path, cfg)
        if sched_res.get("decision") == "deny":
            return _claude_code_deny(str(sched_res.get("reason") or "Polling schedule denied."))
        return {}

    # Case C: Inline file edits (worker horizon/POLA/test-lock/trajectory + Architect parent edit cap)
    if tool_name in CLAUDE_CODE_EDIT_TOOLS:
        parent_model = (
            str(payload.get("model") or os.environ.get("CLAUDE_MODEL") or "").strip().lower()
            or infer_transcript_model(transcript_path)
        )
        target = str(
            tool_input.get("file_path")
            or tool_input.get("notebook_path")
            or tool_input.get("Path")
            or ""
        )
        edit_args: dict[str, Any] = dict(tool_input)
        edit_args["Path"] = target
        tamper_deny = check_worker_control_plane_state_tamper(
            edit_args,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
            cwd=cwd,
        )
        if tamper_deny is not None:
            return _claude_code_deny(
                str(tamper_deny.get("reason") or "Worker cannot tamper with control-plane state.")
            )
        horizon_deny = check_worker_context_horizon(
            edit_args,
            last_input,
            transcript_path,
            cfg,
            cwd=cwd,
        )
        if horizon_deny is not None:
            return _claude_code_deny(str(horizon_deny.get("reason") or "Worker context horizon reached."))

        pola_deny = check_worker_readonly_pola(
            edit_args,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
        )
        if pola_deny is not None:
            return _claude_code_deny(str(pola_deny.get("reason") or "Read-only worker cannot edit files."))

        test_lock_deny = check_worker_test_lock(
            edit_args,
            last_input,
            transcript_path,
            cfg,
        )
        if test_lock_deny is not None:
            return _claude_code_deny(str(test_lock_deny.get("reason") or "Locked test path cannot be edited."))

        blast_deny = check_worker_diff_blast_radius(
            edit_args,
            last_input,
            transcript_path,
            cfg,
            conv_id=conv_id,
            cwd=cwd,
        )
        if blast_deny is not None:
            return _claude_code_deny(str(blast_deny.get("reason") or "Worker diff blast radius reached."))

        if not _is_claude_code_architect_parent(parent_model, cfg):
            traj_deny = check_worker_edit_trajectory(
                edit_args,
                parent_model,
                transcript_path,
                cfg,
            )
            if traj_deny is not None:
                return _claude_code_deny(
                    str(traj_deny.get("reason") or "Worker verification failure streak reached.")
                )
            return {}

        if turn_flags & INLINE_EDIT_TURN_FLAGS:
            return {}

        res = handle_edit(
            edit_args,
            model_name="gemini-4-carbon-high",
            conv_id=str(payload.get("session_id") or "default"),
            last_input=last_input,
            transcript_path=transcript_path,
            cfg=cfg,
            cwd=cwd,
        )
        if res.get("decision") == "deny":
            return _claude_code_deny(str(res.get("reason") or "Inline Architect edit cap reached."))
        return {}

    # Case D: Worker read horizon, duplicate unchanged reads, and heavy Architect parent scout offload
    if tool_name in CLAUDE_CODE_READ_TOOLS:
        target = str(
            tool_input.get("file_path")
            or tool_input.get("path")
            or tool_input.get("pattern")
            or tool_input.get("Path")
            or tool_input.get("SearchPath")
            or ""
        )
        read_args: dict[str, Any] = dict(tool_input)
        if target and "Path" not in read_args:
            read_args["Path"] = target

        if is_swarm_or_kernel_transcript(transcript_path, cwd=cwd):
            tamper_deny = check_worker_control_plane_state_tamper(
                read_args,
                last_input,
                transcript_path,
                cfg,
                tool_name=tool_name,
                cwd=cwd,
            )
            if tamper_deny is not None:
                return _claude_code_deny(
                    str(tamper_deny.get("reason") or "Worker cannot access control-plane state.")
                )
            horizon_deny = check_worker_context_horizon(
                read_args,
                last_input,
                transcript_path,
                cfg,
                tool_name=tool_name,
                cwd=cwd,
            )
            if horizon_deny is not None:
                return _claude_code_deny(
                    str(horizon_deny.get("reason") or "Worker context horizon reached.")
                )
            if tool_name == "Read":
                dup_deny = check_unchanged_duplicate_read(read_args, last_input, transcript_path, cfg)
                if dup_deny is not None:
                    return _claude_code_deny(
                        str(dup_deny.get("reason") or "Unchanged duplicate read denied.")
                    )
            ensure_worker_diff_baseline(conv_id, transcript_path, target_path=target, cwd=cwd)
            return {}

        if tool_name == "Read":
            dup_deny = check_unchanged_duplicate_read(read_args, last_input, transcript_path, cfg)
            if dup_deny is not None:
                return _claude_code_deny(str(dup_deny.get("reason") or "Unchanged duplicate read denied."))

        parent_model = (
            str(payload.get("model") or os.environ.get("CLAUDE_MODEL") or "").strip().lower()
            or infer_transcript_model(transcript_path)
        )
        if _is_claude_code_architect_parent(parent_model, cfg):
            mapped_tool = (
                "read_file"
                if tool_name == "Read"
                else ("grep_search" if tool_name == "Grep" else "find_by_name")
            )
            res = handle_read_or_executor_op(
                read_args,
                "gemini-4-carbon-high",
                conv_id or "default",
                last_input,
                transcript_path,
                cfg,
                tool_name=mapped_tool,
                cwd=cwd,
            )
            if res.get("decision") == "deny":
                return _claude_code_deny(str(res.get("reason") or "Heavy parent read budget reached."))
        return {}

    # Case E: Shell governance (worker horizon/POLA/test-lock, dedup, heavy parent offload, verbose guidance)
    if tool_name in CLAUDE_CODE_SHELL_TOOLS:
        tamper_deny = check_worker_control_plane_state_tamper(
            tool_input,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
            cwd=cwd,
        )
        if tamper_deny is not None:
            return _claude_code_deny(
                str(tamper_deny.get("reason") or "Worker shell cannot access control-plane state.")
            )
        horizon_deny = check_worker_context_horizon(
            tool_input,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
            cwd=cwd,
        )
        if horizon_deny is not None:
            return _claude_code_deny(str(horizon_deny.get("reason") or "Worker context horizon reached."))
        pola_deny = check_worker_readonly_pola(
            tool_input,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
        )
        if pola_deny is not None:
            return _claude_code_deny(
                str(pola_deny.get("reason") or "Read-only worker cannot run mutating shell commands.")
            )
        test_lock_deny = check_worker_test_lock(
            tool_input,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
        )
        if test_lock_deny is not None:
            return _claude_code_deny(
                str(test_lock_deny.get("reason") or "Locked test path cannot be modified via shell.")
            )
        dup_sh_deny = check_unchanged_duplicate_shell(tool_input, last_input, transcript_path, cfg)
        if dup_sh_deny is not None:
            return _claude_code_deny(
                str(dup_sh_deny.get("reason") or "Unchanged duplicate shell command denied.")
            )
        if is_swarm_or_kernel_transcript(transcript_path, cwd=cwd):
            ensure_worker_diff_baseline(conv_id, transcript_path, cwd=cwd)
        else:
            parent_model = (
                str(payload.get("model") or os.environ.get("CLAUDE_MODEL") or "").strip().lower()
                or infer_transcript_model(transcript_path)
            )
            if _is_claude_code_architect_parent(parent_model, cfg) or is_parent_executor(parent_model, cfg):
                eff_model = (
                    "gemini-4-carbon-high"
                    if _is_claude_code_architect_parent(parent_model, cfg)
                    else parent_model
                )
                sh_res = handle_read_or_executor_op(
                    tool_input,
                    eff_model,
                    conv_id or "default",
                    last_input,
                    transcript_path,
                    cfg,
                    tool_name="Bash",
                    cwd=cwd,
                )
                if sh_res.get("decision") == "deny":
                    return _claude_code_deny(
                        str(sh_res.get("reason") or "Heavy parent shell budget reached.")
                    )
        pre_advisory = check_shell_pre_verbose_advisory(tool_input, cfg)
        if pre_advisory:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "additionalContext": pre_advisory,
                }
            }
        return {}

    return {}


def _to_gemini_cli_resp(res: dict[str, Any] | None) -> dict[str, Any]:
    """Translate an internal allow/deny guard dict into a Gemini CLI hook JSON response."""
    if res is not None and res.get("decision") == "deny":
        return {"decision": "deny", "reason": str(res.get("reason") or "Blocked by Eutectic.")}
    return {}


def handle_gemini_cli_payload(payload: dict[str, Any], cfg: RouterConfig) -> dict[str, Any]:
    """Handle a Gemini CLI BeforeTool, AfterTool, or BeforeToolSelection hook payload."""
    event = str(payload.get("hook_event_name") or payload.get("event") or "BeforeTool").strip()
    if event in ("BeforeToolSelection", "AfterAgent"):
        return {}

    transcript_path = resolve_transcript_path(payload)
    cwd = str(payload.get("cwd") or "")
    conv_id = str(payload.get("session_id") or payload.get("conversationId") or "default").strip() or "default"
    if event == "BeforeAgent":
        ensure_worker_diff_baseline(conv_id, transcript_path, cwd=cwd)
        if brief := session_memory_context(conv_id, cwd):
            return {"hookSpecificOutput": {"hookEventName": "BeforeAgent", "additionalContext": brief}}
        return {}

    tool_name = str(payload.get("tool_name") or payload.get("toolName") or "").strip()
    raw_input = payload.get("tool_input") if "tool_input" in payload else payload.get("toolInput")
    if isinstance(raw_input, str):
        try:
            parsed_in = json.loads(raw_input)
            tool_input: dict[str, Any] | None = parsed_in if isinstance(parsed_in, dict) else None
        except ValueError:
            tool_input = None
    elif isinstance(raw_input, dict):
        tool_input = raw_input
    else:
        tool_input = None

    if event == "AfterTool":
        err_str = _extract_claude_code_post_error(payload)
        norm_post: dict[str, Any] = {
            "hookEventName": "PostToolUse",
            "transcriptPath": transcript_path,
            "toolCall": {
                "name": tool_name,
                "args": tool_input if isinstance(tool_input, dict) else {},
            },
            "error": err_str,
        }
        handle_post_tool_use(norm_post, cfg)
        if tool_name in _GEMINI_CLI_SHELL_TOOLS or _is_command_tool(tool_name):
            advisory = check_shell_post_output_advisory(payload, cfg)
            if advisory:
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "AfterTool",
                        "additionalContext": advisory,
                    }
                }
        return {}

    raw_last_input = str(
        payload.get("last_user_input")
        or payload.get("lastUserInput")
        or payload.get("prompt")
        or ""
    )
    last_input = (
        infer_active_human_turn_input(transcript_path, raw_last_input)
        if transcript_path
        else raw_last_input
    )
    if extract_turn_flags(last_input) & BYPASS_TURN_FLAGS:
        return {}

    if not isinstance(tool_input, dict):
        return {}

    model_name = (
        str(
            payload.get("model")
            or payload.get("modelName")
            or os.environ.get("GEMINI_MODEL")
            or ""
        )
        .strip()
        .lower()
        or infer_transcript_model(transcript_path)
    )

    if is_swarm_wait_tool(tool_name):
        return _to_gemini_cli_resp(
            handle_swarm_wait(tool_input, last_input, transcript_path, cfg, conv_id=conv_id, cwd=cwd)
        )

    if is_post_message_tool(tool_name):
        return _to_gemini_cli_resp(
            handle_post_message(tool_input, last_input, transcript_path, cfg, cwd=cwd)
        )

    if is_swarm_control_tool(tool_name):
        exp = explain_swarm_route(
            tool_input,
            last_input=last_input,
            transcript_path=transcript_path,
            cfg=cfg,
            conv_id=conv_id,
        )
        if exp.decision == "deny":
            return {"decision": "deny", "reason": f"Eutectic [{exp.rule_id}]: {exp.reason}"}
        return {}

    if tool_name == "manage_task":
        return _to_gemini_cli_resp(handle_manage_task(tool_input, last_input, transcript_path, cfg))

    if tool_name == "schedule":
        return _to_gemini_cli_resp(
            handle_schedule(tool_input, model_name, last_input, transcript_path, cfg)
        )

    if tool_name in _GEMINI_CLI_EDIT_TOOLS:
        target = str(
            tool_input.get("file_path")
            or tool_input.get("path")
            or tool_input.get("Path")
            or tool_input.get("TargetFile")
            or ""
        )
        edit_args: dict[str, Any] = dict(tool_input)
        if target and "Path" not in edit_args:
            edit_args["Path"] = target
        return _to_gemini_cli_resp(
            handle_edit(edit_args, model_name, conv_id, last_input, transcript_path, cfg, cwd=cwd)
        )

    if tool_name in _GEMINI_CLI_SHELL_TOOLS:
        tamper_deny = check_worker_control_plane_state_tamper(
            tool_input,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
            cwd=cwd,
        )
        if tamper_deny is not None:
            return _to_gemini_cli_resp(tamper_deny)
        horizon_deny = check_worker_context_horizon(
            tool_input,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
            cwd=cwd,
        )
        if horizon_deny is not None:
            return _to_gemini_cli_resp(horizon_deny)
        pola_deny = check_worker_readonly_pola(
            tool_input,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
        )
        if pola_deny is not None:
            return _to_gemini_cli_resp(pola_deny)
        test_lock_deny = check_worker_test_lock(
            tool_input,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
        )
        if test_lock_deny is not None:
            return _to_gemini_cli_resp(test_lock_deny)
        op_res = handle_read_or_executor_op(
            tool_input,
            model_name,
            conv_id,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
            cwd=cwd,
        )
        if op_res.get("decision") == "deny":
            return _to_gemini_cli_resp(op_res)
        pre_advisory = check_shell_pre_verbose_advisory(tool_input, cfg)
        if pre_advisory:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "BeforeTool",
                    "additionalContext": pre_advisory,
                }
            }
        return {}

    if tool_name in _GEMINI_CLI_READ_TOOLS:
        target = str(
            tool_input.get("file_path")
            or tool_input.get("path")
            or tool_input.get("dir_path")
            or tool_input.get("Path")
            or tool_input.get("TargetFile")
            or tool_input.get("SearchPath")
            or tool_input.get("DirectoryPath")
            or ""
        )
        read_args: dict[str, Any] = dict(tool_input)
        if target and "Path" not in read_args:
            read_args["Path"] = target
        if tool_name in ("read_file", "Read"):
            mapped_read = "read_file"
        elif tool_name in ("grep_search", "search_file_content", "Grep"):
            mapped_read = "grep_search"
        elif tool_name in ("list_directory", "list_dir"):
            mapped_read = "list_dir"
        else:
            mapped_read = "find_by_name"
        return _to_gemini_cli_resp(
            handle_read_or_executor_op(
                read_args,
                model_name,
                conv_id,
                last_input,
                transcript_path,
                cfg,
                tool_name=mapped_read,
                cwd=cwd,
            )
        )

    return {}
