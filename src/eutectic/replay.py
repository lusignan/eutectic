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
    _SWARM_ASSIGNMENT_SEQ_RE,
    _VERIFY_CMD_RE,
    _VERIFY_FAIL_RE,
    _WORKER_HEADER_SCAN_BYTES,
    DOC_EXTENSIONS,
    EDIT_TOOLS,
    EXECUTOR_OP_TOOLS,
    READ_TOOLS,
    SHELL_TOOLS,
    _BoardCursorState,
    _canonicalize_path,
    _command_targets_locked_test_path,
    _evaluate_worker_horizon_limits,
    _expand_truncated_tool_output,
    _extract_cmd_from_args,
    _extract_coordinator_board_grant_sources,
    _extract_genuine_human_message_text,
    _extract_header_role_tags,
    _extract_message_header_tags,
    _extract_own_board_seq,
    _extract_row_context_tokens,
    _extract_system_message_override,
    _extract_worker_name_from_header,
    _flatten_content_text,
    _has_side_question_tag,
    _infer_worker_role_max_turns,
    _inspect_transcript_role,
    _is_architect_or_gemini_parent,
    _is_assistant_stop_boundary,
    _is_command_tool,
    _is_exempt_agent_config_path,
    _is_exempt_parent_shell_command,
    _is_exempt_parent_status_read,
    _is_locked_test_path,
    _is_mutating_shell_command,
    _is_non_worktree_gemini_state_path,
    _is_post_message_tool,
    _is_read_board_tool,
    _is_readonly_worker_header,
    _is_swarm_tool_error,
    _is_swarm_tool_name,
    _parse_nonneg_int_arg,
    _parse_positive_seq,
    _row_has_assistant_tool_calls,
    _transcript_conv_id,
    handle_schedule,
    handle_subagent,
    handle_workflow,
    is_gemini_parent,
    is_handoff_git_command,
    is_parent_executor,
    is_swarm_wait_tool,
)
from .quota import (
    _CLAUDE_OR_THIRD_PARTY_MODEL_TOKENS,
    _QUOTA_LOW_WARNING_RE,
    _SWARM_WORKER_CRASH_RE,
    QUOTA_ERROR_MARKERS,
    _extract_system_alert_text,
    parse_iso_utc,
    parse_pct_fraction,
    parse_reset_timestamp,
)
from .text import (
    BYPASS_TURN_FLAGS,
    EMPTY_WAIT_OVERRIDE_FLAGS,
    INLINE_EDIT_TURN_FLAGS,
    LONG_WORKER_OVERRIDE_FLAGS,
    PARENT_READ_OVERRIDE_FLAGS,
    SCHEDULE_OVERRIDE_FLAGS,
    TEST_EDIT_OVERRIDE_FLAGS,
    TEST_LOCK_TAGS,
    WORKER_EDIT_OVERRIDE_FLAGS,
    extract_turn_flags,
    strip_code_spans,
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
    "cache_hysteresis_vetoes",
    "pola_readonly_blocks",
    "test_lock_blocks",
    "task_poll_blocks",
    "edit_mismatch_blocks",
    "swarm_wait_deadlock_blocks",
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
    max_slot_share: float = 0.0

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
            "max_slot_share": self.max_slot_share,
        }


def format_replay_report(summary: ReplaySummary) -> str:
    """Format a ReplaySummary as a cleanly aligned ASCII report."""
    pct = summary.frontier_offload_fraction * 100.0
    max_share_pct = summary.max_slot_share * 100.0
    lines: list[str] = [
        "Eutectic Historical Replay Report",
        "=================================",
        f"{'Files scanned':<34}: {summary.files_scanned}",
        f"{'Total steps':<34}: {summary.total_steps}",
        f"{'Swarm / Task dispatches':<34}: {summary.swarm_dispatches}",
        f"{'Model switches':<34}: {summary.model_switches}",
        f"{'Rewritten dispatches':<34}: {summary.rewritten_dispatches}",
        f"{'Frontier offload fraction':<34}: {pct:.1f}%",
        f"{'Max role-slot share':<34}: {max_share_pct:.1f}%",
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
    gemini_window_seconds: float | None = None
    error_ts: float | None = None
    step_ts: float = 0.0

    def _update_gemini_window_seconds(
        self,
        new_reset_ts: float | None,
        step_ts: float,
        conf: RouterConfig,
    ) -> None:
        """Infer active Gemini quota window length while preserving an observed weekly window for the same reset."""
        prev_reset_ts = self.gemini_reset_ts
        prev_window = self.gemini_window_seconds
        self.gemini_reset_ts = new_reset_ts
        if new_reset_ts is None:
            self.gemini_window_seconds = None
            return
        if step_ts <= 0.0:
            if prev_reset_ts is None or abs(new_reset_ts - prev_reset_ts) > 60.0:
                self.gemini_window_seconds = None
            return
        th = conf.thresholds
        span = new_reset_ts - step_ts
        inferred = (
            th.quota_weekly_window_seconds
            if span > th.quota_rolling_window_seconds * 1.2
            else th.quota_rolling_window_seconds
        )
        if (
            prev_reset_ts is not None
            and abs(new_reset_ts - prev_reset_ts) <= 60.0
            and prev_window is not None
            and prev_window > inferred
        ):
            self.gemini_window_seconds = prev_window
        else:
            self.gemini_window_seconds = inferred

    def effective_gemini_window_seconds(self, now: float) -> float | None:
        """Return observed Gemini quota window length while active, or None once reset has passed."""
        if self.gemini_reset_ts is not None and self.gemini_reset_ts > 0.0 and now >= self.gemini_reset_ts:
            return None
        return self.gemini_window_seconds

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
            self._update_gemini_window_seconds(
                max(gemini_resets) if gemini_resets else None,
                step_ts,
                conf,
            )
            self.step_ts = step_ts

            new_claude_rem = max(claude_vals) if claude_vals else max(gpt_vals)
            superseded_err = (
                self.error_ts is not None
                and step_ts > self.error_ts
                and new_claude_rem > th.claude_exhausted_threshold
            )
            active_err_lock = (
                not superseded_err
                and self.error_ts is not None
                and self.claude_rem <= th.claude_exhausted_threshold
                and self.claude_reset_ts is not None
                and self.claude_reset_ts > 0.0
                and step_ts < self.claude_reset_ts
            )
            if not active_err_lock:
                self.claude_rem = new_claude_rem
                if superseded_err:
                    self.claude_reset_ts = None
                else:
                    self.claude_reset_ts = (
                        max(claude_resets)
                        if claude_resets
                        else (max(gpt_resets) if (not claude_vals and gpt_resets) else None)
                    )
                if gpt_vals:
                    self.gpt_rem = max(gpt_vals)
                    self.gpt_reset_ts = (
                        None
                        if (superseded_err and self.gpt_rem > th.claude_exhausted_threshold)
                        else (max(gpt_resets) if gpt_resets else None)
                    )
                elif superseded_err or (
                    self.gpt_rem <= th.claude_exhausted_threshold
                    and (self.gpt_reset_ts is None or step_ts >= self.gpt_reset_ts)
                ):
                    self.gpt_rem = 1.0
                    self.gpt_reset_ts = None
            return

    def ingest_system_quota_error(
        self,
        obj: dict[str, Any],
        content: str,
        step_ts: float,
        *,
        roster_state: dict[str, dict[str, Any]] | None = None,
        conv_key: str = "",
        conf: RouterConfig | None = None,
    ) -> None:
        """Update in-memory quota state from SYSTEM_MESSAGE [quota] warnings or third-party 429 alerts."""
        if obj.get("source") not in ("SYSTEM", "", None):
            return
        alert_text = _extract_system_alert_text(content)
        if not alert_text:
            return
        content_low = alert_text.lower()

        if "[quota]" in content_low:
            for m_q in _QUOTA_LOW_WARNING_RE.finditer(alert_text):
                rem = parse_pct_fraction(m_q.group(2))
                if rem is None:
                    continue
                rst = parse_iso_utc(m_q.group(3)) if m_q.group(3) else None
                low_m = m_q.group(1).lower()
                if any(tok in low_m for tok in ("claude", "sonnet", "opus", "haiku")):
                    self.claude_rem = rem
                    if rst is not None:
                        self.claude_reset_ts = rst
                    self.step_ts = max(self.step_ts, step_ts)
                elif "gpt" in low_m:
                    self.gpt_rem = rem
                    if rst is not None:
                        self.gpt_reset_ts = rst
                    self.step_ts = max(self.step_ts, step_ts)
                elif "gemini" in low_m and "flash" not in low_m:
                    self.gemini_rem = rem
                    if rst is not None:
                        self._update_gemini_window_seconds(
                            rst,
                            step_ts,
                            conf or RouterConfig.default(),
                        )
                    elif self.gemini_reset_ts is not None and step_ts >= self.gemini_reset_ts:
                        self.gemini_reset_ts = None
                        self.gemini_window_seconds = None
                    self.step_ts = max(self.step_ts, step_ts)

        has_err_marker = any(m in content_low for m in QUOTA_ERROR_MARKERS)
        is_third_party_err = has_err_marker and "third-party quota reached" in content_low
        if not is_third_party_err and has_err_marker:
            for m_crash in _SWARM_WORKER_CRASH_RE.finditer(alert_text):
                if any(tok in content_low for tok in _CLAUDE_OR_THIRD_PARTY_MODEL_TOKENS):
                    is_third_party_err = True
                    break
                if roster_state:
                    w_low = m_crash.group(1).strip().lower()
                    entry = roster_state.get(f"{conv_key}:{w_low}") or roster_state.get(w_low)
                    if isinstance(entry, dict):
                        eff = str(entry.get("effective_model") or "").strip().lower()
                        if any(tok in eff for tok in _CLAUDE_OR_THIRD_PARTY_MODEL_TOKENS):
                            is_third_party_err = True
                            break

        if is_third_party_err:
            err_rst = parse_reset_timestamp(alert_text, step_ts)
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
    fbx = m.failover_builder_xhigh.lower()
    fbh = m.failover_builder_high.lower()
    fgh = m.failover_grunt_high.lower()
    fgl = m.failover_grunt_low.lower()
    forensic = m.forensic.lower()

    rid = exp.rule_id
    tags = set(exp.worker_tags)

    if rid in ("cross_audit.forensic", "opus.gated") and eff_low == forensic:
        return "forensic"
    if rid == "cross_audit.sonnet_fallback" and eff_low == gh:
        return "grunt_high"
    if rid == "builder.claude_failover_xhigh" and eff_low == fbx:
        return "builder_xhigh"
    if rid == "builder.claude_failover_high" and eff_low == fbh:
        return "builder_high"
    if rid == "carbon.prose_audit_cap_redirect" and eff_low == forensic and forensic != arch:
        return "forensic"
    if rid == "scout.tag_quarantined_low" and eff_low == fgl:
        return "failover_grunt_low"
    if rid in ("grunt.explicit_tag", "grunt.heuristic", "grunt.code_exclusivity_light_offload"):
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
        "cross_audit.architect",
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
    """Detect whether a transcript starts directly as a spawned worker (excluding forked/root transcripts)."""
    del head_bytes
    if "/subagents/" in _canonicalize_path(str(path)).lower():
        return True
    return _inspect_transcript_role(path) == "worker"


def _exempt_trajectory_models(conf: RouterConfig) -> set[str]:
    return {
        conf.models.builder_xhigh.lower(),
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
        elif exp.rule_id == "swarm.cache_hysteresis_veto":
            self.prevented_hazards["cache_hysteresis_vetoes"] += 1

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
        max_slot_share = (
            (max(self.role_slot_counts.values()) / total_allowed_slots)
            if total_allowed_slots > 0
            else 0.0
        )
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
            max_slot_share=max_slot_share,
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
    worker_conv_id = _transcript_conv_id(conv_key)
    prose_state: dict[str, dict[str, Any]] = {}
    roster_state: dict[str, dict[str, Any]] = {}
    qstate = _ReplayQuotaState()

    last_user_input = ""
    human_turn_messages: list[str] = []
    genuine_human_turn_input = ""
    saw_turn_stop_since_human = False
    last_stop_msg_id = ""
    active_model_name = ""
    last_ts = file_mtime
    transcript_bytes_so_far = 0
    worker_fork_byte_offset = 0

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
    worker_turn1_context_tokens = 0
    worker_latest_context_tokens = 0
    worker_allow_long = False
    worker_allow_long_grant_turns = 0
    worker_allow_long_grant_bytes = 0
    worker_allow_long_grant_ctx_delta = 0
    worker_allow_long_grants: list[tuple[int, int, int]] = []
    worker_grant_sources: set[str] = set()
    worker_seen_coord_seqs: set[int] = set()
    is_side_question_turn = False
    pending_system_side_question = False

    def _record_human_turn_message(txt: str, *, is_genuine: bool) -> None:
        nonlocal last_user_input, genuine_human_turn_input
        nonlocal saw_turn_stop_since_human, last_stop_msg_id
        if is_genuine:
            if saw_turn_stop_since_human:
                human_turn_messages.clear()
                saw_turn_stop_since_human = False
                last_stop_msg_id = ""
            if txt:
                human_turn_messages.append(txt)
            joined = "\n".join(human_turn_messages) if human_turn_messages else txt
            last_user_input = joined
            genuine_human_turn_input = joined
        else:
            last_user_input = txt

    def _observe_assistant_row_for_turn_window(
        row_obj: dict[str, Any], row_msg: dict[str, Any]
    ) -> None:
        nonlocal saw_turn_stop_since_human, last_stop_msg_id
        row_mid = str(row_msg.get("id") or row_obj.get("requestId") or "").strip()
        if _row_has_assistant_tool_calls(row_obj):
            if row_mid and row_mid == last_stop_msg_id:
                saw_turn_stop_since_human = False
                last_stop_msg_id = ""
        elif _is_assistant_stop_boundary(row_obj):
            saw_turn_stop_since_human = True
            last_stop_msg_id = row_mid

    def _reset_worker_allow_long() -> None:
        nonlocal worker_allow_long, worker_allow_long_grant_turns
        nonlocal worker_allow_long_grant_bytes, worker_allow_long_grant_ctx_delta
        worker_allow_long = False
        worker_allow_long_grant_turns = 0
        worker_allow_long_grant_bytes = 0
        worker_allow_long_grant_ctx_delta = 0
        worker_allow_long_grants.clear()
        worker_grant_sources.clear()
        worker_seen_coord_seqs.clear()

    def _record_replay_assignment_seqs(raw_txt: str) -> None:
        if not raw_txt:
            return
        for m_asg in _SWARM_ASSIGNMENT_SEQ_RE.finditer(strip_code_spans(raw_txt)):
            aseq = _parse_positive_seq(m_asg.group(1))
            if aseq is not None:
                worker_seen_coord_seqs.add(aseq)
                worker_grant_sources.add(f"board_seq:{aseq}")

    def _grant_worker_allow_long(source_key: str) -> None:
        nonlocal worker_allow_long, worker_allow_long_grant_turns
        nonlocal worker_allow_long_grant_bytes, worker_allow_long_grant_ctx_delta
        if source_key in worker_grant_sources:
            return
        worker_grant_sources.add(source_key)
        worker_allow_long = True
        cur_bytes = max(0, transcript_bytes_so_far - worker_fork_byte_offset)
        cur_delta = (
            max(0, worker_latest_context_tokens - worker_turn1_context_tokens)
            if (worker_latest_context_tokens > 0 and worker_turn1_context_tokens > 0)
            else 0
        )
        worker_allow_long_grant_turns = worker_turns
        worker_allow_long_grant_bytes = cur_bytes
        worker_allow_long_grant_ctx_delta = cur_delta
        worker_allow_long_grants.append((worker_turns, cur_bytes, cur_delta))

    def _seed_worker_allow_long_from_header() -> None:
        if header_flags & LONG_WORKER_OVERRIDE_FLAGS:
            _grant_worker_allow_long("initial_header")
            _record_replay_assignment_seqs(head_text)

    def _replay_msg_grant_source(
        row_obj: dict[str, Any], row_num: int, raw_txt: str, *, is_initial: bool
    ) -> str:
        if is_initial:
            _record_replay_assignment_seqs(raw_txt)
            return "initial_header"
        m_asg = _SWARM_ASSIGNMENT_SEQ_RE.search(strip_code_spans(raw_txt))
        if m_asg is not None:
            aseq = _parse_positive_seq(m_asg.group(1))
            if aseq is not None:
                worker_seen_coord_seqs.add(aseq)
                return f"board_seq:{aseq}"
        step_val = row_obj.get("step_index")
        if isinstance(step_val, int) and not isinstance(step_val, bool):
            return f"step:{step_val}"
        return f"row:{row_num}"

    def _effective_replay_allow_long(
        role_max_turns: int, conf: RouterConfig
    ) -> tuple[int | None, int | None, int | None]:
        if not worker_allow_long or not worker_allow_long_grants:
            return None, None, None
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
        eff_t = role_max_turns
        eff_b = th.max_worker_transcript_bytes
        eff_d = soft_ctx_delta
        for gt, gb, gd in worker_allow_long_grants:
            if role_max_turns > 0 and inc_turns > 0:
                eff_t = max(eff_t, gt) + inc_turns
                if hard_turns > 0:
                    eff_t = min(hard_turns, eff_t)
            if th.max_worker_transcript_bytes > 0 and inc_bytes > 0:
                eff_b = max(eff_b, gb) + inc_bytes
                if hard_bytes > 0:
                    eff_b = min(hard_bytes, eff_b)
            if soft_ctx_delta > 0 and inc_ctx > 0:
                eff_d = max(eff_d, gd) + inc_ctx
                if hard_ctx_delta > 0:
                    eff_d = min(hard_ctx_delta, eff_d)
        return eff_t, eff_b, eff_d
    consecutive_failures = 0
    pending_claude_verify_ids: set[str] = set()
    pending_agy_calls: deque[tuple[str, bool]] = deque()
    board_cursor = _BoardCursorState()
    pending_board_calls: deque[tuple[str, str, dict[str, Any]]] = deque()
    cc_board_tool_calls: dict[str, tuple[str, dict[str, Any]]] = {}

    def _apply_replay_board_result(
        tname: str,
        call_args: dict[str, Any],
        res_status: str,
        res_is_err: bool,
        res_text: str,
    ) -> None:
        if _is_swarm_tool_error(res_status, res_is_err, res_text):
            return
        if _is_read_board_tool(tname):
            board_cursor.apply_read_board_result(call_args, res_text)
            if is_worker:
                for src_key in _extract_coordinator_board_grant_sources(
                    res_text,
                    LONG_WORKER_OVERRIDE_FLAGS,
                    worker_seen_coord_seqs,
                    worker_name=_extract_worker_name_from_header(head_text),
                    fallback_prefix=f"replay_board:{acc.total_steps}",
                ):
                    _grant_worker_allow_long(src_key)
        elif _is_post_message_tool(tname):
            board_cursor.apply_own_post_seq(
                _extract_own_board_seq(tname, res_text),
                fallback_increment=True,
            )
        elif _is_swarm_tool_name(tname) and str(call_args.get("action") or "").strip().lower() == "add":
            board_cursor.apply_own_post_seq(
                _extract_own_board_seq(tname, res_text),
                fallback_increment=False,
            )
    head_text = ""
    header_flags: set[str] = set()
    readonly_worker_role = ""
    last_poll_task_id = ""
    consecutive_task_polls = 0

    def _reset_task_polls() -> None:
        nonlocal last_poll_task_id, consecutive_task_polls
        last_poll_task_id = ""
        consecutive_task_polls = 0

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

    task_poll_window_history: dict[str, list[int]] = {}
    replay_turn_counter = 0

    def _simulate_manage_task(op_args: dict[str, Any], conf: RouterConfig) -> None:
        nonlocal last_poll_task_id, consecutive_task_polls, replay_turn_counter
        replay_turn_counter += 1
        action = str(op_args.get("Action") or op_args.get("action") or "").strip().lower()
        task_id = str(op_args.get("TaskId") or op_args.get("task_id") or "").strip()
        if action != "status" or not task_id:
            _reset_task_polls()
            if task_id and action in ("send_input", "kill"):
                task_poll_window_history.pop(task_id, None)
            return
        max_polls = conf.thresholds.max_consecutive_task_polls
        max_win = conf.thresholds.max_window_task_polls
        win_turns = conf.thresholds.task_poll_window_turns
        turn_flags = extract_turn_flags(last_user_input)
        hist = [
            t
            for t in task_poll_window_history.get(task_id, [])
            if win_turns <= 0 or (replay_turn_counter - t) <= win_turns
        ]
        if (max_polls <= 0 and max_win <= 0) or (turn_flags & (BYPASS_TURN_FLAGS | SCHEDULE_OVERRIDE_FLAGS)):
            if task_id == last_poll_task_id:
                consecutive_task_polls += 1
            else:
                last_poll_task_id = task_id
                consecutive_task_polls = 1
            hist.append(replay_turn_counter)
            task_poll_window_history[task_id] = hist
            return
        consec_hit = max_polls > 0 and task_id == last_poll_task_id and consecutive_task_polls >= max_polls
        win_hit = max_win > 0 and win_turns > 0 and len(hist) >= max_win
        if consec_hit or win_hit:
            acc.prevented_hazards["task_poll_blocks"] += 1
            acc.rule_counts["executor.task_status_poll_denied"] = (
                acc.rule_counts.get("executor.task_status_poll_denied", 0) + 1
            )
        if task_id == last_poll_task_id:
            consecutive_task_polls += 1
        else:
            last_poll_task_id = task_id
            consecutive_task_polls = 1
        hist.append(replay_turn_counter)
        task_poll_window_history[task_id] = hist

    def _simulate_shell_horizon(
        op_args: dict[str, Any],
        conf: RouterConfig,
        *,
        is_worker_flag: bool,
    ) -> bool:
        if not is_worker_flag:
            return False
        turn_flags = extract_turn_flags(last_user_input)
        if turn_flags & BYPASS_TURN_FLAGS:
            return False
        cmd = _extract_cmd_from_args(op_args)
        role_max_turns = _infer_worker_role_max_turns(head_text, conf)
        worker_bytes = max(0, transcript_bytes_so_far - worker_fork_byte_offset)
        eff_t, eff_b, eff_d = _effective_replay_allow_long(role_max_turns, conf)
        horizon_hit = (
            _evaluate_worker_horizon_limits(
                turn_count=worker_turns,
                role_max_turns=role_max_turns,
                transcript_bytes=worker_bytes,
                latest_context_tokens=worker_latest_context_tokens,
                turn1_context_tokens=worker_turn1_context_tokens,
                allow_long_active=worker_allow_long,
                allow_long_grant_turns=worker_allow_long_grant_turns,
                allow_long_grant_bytes=worker_allow_long_grant_bytes,
                allow_long_grant_context_delta_tokens=worker_allow_long_grant_ctx_delta,
                allow_long_effective_turns=eff_t,
                allow_long_effective_bytes=eff_b,
                allow_long_effective_context_delta_tokens=eff_d,
                cfg=conf,
            )
            if (not is_handoff_git_command(cmd) and role_max_turns > 0)
            else None
        )
        if horizon_hit is not None:
            rule_id, _ = horizon_hit
            acc.prevented_hazards["worker_horizon_cap_blocks"] += 1
            acc.rule_counts[rule_id] = acc.rule_counts.get(rule_id, 0) + 1
            return True
        if (
            readonly_worker_role
            and not ((turn_flags | header_flags) & WORKER_EDIT_OVERRIDE_FLAGS)
            and _is_mutating_shell_command(cmd)
        ):
            acc.prevented_hazards["pola_readonly_blocks"] += 1
            acc.rule_counts["worker.readonly_pola_denied"] = (
                acc.rule_counts.get("worker.readonly_pola_denied", 0) + 1
            )
            return True
        if (
            ((turn_flags | header_flags) & TEST_LOCK_TAGS)
            and not ((turn_flags | header_flags) & TEST_EDIT_OVERRIDE_FLAGS)
            and _is_mutating_shell_command(cmd)
            and _command_targets_locked_test_path(cmd)
        ):
            acc.prevented_hazards["test_lock_blocks"] += 1
            acc.rule_counts["worker.test_lock_denied"] = (
                acc.rule_counts.get("worker.test_lock_denied", 0) + 1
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
        if turn_flags & BYPASS_TURN_FLAGS:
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
        normalized_target = _canonicalize_path(target_path)

        if is_worker_flag:
            if tname in (READ_TOOLS | CLAUDE_CODE_READ_TOOLS):
                if _is_non_worktree_gemini_state_path(normalized_target):
                    return
                role_max_turns = _infer_worker_role_max_turns(head_text, conf)
                worker_bytes = max(0, transcript_bytes_so_far - worker_fork_byte_offset)
                eff_t, eff_b, eff_d = _effective_replay_allow_long(role_max_turns, conf)
                horizon_hit = (
                    _evaluate_worker_horizon_limits(
                        turn_count=worker_turns,
                        role_max_turns=role_max_turns,
                        transcript_bytes=worker_bytes,
                        latest_context_tokens=worker_latest_context_tokens,
                        turn1_context_tokens=worker_turn1_context_tokens,
                        allow_long_active=worker_allow_long,
                        allow_long_grant_turns=worker_allow_long_grant_turns,
                        allow_long_grant_bytes=worker_allow_long_grant_bytes,
                        allow_long_grant_context_delta_tokens=worker_allow_long_grant_ctx_delta,
                        allow_long_effective_turns=eff_t,
                        allow_long_effective_bytes=eff_b,
                        allow_long_effective_context_delta_tokens=eff_d,
                        cfg=conf,
                    )
                    if role_max_turns > 0
                    else None
                )
                if horizon_hit is not None:
                    rule_id, _ = horizon_hit
                    acc.prevented_hazards["worker_horizon_cap_blocks"] += 1
                    acc.rule_counts[rule_id] = acc.rule_counts.get(rule_id, 0) + 1
            return

        if (
            (turn_flags & PARENT_READ_OVERRIDE_FLAGS)
            or is_side_question_turn
            or _has_side_question_tag(last_user_input)
        ):
            return

        th = conf.thresholds
        if th.scout_offload_transcript_bytes <= 0 or transcript_bytes_so_far < th.scout_offload_transcript_bytes:
            return

        if (
            _is_non_worktree_gemini_state_path(normalized_target)
            or _is_exempt_agent_config_path(normalized_target)
            or "/.claude/" in normalized_target
            or "/.agents/" in normalized_target
            or normalized_target.startswith((".claude/", ".agents/"))
        ):
            return

        batch_id = f"b{batch_idx}"
        if is_claude_code:
            if not _is_claude_code_architect_parent(active_model_name, conf):
                return
            if _is_exempt_parent_status_read(op_args, normalized_target, th.max_status_read_lines):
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
            if tname in READ_TOOLS and _is_exempt_parent_status_read(
                op_args, normalized_target, th.max_status_read_lines
            ):
                return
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

        if not is_exec and (tname in READ_TOOLS or tname in SHELL_TOOLS) and _is_architect_or_gemini_parent(
            active_model_name, conf
        ):
            if tname in READ_TOOLS and _is_exempt_parent_status_read(
                op_args, normalized_target, th.max_status_read_lines
            ):
                return
            if tname in SHELL_TOOLS and _is_exempt_parent_shell_command(_extract_cmd_from_args(op_args)):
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
        if turn_flags & BYPASS_TURN_FLAGS:
            return
        if edit_args.get("ArtifactMetadata") is not None or bool(edit_args.get("IsArtifact")):
            return
        normalized_target = _canonicalize_path(target_path)
        if _is_non_worktree_gemini_state_path(normalized_target):
            return

        if is_worker_flag:
            role_max_turns = _infer_worker_role_max_turns(head_text, conf)
            worker_bytes = max(0, transcript_bytes_so_far - worker_fork_byte_offset)
            eff_t, eff_b, eff_d = _effective_replay_allow_long(role_max_turns, conf)
            horizon_hit = (
                _evaluate_worker_horizon_limits(
                    turn_count=worker_turns,
                    role_max_turns=role_max_turns,
                    transcript_bytes=worker_bytes,
                    latest_context_tokens=worker_latest_context_tokens,
                    turn1_context_tokens=worker_turn1_context_tokens,
                    allow_long_active=worker_allow_long,
                    allow_long_grant_turns=worker_allow_long_grant_turns,
                    allow_long_grant_bytes=worker_allow_long_grant_bytes,
                    allow_long_grant_context_delta_tokens=worker_allow_long_grant_ctx_delta,
                    allow_long_effective_turns=eff_t,
                    allow_long_effective_bytes=eff_b,
                    allow_long_effective_context_delta_tokens=eff_d,
                    cfg=conf,
                )
                if role_max_turns > 0
                else None
            )
            if horizon_hit is not None:
                rule_id, _ = horizon_hit
                acc.prevented_hazards["worker_horizon_cap_blocks"] += 1
                acc.rule_counts[rule_id] = acc.rule_counts.get(rule_id, 0) + 1
                return
            if readonly_worker_role and not ((turn_flags | header_flags) & WORKER_EDIT_OVERRIDE_FLAGS):
                acc.prevented_hazards["pola_readonly_blocks"] += 1
                acc.rule_counts["worker.readonly_pola_denied"] = (
                    acc.rule_counts.get("worker.readonly_pola_denied", 0) + 1
                )
                return
            if (
                ((turn_flags | header_flags) & TEST_LOCK_TAGS)
                and not ((turn_flags | header_flags) & TEST_EDIT_OVERRIDE_FLAGS)
                and _is_locked_test_path(normalized_target)
            ):
                acc.prevented_hazards["test_lock_blocks"] += 1
                acc.rule_counts["worker.test_lock_denied"] = (
                    acc.rule_counts.get("worker.test_lock_denied", 0) + 1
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

        if (
            (turn_flags & TEST_LOCK_TAGS)
            and not (turn_flags & TEST_EDIT_OVERRIDE_FLAGS)
            and _is_locked_test_path(normalized_target)
        ):
            acc.prevented_hazards["test_lock_blocks"] += 1
            acc.rule_counts["worker.test_lock_denied"] = (
                acc.rule_counts.get("worker.test_lock_denied", 0) + 1
            )
            return

        if turn_flags & INLINE_EDIT_TURN_FLAGS:
            return

        if _is_exempt_agent_config_path(normalized_target):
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
        gem_win_ov = qstate.effective_gemini_window_seconds(last_ts)

        entry = prose_state.get(conv_key)
        current_rounds = int(entry.get("count", 0)) if isinstance(entry, dict) else 0
        current_spec_rounds = int(entry.get("spec_count", 0)) if isinstance(entry, dict) else 0
        roster_entry = (
            roster_state.get(f"{conv_key}:{w_lower}")
            if (action == "model" and w_lower)
            else None
        )

        hyst_bytes = conf.thresholds.cache_hysteresis_transcript_bytes
        tr_path_for_route = (
            str(path) if (hyst_bytes > 0 and transcript_bytes_so_far >= hyst_bytes) else ""
        )
        exp = _evaluate_swarm_route(
            args=swarm_args,
            last_input=last_user_input,
            transcript_path=tr_path_for_route,
            cfg=conf,
            claude_quota_override=claude_ov,
            gemini_quota_override=gem_ov,
            consecutive_prose_rounds=current_rounds,
            consecutive_spec_rounds=current_spec_rounds,
            gemini_reset_ts_override=gem_rst_ov,
            now=last_ts,
            roster_entry=roster_entry,
            gpt_quota_override=gpt_ov,
            gemini_window_seconds_override=gem_win_ov,
            cooldown_pools_override=frozenset(),
            human_turn_input=genuine_human_turn_input,
            ai_credits_active=False,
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
            head_bytes = fh.read(_WORKER_HEADER_SCAN_BYTES)
            head_text = head_bytes.decode("utf-8", errors="ignore")
            is_worker = _detect_head_is_worker(head_bytes, path)
            header_flags, _ = _extract_header_role_tags(head_text)
            readonly_worker_role = _is_readonly_worker_header(head_text)
            if is_worker:
                _seed_worker_allow_long_from_header()
            fh.seek(0)
            acc.files_scanned += 1

            for raw_line in fh:
                line_start_bytes = transcript_bytes_so_far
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
                if not is_worker and bool(obj.get("isSidechain")):
                    is_worker = True
                    worker_fork_byte_offset = line_start_bytes
                    worker_turns = 0
                    worker_turn1_context_tokens = 0
                    worker_latest_context_tokens = 0
                    _reset_worker_allow_long()
                    board_cursor = _BoardCursorState()
                    pending_board_calls.clear()
                    cc_board_tool_calls.clear()
                    head_text = line[:_WORKER_HEADER_SCAN_BYTES]
                    header_flags, _ = _extract_header_role_tags(head_text)
                    readonly_worker_role = _is_readonly_worker_header(head_text)
                    _seed_worker_allow_long_from_header()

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

                # Claude Code / Gemini CLI user rows (distinguishing real prompts from tool_result rows)
                if role == "user" or row_type.lower() == "user":
                    content = msg.get("content")
                    if not is_worker and "<swarm_worker>" in _flatten_content_text(content).lower():
                        is_worker = True
                        worker_fork_byte_offset = line_start_bytes
                        worker_turns = 0
                        worker_turn1_context_tokens = 0
                        worker_latest_context_tokens = 0
                        _reset_worker_allow_long()
                        board_cursor = _BoardCursorState()
                        pending_board_calls.clear()
                        cc_board_tool_calls.clear()
                        head_text = line[:_WORKER_HEADER_SCAN_BYTES]
                        header_flags, _ = _extract_header_role_tags(head_text)
                        readonly_worker_role = _is_readonly_worker_header(head_text)
                        _seed_worker_allow_long_from_header()
                    if isinstance(content, str):
                        _record_human_turn_message(
                            content,
                            is_genuine=_extract_genuine_human_message_text(obj) is not None,
                        )
                        is_side_question_turn = (
                            _has_side_question_tag(content) or pending_system_side_question
                        )
                        pending_system_side_question = False
                        _reset_turn_edits()
                        _reset_task_polls()
                        board_cursor.ingest_notice_text(content, is_worker_assignment=is_worker)
                        if is_worker and (
                            _extract_message_header_tags(content) & LONG_WORKER_OVERRIDE_FLAGS
                        ):
                            _grant_worker_allow_long(
                                _replay_msg_grant_source(
                                    obj, acc.total_steps, content, is_initial=(worker_turns == 0)
                                )
                            )
                        if "@" in content:
                            consecutive_failures = 0
                            pending_claude_verify_ids.clear()
                            pending_agy_calls.clear()
                    elif isinstance(content, list):
                        has_tool_result = any(
                            isinstance(blk, dict)
                            and (
                                str(blk.get("type") or "").strip().lower()
                                in ("tool_result", "function_response", "functionresponse")
                                or "functionResponse" in blk
                                or "function_response" in blk
                            )
                            for blk in content
                        )
                        prompt_parts: list[str] = []
                        for blk in content:
                            if not isinstance(blk, dict):
                                continue
                            btype = str(blk.get("type") or "").strip().lower()
                            if btype == "tool_result":
                                tid = str(blk.get("tool_use_id") or "").strip()
                                if tid and tid in cc_board_tool_calls:
                                    bt_name, bt_args = cc_board_tool_calls.pop(tid)
                                    res_is_err = bool(blk.get("is_error"))
                                    res_txt = _expand_truncated_tool_output(
                                        _flatten_content_text(blk.get("content"))
                                    )
                                    _apply_replay_board_result(
                                        bt_name,
                                        bt_args,
                                        "ERROR" if res_is_err else "DONE",
                                        res_is_err,
                                        res_txt,
                                    )
                                if tid and tid in pending_claude_verify_ids:
                                    pending_claude_verify_ids.discard(tid)
                                    out_txt = _flatten_content_text(blk.get("content"))
                                    if bool(blk.get("is_error")) or bool(_VERIFY_FAIL_RE.search(out_txt)):
                                        consecutive_failures += 1
                                    else:
                                        consecutive_failures = 0
                            elif (
                                btype in ("", "text")
                                and not has_tool_result
                                and isinstance(blk.get("text"), str)
                            ):
                                txt = str(blk.get("text") or "")
                                prompt_parts.append(txt)
                                if "@" in txt:
                                    consecutive_failures = 0
                                    pending_claude_verify_ids.clear()
                                    pending_agy_calls.clear()
                        if not has_tool_result and prompt_parts:
                            joined_prompt = "\n".join(prompt_parts)
                            _record_human_turn_message(
                                joined_prompt,
                                is_genuine=_extract_genuine_human_message_text(obj) is not None,
                            )
                            is_side_question_turn = (
                                _has_side_question_tag(joined_prompt)
                                or pending_system_side_question
                            )
                            pending_system_side_question = False
                            _reset_turn_edits()
                            _reset_task_polls()
                            board_cursor.ingest_notice_text(
                                joined_prompt, is_worker_assignment=is_worker
                            )
                            if is_worker and (
                                _extract_message_header_tags(joined_prompt) & LONG_WORKER_OVERRIDE_FLAGS
                            ):
                                _grant_worker_allow_long(
                                    _replay_msg_grant_source(
                                        obj, acc.total_steps, joined_prompt, is_initial=(worker_turns == 0)
                                    )
                                )
                    else:
                        gem_user_txt = _extract_genuine_human_message_text(obj)
                        if gem_user_txt is not None:
                            _record_human_turn_message(gem_user_txt, is_genuine=True)
                            is_side_question_turn = (
                                _has_side_question_tag(gem_user_txt)
                                or pending_system_side_question
                            )
                            pending_system_side_question = False
                            _reset_turn_edits()
                            _reset_task_polls()
                    continue

                # Claude Code assistant rows
                if role == "assistant" or row_type == "assistant":
                    batch_idx += 1
                    pending_system_side_question = False
                    if is_worker:
                        worker_turns += 1
                        row_ctx = _extract_row_context_tokens(obj, msg)
                        if row_ctx > 0:
                            if worker_turn1_context_tokens == 0:
                                worker_turn1_context_tokens = row_ctx
                            worker_latest_context_tokens = row_ctx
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
                            cc_tid = str(blk.get("id") or "").strip()
                            if cc_tid and (
                                _is_read_board_tool(tname)
                                or _is_post_message_tool(tname)
                                or _is_swarm_tool_name(tname)
                            ):
                                cc_board_tool_calls[cc_tid] = (tname, parsed_in)
                            cc_turn_flags = extract_turn_flags(last_user_input)
                            if is_swarm_wait_tool(tname):
                                if not (cc_turn_flags & (BYPASS_TURN_FLAGS | EMPTY_WAIT_OVERRIDE_FLAGS)):
                                    req_since_cc = _parse_nonneg_int_arg(parsed_in.get("since"))
                                    if board_cursor.is_wait_unread(req_since_cc):
                                        acc.prevented_hazards["swarm_wait_deadlock_blocks"] += 1
                                        acc.rule_counts["swarm.wait_unread_board_denied"] = (
                                            acc.rule_counts.get("swarm.wait_unread_board_denied", 0) + 1
                                        )
                            elif tname == "schedule" or tname_low.endswith(
                                ("__schedule", "/schedule", ".schedule")
                            ):
                                if not (cc_turn_flags & BYPASS_TURN_FLAGS):
                                    sch_cc = handle_schedule(
                                        parsed_in, active_model_name, last_user_input, "", cc_cfg
                                    )
                                    if sch_cc.get("decision") == "deny":
                                        acc.prevented_hazards["polling_schedule_blocks"] += 1
                                        acc.rule_counts["executor.polling_schedule_denied"] = (
                                            acc.rule_counts.get("executor.polling_schedule_denied", 0) + 1
                                        )
                            elif tname in ("Task", "Agent"):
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
                    _observe_assistant_row_for_turn_window(obj, msg)
                    continue

                # Gemini CLI gemini/model rows
                if role in ("gemini", "model") or row_type.lower() in ("gemini", "model"):
                    gem_calls: list[Any] = []
                    call_sources: tuple[dict[str, Any], ...] = (
                        (obj,) if msg is obj else (obj, msg)
                    )
                    for c_src in call_sources:
                        for c_key in ("toolCalls", "tool_calls", "functionCalls", "function_calls"):
                            c_val = c_src.get(c_key)
                            if isinstance(c_val, list):
                                gem_calls.extend(c_val)
                    part_seqs: list[Any] = [msg.get("parts"), msg.get("content")]
                    if msg is not obj:
                        part_seqs.append(obj.get("parts"))
                    for seq_val in part_seqs:
                        if isinstance(seq_val, list):
                            for blk in seq_val:
                                if isinstance(blk, dict):
                                    fc = blk.get("functionCall") or blk.get("function_call")
                                    if isinstance(fc, dict):
                                        gem_calls.append(fc)
                    for gem_tc in gem_calls:
                        if not isinstance(gem_tc, dict):
                            continue
                        raw_gem_fn = gem_tc.get("function")
                        gem_fn: dict[str, Any] = (
                            raw_gem_fn if isinstance(raw_gem_fn, dict) else gem_tc
                        )
                        gem_tname = str(
                            gem_fn.get("name") or gem_tc.get("tool_name") or ""
                        ).strip()
                        if not gem_tname or not is_swarm_control_tool(gem_tname):
                            continue
                        raw_gem_a = (
                            gem_fn.get("args")
                            if "args" in gem_fn
                            else (
                                gem_fn.get("arguments")
                                if "arguments" in gem_fn
                                else (
                                    gem_fn.get("input")
                                    if "input" in gem_fn
                                    else (
                                        gem_tc.get("args")
                                        if "args" in gem_tc
                                        else gem_tc.get("input")
                                    )
                                )
                            )
                        )
                        parsed_gem_a = _parse_tool_args(raw_gem_a)
                        if parsed_gem_a is not None:
                            _simulate_swarm_dispatch(parsed_gem_a, agy_cfg)
                    _observe_assistant_row_for_turn_window(obj, msg)
                    continue

                # Antigravity CHECKPOINT resets prompt-context baseline while preserving monotonic grants.
                if row_type_upper == "CHECKPOINT":
                    worker_turn1_context_tokens = 0
                    worker_latest_context_tokens = 0
                    continue

                # Antigravity USER_INPUT
                if row_type_upper == "USER_INPUT":
                    txt = _flatten_content_text(obj.get("content"))
                    _record_human_turn_message(
                        txt,
                        is_genuine=_extract_genuine_human_message_text(obj) is not None,
                    )
                    is_side_question_turn = (
                        _has_side_question_tag(txt) or pending_system_side_question
                    )
                    pending_system_side_question = False
                    _reset_turn_edits()
                    _reset_task_polls()
                    sys_override = _extract_system_message_override(
                        txt,
                        LONG_WORKER_OVERRIDE_FLAGS,
                        is_initial_turn=(worker_turns == 0),
                        worker_name=_extract_worker_name_from_header(head_text),
                        worker_conv_id=worker_conv_id,
                    )
                    if is_worker and sys_override is True:
                        _grant_worker_allow_long(
                            _replay_msg_grant_source(
                                obj, acc.total_steps, txt, is_initial=(worker_turns == 0)
                            )
                        )
                    if "@" in txt:
                        consecutive_failures = 0
                        pending_agy_calls.clear()
                        pending_claude_verify_ids.clear()
                    continue

                # Antigravity SYSTEM_MESSAGE / Claude Code system row
                if row_type_upper in ("SYSTEM_MESSAGE", "SYSTEM") or role == "system":
                    txt = _flatten_content_text(
                        msg.get("content") if "content" in msg else obj.get("content")
                    )
                    if _has_side_question_tag(txt):
                        is_side_question_turn = True
                        pending_system_side_question = True
                    if row_type_upper != "SYSTEM_MESSAGE":
                        continue
                    _reset_task_polls()
                    txt_low = txt.lower()
                    is_fork_assignment = (
                        not is_worker
                        and (
                            "you have just started. your assignment" in txt_low
                            or "<swarm_worker>" in txt_low
                            or "you are a worker" in txt_low
                        )
                    ) or (
                        is_worker
                        and line_start_bytes > 0
                        and "you have just started. your assignment" in txt_low
                    )
                    if is_fork_assignment:
                        is_worker = True
                        worker_fork_byte_offset = line_start_bytes
                        worker_turns = 0
                        worker_turn1_context_tokens = 0
                        worker_latest_context_tokens = 0
                        _reset_worker_allow_long()
                        consecutive_failures = 0
                        pending_agy_calls.clear()
                        pending_claude_verify_ids.clear()
                        board_cursor = _BoardCursorState()
                        pending_board_calls.clear()
                        cc_board_tool_calls.clear()
                        head_text = line[:_WORKER_HEADER_SCAN_BYTES]
                        header_flags, _ = _extract_header_role_tags(head_text)
                        readonly_worker_role = _is_readonly_worker_header(head_text)
                        _seed_worker_allow_long_from_header()
                    board_cursor.ingest_notice_text(txt, is_worker_assignment=is_worker)
                    qstate.ingest_system_quota_error(
                        obj,
                        txt,
                        last_ts,
                        roster_state=roster_state,
                        conv_key=conv_key,
                        conf=agy_cfg,
                    )
                    sys_override = _extract_system_message_override(
                        txt,
                        LONG_WORKER_OVERRIDE_FLAGS,
                        is_initial_turn=(worker_turns == 0),
                        worker_name=_extract_worker_name_from_header(head_text),
                        worker_conv_id=worker_conv_id,
                    )
                    if is_worker and sys_override is True:
                        _grant_worker_allow_long(
                            _replay_msg_grant_source(
                                obj, acc.total_steps, txt, is_initial=(worker_turns == 0)
                            )
                        )
                    if "@" in txt:
                        consecutive_failures = 0
                        pending_agy_calls.clear()
                        pending_claude_verify_ids.clear()
                    continue

                # Antigravity POST_MESSAGE
                if row_type_upper == "POST_MESSAGE":
                    consecutive_failures = 0
                    pending_agy_calls.clear()
                    pm_txt = _flatten_content_text(obj.get("content"))
                    pm_seq = _parse_positive_seq(obj.get("seq")) or _extract_own_board_seq(
                        "post_message", pm_txt
                    )
                    board_cursor.apply_own_post_seq(pm_seq, fallback_increment=True)
                    continue

                # Antigravity PLANNER_RESPONSE / TOOL_CALL
                if row_type_upper in ("PLANNER_RESPONSE", "TOOL_CALL"):
                    if row_type_upper == "PLANNER_RESPONSE":
                        batch_idx += 1
                        pending_system_side_question = False
                        if is_worker:
                            worker_turns += 1
                            row_ctx = _extract_row_context_tokens(obj, msg)
                            if row_ctx > 0:
                                if worker_turn1_context_tokens == 0:
                                    worker_turn1_context_tokens = row_ctx
                                worker_latest_context_tokens = row_ctx
                        pending_agy_calls.clear()
                        pending_board_calls.clear()
                    raw_calls = obj.get("tool_calls") or obj.get("toolCalls")
                    calls: list[Any]
                    if isinstance(raw_calls, list):
                        calls = raw_calls
                    elif row_type_upper == "TOOL_CALL":
                        calls = [obj]
                    else:
                        calls = []

                    turn_flags = extract_turn_flags(last_user_input)
                    batch_has_swarm_add = False
                    for tc_i in calls:
                        if not isinstance(tc_i, dict):
                            continue
                        raw_fn_i = tc_i.get("function")
                        fn_i: dict[str, Any] = raw_fn_i if isinstance(raw_fn_i, dict) else tc_i
                        tname_i = str(fn_i.get("name") or tc_i.get("tool_name") or "").strip()
                        if not is_swarm_control_tool(tname_i):
                            continue
                        raw_a_i = (
                            fn_i.get("args")
                            if "args" in fn_i
                            else (
                                fn_i.get("arguments")
                                if "arguments" in fn_i
                                else (tc_i.get("args") if "args" in tc_i else tc_i.get("arguments"))
                            )
                        )
                        parsed_a_i = _parse_tool_args(raw_a_i)
                        if (
                            parsed_a_i is not None
                            and str(parsed_a_i.get("action") or "").strip().lower() == "add"
                        ):
                            batch_has_swarm_add = True
                            break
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
                        pending_board_calls.append((tid, tname, parsed_a or {}))
                        is_mt = tname_low == "manage_task" or tname_low.endswith(
                            ("__manage_task", "/manage_task", ".manage_task")
                        )
                        if not is_mt:
                            _reset_task_polls()
                        if parsed_a is None:
                            continue

                        if is_mt:
                            _simulate_manage_task(parsed_a, agy_cfg)
                        elif is_swarm_wait_tool(tname):
                            if not (turn_flags & (BYPASS_TURN_FLAGS | EMPTY_WAIT_OVERRIDE_FLAGS)):
                                if not is_worker and batch_has_swarm_add:
                                    acc.prevented_hazards["swarm_wait_deadlock_blocks"] += 1
                                    acc.rule_counts["swarm.wait_same_turn_add_denied"] = (
                                        acc.rule_counts.get("swarm.wait_same_turn_add_denied", 0) + 1
                                    )
                                elif board_cursor.is_wait_unread(_parse_nonneg_int_arg(parsed_a.get("since"))):
                                    acc.prevented_hazards["swarm_wait_deadlock_blocks"] += 1
                                    acc.rule_counts["swarm.wait_unread_board_denied"] = (
                                        acc.rule_counts.get("swarm.wait_unread_board_denied", 0) + 1
                                    )
                        elif is_swarm_control_tool(tname):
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
                    if row_type_upper == "PLANNER_RESPONSE":
                        _observe_assistant_row_for_turn_window(obj, msg)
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

                matched_board_call: tuple[str, dict[str, Any]] | None = None
                if step_tid:
                    for idx_b, (pb_id, pb_name, pb_args) in enumerate(pending_board_calls):
                        if pb_id == step_tid:
                            del pending_board_calls[idx_b]
                            matched_board_call = (pb_name, pb_args)
                            break
                if matched_board_call is None and pending_board_calls and (
                    not step_tid or not any(pb_id for pb_id, _, _ in pending_board_calls)
                ):
                    _, pb_name, pb_args = pending_board_calls.popleft()
                    matched_board_call = (pb_name, pb_args)
                if matched_board_call is not None:
                    res_status = str(obj.get("status") or "").strip().upper()
                    res_is_err = bool(obj.get("is_error")) or res_status == "ERROR"
                    raw_out = (
                        obj.get("content")
                        if "content" in obj
                        else (obj.get("output") if "output" in obj else obj.get("result"))
                    )
                    res_text = _expand_truncated_tool_output(_flatten_content_text(raw_out))
                    _apply_replay_board_result(
                        matched_board_call[0],
                        matched_board_call[1],
                        res_status,
                        res_is_err,
                        res_text,
                    )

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
