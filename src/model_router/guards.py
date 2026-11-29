"""PreToolUse guards for subagents, workflows, and inline parent-pool edit caps."""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
from collections import deque
from pathlib import Path
from typing import Any

from .config import RouterConfig, turn_edits_state_path
from .quota import atomic_write_json
from .text import BYPASS_TURN_FLAGS, INLINE_EDIT_TURN_FLAGS, extract_turn_flags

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
    r"|==+\s*\d+\s+failed\b)",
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
            "Model Router (Alloy policy): invoke_subagent inherits the parent context/pool. "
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
                "Model Router (Alloy policy): run_workflow agent() spawns unmanaged parent-pool agents. "
                f'Fan out via swarm(action="add", ...) using Builder ("{conf.models.builder_xhigh}") for code/empirical '
                'sweeps, Grunt ("[grunt]") for grunt work, and Architect ("[carbon]") for audits.'
            ),
        }
    return ALLOW


def is_swarm_or_kernel_transcript(transcript_path: str) -> bool:
    """Return True if transcript_path belongs to a spawned swarm worker (exempt from inline parent cap)."""
    if not transcript_path:
        return False
    p = Path(transcript_path).expanduser()
    if not p.is_file():
        return False
    try:
        with p.open("r", encoding="utf-8", errors="ignore") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    low = head.lower()
    if any(t in low for t in _SWARM_TRANSCRIPT_MARKERS):
        return True
    first_line = head.splitlines()[0] if head else ""
    if first_line:
        try:
            first_obj = json.loads(first_line)
            if (
                isinstance(first_obj, dict)
                and first_obj.get("step_index") == 0
                and first_obj.get("type") == "SYSTEM_MESSAGE"
            ):
                return True
        except ValueError:
            pass
    return False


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


def latest_turn_and_batch_context(transcript_path: str) -> tuple[str, str]:
    """Return (user_turn_salt, batch_id) from the tail of transcriptPath."""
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
                for line in reversed(lines):
                    if not saw_planner and '"PLANNER_RESPONSE"' in line:
                        try:
                            p_obj = json.loads(line)
                            if isinstance(p_obj, dict) and p_obj.get("type") == "PLANNER_RESPONSE":
                                latest_planner = f"p{p_obj.get('step_index')}"
                                saw_planner = True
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


def check_worker_edit_trajectory(
    args: dict[str, Any],
    model_name: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
) -> dict[str, Any] | None:
    """Deny blind edit retries on lower-tier workers after consecutive verification/build failures."""
    conf = cfg or RouterConfig.default()
    max_fails = conf.thresholds.max_worker_test_failures
    if max_fails <= 0 or not transcript_path:
        return None

    if args.get("ArtifactMetadata") is not None or bool(args.get("IsArtifact")):
        return None

    target_path = str(args.get("Path") or args.get("TargetFile") or "")
    normalized_target = target_path.replace("\\", "/")
    if "/.gemini/" in normalized_target or "/brain/" in normalized_target:
        return None

    if not is_swarm_or_kernel_transcript(transcript_path):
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
            "rule_id": "trajectory.escalate_to_xhigh",
            "reason": (
                f"Model Router [trajectory.escalate_to_xhigh]: {consecutive_failures} consecutive "
                f"verification/build failures on lower-tier worker ({model_name}) without convergence. "
                "Stop blind edit retries and report the failure via post_message to @coordinator so "
                f'this worker can be escalated to {conf.models.builder_xhigh} via swarm(action="model") '
                "or reviewed via [cross-audit]."
            ),
        }
    return None


def handle_edit(
    args: dict[str, Any],
    model_name: str,
    conv_id: str,
    last_input: str,
    transcript_path: str,
    cfg: RouterConfig | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Enforce lean/heavy code edit caps, separate doc edit caps, and worker failure-streak guards."""
    if extract_turn_flags(last_input) & (BYPASS_TURN_FLAGS | INLINE_EDIT_TURN_FLAGS):
        return ALLOW

    if args.get("ArtifactMetadata") is not None or bool(args.get("IsArtifact")):
        return ALLOW

    target_path = str(args.get("Path") or args.get("TargetFile") or "")
    normalized_target = target_path.replace("\\", "/")
    if "/.gemini/" in normalized_target or "/brain/" in normalized_target:
        return ALLOW

    traj_deny = check_worker_edit_trajectory(args, model_name, transcript_path, cfg)
    if traj_deny is not None:
        return traj_deny

    if not is_gemini_parent(model_name):
        return ALLOW

    if is_swarm_or_kernel_transcript(transcript_path):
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
        pruned[turn_key] = {
            "count": prev_code_count if is_doc_target else new_count,
            "batches": prev_code_batches if is_doc_target else new_batches,
            "doc_count": new_count if is_doc_target else prev_doc_count,
            "doc_batches": new_batches if is_doc_target else prev_doc_batches,
            "ts": cur_now,
        }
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
            f"Model Router (Alloy policy): inline Architect edit limit ({tier_note}) reached. "
            "Architect owns specs, briefs, research, and adversarial review, never multi-turn edit-test loops. "
            f"{delegation_note}"
        ),
    }
