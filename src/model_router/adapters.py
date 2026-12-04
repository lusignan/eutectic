"""Multi-harness wire protocol adapter for Google Antigravity and Claude Code."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .alloy import RouteExplanation, explain_swarm_route, is_swarm_control_tool
from .config import RouterConfig
from .guards import (
    check_worker_context_horizon,
    check_worker_edit_trajectory,
    handle_edit,
    handle_read_or_executor_op,
    infer_claude_last_user_input,
    is_swarm_or_kernel_transcript,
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


def infer_transcript_model(transcript_path: str) -> str:
    """Infer the newest non-synthetic model string from the tail of a JSONL transcript."""
    if not transcript_path:
        return ""
    p = Path(transcript_path).expanduser()
    full_p = p.with_name("transcript_full.jsonl")
    target = full_p if full_p.is_file() else p
    if not target.is_file():
        return ""
    try:
        size = target.stat().st_size
        if size <= 0:
            return ""
        with target.open("rb") as fh:
            for window in (32_768, 524_288):
                offset = max(0, size - window)
                fh.seek(offset)
                chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
                lines = chunk.splitlines()
                if offset > 0 and lines:
                    lines = lines[1:]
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
                if offset == 0:
                    break
    except OSError:
        return ""
    return ""


def detect_harness(payload: dict[str, Any], harness_override: str = "auto") -> str:
    """Detect whether a hook JSON payload uses Antigravity or Claude Code wire schema."""
    override = (harness_override or "auto").strip().lower()
    if override in ("antigravity", "claude-code"):
        return override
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
                "permissionDecisionReason": f"Model Router [{explanation.rule_id}]: {explanation.reason}",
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
                "permissionDecisionReason": f"Model Router [{explanation.rule_id}]: {explanation.reason}",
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
    """Extract quota/rate-limit error text from Claude Code PostToolUse payload fields."""
    raw_err = payload.get("error")
    if raw_err:
        return str(raw_err)
    tool_resp = payload.get("tool_response")
    if isinstance(tool_resp, dict):
        nested = tool_resp.get("error")
        if nested:
            return str(nested)
    elif isinstance(tool_resp, str):
        low = tool_resp.lower()
        if any(marker in low for marker in QUOTA_ERROR_MARKERS):
            return tool_resp
    return ""


def handle_claude_code_payload(payload: dict[str, Any], cfg: RouterConfig) -> dict[str, Any]:
    """Handle a Claude Code PreToolUse or PostToolUse hook payload."""
    event = str(payload.get("hook_event_name") or "PreToolUse").strip()
    tool_name = str(payload.get("tool_name") or "").strip()
    tool_input = payload.get("tool_input")
    transcript_path = str(payload.get("transcript_path") or "")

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
        return {}

    last_input = str(payload.get("last_user_input") or "")
    if not last_input and transcript_path:
        last_input = infer_claude_last_user_input(transcript_path)
    turn_flags = extract_turn_flags(last_input)
    if turn_flags & BYPASS_TURN_FLAGS:
        return {}

    if not isinstance(tool_input, dict):
        return {}

    conv_id = str(payload.get("session_id") or "")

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

    # Case B: MCP or native swarm tool calls inside Claude Code (excluding swarm_wait)
    if is_swarm_control_tool(tool_name):
        exp = explain_swarm_route(
            tool_input,
            last_input=last_input,
            transcript_path=transcript_path,
            cfg=cfg,
            conv_id=conv_id,
        )
        return format_claude_code_pre_tool_output(exp, tool_input)

    # Case C: Inline file edits (worker 50-turn horizon cap + failure-streak guard + Architect parent edit cap)
    if tool_name in CLAUDE_CODE_EDIT_TOOLS:
        if turn_flags & INLINE_EDIT_TURN_FLAGS:
            return {}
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
        horizon_deny = check_worker_context_horizon(
            {"Path": target},
            last_input,
            transcript_path,
            cfg,
        )
        if horizon_deny is not None:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": str(
                        horizon_deny.get("reason") or "Worker context horizon reached."
                    ),
                }
            }
        if not _is_claude_code_architect_parent(parent_model, cfg):
            traj_deny = check_worker_edit_trajectory(
                {"Path": target},
                parent_model,
                transcript_path,
                cfg,
            )
            if traj_deny is not None:
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": str(
                            traj_deny.get("reason") or "Worker verification failure streak reached."
                        ),
                    }
                }
            return {}
        res = handle_edit(
            {"Path": target},
            model_name="gemini-4-carbon-high",
            conv_id=str(payload.get("session_id") or "default"),
            last_input=last_input,
            transcript_path=transcript_path,
            cfg=cfg,
        )
        if res.get("decision") == "deny":
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": str(
                        res.get("reason") or "Inline Architect edit cap reached."
                    ),
                }
            }
        return {}

    # Case D: Heavy Architect parent reads (scout offload guard)
    if tool_name in CLAUDE_CODE_READ_TOOLS:
        parent_model = (
            str(payload.get("model") or os.environ.get("CLAUDE_MODEL") or "").strip().lower()
            or infer_transcript_model(transcript_path)
        )
        if _is_claude_code_architect_parent(parent_model, cfg) and not is_swarm_or_kernel_transcript(
            transcript_path
        ):
            target = str(
                tool_input.get("file_path")
                or tool_input.get("path")
                or tool_input.get("pattern")
                or tool_input.get("Path")
                or tool_input.get("SearchPath")
                or ""
            )
            res = handle_read_or_executor_op(
                {"Path": target},
                "gemini-4-carbon-high",
                conv_id or "default",
                last_input,
                transcript_path,
                cfg,
                tool_name="read_file",
            )
            if res.get("decision") == "deny":
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": str(
                            res.get("reason") or "Heavy parent read budget reached."
                        ),
                    }
                }
        return {}

    # Case E: Worker context horizon guard on shell commands (exempting clean git handoff)
    if tool_name in CLAUDE_CODE_SHELL_TOOLS:
        horizon_deny = check_worker_context_horizon(
            tool_input,
            last_input,
            transcript_path,
            cfg,
            tool_name=tool_name,
        )
        if horizon_deny is not None:
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": str(
                        horizon_deny.get("reason") or "Worker context horizon reached."
                    ),
                }
            }
        return {}

    return {}
