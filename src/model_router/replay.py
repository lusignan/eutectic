"""Strictly read-only streaming replay of historical Antigravity and Claude Code JSONL transcripts."""
from __future__ import annotations

import json
import os
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .adapters import (
    CLAUDE_CODE_EDIT_TOOLS,
    CLAUDE_CODE_READ_TOOLS,
    CLAUDE_CODE_SHELL_TOOLS,
    _is_claude_code_architect_parent,
)
from .alloy import (
    RouteExplanation,
    _evaluate_swarm_route,
    apply_route_state_update,
    is_swarm_control_tool,
)
from .config import RouterConfig, load_config
from .guards import (
    _SWARM_TRANSCRIPT_MARKERS,
    _VERIFY_CMD_RE,
    _VERIFY_FAIL_RE,
    DOC_EXTENSIONS,
    EDIT_TOOLS,
    EXECUTOR_OP_TOOLS,
    READ_TOOLS,
    SHELL_TOOLS,
    _extract_cmd_from_args,
    _flatten_content_text,
    _is_architect_or_gemini_parent,
    _is_command_tool,
    _is_non_worktree_gemini_state_path,
    _is_post_message_tool,
    handle_schedule,
    handle_subagent,
    handle_workflow,
    is_gemini_parent,
    is_handoff_git_command,
    is_parent_executor,
)
from .quota import (
    QUOTA_ERROR_MARKERS,
    parse_iso_utc,
    parse_pct_fraction,
    parse_reset_timestamp,
)
from .text import (
    BYPASS_TURN_FLAGS,
    INLINE_EDIT_TURN_FLAGS,
    LONG_WORKER_OVERRIDE_FLAGS,
    PARENT_READ_OVERRIDE_FLAGS,
    extract_turn_flags,
)

_SKIP_DIRS: frozenset[str] = frozenset({".git", "__pycache__", "node_modules"})

_ROLE_SLOTS: tuple[str, ...] = (
    "architect",
    "builder_xhigh",
    "builder_high",
    "grunt_high",
    "grunt_low",
    "failover_grunt_high",
    "failover_grunt_low",
    "forensic",
    "other",
)

_OFFLOAD_ROLE_SLOTS: frozenset[str] = frozenset({
    "builder_xhigh",
    "builder_high",
    "grunt_high",
    "grunt_low",
    "failover_grunt_high",
    "failover_grunt_low",
})

_CLEAN_ROOM_BLOCK_RULES: frozenset[str] = frozenset({
    "audit.clean_room_fork_denied",
    "audit.clean_room_rationale_denied",
    "audit.model_switch_self_grade_denied",
    "audit.unverified_red_build_denied",
    "audit.spec_audit_loop_denied",
})

_HAZARD_KEYS: tuple[str, ...] = (
    "architect_coding_loop_redirects",
    "prose_audit_cap_overflows",
    "clean_room_audit_blocks",
    "unmanaged_subagent_blocks",
    "unmanaged_workflow_blocks",
    "parent_inline_edit_cap_blocks",
    "worker_failure_streak_escalations",
    "polling_monitor_blocks",
    "parent_scout_offload_blocks",
    "parent_executor_drift_blocks",
    "polling_schedule_blocks",
    "worker_horizon_cap_blocks",
)


@dataclass(frozen=True)
class ReplaySummary:
    """Aggregate read-only replay statistics across historical JSONL transcripts."""

    files_scanned: int
    total_steps: int
    swarm_dispatches: int
    model_switches: int
    rewritten_dispatches: int
    rule_counts: dict[str, int]
    role_slot_counts: dict[str, int]
    prevented_hazards: dict[str, int]
    frontier_offload_fraction: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize replay summary to a JSON-compatible dictionary."""
        return {
            "files_scanned": self.files_scanned,
            "total_steps": self.total_steps,
            "swarm_dispatches": self.swarm_dispatches,
            "model_switches": self.model_switches,
            "rewritten_dispatches": self.rewritten_dispatches,
            "rule_counts": dict(self.rule_counts),
            "role_slot_counts": dict(self.role_slot_counts),
            "prevented_hazards": dict(self.prevented_hazards),
            "frontier_offload_fraction": self.frontier_offload_fraction,
        }


def format_replay_report(summary: ReplaySummary) -> str:
    """Format a ReplaySummary as a cleanly aligned ASCII report."""
    pct = summary.frontier_offload_fraction * 100.0
    lines: list[str] = [
        "Model Router Historical Replay Report",
        "=====================================",
        f"{'Files scanned':<34}: {summary.files_scanned}",
        f"{'Total steps':<34}: {summary.total_steps}",
        f"{'Swarm / Task dispatches':<34}: {summary.swarm_dispatches}",
        f"{'Model switches':<34}: {summary.model_switches}",
        f"{'Rewritten dispatches':<34}: {summary.rewritten_dispatches}",
        f"{'Frontier offload fraction':<34}: {pct:.1f}%",
        "",
        "Role Slot Distribution",
        "----------------------",
    ]
    for slot in _ROLE_SLOTS:
        lines.append(f"{slot:<34}: {summary.role_slot_counts.get(slot, 0)}")

    lines.extend([
        "",
        "Prevented Hazards",
        "-----------------",
    ])
    for hkey in _HAZARD_KEYS:
        lines.append(f"{hkey:<34}: {summary.prevented_hazards.get(hkey, 0)}")

    lines.extend([
        "",
        "Rule Counts",
        "-----------",
    ])
    if summary.rule_counts:
        for rule_id, count in summary.rule_counts.items():
            lines.append(f"{rule_id:<34}: {count}")
    else:
        lines.append("(none)")

    return "\n".join(lines)


def discover_transcripts(target: Path | str, max_files: int = 500) -> list[Path]:
    """Discover up to max_files newest .jsonl transcripts without double-counting sibling pairs."""
    if max_files <= 0:
        return []
    root = Path(target).expanduser()
    try:
        if not root.exists():
            return []
        if root.is_file():
            return [root] if root.suffix.lower() == ".jsonl" else []
        if not root.is_dir():
            return []
    except OSError:
        return []

    found: list[tuple[int, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        has_full = "transcript_full.jsonl" in filenames
        for fname in filenames:
            if not fname.lower().endswith(".jsonl"):
                continue
            if has_full and fname == "transcript.jsonl":
                continue
            fpath = Path(dirpath) / fname
            try:
                st = fpath.stat()
            except OSError:
                continue
            found.append((st.st_mtime_ns, fpath))

    found.sort(key=lambda item: (-item[0], str(item[1])))
    return [path for _, path in found[:max_files]]


@dataclass
class _ReplayQuotaState:
    """In-memory per-transcript quota state (zero disk cache reads or writes)."""

    claude_rem: float = 1.0
    claude_reset_ts: float | None = None
    gpt_rem: float = 1.0
    gpt_reset_ts: float | None = None
    gemini_rem: float = 1.0
    gemini_reset_ts: float | None = None
    error_ts: float | None = None
    step_ts: float = 0.0

    def effective_overrides(
        self,
        now: float,
        conf: RouterConfig,
    ) -> tuple[float, float, float, float | None]:
        """Return (claude_ov, gpt_ov, gemini_ov, gemini_reset_ts_ov) at timestamp `now`."""
        th = conf.thresholds

        if self.gemini_reset_ts is not None and self.gemini_reset_ts > 0.0 and now >= self.gemini_reset_ts:
            eff_gem = 1.0
            eff_gem_rst: float | None = None
        else:
            eff_gem = self.gemini_rem
            eff_gem_rst = self.gemini_reset_ts

        if self.claude_rem <= th.claude_exhausted_threshold:
            if eff_gem <= th.gemini_min_fallback_quota:
                eff_claude = 1.0
            elif self.claude_reset_ts is not None and self.claude_reset_ts > 0.0:
                eff_claude = self.claude_rem if now < self.claude_reset_ts else 1.0
            else:
                ref_ts = self.error_ts if self.error_ts is not None else self.step_ts
                still_active = ref_ts <= 0.0 or 0.0 <= (now - ref_ts) <= th.legacy_exhausted_grace_seconds
                eff_claude = self.claude_rem if still_active else 1.0
        else:
            eff_claude = self.claude_rem

        if self.gpt_rem <= th.claude_exhausted_threshold:
            if eff_gem <= th.gemini_min_fallback_quota:
                eff_gpt = 1.0
            elif self.gpt_reset_ts is not None and self.gpt_reset_ts > 0.0:
                eff_gpt = self.gpt_rem if now < self.gpt_reset_ts else 1.0
            else:
                ref_ts = self.error_ts if self.error_ts is not None else self.step_ts
                still_active = ref_ts <= 0.0 or 0.0 <= (now - ref_ts) <= th.legacy_exhausted_grace_seconds
                eff_gpt = self.gpt_rem if still_active else 1.0
        else:
            eff_gpt = self.gpt_rem

        return eff_claude, eff_gpt, eff_gem, eff_gem_rst

    def ingest_models_content(self, content: str, step_ts: float, conf: RouterConfig) -> None:
        """Update in-memory quota state from an inline swarm(models) TOOL_RESULT payload."""
        if "quotas" not in content or "quota_remaining" not in content:
            return
        th = conf.thresholds
        for subline in content.splitlines():
            sub = subline.strip()
            if not (sub.startswith("{") and '"quotas"' in sub):
                continue
            try:
                q_obj = json.loads(sub)
            except ValueError:
                continue
            if not (
                isinstance(q_obj, dict)
                and isinstance(q_obj.get("models"), list)
                and isinstance(q_obj.get("display_names"), dict)
                and isinstance(q_obj.get("quotas"), dict)
            ):
                continue
            quotas = q_obj["quotas"]
            if not quotas:
                continue

            claude_vals: list[float] = []
            claude_resets: list[float] = []
            gpt_vals: list[float] = []
            gpt_resets: list[float] = []
            gemini_vals: list[float] = []
            gemini_resets: list[float] = []

            for m_id, qinfo in quotas.items():
                if not isinstance(qinfo, dict):
                    continue
                rem = parse_pct_fraction(qinfo.get("quota_remaining"))
                if rem is None:
                    continue
                rst = parse_iso_utc(str(qinfo.get("quota_resets") or ""))
                low_id = str(m_id).lower()
                if "claude" in low_id:
                    claude_vals.append(rem)
                    if rst is not None:
                        claude_resets.append(rst)
                elif "gpt" in low_id:
                    gpt_vals.append(rem)
                    if rst is not None:
                        gpt_resets.append(rst)
                elif "gemini" in low_id and "flash" not in low_id:
                    gemini_vals.append(rem)
                    if rst is not None:
                        gemini_resets.append(rst)

            if not (claude_vals or gpt_vals) or not gemini_vals:
                continue

            self.gemini_rem = max(gemini_vals)
            self.gemini_reset_ts = max(gemini_resets) if gemini_resets else None
            self.step_ts = step_ts

            active_err_lock = (
                self.error_ts is not None
                and self.claude_rem <= th.claude_exhausted_threshold
                and self.claude_reset_ts is not None
                and self.claude_reset_ts > 0.0
                and step_ts < self.claude_reset_ts
            )
            if not active_err_lock:
                self.claude_rem = max(claude_vals) if claude_vals else max(gpt_vals)
                self.claude_reset_ts = (
                    max(claude_resets)
                    if claude_resets
                    else (max(gpt_resets) if (not claude_vals and gpt_resets) else None)
                )
                if gpt_vals:
                    self.gpt_rem = max(gpt_vals)
                    self.gpt_reset_ts = max(gpt_resets) if gpt_resets else None
                elif self.gpt_rem <= th.claude_exhausted_threshold and (
                    self.gpt_reset_ts is None or step_ts >= self.gpt_reset_ts
                ):
                    self.gpt_rem = 1.0
                    self.gpt_reset_ts = None
            return

    def ingest_system_quota_error(self, obj: dict[str, Any], content: str, step_ts: float) -> None:
        """Update in-memory quota state from a genuine SYSTEM_MESSAGE third-party 429 alert."""
        if obj.get("source") not in ("SYSTEM", "", None):
            return
        content_low = content.lower()
        if "third-party quota reached" not in content_low:
            return
        if not any(m in content_low for m in QUOTA_ERROR_MARKERS):
            return
        err_rst = parse_reset_timestamp(content, step_ts)
        self.claude_rem = 0.0
        self.claude_reset_ts = err_rst
        self.gpt_rem = 0.0
        self.gpt_reset_ts = err_rst
        self.error_ts = step_ts


def _parse_tool_args(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
        except ValueError:
            return None
        if isinstance(loaded, dict):
            return loaded
    return None


def _classify_role_slot(exp: RouteExplanation, conf: RouterConfig) -> str:
    """Map an allowed RouteExplanation to its canonical semantic role slot."""
    eff_low = exp.effective_model.strip().lower()
    if not eff_low:
        return "other"

    m = conf.models
    arch = m.architect.lower()
    bx = m.builder_xhigh.lower()
    bh = m.builder_high.lower()
    gh = m.grunt_high.lower()
    gl = m.grunt_low.lower()
    fgh = m.failover_grunt_high.lower()
    fgl = m.failover_grunt_low.lower()
    forensic = m.forensic.lower()

    rid = exp.rule_id
    tags = set(exp.worker_tags)

    if rid in ("cross_audit.forensic", "opus.gated") and eff_low == forensic:
        return "forensic"
    if rid == "carbon.prose_audit_cap_redirect" and eff_low == forensic and forensic != arch:
        return "forensic"
    if rid in ("grunt.explicit_tag", "grunt.heuristic"):
        if exp.claude_exhausted:
            if eff_low == fgl and (fgl != fgh or "[grunt-low]" in tags):
                return "failover_grunt_low"
            if eff_low == fgh:
                return "failover_grunt_high"
            if eff_low == fgl:
                return "failover_grunt_low"
        else:
            if eff_low == gl and (gl != gh or "[grunt-low]" in tags):
                return "grunt_low"
            if eff_low == gh:
                return "grunt_high"
            if eff_low == gl:
                return "grunt_low"
    if rid == "claude.exhausted_hydrogen_allow":
        if eff_low == fgl and fgl != fgh:
            return "failover_grunt_low"
        return "failover_grunt_high"
    if rid in (
        "exclusivity.carbon",
        "carbon.explicit_authorized",
        "carbon.tag_authorized",
        "cross_audit.dyad_fallback",
    ) and eff_low == arch:
        return "architect"
    if rid in (
        "neon.tag_high",
        "neon.tag_high_quota_saver",
        "neon.xhigh_quota_stepdown",
        "neon.explicit_high",
        "scout.tag_high",
    ) and eff_low == bh:
        return "builder_high"
    if rid in (
        "neon.explicit_xhigh",
        "neon.dyad_or_kernel_upgrade",
        "neon.tag_xhigh",
        "swarm.model_escalation",
    ) and eff_low == bx:
        return "builder_xhigh"
    if rid == "swarm.model_stepdown":
        if eff_low == bh and bh != gh:
            return "builder_high"
        if exp.claude_exhausted:
            if eff_low == fgl and fgl != fgh:
                return "failover_grunt_low"
            if eff_low == fgh:
                return "failover_grunt_high"
            if eff_low == fgl:
                return "failover_grunt_low"
        if eff_low == gl and gl != gh:
            return "grunt_low"
        if eff_low == gh:
            return "grunt_high"
        if eff_low == bh:
            return "builder_high"

    if eff_low == arch:
        return "architect"
    if eff_low == forensic:
        return "forensic"
    if eff_low == bx:
        return "builder_xhigh"
    if eff_low == bh:
        return "builder_high"
    if exp.claude_exhausted:
        if eff_low == fgl and fgl != fgh:
            return "failover_grunt_low"
        if eff_low == fgh:
            return "failover_grunt_high"
        if eff_low == fgl:
            return "failover_grunt_low"
    if eff_low == gh:
        return "grunt_high"
    if eff_low == gl:
        return "grunt_low"
    if eff_low == fgh:
        return "failover_grunt_high"
    if eff_low == fgl:
        return "failover_grunt_low"
    return "other"


def _detect_head_is_worker(head_bytes: bytes, path: Path) -> bool:
    """Detect whether a transcript belongs to a spawned worker from path or first 4 KB."""
    if "/subagents/" in str(path).replace("\\", "/").lower():
        return True
    head_text = head_bytes.decode("utf-8", errors="ignore")
    head_low = head_text.lower()
    if any(marker in head_low for marker in _SWARM_TRANSCRIPT_MARKERS):
        return True
    first_line = head_text.splitlines()[0] if head_text else ""
    if first_line:
        try:
            first_obj = json.loads(first_line)
        except ValueError:
            first_obj = None
        if isinstance(first_obj, dict):
            if first_obj.get("step_index") == 0 and first_obj.get("type") == "SYSTEM_MESSAGE":
                return True
            if bool(first_obj.get("isSidechain")):
                return True
    return False


def _exempt_trajectory_models(conf: RouterConfig) -> set[str]:
    return {
        conf.models.builder_xhigh.lower(),
        conf.models.architect.lower(),
        conf.models.forensic.lower(),
        "gemini-4-neon-xhigh",
        "gemini 4 neon (xhigh)",
        "gemini-4-carbon-high",
        "gemini 4 carbon (high)",
        "claude-opus-5-5-high",
    }


def _extract_row_model(obj: dict[str, Any], msg: dict[str, Any]) -> str:
    for candidate in (
        msg.get("model"),
        obj.get("model"),
        obj.get("modelName"),
        obj.get("model_name"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


class _ReplayAccumulator:
    """Mutable counters aggregated across replayed transcript files."""

    def __init__(self) -> None:
        self.files_scanned: int = 0
        self.total_steps: int = 0
        self.swarm_dispatches: int = 0
        self.model_switches: int = 0
        self.rewritten_dispatches: int = 0
        self.rule_counts: dict[str, int] = {}
        self.role_slot_counts: dict[str, int] = {slot: 0 for slot in _ROLE_SLOTS}
        self.prevented_hazards: dict[str, int] = {key: 0 for key in _HAZARD_KEYS}

    def record_route(
        self,
        exp: RouteExplanation,
        action: str,
        conf: RouterConfig,
    ) -> None:
        if action == "add":
            self.swarm_dispatches += 1
        elif action == "model":
            self.model_switches += 1

        self.rule_counts[exp.rule_id] = self.rule_counts.get(exp.rule_id, 0) + 1
        if exp.overwrite_model is not None:
            self.rewritten_dispatches += 1

        if exp.rule_id == "carbon.coding_loop_redirect":
            self.prevented_hazards["architect_coding_loop_redirects"] += 1
        elif exp.rule_id == "carbon.prose_audit_cap_redirect":
            self.prevented_hazards["prose_audit_cap_overflows"] += 1
        elif exp.rule_id in _CLEAN_ROOM_BLOCK_RULES:
            self.prevented_hazards["clean_room_audit_blocks"] += 1
        elif exp.rule_id == "swarm.polling_monitor_denied":
            self.prevented_hazards["polling_monitor_blocks"] += 1

        if (
            exp.decision == "allow"
            and exp.effective_model
            and exp.rule_id not in ("swarm.coordinator_self_model", "swarm.passthrough_action")
        ):
            slot = _classify_role_slot(exp, conf)
            self.role_slot_counts[slot] = self.role_slot_counts.get(slot, 0) + 1

    def to_summary(self) -> ReplaySummary:
        sorted_rules = dict(sorted(self.rule_counts.items(), key=lambda item: (-item[1], item[0])))
        offloaded = sum(self.role_slot_counts.get(slot, 0) for slot in _OFFLOAD_ROLE_SLOTS)
        total_allowed_slots = sum(self.role_slot_counts.values())
        offload_frac = (offloaded / total_allowed_slots) if total_allowed_slots > 0 else 0.0
        return ReplaySummary(
            files_scanned=self.files_scanned,
            total_steps=self.total_steps,
            swarm_dispatches=self.swarm_dispatches,
            model_switches=self.model_switches,
            rewritten_dispatches=self.rewritten_dispatches,
            rule_counts=sorted_rules,
            role_slot_counts=dict(self.role_slot_counts),
            prevented_hazards=dict(self.prevented_hazards),
            frontier_offload_fraction=offload_frac,
        )


def _replay_single_file(
    path: Path,
    agy_cfg: RouterConfig,
    cc_cfg: RouterConfig,
    acc: _ReplayAccumulator,
) -> None:
    """Stream one JSONL transcript file line-by-line and simulate routing/guard decisions."""
    try:
        file_mtime = float(path.stat().st_mtime)
    except OSError:
        return

    conv_key = str(path)
    prose_state: dict[str, dict[str, Any]] = {}
    roster_state: dict[str, dict[str, Any]] = {}
    qstate = _ReplayQuotaState()

    last_user_input = ""
    active_model_name = ""
    last_ts = file_mtime
    transcript_bytes_so_far = 0

    batch_idx = 0
    code_count = 0
    code_batches: list[str] = []
    doc_count = 0
    doc_batches: list[str] = []
    read_count = 0
    read_batches: list[str] = []
    exec_count = 0
    exec_batches: list[str] = []

    worker_turns = 0
    worker_allow_long = False
    consecutive_failures = 0
    pending_claude_verify_ids: set[str] = set()
    pending_agy_calls: deque[tuple[str, bool]] = deque()

    def _reset_turn_edits() -> None:
        nonlocal code_count, code_batches, doc_count, doc_batches
        nonlocal read_count, read_batches, exec_count, exec_batches
        code_count = 0
        code_batches = []
        doc_count = 0
        doc_batches = []
        read_count = 0
        read_batches = []
        exec_count = 0
        exec_batches = []

    def _simulate_shell_horizon(
        op_args: dict[str, Any],
        conf: RouterConfig,
        *,
        is_worker_flag: bool,
    ) -> bool:
        if not is_worker_flag:
            return False
        turn_flags = extract_turn_flags(last_user_input)
        if turn_flags & (BYPASS_TURN_FLAGS | INLINE_EDIT_TURN_FLAGS | LONG_WORKER_OVERRIDE_FLAGS):
            return False
        if is_handoff_git_command(_extract_cmd_from_args(op_args)):
            return False
        max_turns = conf.thresholds.max_worker_turns
        if max_turns > 0 and worker_turns >= max_turns and not worker_allow_long:
            acc.prevented_hazards["worker_horizon_cap_blocks"] += 1
            acc.rule_counts["worker.context_horizon_exceeded"] = (
                acc.rule_counts.get("worker.context_horizon_exceeded", 0) + 1
            )
            return True
        return False

    def _simulate_read_or_executor_op(
        op_args: dict[str, Any],
        tname: str,
        conf: RouterConfig,
        *,
        is_claude_code: bool,
        is_worker_flag: bool,
    ) -> None:
        nonlocal read_count, read_batches, exec_count, exec_batches

        turn_flags = extract_turn_flags(last_user_input)
        if turn_flags & (BYPASS_TURN_FLAGS | INLINE_EDIT_TURN_FLAGS | PARENT_READ_OVERRIDE_FLAGS):
            return
        if is_worker_flag:
            return
        th = conf.thresholds
        if th.scout_offload_transcript_bytes <= 0 or transcript_bytes_so_far < th.scout_offload_transcript_bytes:
            return

        target_path = str(
            op_args.get("Path")
            or op_args.get("TargetFile")
            or op_args.get("SearchPath")
            or op_args.get("DirectoryPath")
            or op_args.get("file_path")
            or op_args.get("path")
            or op_args.get("pattern")
            or ""
        )
        normalized_target = target_path.replace("\\", "/")
        if (
            _is_non_worktree_gemini_state_path(normalized_target)
            or "/.claude/" in normalized_target
            or "/.agents/" in normalized_target
        ):
            return

        batch_id = f"b{batch_idx}"
        if is_claude_code:
            if not _is_claude_code_architect_parent(active_model_name, conf):
                return
            if th.max_parent_reads_heavy <= 0 or th.max_parent_read_batches_heavy <= 0:
                return
            new_count = read_count + 1
            new_batches = [*read_batches, batch_id] if batch_id not in read_batches else read_batches
            if new_count <= th.max_parent_reads_heavy and len(new_batches) <= th.max_parent_read_batches_heavy:
                read_count = new_count
                read_batches = new_batches
            else:
                acc.prevented_hazards["parent_scout_offload_blocks"] += 1
                acc.rule_counts["parent.scout_offload_required"] = (
                    acc.rule_counts.get("parent.scout_offload_required", 0) + 1
                )
            return

        is_exec = is_parent_executor(active_model_name, conf)
        if is_exec and tname in EXECUTOR_OP_TOOLS:
            if th.max_executor_ops_heavy <= 0 or th.max_executor_ops_batches_heavy <= 0:
                return
            new_count = exec_count + 1
            new_batches = [*exec_batches, batch_id] if batch_id not in exec_batches else exec_batches
            if new_count <= th.max_executor_ops_heavy and len(new_batches) <= th.max_executor_ops_batches_heavy:
                exec_count = new_count
                exec_batches = new_batches
            else:
                acc.prevented_hazards["parent_executor_drift_blocks"] += 1
                acc.rule_counts["executor.parent_drift_denied"] = (
                    acc.rule_counts.get("executor.parent_drift_denied", 0) + 1
                )
            return

        if not is_exec and tname in READ_TOOLS and _is_architect_or_gemini_parent(active_model_name, conf):
            if th.max_parent_reads_heavy <= 0 or th.max_parent_read_batches_heavy <= 0:
                return
            new_count = read_count + 1
            new_batches = [*read_batches, batch_id] if batch_id not in read_batches else read_batches
            if new_count <= th.max_parent_reads_heavy and len(new_batches) <= th.max_parent_read_batches_heavy:
                read_count = new_count
                read_batches = new_batches
            else:
                acc.prevented_hazards["parent_scout_offload_blocks"] += 1
                acc.rule_counts["parent.scout_offload_required"] = (
                    acc.rule_counts.get("parent.scout_offload_required", 0) + 1
                )

    def _simulate_edit(
        edit_args: dict[str, Any],
        target_path: str,
        conf: RouterConfig,
        *,
        is_claude_code: bool,
        is_worker_flag: bool,
    ) -> None:
        nonlocal code_count, code_batches, doc_count, doc_batches

        turn_flags = extract_turn_flags(last_user_input)
        if turn_flags & (BYPASS_TURN_FLAGS | INLINE_EDIT_TURN_FLAGS):
            return
        if edit_args.get("ArtifactMetadata") is not None or bool(edit_args.get("IsArtifact")):
            return
        normalized_target = target_path.replace("\\", "/")
        if _is_non_worktree_gemini_state_path(normalized_target):
            return

        if is_worker_flag:
            max_turns = conf.thresholds.max_worker_turns
            if (
                max_turns > 0
                and worker_turns >= max_turns
                and not worker_allow_long
                and not (turn_flags & LONG_WORKER_OVERRIDE_FLAGS)
            ):
                acc.prevented_hazards["worker_horizon_cap_blocks"] += 1
                acc.rule_counts["worker.context_horizon_exceeded"] = (
                    acc.rule_counts.get("worker.context_horizon_exceeded", 0) + 1
                )
                return
            max_fails = conf.thresholds.max_worker_test_failures
            m_low = active_model_name.strip().lower()
            if (
                max_fails > 0
                and m_low not in ("", "auto")
                and m_low not in _exempt_trajectory_models(conf)
                and consecutive_failures >= max_fails
            ):
                acc.prevented_hazards["worker_failure_streak_escalations"] += 1
                acc.rule_counts["trajectory.escalate_to_xhigh"] = (
                    acc.rule_counts.get("trajectory.escalate_to_xhigh", 0) + 1
                )
            return

        if is_claude_code:
            if not _is_claude_code_architect_parent(active_model_name, conf):
                return
        elif not is_gemini_parent(active_model_name):
            return

        th = conf.thresholds
        is_heavy = transcript_bytes_so_far >= th.heavy_transcript_bytes
        batch_id = f"b{batch_idx}"
        target_ext = Path(normalized_target).suffix.lower() if normalized_target else ""
        is_doc_target = target_ext in DOC_EXTENSIONS

        if is_doc_target:
            max_edits = th.max_inline_doc_edits
            max_batches = th.max_inline_doc_batches
            new_count = doc_count + 1
            new_batches = [*doc_batches, batch_id] if batch_id not in doc_batches else doc_batches
            if new_count <= max_edits and len(new_batches) <= max_batches:
                doc_count = new_count
                doc_batches = new_batches
            else:
                acc.prevented_hazards["parent_inline_edit_cap_blocks"] += 1
        else:
            max_edits = th.max_inline_edits_heavy if is_heavy else th.max_inline_edits_lean
            max_batches = th.max_inline_batches_heavy if is_heavy else th.max_inline_batches_lean
            new_count = code_count + 1
            new_batches = [*code_batches, batch_id] if batch_id not in code_batches else code_batches
            if new_count <= max_edits and len(new_batches) <= max_batches:
                code_count = new_count
                code_batches = new_batches
            else:
                acc.prevented_hazards["parent_inline_edit_cap_blocks"] += 1

    def _simulate_swarm_dispatch(
        swarm_args: dict[str, Any],
        conf: RouterConfig,
    ) -> None:
        action = str(swarm_args.get("action") or "").strip().lower()
        if action not in ("add", "model"):
            return

        w_name = str(swarm_args.get("name") or "").strip()
        w_lower = w_name.lower()
        turn_flags = extract_turn_flags(last_user_input)
        claude_ov, gpt_ov, gem_ov, gem_rst_ov = qstate.effective_overrides(last_ts, conf)

        entry = prose_state.get(conv_key)
        current_rounds = int(entry.get("count", 0)) if isinstance(entry, dict) else 0
        current_spec_rounds = int(entry.get("spec_count", 0)) if isinstance(entry, dict) else 0
        roster_entry = (
            roster_state.get(f"{conv_key}:{w_lower}")
            if (action == "model" and w_lower)
            else None
        )

        exp = _evaluate_swarm_route(
            args=swarm_args,
            last_input=last_user_input,
            transcript_path="",
            cfg=conf,
            claude_quota_override=claude_ov,
            gemini_quota_override=gem_ov,
            consecutive_prose_rounds=current_rounds,
            consecutive_spec_rounds=current_spec_rounds,
            gemini_reset_ts_override=gem_rst_ov,
            now=last_ts,
            roster_entry=roster_entry,
            gpt_quota_override=gpt_ov,
        )
        acc.record_route(exp, action, conf)

        if (
            not (turn_flags & BYPASS_TURN_FLAGS)
            and not (action == "model" and w_lower in ("", "coordinator"))
        ):
            apply_route_state_update(
                exp,
                swarm_args,
                conf,
                current_rounds,
                conv_key,
                last_ts,
                prose_state,
                roster_state,
                current_spec_rounds=current_spec_rounds,
            )

    try:
        with path.open("rb") as fh:
            head_bytes = fh.read(4096)
            is_worker = _detect_head_is_worker(head_bytes, path)
            fh.seek(0)
            acc.files_scanned += 1

            for raw_line in fh:
                transcript_bytes_so_far += len(raw_line)
                line = raw_line.decode("utf-8", errors="ignore").strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue

                acc.total_steps += 1
                if bool(obj.get("isSidechain")):
                    is_worker = True

                raw_ts = obj.get("created_at") or obj.get("timestamp")
                if isinstance(raw_ts, str) and raw_ts.strip():
                    parsed_ts = parse_iso_utc(raw_ts)
                    if parsed_ts is not None:
                        last_ts = parsed_ts

                row_type = str(obj.get("type") or "").strip()
                row_type_upper = row_type.upper()
                raw_msg = obj.get("message")
                msg: dict[str, Any] = raw_msg if isinstance(raw_msg, dict) else obj
                role = str(msg.get("role") or "").strip().lower()

                row_model = _extract_row_model(obj, msg)
                if row_model:
                    active_model_name = row_model

                # Claude Code user rows (distinguishing real prompts from tool_result rows)
                if role == "user" or row_type == "user":
                    content = msg.get("content")
                    if isinstance(content, str):
                        last_user_input = content
                        _reset_turn_edits()
                        if "@" in content or worker_turns == 0:
                            worker_allow_long = bool(
                                extract_turn_flags(content) & LONG_WORKER_OVERRIDE_FLAGS
                            )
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
                        prompt_parts: list[str] = []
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
                                prompt_parts.append(txt)
                                if "@" in txt:
                                    consecutive_failures = 0
                                    pending_claude_verify_ids.clear()
                                    pending_agy_calls.clear()
                        if not has_tool_result and prompt_parts:
                            last_user_input = "\n".join(prompt_parts)
                            _reset_turn_edits()
                            if "@" in last_user_input or worker_turns == 0:
                                worker_allow_long = bool(
                                    extract_turn_flags(last_user_input) & LONG_WORKER_OVERRIDE_FLAGS
                                )
                    continue

                # Claude Code assistant rows
                if role == "assistant" or row_type == "assistant":
                    batch_idx += 1
                    if is_worker:
                        worker_turns += 1
                    content = msg.get("content")
                    if isinstance(content, list):
                        for blk in content:
                            if not isinstance(blk, dict):
                                continue
                            if str(blk.get("type") or "").strip().lower() != "tool_use":
                                continue
                            tname = str(blk.get("name") or "").strip()
                            tname_low = tname.lower()
                            raw_in = blk.get("input") if "input" in blk else blk.get("args")
                            parsed_in = _parse_tool_args(raw_in)

                            if _is_post_message_tool(tname_low):
                                consecutive_failures = 0
                                pending_claude_verify_ids.clear()
                            elif _is_command_tool(tname_low):
                                cmd = _extract_cmd_from_args(raw_in)
                                if cmd and _VERIFY_CMD_RE.search(cmd):
                                    tid = str(blk.get("id") or "").strip()
                                    if tid:
                                        pending_claude_verify_ids.add(tid)
                                    else:
                                        pending_agy_calls.append(("", True))

                            if parsed_in is None:
                                continue
                            if tname in ("Task", "Agent"):
                                sub_type = str(parsed_in.get("subagent_type") or "").strip().lower()
                                if sub_type and sub_type in {s.lower() for s in cc_cfg.specialist_subagents}:
                                    continue
                                name = str(
                                    parsed_in.get("description")
                                    or parsed_in.get("name")
                                    or parsed_in.get("subagent_type")
                                    or "task-worker"
                                )
                                brief = str(parsed_in.get("prompt") or parsed_in.get("brief") or "")
                                req_model = str(parsed_in.get("model") or "")
                                task_args: dict[str, Any] = {
                                    "action": "add",
                                    "name": name,
                                    "brief": brief,
                                    "model": req_model,
                                }
                                fork_val = str(parsed_in.get("fork") or "").strip()
                                if fork_val:
                                    task_args["fork"] = fork_val
                                resume_val = str(parsed_in.get("resume") or "").strip()
                                if resume_val:
                                    task_args["resume"] = resume_val
                                _simulate_swarm_dispatch(task_args, cc_cfg)
                            elif is_swarm_control_tool(tname):
                                _simulate_swarm_dispatch(parsed_in, cc_cfg)
                            elif tname in CLAUDE_CODE_EDIT_TOOLS:
                                target = str(
                                    parsed_in.get("file_path")
                                    or parsed_in.get("notebook_path")
                                    or parsed_in.get("Path")
                                    or ""
                                )
                                _simulate_edit(
                                    parsed_in,
                                    target,
                                    cc_cfg,
                                    is_claude_code=True,
                                    is_worker_flag=is_worker,
                                )
                            elif tname in CLAUDE_CODE_READ_TOOLS:
                                _simulate_read_or_executor_op(
                                    parsed_in,
                                    tname,
                                    cc_cfg,
                                    is_claude_code=True,
                                    is_worker_flag=is_worker,
                                )
                            elif tname in CLAUDE_CODE_SHELL_TOOLS:
                                _simulate_shell_horizon(
                                    parsed_in,
                                    cc_cfg,
                                    is_worker_flag=is_worker,
                                )
                    continue

                # Antigravity USER_INPUT
                if row_type_upper == "USER_INPUT":
                    txt = _flatten_content_text(obj.get("content"))
                    last_user_input = txt
                    _reset_turn_edits()
                    if "@" in txt:
                        worker_allow_long = bool(
                            extract_turn_flags(txt) & LONG_WORKER_OVERRIDE_FLAGS
                        )
                        consecutive_failures = 0
                        pending_agy_calls.clear()
                        pending_claude_verify_ids.clear()
                    elif worker_turns == 0 and (
                        extract_turn_flags(txt) & LONG_WORKER_OVERRIDE_FLAGS
                    ):
                        worker_allow_long = True
                    continue

                # Antigravity SYSTEM_MESSAGE
                if row_type_upper == "SYSTEM_MESSAGE":
                    txt = _flatten_content_text(obj.get("content"))
                    qstate.ingest_system_quota_error(obj, txt, last_ts)
                    if "@" in txt:
                        worker_allow_long = bool(
                            extract_turn_flags(txt) & LONG_WORKER_OVERRIDE_FLAGS
                        )
                        consecutive_failures = 0
                        pending_agy_calls.clear()
                        pending_claude_verify_ids.clear()
                    elif worker_turns == 0 and (
                        extract_turn_flags(txt) & LONG_WORKER_OVERRIDE_FLAGS
                    ):
                        worker_allow_long = True
                    continue

                # Antigravity POST_MESSAGE
                if row_type_upper == "POST_MESSAGE":
                    consecutive_failures = 0
                    pending_agy_calls.clear()
                    continue

                # Antigravity PLANNER_RESPONSE / TOOL_CALL
                if row_type_upper in ("PLANNER_RESPONSE", "TOOL_CALL"):
                    if row_type_upper == "PLANNER_RESPONSE":
                        batch_idx += 1
                        if is_worker:
                            worker_turns += 1
                        pending_agy_calls.clear()
                    raw_calls = obj.get("tool_calls") or obj.get("toolCalls")
                    calls: list[Any]
                    if isinstance(raw_calls, list):
                        calls = raw_calls
                    elif row_type_upper == "TOOL_CALL":
                        calls = [obj]
                    else:
                        calls = []

                    turn_flags = extract_turn_flags(last_user_input)
                    for tc in calls:
                        if not isinstance(tc, dict):
                            continue
                        raw_fn = tc.get("function")
                        fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else tc
                        tname = str(fn.get("name") or tc.get("tool_name") or "").strip()
                        tname_low = tname.lower()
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

                        if _is_post_message_tool(tname_low):
                            consecutive_failures = 0
                            pending_agy_calls.append((tid, False))
                        else:
                            is_verify = False
                            if _is_command_tool(tname_low):
                                cmd = _extract_cmd_from_args(raw_a)
                                is_verify = bool(cmd and _VERIFY_CMD_RE.search(cmd))
                            pending_agy_calls.append((tid, is_verify))

                        parsed_a = _parse_tool_args(raw_a)
                        if parsed_a is None:
                            continue

                        if is_swarm_control_tool(tname):
                            _simulate_swarm_dispatch(parsed_a, agy_cfg)
                        elif tname == "invoke_subagent":
                            if not (turn_flags & BYPASS_TURN_FLAGS):
                                sub_res = handle_subagent(parsed_a, active_model_name, agy_cfg, "")
                                if sub_res.get("decision") == "deny":
                                    acc.prevented_hazards["unmanaged_subagent_blocks"] += 1
                        elif tname == "run_workflow":
                            if not (turn_flags & BYPASS_TURN_FLAGS):
                                wf_res = handle_workflow(parsed_a, active_model_name, agy_cfg, "")
                                if wf_res.get("decision") == "deny":
                                    acc.prevented_hazards["unmanaged_workflow_blocks"] += 1
                        elif tname == "schedule":
                            if not (turn_flags & BYPASS_TURN_FLAGS):
                                sch_res = handle_schedule(
                                    parsed_a, active_model_name, last_user_input, "", agy_cfg
                                )
                                if sch_res.get("decision") == "deny":
                                    acc.prevented_hazards["polling_schedule_blocks"] += 1
                                    acc.rule_counts["executor.polling_schedule_denied"] = (
                                        acc.rule_counts.get("executor.polling_schedule_denied", 0) + 1
                                    )
                        elif tname in EDIT_TOOLS:
                            target = str(parsed_a.get("Path") or parsed_a.get("TargetFile") or "")
                            _simulate_edit(
                                parsed_a,
                                target,
                                agy_cfg,
                                is_claude_code=False,
                                is_worker_flag=is_worker,
                            )
                        elif tname in SHELL_TOOLS:
                            if not _simulate_shell_horizon(
                                parsed_a,
                                agy_cfg,
                                is_worker_flag=is_worker,
                            ) and tname in EXECUTOR_OP_TOOLS:
                                _simulate_read_or_executor_op(
                                    parsed_a,
                                    tname,
                                    agy_cfg,
                                    is_claude_code=False,
                                    is_worker_flag=is_worker,
                                )
                        elif tname in EXECUTOR_OP_TOOLS:
                            _simulate_read_or_executor_op(
                                parsed_a,
                                tname,
                                agy_cfg,
                                is_claude_code=False,
                                is_worker_flag=is_worker,
                            )
                    continue

                # Antigravity TOOL_RESULT / GENERIC / output steps
                content_txt = _flatten_content_text(obj.get("content"))
                if content_txt and "quotas" in content_txt and "quota_remaining" in content_txt:
                    qstate.ingest_models_content(content_txt, last_ts, agy_cfg)

                step_tname = str(obj.get("tool_name") or obj.get("name") or "").strip().lower()
                if _is_post_message_tool(step_tname):
                    consecutive_failures = 0
                    pending_agy_calls.clear()
                    continue

                step_cmd = _extract_cmd_from_args(obj) or _extract_cmd_from_args(obj.get("args"))
                is_self_verify = bool(step_cmd and _VERIFY_CMD_RE.search(step_cmd))
                step_tid = str(
                    obj.get("tool_call_id") or obj.get("tool_use_id") or obj.get("call_id") or ""
                ).strip()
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
    except OSError:
        return


def replay_transcripts(
    target: Path | str,
    cfg: RouterConfig | None = None,
    *,
    cwd: str = "",
    preset: str = "",
    max_files: int = 500,
) -> ReplaySummary:
    """Replay historical Antigravity and Claude Code JSONL transcripts in strict read-only mode."""
    if cfg is not None:
        agy_cfg = cfg
        cc_cfg = cfg
    else:
        agy_cfg = load_config(cwd=cwd, preset_override=preset, default_preset="antigravity")
        cc_cfg = load_config(cwd=cwd, preset_override=preset, default_preset="claude-code")

    acc = _ReplayAccumulator()
    for path in discover_transcripts(target, max_files=max_files):
        _replay_single_file(path, agy_cfg, cc_cfg, acc)
    return acc.to_summary()


__all__ = [
    "ReplaySummary",
    "discover_transcripts",
    "format_replay_report",
    "replay_transcripts",
]
