#!/usr/bin/env python3
"""Cross-harness PreToolUse/PostToolUse hook entrypoint for Model Router (Alloy Policy)."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

import model_router as _model_router  # noqa: E402
from model_router import (  # noqa: E402
    ALLOW,
    BYPASS_TURN_FLAGS,
    CLAUDE_CODE_EDIT_TOOLS,
    CLAUDE_CODE_READ_TOOLS,
    CLAUDE_CODE_SHELL_TOOLS,
    CLEAN_ROOM_OVERRIDE_FLAGS,
    EDIT_TOOLS,
    EXCLUSIVITY_FLAGS,
    EXECUTOR_OP_TOOLS,
    EXHAUSTED_FLAGS,
    LONG_WORKER_OVERRIDE_FLAGS,
    MODEL_PRESETS,
    MONITOR_OVERRIDE_FLAGS,
    PARENT_READ_OVERRIDE_FLAGS,
    READ_TOOLS,
    RED_AUDIT_OVERRIDE_FLAGS,
    SCHEDULE_OVERRIDE_FLAGS,
    SCOUT_TAGS,
    SHELL_TOOLS,
    SPEC_AUDIT_OVERRIDE_FLAGS,
    AlloyConfig,
    ModelPool,
    RouteExplanation,
    RouterConfig,
    Thresholds,
    check_worker_context_horizon,
    check_worker_edit_trajectory,
    classify_alloy_worker,
    claude_pool_exhausted,
    decide,
    detect_harness,
    effective_builder_xhigh_floors,
    explain_swarm_route,
    extract_turn_flags,
    extract_worker_tags,
    format_claude_code_pre_tool_output,
    format_explanation,
    gemini_headroom_ok,
    gemini_remaining_fraction,
    handle_claude_code_payload,
    handle_edit,
    handle_post_tool_use,
    handle_read_or_executor_op,
    handle_schedule,
    handle_subagent,
    handle_swarm,
    handle_workflow,
    infer_claude_last_user_input,
    infer_transcript_model,
    is_carbon_authorized_role,
    is_carbon_coding_loop,
    is_carbon_neon_exclusive,
    is_doc_only_revision_dispatch,
    is_gemini_parent,
    is_grunt_task,
    is_handoff_git_command,
    is_light_grunt,
    is_neon_xhigh_task,
    is_parent_executor,
    is_plumbing_grunt,
    is_spec_only_audit_dispatch,
    is_substantive_builder_task,
    load_config,
    main,
    mask_code_spans,
    opus_authorized,
    quota_cache_path,
    scrub_negated_coding_markers,
    strip_code_spans,
    turn_edits_state_path,
    worker_roster_state_path,
)

if TYPE_CHECKING:
    from model_router import (
        AuditPacket,
        ReplaySummary,
        build_audit_packet,
        discover_transcripts,
        format_audit_packet,
        format_replay_report,
        replay_transcripts,
    )

_DEFAULT_MODELS = ModelPool()
CARBON_WORKER = _DEFAULT_MODELS.carbon
NEON_XHIGH_WORKER = _DEFAULT_MODELS.neon_xhigh
NEON_HIGH_WORKER = _DEFAULT_MODELS.neon_high
SONNET_HIGH_WORKER = _DEFAULT_MODELS.sonnet_high
SONNET_LOW_WORKER = _DEFAULT_MODELS.sonnet_low
HYDROGEN_HIGH_WORKER = _DEFAULT_MODELS.hydrogen_high
HYDROGEN_LOW_WORKER = _DEFAULT_MODELS.hydrogen_low
OPUS_WORKER = _DEFAULT_MODELS.opus

_LAZY_REEXPORTS: frozenset[str] = frozenset({
    "AuditPacket",
    "ReplaySummary",
    "build_audit_packet",
    "discover_transcripts",
    "format_audit_packet",
    "format_replay_report",
    "replay_transcripts",
})


def __getattr__(name: str) -> Any:
    """Resolve optional analytics/audit-packet re-exports lazily to keep cold hook startup lean."""
    if name in _LAZY_REEXPORTS:
        val = getattr(_model_router, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ALLOW",
    "BYPASS_TURN_FLAGS",
    "CARBON_WORKER",
    "CLAUDE_CODE_EDIT_TOOLS",
    "CLAUDE_CODE_READ_TOOLS",
    "CLAUDE_CODE_SHELL_TOOLS",
    "CLEAN_ROOM_OVERRIDE_FLAGS",
    "EDIT_TOOLS",
    "EXCLUSIVITY_FLAGS",
    "EXECUTOR_OP_TOOLS",
    "EXHAUSTED_FLAGS",
    "HYDROGEN_HIGH_WORKER",
    "HYDROGEN_LOW_WORKER",
    "LONG_WORKER_OVERRIDE_FLAGS",
    "MODEL_PRESETS",
    "MONITOR_OVERRIDE_FLAGS",
    "NEON_HIGH_WORKER",
    "NEON_XHIGH_WORKER",
    "OPUS_WORKER",
    "PARENT_READ_OVERRIDE_FLAGS",
    "READ_TOOLS",
    "RED_AUDIT_OVERRIDE_FLAGS",
    "SCHEDULE_OVERRIDE_FLAGS",
    "SCOUT_TAGS",
    "SHELL_TOOLS",
    "SONNET_HIGH_WORKER",
    "SONNET_LOW_WORKER",
    "SPEC_AUDIT_OVERRIDE_FLAGS",
    "AlloyConfig",
    "AuditPacket",
    "ModelPool",
    "ReplaySummary",
    "RouteExplanation",
    "RouterConfig",
    "Thresholds",
    "build_audit_packet",
    "check_worker_context_horizon",
    "check_worker_edit_trajectory",
    "classify_alloy_worker",
    "claude_pool_exhausted",
    "decide",
    "detect_harness",
    "discover_transcripts",
    "effective_builder_xhigh_floors",
    "explain_swarm_route",
    "extract_turn_flags",
    "extract_worker_tags",
    "format_audit_packet",
    "format_claude_code_pre_tool_output",
    "format_explanation",
    "format_replay_report",
    "gemini_headroom_ok",
    "gemini_remaining_fraction",
    "handle_claude_code_payload",
    "handle_edit",
    "handle_post_tool_use",
    "handle_read_or_executor_op",
    "handle_schedule",
    "handle_subagent",
    "handle_swarm",
    "handle_workflow",
    "infer_claude_last_user_input",
    "infer_transcript_model",
    "is_carbon_authorized_role",
    "is_carbon_coding_loop",
    "is_carbon_neon_exclusive",
    "is_doc_only_revision_dispatch",
    "is_gemini_parent",
    "is_grunt_task",
    "is_handoff_git_command",
    "is_light_grunt",
    "is_neon_xhigh_task",
    "is_parent_executor",
    "is_plumbing_grunt",
    "is_spec_only_audit_dispatch",
    "is_substantive_builder_task",
    "load_config",
    "main",
    "mask_code_spans",
    "opus_authorized",
    "quota_cache_path",
    "replay_transcripts",
    "scrub_negated_coding_markers",
    "strip_code_spans",
    "turn_edits_state_path",
    "worker_roster_state_path",
]

if __name__ == "__main__":
    raise SystemExit(main())
