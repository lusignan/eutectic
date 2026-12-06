"""Cross-harness hook dispatcher and CLI (--explain, --replay, --audit-packet, --refresh-quota, --self-test)."""
from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__
from .adapters import (
    detect_harness,
    format_claude_code_pre_tool_output,
    handle_claude_code_payload,
    handle_gemini_cli_payload,
)
from .alloy import ALLOW, RouteExplanation, explain_swarm_route, handle_swarm, is_swarm_control_tool
from .config import MODEL_PRESETS, RouterConfig, load_config
from .guards import (
    EDIT_TOOLS,
    EXECUTOR_OP_TOOLS,
    SHELL_TOOLS,
    check_worker_context_horizon,
    check_worker_readonly_pola,
    handle_edit,
    handle_manage_task,
    handle_read_or_executor_op,
    handle_schedule,
    handle_subagent,
    handle_workflow,
    resolve_transcript_path,
)
from .quota import handle_post_tool_use, refresh_quota_snapshot
from .text import BYPASS_TURN_FLAGS, extract_turn_flags

if TYPE_CHECKING:
    import argparse


_ANTIGRAVITY_ALLOWED_KEYS: frozenset[str] = frozenset({
    "decision",
    "reason",
    "overwrite",
})


def _sanitize_antigravity_response(resp: dict[str, Any]) -> dict[str, Any]:
    """Strip any non-protojson top-level keys from an Antigravity PreToolUse hook response."""
    if set(resp.keys()).issubset(_ANTIGRAVITY_ALLOWED_KEYS):
        return resp
    return {k: v for k, v in resp.items() if k in _ANTIGRAVITY_ALLOWED_KEYS}


def _handle_antigravity_payload(payload: dict[str, Any], conf: RouterConfig) -> dict[str, Any]:
    event_name = str(payload.get("hookEventName") or "PreToolUse").strip()
    transcript_path = resolve_transcript_path(payload)
    if event_name == "PostToolUse":
        post_payload = (
            {**payload, "transcriptPath": transcript_path}
            if transcript_path and not payload.get("transcriptPath")
            else payload
        )
        return handle_post_tool_use(post_payload, conf)

    model_name = str(payload.get("modelName") or "").strip().lower()
    last_input = str(payload.get("lastUserInput") or "")
    turn_flags = extract_turn_flags(last_input)
    if turn_flags & BYPASS_TURN_FLAGS:
        return ALLOW

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return ALLOW

    tool_name = str(tool_call.get("name") or "").strip()
    raw_args = tool_call.get("args")
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except ValueError:
            return ALLOW
    if not isinstance(raw_args, dict):
        return ALLOW

    conv_id = str(payload.get("conversationId") or "")
    if is_swarm_control_tool(tool_name):
        return _sanitize_antigravity_response(
            handle_swarm(raw_args, last_input, transcript_path, conf, conv_id=conv_id)
        )
    if tool_name == "invoke_subagent":
        return _sanitize_antigravity_response(
            handle_subagent(raw_args, model_name, conf, transcript_path)
        )
    if tool_name == "run_workflow":
        return _sanitize_antigravity_response(
            handle_workflow(raw_args, model_name, conf, transcript_path)
        )
    if tool_name == "schedule":
        return _sanitize_antigravity_response(
            handle_schedule(raw_args, model_name, last_input, transcript_path, conf)
        )
    if tool_name == "manage_task":
        return _sanitize_antigravity_response(
            handle_manage_task(raw_args, last_input, transcript_path, conf)
        )
    if tool_name in EDIT_TOOLS:
        edit_conv_id = str(payload.get("conversationId") or "default")
        return _sanitize_antigravity_response(
            handle_edit(raw_args, model_name, edit_conv_id, last_input, transcript_path, conf)
        )
    if tool_name in SHELL_TOOLS:
        shell_horizon_deny = check_worker_context_horizon(
            raw_args,
            last_input,
            transcript_path,
            conf,
            tool_name=tool_name,
        )
        if shell_horizon_deny is not None:
            return _sanitize_antigravity_response(shell_horizon_deny)
        shell_pola_deny = check_worker_readonly_pola(
            raw_args,
            last_input,
            transcript_path,
            conf,
            tool_name=tool_name,
        )
        if shell_pola_deny is not None:
            return _sanitize_antigravity_response(shell_pola_deny)
    if tool_name in EXECUTOR_OP_TOOLS:
        op_conv_id = str(payload.get("conversationId") or "default")
        return _sanitize_antigravity_response(
            handle_read_or_executor_op(
                raw_args,
                model_name,
                op_conv_id,
                last_input,
                transcript_path,
                conf,
                tool_name=tool_name,
            )
        )
    return ALLOW


def decide(
    payload: dict[str, Any],
    cfg: RouterConfig | None = None,
    harness: str = "auto",
) -> dict[str, Any]:
    """Compute PreToolUse/PostToolUse hook output for Antigravity, Claude Code, or Gemini CLI payloads."""
    resolved_harness = detect_harness(payload, harness)
    if cfg is None:
        cwd = str(payload.get("cwd") or "")
        raw_workspaces = payload.get("workspacePaths")
        workspaces: list[str] = (
            [str(p) for p in raw_workspaces if isinstance(p, str)]
            if isinstance(raw_workspaces, list)
            else []
        )
        default_preset = "claude-code" if resolved_harness == "claude-code" else "antigravity"
        conf = load_config(
            cwd=cwd,
            workspace_paths=workspaces,
            default_preset=default_preset,
        )
    else:
        conf = cfg

    if resolved_harness == "claude-code":
        return handle_claude_code_payload(payload, conf)
    if resolved_harness == "gemini-cli":
        return handle_gemini_cli_payload(payload, conf)
    return _handle_antigravity_payload(payload, conf)


def format_explanation(
    exp: RouteExplanation,
    harness: str = "antigravity",
    hook_response: dict[str, Any] | None = None,
) -> str:
    """Format a RouteExplanation as a clean human-readable multi-line report."""
    resp = exp.to_hook_response() if hook_response is None else hook_response
    hook_json = json.dumps(resp, separators=(",", ":"))
    tags_str = ", ".join(exp.worker_tags) if exp.worker_tags else "(none)"
    flags_str = ", ".join(exp.turn_flags) if exp.turn_flags else "(none)"
    sources_str = ", ".join(exp.config_sources)
    lines = [
        "Eutectic (Alloy Policy) Explanation",
        "-----------------------------------",
        f"Harness / Preset: {harness} / {exp.preset}",
        f"Worker          : {exp.worker_name or '(unnamed)'}",
        f"Requested model : {exp.requested_model or '(omitted)'}",
        f"Effective model : {exp.effective_model or '(unchanged)'}",
        f"Overwrite model : {exp.overwrite_model or '(none: allow as requested)'}",
        f"Rule ID         : {exp.rule_id}",
        f"Reason          : {exp.reason}",
        f"Worker tags     : {tags_str}",
        f"Turn flags      : {flags_str}",
        f"Quota state     : claude_exhausted={exp.claude_exhausted}, gemini_quota={exp.gemini_quota:.2f}",
        f"Exclusivity     : carbon_neon_exclusive={exp.carbon_neon_exclusive}",
        f"Config sources  : {sources_str}",
    ]
    if exp.config_warnings:
        lines.append(f"Config warnings : {'; '.join(exp.config_warnings)}")
    lines.append(f"Hook response   : {hook_json}")
    return "\n".join(lines)


def _build_explain_parser() -> argparse.ArgumentParser:
    import argparse

    parser = argparse.ArgumentParser(
        prog="eutectic",
        description="Inspect, replay, or run Eutectic (role-separated multi-LLM control plane).",
    )
    parser.add_argument("--version", action="version", version=f"eutectic {__version__}")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Verify config and CLI load cleanly without reading stdin.",
    )
    parser.add_argument("--explain", action="store_true", help="Explain routing for a worker brief.")
    parser.add_argument(
        "--replay",
        default="",
        metavar="PATH",
        help="Read-only historical replay of a JSONL transcript file or directory.",
    )
    parser.add_argument(
        "--audit-packet",
        action="store_true",
        help="Generate a clean-room Stage 4 audit packet (git diff, changed AST symbols, optional verification).",
    )
    parser.add_argument(
        "--base",
        default="HEAD",
        metavar="REF",
        help="Base git ref for --audit-packet, or 'auto' for nearest branch/commit baseline (default: HEAD).",
    )
    parser.add_argument(
        "--spec",
        default="",
        metavar="PATH",
        help="Optional locked spec file path for --audit-packet.",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=24_000,
        metavar="N",
        help="Maximum unified diff characters for --audit-packet (default: 24000).",
    )
    parser.add_argument(
        "--verify-cmd",
        default="",
        metavar="CMD",
        help="Optional deterministic verification command to execute for --audit-packet.",
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=500,
        help="Maximum newest .jsonl transcripts to scan with --replay (default: 500).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output for --replay or --audit-packet.",
    )
    parser.add_argument(
        "--preset",
        choices=tuple(sorted(MODEL_PRESETS.keys())),
        default="",
        help="Optional named model pool preset (antigravity, claude-code, multi-provider).",
    )
    parser.add_argument(
        "--harness",
        choices=("auto", "antigravity", "claude-code", "gemini-cli"),
        default="antigravity",
        help="Target hook schema format for hook_response (default: antigravity).",
    )
    parser.add_argument("--name", default="", help="Worker roster name or Claude Code Task description.")
    parser.add_argument("--brief", default="", help="Worker brief or Claude Code Task prompt.")
    parser.add_argument("--model", default="", help="Requested worker model (omit for default).")
    parser.add_argument("--last-input", default="", help="Parent turn last user input text.")
    parser.add_argument("--claude-quota", type=float, default=None, help="Simulated Claude quota fraction (0..1).")
    parser.add_argument("--gemini-quota", type=float, default=None, help="Simulated Gemini quota fraction (0..1).")
    parser.add_argument("--cwd", default="", help="Workspace directory for .agents/eutectic.json discovery.")
    parser.add_argument("--pretty", action="store_true", help="Print a human-readable explanation summary.")
    return parser


def _run_self_test(cwd: str = "", preset: str = "") -> int:
    """Verify config loading and in-process hook decision flow without reading stdin."""
    cfg = load_config(cwd=cwd, preset_override=preset)
    noop = decide(
        {
            "hookEventName": "PreToolUse",
            "modelName": "orchestrator (carbon)",
            "toolCall": {"name": "swarm_wait", "args": {"since": 0}},
        },
        cfg=cfg,
    )
    ok = noop == ALLOW
    print(
        json.dumps(
            {
                "status": "ok" if ok else "failed",
                "version": __version__,
                "preset": cfg.preset,
                "config_sources": list(cfg.sources),
                "noop": noop,
            },
            sort_keys=True,
        )
    )
    return 0 if ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    """Entrypoint for hook execution (stdin JSON), --self-test, --version, --refresh-quota, --replay, and --explain."""
    args_list = list(sys.argv[1:] if argv is None else argv)

    if "--refresh-quota" in args_list:
        cfg = load_config()
        result = refresh_quota_snapshot(cfg=cfg)
        print(json.dumps(result))
        return 0

    has_replay = any(a == "--replay" or a.startswith("--replay=") for a in args_list)
    has_audit_packet = "--audit-packet" in args_list
    if (
        has_replay
        or has_audit_packet
        or "--explain" in args_list
        or "--self-test" in args_list
        or "--version" in args_list
        or "-h" in args_list
        or "--help" in args_list
    ):
        parser = _build_explain_parser()
        parsed = parser.parse_args(args_list)
        if parsed.self_test:
            return _run_self_test(cwd=parsed.cwd, preset=parsed.preset)
        if parsed.audit_packet:
            from .audit_packet import build_audit_packet, format_audit_packet

            packet = build_audit_packet(
                cwd=parsed.cwd,
                base_ref=parsed.base,
                spec_path=parsed.spec,
                max_diff_chars=parsed.max_chars,
                verify_cmd=parsed.verify_cmd,
            )
            if parsed.json:
                print(json.dumps(packet.to_dict(), indent=2))
            else:
                print(format_audit_packet(packet))
            return 1 if packet.verify_passed is False else 0
        if parsed.replay:
            from .replay import format_replay_report, replay_transcripts

            target = Path(parsed.replay).expanduser()
            if not target.exists():
                print(f"eutectic: replay path does not exist: {parsed.replay}", file=sys.stderr)
                return 2
            summary = replay_transcripts(
                target,
                cwd=parsed.cwd,
                preset=parsed.preset,
                max_files=parsed.max_files,
            )
            if parsed.json:
                print(json.dumps(summary.to_dict(), indent=2))
            else:
                print(format_replay_report(summary))
            return 0
        eff_harness = "antigravity" if parsed.harness == "auto" else parsed.harness
        default_preset = "claude-code" if eff_harness == "claude-code" else "antigravity"
        cfg = load_config(
            cwd=parsed.cwd,
            preset_override=parsed.preset,
            default_preset=default_preset,
        )
        swarm_args: dict[str, Any] = {
            "action": "add",
            "name": parsed.name,
            "brief": parsed.brief,
        }
        if parsed.model:
            swarm_args["model"] = parsed.model
        exp = explain_swarm_route(
            args=swarm_args,
            last_input=parsed.last_input,
            cfg=cfg,
            claude_quota_override=parsed.claude_quota,
            gemini_quota_override=parsed.gemini_quota,
        )
        if eff_harness == "claude-code":
            task_input: dict[str, Any] = {
                "description": parsed.name or "task-worker",
                "prompt": parsed.brief,
            }
            if parsed.model:
                task_input["model"] = parsed.model
            hook_resp = format_claude_code_pre_tool_output(exp, task_input)
        elif eff_harness == "gemini-cli":
            hook_resp = (
                {"decision": "deny", "reason": f"Eutectic [{exp.rule_id}]: {exp.reason}"}
                if exp.decision != "allow"
                else {}
            )
        else:
            hook_resp = exp.to_hook_response()

        if parsed.pretty:
            print(format_explanation(exp, harness=eff_harness, hook_response=hook_resp))
        else:
            out_dict = exp.to_dict()
            out_dict["harness"] = eff_harness
            out_dict["hook_response"] = hook_resp
            print(json.dumps(out_dict, indent=2))
        return 0

    raw = ""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        out = decide(payload if isinstance(payload, dict) else {})
    except Exception:
        is_empty_failopen = (
            '"PostToolUse"' in raw
            or '"hook_event_name"' in raw
            or '"tool_name"' in raw
            or '"BeforeTool"' in raw
            or '"AfterTool"' in raw
            or '"BeforeToolSelection"' in raw
        )
        out = {} if is_empty_failopen else ALLOW
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
