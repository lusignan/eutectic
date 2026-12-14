"""Cross-harness hook dispatcher and CLI (--explain, --replay, --audit-packet, --doctor, --refresh-quota, --self-test)."""
from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import shlex
import subprocess
import sys
import tempfile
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
from .config import (
    MODEL_PRESETS,
    RouterConfig,
    compare_effective_task_costs,
    load_config,
)
from .guards import (
    EDIT_TOOLS,
    EXECUTOR_OP_TOOLS,
    SHELL_TOOLS,
    check_shell_pre_verbose_advisory,
    check_worker_context_horizon,
    check_worker_control_plane_state_tamper,
    check_worker_readonly_pola,
    check_worker_test_lock,
    dispatch_transcript_cache,
    ensure_worker_diff_baseline,
    handle_edit,
    handle_manage_task,
    handle_post_message,
    handle_read_or_executor_op,
    handle_schedule,
    handle_subagent,
    handle_swarm_wait,
    handle_workflow,
    infer_active_human_turn_input,
    is_post_message_tool,
    is_swarm_wait_tool,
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

    cwd = str(payload.get("cwd") or "")
    raw_workspaces = payload.get("workspacePaths")
    workspaces: list[str] = (
        [str(p) for p in raw_workspaces if isinstance(p, str)]
        if isinstance(raw_workspaces, list)
        else []
    )
    conv_id = str(payload.get("conversationId") or "")
    if event_name in ("PreInvocation", "SessionStart"):
        ensure_worker_diff_baseline(
            conv_id,
            transcript_path,
            cwd=cwd,
            workspace_paths=workspaces,
        )
        return ALLOW

    model_name = str(payload.get("modelName") or "").strip().lower()
    raw_last_input = str(payload.get("lastUserInput") or "")
    last_input = (
        infer_active_human_turn_input(transcript_path, raw_last_input)
        if transcript_path
        else raw_last_input
    )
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

    if is_swarm_wait_tool(tool_name):
        return _sanitize_antigravity_response(
            handle_swarm_wait(raw_args, last_input, transcript_path, conf, conv_id=conv_id, cwd=cwd)
        )
    if is_post_message_tool(tool_name):
        return _sanitize_antigravity_response(
            handle_post_message(raw_args, last_input, transcript_path, conf, cwd=cwd)
        )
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
        edit_conv_id = conv_id or "default"
        return _sanitize_antigravity_response(
            handle_edit(raw_args, model_name, edit_conv_id, last_input, transcript_path, conf, cwd=cwd)
        )
    if tool_name in SHELL_TOOLS:
        shell_tamper_deny = check_worker_control_plane_state_tamper(
            raw_args,
            last_input,
            transcript_path,
            conf,
            tool_name=tool_name,
            cwd=cwd,
        )
        if shell_tamper_deny is not None:
            return _sanitize_antigravity_response(shell_tamper_deny)
        shell_horizon_deny = check_worker_context_horizon(
            raw_args,
            last_input,
            transcript_path,
            conf,
            tool_name=tool_name,
            cwd=cwd,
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
        shell_lock_deny = check_worker_test_lock(
            raw_args,
            last_input,
            transcript_path,
            conf,
            tool_name=tool_name,
        )
        if shell_lock_deny is not None:
            return _sanitize_antigravity_response(shell_lock_deny)
    if tool_name in EXECUTOR_OP_TOOLS:
        op_conv_id = conv_id or "default"
        op_res = handle_read_or_executor_op(
            raw_args,
            model_name,
            op_conv_id,
            last_input,
            transcript_path,
            conf,
            tool_name=tool_name,
            cwd=cwd,
            workspace_paths=workspaces,
        )
        if op_res.get("decision") == "deny":
            return _sanitize_antigravity_response(op_res)
        if tool_name in SHELL_TOOLS:
            pre_adv = check_shell_pre_verbose_advisory(raw_args, conf)
            if pre_adv:
                return _sanitize_antigravity_response({"decision": "allow", "reason": pre_adv})
        return _sanitize_antigravity_response(op_res)
    return ALLOW


def decide(
    payload: dict[str, Any],
    cfg: RouterConfig | None = None,
    harness: str = "auto",
) -> dict[str, Any]:
    """Compute PreToolUse/PostToolUse hook output for Antigravity, Claude Code, or Gemini CLI payloads."""
    with dispatch_transcript_cache():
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
    cost_comparison: dict[str, Any] | None = None,
) -> str:
    """Format a RouteExplanation as a clean human-readable multi-line report."""
    resp = exp.to_hook_response() if hook_response is None else hook_response
    hook_json = json.dumps(resp, separators=(",", ":"))
    tags_str = ", ".join(exp.worker_tags) if exp.worker_tags else "(none)"
    flags_str = ", ".join(exp.turn_flags) if exp.turn_flags else "(none)"
    sources_str = ", ".join(exp.config_sources)
    comp = (
        cost_comparison
        if cost_comparison is not None
        else (compare_effective_task_costs(exp.effective_model) if exp.effective_model else None)
    )
    eff_cost_line = (
        f"${exp.effective_task_cost_usd:.4f} / resolved task"
        if exp.effective_task_cost_usd is not None
        else "(no efficiency profile)"
    )
    lines = [
        "Eutectic (Alloy Policy) Explanation",
        "-----------------------------------",
        f"Harness / Preset: {harness} / {exp.preset}",
        f"Objective       : {exp.optimization_objective}",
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
        f"Tokens/turn wt  : {exp.tokens_per_turn_weight:.2f}",
        f"Effective cost  : {eff_cost_line}",
        f"Config sources  : {sources_str}",
    ]
    if comp and comp.get("models"):
        lines.append("Cost comparison : (20-turn baseline, 40k in/turn, 80% cache hit)")
        for row in comp["models"]:
            marker = "*" if row.get("model_id") == comp.get("selected_model") else " "
            lines.append(
                f"  {marker} {row['model_id']:<24} ${float(row['effective_cost_usd']):.4f}/task "
                f"(nom ${float(row['nominal_input_usd_per_mtok']):.2f}/${float(row['nominal_output_usd_per_mtok']):.2f} MTok, "
                f"turns {float(row['empirical_turns_ratio']):.2f}x, "
                f"out {int(row['empirical_output_tokens_per_turn'])} tok/turn)"
            )
        div = str(comp.get("divergence_summary") or "").strip()
        if div:
            lines.append(f"Nominal vs eff. : {div}")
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
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Check hooks.json path resolution, workspace worker hook wiring, and cross-harness synthetic replays.",
    )
    parser.add_argument(
        "--install-workspace-hooks",
        action="store_true",
        help="Idempotently wire suite_dispatch.py into <workspace_root>/.agents/hooks.json for child swarm workers.",
    )
    parser.add_argument(
        "--root",
        default="",
        metavar="DIR",
        help="Starting directory for install-workspace-hooks (walks up to .git, or uses DIR if no .git).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview install-workspace-hooks edits without modifying .agents/hooks.json.",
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
        help="Emit machine-readable JSON output for --doctor, --install-workspace-hooks, --replay, or --audit-packet.",
    )
    parser.add_argument(
        "--preset",
        choices=tuple(sorted(MODEL_PRESETS.keys())),
        default="",
        help="Optional named model pool preset (antigravity, claude-code, cost-optimal, multi-provider).",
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
    for _fl, _hlp, _mv in (("--compile-packet", "Compile AST closure packet for REPO_DIR.", "REPO_DIR"), ("--issue", "Issue text or file path for --compile-packet.", "TEXT"), ("--resolve-dyad", "Run blinded DisagreementResolver from JSON_FILE.", "JSON_FILE"), ("--lifecycle-ledger", "Inspect LifecycleLedger cost totals for DIR.", "DIR")):
        parser.add_argument(_fl, default="", metavar=_mv, help=_hlp)
    for _fl, _hlp in (("--ensure-daemon", "Ensure local AF_UNIX FramedSuiteDaemon is running."), ("--shutdown-daemon", "Stop local AF_UNIX FramedSuiteDaemon cleanly."), ("--procedures", "Show ProcedureLibrary solvers and ArtifactStats status.")):
        parser.add_argument(_fl, action="store_true", help=_hlp)
    return parser


def _check_plugin_hooks_json(plugin_root: Path) -> dict[str, Any]:
    """Validate plugin hooks.json schema, shell matchers, and CWD-independent command resolution."""
    hooks_path = plugin_root / "hooks.json"
    issues: list[str] = []
    if not hooks_path.is_file():
        return {
            "name": "plugin_hooks_json",
            "status": "fail",
            "path": str(hooks_path),
            "details": "hooks.json not found at plugin root",
        }
    try:
        loaded = json.loads(hooks_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "name": "plugin_hooks_json",
            "status": "fail",
            "path": str(hooks_path),
            "details": f"failed to parse hooks.json: {exc}",
        }
    spec = loaded.get("eutectic") if isinstance(loaded, dict) else None
    if not isinstance(spec, dict):
        return {
            "name": "plugin_hooks_json",
            "status": "fail",
            "path": str(hooks_path),
            "details": "missing top-level 'eutectic' hook group",
        }

    pre_entries = spec.get("PreToolUse")
    post_entries = spec.get("PostToolUse")
    if not isinstance(pre_entries, list) or not pre_entries:
        issues.append("missing PreToolUse hook entry")
    if not isinstance(post_entries, list) or not post_entries:
        issues.append("missing PostToolUse hook entry")

    commands: list[str] = []
    required_pre_matchers = (
        "run_command",
        "execute_command",
        "run_shell_command",
        "shell",
        "terminal",
        "Bash",
        "swarm",
        "post_message",
    )
    if isinstance(pre_entries, list) and pre_entries and isinstance(pre_entries[0], dict):
        matcher = str(pre_entries[0].get("matcher") or "")
        for tok in required_pre_matchers:
            if tok not in matcher:
                issues.append(f"PreToolUse matcher missing '{tok}'")
        for hook_def in pre_entries[0].get("hooks") or []:
            if isinstance(hook_def, dict) and isinstance(hook_def.get("command"), str):
                commands.append(hook_def["command"])
    if isinstance(post_entries, list) and post_entries and isinstance(post_entries[0], dict):
        for hook_def in post_entries[0].get("hooks") or []:
            if isinstance(hook_def, dict) and isinstance(hook_def.get("command"), str):
                commands.append(hook_def["command"])

    for cmd in commands:
        if cmd.strip().startswith(("python3 ./hooks/", "python ./hooks/")):
            issues.append(f"cwd-relative hook command breaks in worktrees: {cmd}")

    # Test-execute the first command from an unrelated temp working directory with PLUGIN_ROOT set.
    exec_ok = False
    if commands:
        with tempfile.TemporaryDirectory(prefix="eutectic_doctor_cwd_") as tmp_cwd:
            env = dict(os.environ)
            env["PLUGIN_ROOT"] = str(plugin_root)
            env["EUTECTIC_DISABLE_GLOBAL_CONFIG"] = "1"
            noop_payload = json.dumps(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "toolCall": {"name": "swarm_wait", "args": {"since": 0}},
                }
            )
            try:
                proc = subprocess.run(
                    commands[0],
                    shell=True,
                    cwd=tmp_cwd,
                    input=noop_payload,
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=8,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    resp = json.loads(proc.stdout.strip().splitlines()[-1])
                    exec_ok = isinstance(resp, dict) and resp.get("decision") == "allow"
                if not exec_ok:
                    issues.append(
                        f"off-cwd hook execution failed (rc={proc.returncode}): {proc.stderr.strip()[:160]}"
                    )
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                issues.append(f"off-cwd hook execution error: {exc}")

    return {
        "name": "plugin_hooks_json",
        "status": "ok" if not issues else "fail",
        "path": str(hooks_path),
        "off_cwd_exec_ok": exec_ok,
        "issues": issues,
    }


_WORKSPACE_SUITE_GROUP = "eutectic-suite"

_FLAT_LIFECYCLE_EVENTS: frozenset[str] = frozenset({
    "PreInvocation",
    "PostInvocation",
    "Stop",
    "SessionStart",
})

_GROUPED_TOOL_EVENTS: frozenset[str] = frozenset({
    "PreToolUse",
    "PostToolUse",
})

_WORKSPACE_SUITE_EVENTS: tuple[str, ...] = (
    "PreInvocation",
    "PreToolUse",
    "PostToolUse",
    "Stop",
)

_WORKSPACE_SUITE_MATCHERS: dict[str, str] = {
    "PreToolUse": (
        ".*swarm.*|.*post_message|invoke_subagent|run_workflow|schedule"
        "|edit_file|write_file|replace_file_content|multi_replace_file_content|write_to_file"
        "|Edit|MultiEdit|Write|NotebookEdit|replace"
        "|read_file|grep_search|find_by_name|list_dir|Read|Grep|Glob"
        "|run_command|execute_command|run_shell_command|shell|terminal|Bash|manage_task|Task|Agent"
    ),
    "PostToolUse": (
        ".*swarm.*|edit_file|write_file|replace_file_content|multi_replace_file_content|write_to_file"
        "|Edit|MultiEdit|Write|NotebookEdit|replace"
        "|run_command|execute_command|run_shell_command|shell|terminal|Bash|Task|Agent"
    ),
}


def _resolve_workspace_root(start_dir: str = "") -> Path:
    """Walk upward from start_dir (or CWD) to the nearest .git root, or start_dir itself if no .git."""
    base = Path(start_dir).expanduser().resolve() if start_dir.strip() else Path.cwd().resolve()
    if base.is_file():
        base = base.parent
    cur = base
    visited: set[Path] = set()
    while cur not in visited:
        visited.add(cur)
        try:
            if (cur / ".git").exists():
                return cur
        except OSError:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return base


def _resolve_git_common_dir(ws_root: Path) -> Path | None:
    """Resolve the shared .git directory for a standard checkout or linked git worktree (read-only)."""
    git_entry = ws_root / ".git"
    try:
        if git_entry.is_dir():
            return git_entry.resolve()
        if not git_entry.is_file():
            return None
        first_line = ""
        for line in git_entry.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if stripped:
                first_line = stripped
                break
        if not first_line.lower().startswith("gitdir:"):
            return None
        raw_gd = first_line.split(":", 1)[1].strip()
        if not raw_gd:
            return None
        gd_path = Path(raw_gd)
        gd = gd_path.resolve() if gd_path.is_absolute() else (ws_root / gd_path).resolve()
        commondir_file = gd / "commondir"
        if commondir_file.is_file():
            raw_common = commondir_file.read_text(encoding="utf-8", errors="ignore").strip()
            if raw_common:
                cand = Path(raw_common)
                resolved = cand.resolve() if cand.is_absolute() else (gd / cand).resolve()
                if resolved.is_dir():
                    return resolved
        if gd.parent.name == "worktrees" and gd.parent.parent.is_dir():
            return gd.parent.parent.resolve()
        return gd if gd.is_dir() else None
    except OSError:
        return None


def _ignore_file_excludes_agents_hooks(path: Path, *, inside_agents_dir: bool = False) -> bool:
    """Check whether a .git/info/exclude or .gitignore file ignores .agents/hooks.json (read-only)."""
    if not path.is_file():
        return False
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return False
    matched: bool | None = None
    targets = ("hooks.json",) if inside_agents_dir else (".agents", ".agents/hooks.json")
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pat = line[1:].strip() if negated else line
        if not pat:
            continue
        pat_norm = pat.lstrip("/").rstrip("/")
        if not pat_norm:
            continue
        hit = False
        for target in targets:
            if pat_norm == target or fnmatch.fnmatch(target, pat_norm):
                hit = True
                break
            if pat_norm.endswith("/**") and target.startswith(pat_norm[:-3]):
                hit = True
                break
            if pat_norm.startswith("**/") and fnmatch.fnmatch(target, pat_norm[3:]):
                hit = True
                break
        if hit:
            matched = not negated
    return bool(matched)


def _check_git_exclude_status(ws_root: Path) -> tuple[bool, str, str]:
    """Inspect .git/info/exclude and .gitignore without running mutating git commands."""
    git_dir = _resolve_git_common_dir(ws_root)
    if git_dir is not None:
        info_exclude = git_dir / "info" / "exclude"
        if _ignore_file_excludes_agents_hooks(info_exclude, inside_agents_dir=False):
            return (
                True,
                str(info_exclude),
                "Safe: .agents/hooks.json is excluded via .git/info/exclude.",
            )
    root_gitignore = ws_root / ".gitignore"
    if _ignore_file_excludes_agents_hooks(root_gitignore, inside_agents_dir=False):
        return (
            True,
            str(root_gitignore),
            "Safe: .agents/hooks.json is excluded via .gitignore.",
        )
    agents_gitignore = ws_root / ".agents" / ".gitignore"
    if _ignore_file_excludes_agents_hooks(agents_gitignore, inside_agents_dir=True):
        return (
            True,
            str(agents_gitignore),
            "Safe: .agents/hooks.json is excluded via .agents/.gitignore.",
        )
    if git_dir is None:
        return (
            False,
            "",
            "No .git directory found at workspace root; git exclude status not applicable.",
        )
    return (
        False,
        "",
        "Note: .agents/hooks.json is not excluded in .git/info/exclude or .gitignore; "
        "add '.agents/' to .git/info/exclude to keep local workspace hooks untracked.",
    )


def _command_runs_suite_dispatch(cmd: str) -> bool:
    return "suite_dispatch.py" in cmd


def _command_wires_child_worker_hooks(cmd: str) -> bool:
    if "--skip-stage" in cmd and "eutectic" in cmd:
        return False
    return "suite_dispatch.py" in cmd or "eutectic_hook.py" in cmd or "eutectic-shim" in cmd


def install_workspace_hooks(
    root: str = "",
    *,
    dry_run: bool = False,
    plugin_root: Path | None = None,
) -> dict[str, Any]:
    """Idempotently merge suite_dispatch.py (--skip-root-stage eutectic) into <root>/.agents/hooks.json."""
    resolved_plugin = (
        plugin_root.expanduser().resolve()
        if plugin_root is not None
        else Path(__file__).resolve().parents[2]
    )
    ws_root = _resolve_workspace_root(root)
    hooks_path = ws_root / ".agents" / "hooks.json"
    suite_dispatch_path = (resolved_plugin / "hooks" / "suite_dispatch.py").resolve()
    quoted_path = shlex.quote(str(suite_dispatch_path))
    target_cmd = f"python3 {quoted_path} --skip-root-stage eutectic"

    existed_before = hooks_path.is_file()
    existing: dict[str, Any] = {}
    if existed_before:
        try:
            loaded = json.loads(hooks_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {
                "status": "fail",
                "workspace_root": str(ws_root),
                "hooks_path": str(hooks_path),
                "command": target_cmd,
                "dry_run": dry_run,
                "changed": False,
                "error": f"failed to parse existing {hooks_path}: {exc}",
            }
        if not isinstance(loaded, dict):
            return {
                "status": "fail",
                "workspace_root": str(ws_root),
                "hooks_path": str(hooks_path),
                "command": target_cmd,
                "dry_run": dry_run,
                "changed": False,
                "error": f"existing {hooks_path} must be a JSON object",
            }
        existing = json.loads(json.dumps(loaded))

    preserved_groups = sorted(k for k in existing if k != _WORKSPACE_SUITE_GROUP)
    merged: dict[str, Any] = existing

    events_added: list[str] = []
    events_updated: list[str] = []
    events_unchanged: list[str] = []

    # Auto-repair any extra flat lifecycle events (PostInvocation, SessionStart) in eutectic-suite
    # if previously written with a grouped {matcher, hooks} wrapper.
    existing_suite = merged.get(_WORKSPACE_SUITE_GROUP)
    if isinstance(existing_suite, dict):
        for extra_ev in ("PostInvocation", "SessionStart"):
            extra_entries = existing_suite.get(extra_ev)
            if not isinstance(extra_entries, list):
                continue
            if any(
                isinstance(item, dict) and ("hooks" in item or "matcher" in item)
                for item in extra_entries
            ):
                repaired_extra: list[Any] = []
                for item in extra_entries:
                    if isinstance(item, dict) and ("hooks" in item or "matcher" in item):
                        for h_def in item.get("hooks") or []:
                            if isinstance(h_def, dict):
                                flat_extra = dict(h_def)
                                if _command_runs_suite_dispatch(
                                    str(flat_extra.get("command") or "").strip()
                                ):
                                    flat_extra["type"] = "command"
                                    flat_extra["command"] = target_cmd
                                    flat_extra.setdefault("timeout", 10)
                                repaired_extra.append(flat_extra)
                    else:
                        repaired_extra.append(item)
                existing_suite[extra_ev] = repaired_extra
                events_updated.append(extra_ev)

    for ev_name in _WORKSPACE_SUITE_EVENTS:
        if ev_name in _FLAT_LIFECYCLE_EVENTS:
            suite_cur = merged.get(_WORKSPACE_SUITE_GROUP)
            suite_ev_cur = suite_cur.get(ev_name) if isinstance(suite_cur, dict) else None
            suite_has_grouped = isinstance(suite_ev_cur, list) and any(
                isinstance(item, dict) and ("hooks" in item or "matcher" in item)
                for item in suite_ev_cur
            )

            already_flat_exact = False
            if not suite_has_grouped:
                for group_val in merged.values():
                    if not isinstance(group_val, dict):
                        continue
                    ev_entries = group_val.get(ev_name)
                    if not isinstance(ev_entries, list):
                        continue
                    for entry in ev_entries:
                        if (
                            isinstance(entry, dict)
                            and "hooks" not in entry
                            and "matcher" not in entry
                            and str(entry.get("command") or "").strip() == target_cmd
                        ):
                            already_flat_exact = True
                            break
                    if already_flat_exact:
                        break

            if already_flat_exact:
                events_unchanged.append(ev_name)
                continue

            suite_group_raw = merged.get(_WORKSPACE_SUITE_GROUP)
            suite_group: dict[str, Any]
            if not isinstance(suite_group_raw, dict):
                suite_group = {"enabled": True}
                merged[_WORKSPACE_SUITE_GROUP] = suite_group
            else:
                suite_group = suite_group_raw

            ev_list_raw = suite_group.get(ev_name)
            ev_list: list[Any] = ev_list_raw if isinstance(ev_list_raw, list) else []

            new_flat_list: list[Any] = []
            updated_flat = False
            seen_target_cmd = False
            for entry in ev_list:
                if not isinstance(entry, dict):
                    new_flat_list.append(entry)
                    continue
                if "hooks" in entry or "matcher" in entry:
                    updated_flat = True
                    hooks_arr = entry.get("hooks")
                    if isinstance(hooks_arr, list):
                        for hook_def in hooks_arr:
                            if not isinstance(hook_def, dict):
                                continue
                            flat_def = dict(hook_def)
                            cmd_str = str(flat_def.get("command") or "").strip()
                            if _command_runs_suite_dispatch(cmd_str):
                                flat_def["type"] = "command"
                                flat_def["command"] = target_cmd
                                flat_def.setdefault("timeout", 10)
                                if not seen_target_cmd:
                                    new_flat_list.append(flat_def)
                                    seen_target_cmd = True
                            else:
                                new_flat_list.append(flat_def)
                    continue

                cmd_str = str(entry.get("command") or "").strip()
                if _command_runs_suite_dispatch(cmd_str):
                    flat_def = dict(entry)
                    flat_def["type"] = "command"
                    flat_def["command"] = target_cmd
                    flat_def.setdefault("timeout", 10)
                    if flat_def != entry or seen_target_cmd:
                        updated_flat = True
                    if not seen_target_cmd:
                        new_flat_list.append(flat_def)
                        seen_target_cmd = True
                else:
                    new_flat_list.append(entry)

            if seen_target_cmd:
                suite_group[ev_name] = new_flat_list
                events_updated.append(ev_name)
            else:
                new_flat_list.append(
                    {
                        "type": "command",
                        "command": target_cmd,
                        "timeout": 10,
                    }
                )
                suite_group[ev_name] = new_flat_list
                if updated_flat:
                    events_updated.append(ev_name)
                else:
                    events_added.append(ev_name)
            continue

        desired_matcher = _WORKSPACE_SUITE_MATCHERS[ev_name]

        already_exact = False
        for group_val in merged.values():
            if not isinstance(group_val, dict):
                continue
            ev_entries = group_val.get(ev_name)
            if not isinstance(ev_entries, list):
                continue
            for entry in ev_entries:
                if not isinstance(entry, dict):
                    continue
                if str(entry.get("matcher") or "") != desired_matcher:
                    continue
                for hook_def in entry.get("hooks") or []:
                    if (
                        isinstance(hook_def, dict)
                        and str(hook_def.get("command") or "").strip() == target_cmd
                    ):
                        already_exact = True
                        break
                if already_exact:
                    break
            if already_exact:
                break

        if already_exact:
            events_unchanged.append(ev_name)
            continue

        suite_group_raw = merged.get(_WORKSPACE_SUITE_GROUP)
        if not isinstance(suite_group_raw, dict):
            suite_group = {"enabled": True}
            merged[_WORKSPACE_SUITE_GROUP] = suite_group
        else:
            suite_group = suite_group_raw

        ev_list_raw = suite_group.get(ev_name)
        if not isinstance(ev_list_raw, list):
            ev_list = []
            suite_group[ev_name] = ev_list
        else:
            ev_list = ev_list_raw

        updated_in_place = False
        for idx, entry in enumerate(ev_list):
            if not isinstance(entry, dict):
                continue
            hooks_arr = entry.get("hooks")
            if isinstance(hooks_arr, list):
                for hook_def in hooks_arr:
                    if isinstance(hook_def, dict) and _command_runs_suite_dispatch(
                        str(hook_def.get("command") or "")
                    ):
                        hook_def["type"] = "command"
                        hook_def["command"] = target_cmd
                        hook_def.setdefault("timeout", 10)
                        entry["matcher"] = desired_matcher
                        updated_in_place = True
                        break
            elif _command_runs_suite_dispatch(str(entry.get("command") or "")):
                flat_upgraded = dict(entry)
                flat_upgraded["type"] = "command"
                flat_upgraded["command"] = target_cmd
                flat_upgraded.setdefault("timeout", 10)
                ev_list[idx] = {
                    "matcher": desired_matcher,
                    "hooks": [flat_upgraded],
                }
                updated_in_place = True
            if updated_in_place:
                break

        if updated_in_place:
            events_updated.append(ev_name)
        else:
            ev_list.append(
                {
                    "matcher": desired_matcher,
                    "hooks": [
                        {
                            "type": "command",
                            "command": target_cmd,
                            "timeout": 10,
                        }
                    ],
                }
            )
            events_added.append(ev_name)

    changed = bool(events_added or events_updated or not existed_before)
    if changed and not dry_run:
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(merged, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            prefix=".hooks_", suffix=".tmp", dir=str(hooks_path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(serialized)
            os.replace(tmp_name, hooks_path)
        except OSError as exc:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            return {
                "status": "fail",
                "workspace_root": str(ws_root),
                "hooks_path": str(hooks_path),
                "command": target_cmd,
                "dry_run": dry_run,
                "changed": False,
                "error": f"failed to write {hooks_path}: {exc}",
            }

    git_excluded, git_exclude_source, git_exclude_note = _check_git_exclude_status(ws_root)
    return {
        "status": "ok",
        "workspace_root": str(ws_root),
        "hooks_path": str(hooks_path),
        "command": target_cmd,
        "dry_run": dry_run,
        "changed": changed,
        "created": not existed_before,
        "events_added": events_added,
        "events_updated": events_updated,
        "events_unchanged": events_unchanged,
        "preserved_groups": preserved_groups,
        "git_excluded": git_excluded,
        "git_exclude_source": git_exclude_source,
        "git_exclude_note": git_exclude_note,
        "hooks_config": merged,
    }


def format_install_workspace_hooks_report(report: dict[str, Any]) -> str:
    """Format an install_workspace_hooks() dictionary into a concise human-readable report."""
    status = str(report.get("status") or "fail").upper()
    mode = " (DRY RUN)" if report.get("dry_run") else ""
    lines = [
        f"Eutectic install-workspace-hooks{mode}: {status}",
        f"Workspace root  : {report.get('workspace_root', '')}",
        f"Hooks file      : {report.get('hooks_path', '')}",
        f"Suite command   : {report.get('command', '')}",
    ]
    if report.get("error"):
        lines.append(f"Error           : {report['error']}")
        return "\n".join(lines)
    lines.append(f"Changed         : {bool(report.get('changed'))}")
    if report.get("events_added"):
        lines.append(f"Events added    : {', '.join(report['events_added'])}")
    if report.get("events_updated"):
        lines.append(f"Events updated  : {', '.join(report['events_updated'])}")
    if report.get("events_unchanged"):
        lines.append(f"Events unchanged: {', '.join(report['events_unchanged'])}")
    if report.get("preserved_groups"):
        lines.append(f"Preserved groups: {', '.join(report['preserved_groups'])}")
    exclude_status = "yes" if report.get("git_excluded") else "no"
    lines.append(f"Git excluded    : {exclude_status} ({report.get('git_exclude_note', '')})")
    return "\n".join(lines)


def _check_workspace_hooks_wiring(cwd: str) -> dict[str, Any]:
    """Walk up to workspace/Git root and verify .agents/hooks.json wires child-worker hooks cleanly."""
    ws_root = _resolve_workspace_root(cwd)
    ws_hooks = ws_root / ".agents" / "hooks.json"
    remediation = f"eutectic install-workspace-hooks --root {ws_root}"
    if not ws_hooks.is_file():
        return {
            "name": "workspace_hooks_wiring",
            "status": "warn",
            "workspace_root": str(ws_root),
            "path": str(ws_hooks),
            "present": False,
            "worker_hooks_wired": False,
            "wired_events": [],
            "remediation": remediation,
            "details": (
                f"missing workspace .agents/hooks.json for child swarm workers; run: {remediation}"
            ),
            "warnings": [
                f"workspace {ws_hooks} missing child-worker hook wiring (suite_dispatch.py / eutectic_hook.py); "
                f"run: {remediation}"
            ],
        }
    issues: list[str] = []
    warnings: list[str] = []
    wired_events: set[str] = set()
    try:
        loaded = json.loads(ws_hooks.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "name": "workspace_hooks_wiring",
            "status": "fail",
            "workspace_root": str(ws_root),
            "path": str(ws_hooks),
            "present": True,
            "worker_hooks_wired": False,
            "wired_events": [],
            "remediation": remediation,
            "details": f"invalid workspace hooks JSON: {exc}; run {remediation}",
            "issues": [str(exc)],
            "warnings": [str(exc)],
        }
    if not isinstance(loaded, dict):
        msg = f"workspace {ws_hooks} root must be a JSON object; run {remediation}"
        return {
            "name": "workspace_hooks_wiring",
            "status": "fail",
            "workspace_root": str(ws_root),
            "path": str(ws_hooks),
            "present": True,
            "worker_hooks_wired": False,
            "wired_events": [],
            "remediation": remediation,
            "details": msg,
            "issues": [msg],
            "warnings": [],
        }

    def _inspect_hook_command(grp: str, ev: str, hook_def: dict[str, Any]) -> None:
        cmd = str(hook_def.get("command") or "").strip()
        if cmd.startswith(("python3 ./hooks/", "python ./hooks/")):
            rel_target = cmd.split("./", 1)[1].split()[0]
            if not (ws_root / ".agents" / rel_target).is_file():
                warnings.append(
                    f"{grp}.{ev}: relative command target './{rel_target}' "
                    "not found under .agents/ (may break in worktrees)"
                )
        if "--skip-stage" in cmd and "eutectic" in cmd:
            warnings.append(
                f"{grp}.{ev}: eutectic stage explicitly skipped in workspace hook"
            )
        if _command_wires_child_worker_hooks(cmd):
            wired_events.add(str(ev))

    for group_name, group_val in loaded.items():
        if not isinstance(group_val, dict):
            continue
        for ev_name, entries in group_val.items():
            if ev_name in ("enabled", "description", "version"):
                continue
            if not isinstance(entries, list):
                if ev_name in (_FLAT_LIFECYCLE_EVENTS | _GROUPED_TOOL_EVENTS):
                    issues.append(
                        f"{group_name}.{ev_name}: expected a JSON array of hook entries; "
                        f"run {remediation}"
                    )
                continue
            if ev_name in _FLAT_LIFECYCLE_EVENTS:
                for entry in entries:
                    if not isinstance(entry, dict) or "hooks" in entry or "matcher" in entry:
                        issues.append(
                            f"{group_name}.{ev_name}: lifecycle event uses a {{matcher, hooks}} wrapper "
                            f"instead of a flat handler list; run {remediation}"
                        )
                        continue
                    _inspect_hook_command(group_name, ev_name, entry)
            elif ev_name in _GROUPED_TOOL_EVENTS:
                for entry in entries:
                    if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                        issues.append(
                            f"{group_name}.{ev_name}: tool event must use grouped {{matcher, hooks}} entries; "
                            f"run {remediation}"
                        )
                        continue
                    for hook_def in entry.get("hooks") or []:
                        if isinstance(hook_def, dict):
                            _inspect_hook_command(group_name, ev_name, hook_def)
            else:
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    if isinstance(entry.get("hooks"), list):
                        for hook_def in entry.get("hooks") or []:
                            if isinstance(hook_def, dict):
                                _inspect_hook_command(group_name, ev_name, hook_def)
                    else:
                        _inspect_hook_command(group_name, ev_name, entry)

    worker_hooks_wired = "PreToolUse" in wired_events
    if not worker_hooks_wired:
        warnings.append(
            f"workspace {ws_hooks} does not wire suite_dispatch.py or eutectic_hook.py on PreToolUse "
            f"for child swarm workers; run: {remediation}"
        )
    if issues:
        return {
            "name": "workspace_hooks_wiring",
            "status": "fail",
            "workspace_root": str(ws_root),
            "path": str(ws_hooks),
            "present": True,
            "worker_hooks_wired": worker_hooks_wired,
            "wired_events": sorted(wired_events),
            "remediation": remediation,
            "details": f"invalid workspace hooks schema in {ws_hooks}; run {remediation}",
            "issues": issues,
            "warnings": warnings,
        }
    return {
        "name": "workspace_hooks_wiring",
        "status": "warn" if warnings else "ok",
        "workspace_root": str(ws_root),
        "path": str(ws_hooks),
        "present": True,
        "worker_hooks_wired": worker_hooks_wired,
        "wired_events": sorted(wired_events),
        "remediation": "" if worker_hooks_wired else remediation,
        "issues": [],
        "warnings": warnings,
    }


def _run_synthetic_harness_replays(cfg: RouterConfig) -> list[dict[str, Any]]:
    """Replay isolated synthetic payloads across Claude Code, Google Antigravity, and Gemini CLI."""
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="eutectic_doctor_replay_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        env_patch = {
            "EUTECTIC_QUOTA_CACHE_PATH": str(tmp_dir / "quota.json"),
            "EUTECTIC_EDIT_STATE_PATH": str(tmp_dir / "edits.json"),
            "EUTECTIC_PROSE_STATE_PATH": str(tmp_dir / "prose.json"),
            "EUTECTIC_ROSTER_STATE_PATH": str(tmp_dir / "roster.json"),
        }
        old_env = {k: os.environ.get(k) for k in env_patch}
        os.environ.update(env_patch)
        try:
            # 1. Claude Code: Task routing + PostToolUse stdout-bloat advisory
            cc_cfg = RouterConfig.default("claude-code")
            cc_task = decide(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "doc-cc-1",
                    "tool_name": "Task",
                    "tool_input": {
                        "description": "commit-lint",
                        "prompt": "[grunt-low] Run lint and atomic git commit.",
                        "model": "opus",
                    },
                },
                cfg=cc_cfg,
            )
            cc_post = decide(
                {
                    "hook_event_name": "PostToolUse",
                    "session_id": "doc-cc-1",
                    "tool_name": "Bash",
                    "tool_input": {"command": "pytest -vv"},
                    "tool_response": {"stdout": "x" * 30_000},
                },
                cfg=cc_cfg,
            )
            cc_ok = (
                isinstance(cc_task.get("hookSpecificOutput"), dict)
                and cc_task["hookSpecificOutput"].get("updatedInput", {}).get("model") == "haiku"
                and isinstance(cc_post.get("hookSpecificOutput"), dict)
                and "shell.verbose_output_warning"
                in str(cc_post["hookSpecificOutput"].get("additionalContext") or "")
            )
            results.append(
                {
                    "name": "replay_claude_code",
                    "harness": "Claude Code",
                    "status": "ok" if cc_ok else "fail",
                    "details": "Task routing + PostToolUse verbose stdout advisory",
                }
            )

            # 2. Google Antigravity (root coordinator): swarm_wait deadlock guard
            coord_tr = tmp_dir / "coord.jsonl"
            coord_tr.write_text(
                "\n".join(
                    [
                        json.dumps({"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Run task"}),
                        json.dumps(
                            {
                                "step_index": 1,
                                "type": "PLANNER_RESPONSE",
                                "tool_calls": [{"name": "swarm", "args": {"action": "status"}}],
                            }
                        ),
                        json.dumps(
                            {
                                "step_index": 2,
                                "type": "GENERIC",
                                "status": "DONE",
                                "content": json.dumps(
                                    {
                                        "head": 5,
                                        "members": [
                                            {"name": "coordinator", "state": "working"},
                                            {"name": "builder-1", "state": "waiting"},
                                        ],
                                    }
                                ),
                            }
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            ag_root_deny = decide(
                {
                    "hookEventName": "PreToolUse",
                    "conversationId": "doc-ag-root",
                    "modelName": "orchestrator (carbon)",
                    "transcriptPath": str(coord_tr),
                    "toolCall": {"name": "swarm_wait", "args": {"since": 5}},
                },
                cfg=cfg,
            )
            ag_root_ok = ag_root_deny.get("decision") == "deny" and (
                "swarm.wait_without_active_worker_denied" in str(ag_root_deny.get("reason") or "")
            )
            results.append(
                {
                    "name": "replay_antigravity_root",
                    "harness": "Google Antigravity (root)",
                    "status": "ok" if ag_root_ok else "fail",
                    "details": "coordinator swarm_wait zero-working-worker deadlock denial",
                }
            )

            # 3. Google Antigravity (child worker): context horizon + read-only POLA
            worker_tr = tmp_dir / "worker.jsonl"
            worker_rows = [
                json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@sc [scout]\nInspect src/."}),
                *[
                    json.dumps({"step_index": i + 1, "type": "PLANNER_RESPONSE", "content": f"step {i}"})
                    for i in range(20)
                ],
            ]
            worker_tr.write_text("\n".join(worker_rows) + "\n", encoding="utf-8")
            ag_w_horizon = decide(
                {
                    "hookEventName": "PreToolUse",
                    "conversationId": "doc-ag-worker",
                    "modelName": cfg.models.builder_high,
                    "transcriptPath": str(worker_tr),
                    "toolCall": {"name": "read_file", "args": {"Path": "/repo/src/app.py"}},
                },
                cfg=cfg,
            )
            ag_w_pola = decide(
                {
                    "hookEventName": "PreToolUse",
                    "conversationId": "doc-ag-worker",
                    "modelName": cfg.models.builder_high,
                    "transcriptPath": str(worker_tr),
                    "toolCall": {"name": "execute_command", "args": {"CommandLine": "touch src/x.py"}},
                },
                cfg=cfg,
            )
            ag_worker_ok = (
                ag_w_horizon.get("decision") == "deny"
                and "worker.context_horizon_exceeded" in str(ag_w_horizon.get("reason") or "")
                and ag_w_pola.get("decision") == "deny"
            )
            results.append(
                {
                    "name": "replay_antigravity_worker",
                    "harness": "Google Antigravity (child worker)",
                    "status": "ok" if ag_worker_ok else "fail",
                    "details": "worker context horizon + expanded shell tool enforcement",
                }
            )

            # 4. Gemini CLI: BeforeTool worker shell POLA + AfterTool verbose stdout advisory
            gem_pola_tr = tmp_dir / "gem_scout.jsonl"
            gem_pola_tr.write_text(
                json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@sc [scout]\nRead only."})
                + "\n",
                encoding="utf-8",
            )
            gem_before = decide(
                {
                    "hook_event_name": "BeforeTool",
                    "session_id": "doc-gem-1",
                    "transcript_path": str(gem_pola_tr),
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "python3 -c \"open('src/a.py','w').write('x')\""},
                },
                cfg=cfg,
            )
            gem_after = decide(
                {
                    "hook_event_name": "AfterTool",
                    "session_id": "doc-gem-1",
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "pytest"},
                    "tool_response": {"output": "y" * 30_000},
                },
                cfg=cfg,
            )
            gem_ok = (
                gem_before.get("decision") == "deny"
                and "worker.readonly_pola_denied" in str(gem_before.get("reason") or "")
                and isinstance(gem_after.get("hookSpecificOutput"), dict)
                and "shell.verbose_output_warning"
                in str(gem_after["hookSpecificOutput"].get("additionalContext") or "")
            )
            results.append(
                {
                    "name": "replay_gemini_cli",
                    "harness": "Gemini CLI",
                    "status": "ok" if gem_ok else "fail",
                    "details": "BeforeTool inline-write POLA denial + AfterTool stdout advisory",
                }
            )
        finally:
            for k, old_val in old_env.items():
                if old_val is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old_val
    return results


def run_doctor(cwd: str = "", preset: str = "") -> dict[str, Any]:
    """Run end-to-end hook wiring, config, and cross-harness synthetic replay diagnostics."""
    plugin_root = Path(__file__).resolve().parents[2]
    cfg = load_config(cwd=cwd, preset_override=preset)
    checks: list[dict[str, Any]] = [
        _check_plugin_hooks_json(plugin_root),
        _check_workspace_hooks_wiring(cwd),
        {
            "name": "config_load",
            "status": "warn" if cfg.config_warnings else "ok",
            "preset": cfg.preset,
            "sources": list(cfg.sources),
            "warnings": list(cfg.config_warnings),
        },
        *_run_synthetic_harness_replays(cfg),
    ]
    statuses = [str(c.get("status") or "fail") for c in checks]
    overall = "fail" if "fail" in statuses else ("warn" if "warn" in statuses else "ok")
    return {
        "status": overall,
        "version": __version__,
        "plugin_root": str(plugin_root),
        "checks": checks,
    }


def format_doctor_report(report: dict[str, Any]) -> str:
    """Format a run_doctor() dictionary into a concise human-readable diagnostic report."""
    lines = [
        f"Eutectic Doctor ({report.get('version', __version__)}): {str(report.get('status', 'fail')).upper()}",
        f"Plugin root: {report.get('plugin_root', '')}",
        "Checks:",
    ]
    for chk in report.get("checks") or []:
        if not isinstance(chk, dict):
            continue
        status = str(chk.get("status") or "fail").upper()
        name = str(chk.get("name") or "")
        detail = str(chk.get("details") or chk.get("path") or "")
        lines.append(f"  [{status}] {name}" + (f": {detail}" if detail else ""))
        seen_items: set[str] = set()
        for item in [*(chk.get("issues") or []), *(chk.get("warnings") or [])]:
            item_str = str(item)
            if item_str not in seen_items:
                seen_items.add(item_str)
                lines.append(f"    - {item_str}")
    return "\n".join(lines)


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


_V040_FLAGS: frozenset[str] = frozenset({"--compile-packet", "--resolve-dyad", "--ensure-daemon", "--shutdown-daemon", "--lifecycle-ledger", "--procedures"})
_PACKET_SKIP: frozenset[str] = frozenset({".git", ".venv", "venv", "__pycache__", "node_modules", ".mypy_cache", ".pytest_cache", ".ruff_cache"})


def _dispatch_v040_flags(parsed: argparse.Namespace) -> int | None:
    def _emit(obj: dict[str, Any], text: str, rc: int = 0) -> int:
        print(json.dumps(obj, indent=2) if parsed.json else text)
        return rc

    try:
        if parsed.compile_packet:
            from dataclasses import asdict

            from .compiler import ContextCompiler
            if not (repo := Path(parsed.compile_packet).expanduser().resolve()).is_dir():
                raise ValueError(f"repo directory does not exist: {parsed.compile_packet}")
            issue_txt = str(parsed.issue or "")
            if parsed.issue:
                ip = Path(parsed.issue).expanduser()
                try:
                    is_issue_file = ip.is_file()
                except OSError:
                    is_issue_file = False
                if is_issue_file:
                    issue_txt = ip.read_text(encoding="utf-8", errors="replace")
            files: dict[str, str] = {}
            for root, dirs, names in os.walk(repo):
                dirs[:] = [] if len(files) >= 500 else [d for d in sorted(dirs) if d not in _PACKET_SKIP and not (Path(root) / d).is_symlink()]
                for nm in sorted(names):
                    if len(files) < 500 and nm.endswith((".py", ".pyi")) and not (fp := Path(root) / nm).is_symlink():
                        with contextlib.suppress(OSError):
                            files[fp.relative_to(repo).as_posix()] = fp.read_text(encoding="utf-8", errors="replace")
            pkt = ContextCompiler().compile_packet(issue_txt, files)
            return _emit({**pkt, "blocks": [asdict(b) for b in pkt["blocks"]], "source_blocks": [asdict(b) for b in pkt["source_blocks"]], "test_blocks": [asdict(b) for b in pkt["test_blocks"]]}, str(pkt["packet_text"]) or f"Compiled 0 blocks from {repo}")
        if parsed.resolve_dyad:
            from dataclasses import asdict

            from .dyad import MAX_PROBE_SECONDS, DisagreementResolver, ProbeSpec, seal
            from .store import CurriculumStore
            if not isinstance(raw := json.loads(Path(parsed.resolve_dyad).expanduser().read_text(encoding="utf-8")), dict):
                raise ValueError("dyad input must be a JSON object")
            st = CurriculumStore(Path(str(raw.get("workspace") or parsed.cwd or ".")), state_dir=Path(str(raw["store_dir"])) if raw.get("store_dir") else None) if (raw.get("workspace") or raw.get("store_dir")) else None
            default_probes = raw.get("probes") or ()
            default_allow_consensus = bool(raw.get("allow_consensus", False))
            default_null_baseline = raw.get("null_baseline")
            default_max_probe_s = float(raw.get("max_probe_seconds", MAX_PROBE_SECONDS))

            def _resolve_case(
                case_raw: dict[str, Any],
                default_cid: str,
            ) -> tuple[dict[str, Any], str]:
                case_store = (
                    CurriculumStore(
                        Path(str(case_raw.get("workspace") or raw.get("workspace") or parsed.cwd or ".")),
                        state_dir=Path(str(case_raw["store_dir"])) if case_raw.get("store_dir") else None,
                    )
                    if (case_raw.get("workspace") or case_raw.get("store_dir")) and case_raw is not raw
                    else st
                )
                probes_src = case_raw.get("probes", default_probes)
                case_nb = case_raw.get("null_baseline", default_null_baseline)
                case_allow_cons = bool(case_raw.get("allow_consensus", default_allow_consensus))
                case_max_s = float(case_raw.get("max_probe_seconds", default_max_probe_s))
                res = DisagreementResolver(
                    store=case_store,
                    probes=[ProbeSpec(**p) for p in (probes_src or ())],
                    max_probe_seconds=case_max_s,
                    allow_consensus=case_allow_cons,
                )
                cid = str(case_raw.get("case_id") or case_raw.get("case") or default_cid)
                raw_nonces = case_raw.get("nonces")
                nonces: dict[str, Any] = raw_nonces if isinstance(raw_nonces, dict) else {}
                commits = (
                    case_raw["commits"]
                    if isinstance(case_raw.get("commits"), dict)
                    else {f: seal(cid, f, case_raw["proposals"][f], str(nonces.get(f, f"nonce-{f}"))) for f in ("claude", "gemini")}
                )
                reveals = (
                    case_raw["reveals"]
                    if isinstance(case_raw.get("reveals"), dict)
                    else {f: {"proposal": case_raw["proposals"][f], "nonce": str(nonces.get(f, f"nonce-{f}"))} for f in ("claude", "gemini")}
                )
                for fam, dig in commits.items():
                    res.commit(cid, str(fam), str(dig))
                for fam, rev in reveals.items():
                    res.reveal(
                        cid,
                        str(fam),
                        rev["proposal"],
                        str(rev["nonce"]),
                        null_baseline=case_nb,
                        allow_consensus=case_allow_cons,
                    )
                if "measurements" in case_raw:
                    rcpt = res.settle(
                        cid,
                        case_raw["measurements"],
                        probe_id=case_raw.get("probe_id"),
                        null_baseline=case_nb,
                        allow_consensus=case_allow_cons,
                    ).to_dict()
                    return rcpt, f"Resolved {cid}: winner={rcpt['winning_family']} probe={rcpt['probe_id']} spec={rcpt['spec_sha256'][:12]}"
                prb = asdict(res.select_probe(cid, null_baseline=case_nb, allow_consensus=case_allow_cons))
                return {"case_id": cid, "selected_probe": prb}, f"Selected probe {prb['probe_id']} ({prb['contrast']}, {prb['cost_seconds']}s)"

            if "cases" in raw:
                raw_cases = raw["cases"]
                if not isinstance(raw_cases, list) or not raw_cases or not all(isinstance(c, dict) for c in raw_cases):
                    raise ValueError("dyad 'cases' must be a non-empty list of JSON objects")
                results: list[dict[str, Any]] = []
                lines: list[str] = []
                for idx, item in enumerate(raw_cases, start=1):
                    out_item, line = _resolve_case(item, f"case-{idx}")
                    results.append(out_item)
                    lines.append(line)
                return _emit({"count": len(results), "cases": results}, "\n".join(lines))

            single_out, single_line = _resolve_case(raw, "case-1")
            return _emit(single_out, single_line)
        if parsed.shutdown_daemon or parsed.ensure_daemon:
            import time

            from .daemon import compile_shim, default_socket_path, is_daemon_running, shutdown_daemon
            sock = default_socket_path()
            if parsed.shutdown_daemon:
                stopped = shutdown_daemon(sock)
                return _emit({"status": "stopped" if stopped else "not_running", "socket_path": str(sock)}, f"Daemon {'stopped' if stopped else 'not running'}: {sock}")
            shim, already = compile_shim(), is_daemon_running(sock)
            if not already:
                env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in (str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH", "")) if p)}
                subprocess.Popen([sys.executable, "-m", "eutectic.daemon", str(sock)], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                for _ in range(150):
                    if is_daemon_running(sock):
                        break
                    time.sleep(0.02)
            out_d = {"status": "running" if (running := is_daemon_running(sock)) else "failed", "already_running": already, "socket_path": str(sock), "shim_path": str(shim) if shim else None}
            return _emit(out_d, f"Daemon {out_d['status']}: {sock} (shim={out_d['shim_path'] or 'unavailable'})", 0 if running else 1)
        if parsed.lifecycle_ledger:
            from .economics import LifecycleLedger
            from .store import CurriculumStore
            target = Path(parsed.lifecycle_ledger).expanduser().resolve()
            store = CurriculumStore(target, state_dir=target if ((target / "curriculum_store.json").is_file() or (target / "state_hmac.key").is_file()) else None)
            out_l = {**LifecycleLedger(store).summary(), "workspace": str(store.workspace), "store_path": str(store.store_path)}
            return _emit(out_l, f"LifecycleLedger ({out_l['attempts']} attempts): total=${out_l['total_usd']:.6f} (acq=${out_l['acquisition_usd']:.6f}, marginal=${out_l['marginal_usd']:.6f})")
        if parsed.procedures:
            import importlib

            from .store import CurriculumStore
            certs: Any = importlib.import_module("eutectic.certificates")
            reg = getattr(lib := certs.ProcedureLibrary(), "_procedures", None) or getattr(lib, "procedures", None) or getattr(certs, "BUILTIN_PROCEDURES", {})
            procs = sorted(f"{k[0]}:{k[1]}" if isinstance(k, tuple) else str(k) for k in (reg if isinstance(reg, dict) else ()))
            stats = {k: v for k, v in (CurriculumStore(Path(parsed.cwd).expanduser().resolve()).read_snapshot().items() if parsed.cwd else ()) if k in ("procedures", "artifacts", "artifact_stats") and isinstance(v, dict)}
            return _emit({"count": len(procs), "procedures": procs, "stats": stats}, f"ProcedureLibrary ({len(procs)} registered): {', '.join(procs) or '(none)'}")
    except (ImportError, KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        print(f"eutectic: {exc}", file=sys.stderr)
        return 2
    return None


def main(argv: Sequence[str] | None = None) -> int:
    """Entrypoint for hook execution (stdin JSON), doctor, install-workspace-hooks, --self-test, --version, --refresh-quota, --replay, and --explain."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "doctor":
        args_list = ["--doctor", *args_list[1:]]
    elif args_list and args_list[0] == "install-workspace-hooks":
        args_list = ["--install-workspace-hooks", *args_list[1:]]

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
        or "--doctor" in args_list
        or "--install-workspace-hooks" in args_list
        or "--explain" in args_list
        or "--self-test" in args_list
        or "--version" in args_list
        or any(a.split("=", 1)[0] in _V040_FLAGS for a in args_list)
        or "-h" in args_list
        or "--help" in args_list
    ):
        parser = _build_explain_parser()
        parsed = parser.parse_args(args_list)
        if (v040_rc := _dispatch_v040_flags(parsed)) is not None:
            return v040_rc
        if parsed.install_workspace_hooks:
            target_root = parsed.root or parsed.cwd
            inst_report = install_workspace_hooks(root=target_root, dry_run=parsed.dry_run)
            if parsed.json:
                print(json.dumps(inst_report, indent=2))
            else:
                print(format_install_workspace_hooks_report(inst_report))
            return 0 if inst_report.get("status") == "ok" else 1
        if parsed.doctor:
            report = run_doctor(cwd=parsed.cwd or parsed.root, preset=parsed.preset)
            if parsed.json:
                print(json.dumps(report, indent=2))
            else:
                print(format_doctor_report(report))
            return 0 if report.get("status") != "fail" else 1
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

        eff_profiles = cfg.efficiency_profiles_map() if cfg.model_efficiency_profiles else None
        cost_comp = (
            compare_effective_task_costs(exp.effective_model, profiles=eff_profiles)
            if exp.effective_model
            else None
        )
        if parsed.pretty:
            print(
                format_explanation(
                    exp,
                    harness=eff_harness,
                    hook_response=hook_resp,
                    cost_comparison=cost_comp,
                )
            )
        else:
            out_dict = exp.to_dict()
            out_dict["harness"] = eff_harness
            out_dict["effective_cost_comparison"] = cost_comp
            out_dict["hook_response"] = hook_resp
            print(json.dumps(out_dict, indent=2))
        return 0

    raw = ""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        out = decide(payload if isinstance(payload, dict) else {})
    except Exception as exc:
        sys.stderr.write(f"eutectic [hook-error]: {type(exc).__name__}: {exc}\n")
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
