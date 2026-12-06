"""Backward-compatibility shim for `eutectic` (preserving lazy PEP 562 analytics exports)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .adapters import (
    CLAUDE_CODE_EDIT_TOOLS,
    CLAUDE_CODE_READ_TOOLS,
    CLAUDE_CODE_SHELL_TOOLS,
    detect_harness,
    format_claude_code_pre_tool_output,
    handle_claude_code_payload,
    handle_gemini_cli_payload,
    infer_transcript_model,
)
from .alloy import (
    ALLOW,
    RouteExplanation,
    apply_route_state_update,
    classify_alloy_worker,
    explain_swarm_route,
    handle_swarm,
    is_carbon_authorized_role,
    is_carbon_coding_loop,
    is_clean_room_audit_dispatch,
    is_doc_only_revision_dispatch,
    is_grunt_task,
    is_light_grunt,
    is_neon_xhigh_task,
    is_plumbing_grunt,
    is_spec_only_audit_dispatch,
    is_substantive_builder_task,
    opus_authorized,
)
from .config import (
    MODEL_PRESETS,
    AlloyConfig,
    ModelPool,
    RouterConfig,
    Thresholds,
    load_config,
    prose_audit_state_path,
    quota_cache_path,
    turn_edits_state_path,
    worker_roster_state_path,
)
from .guards import (
    DOC_EXTENSIONS,
    EDIT_TOOLS,
    EXECUTOR_OP_TOOLS,
    READ_TOOLS,
    SHELL_TOOLS,
    check_unchanged_duplicate_read,
    check_worker_context_horizon,
    check_worker_edit_trajectory,
    check_worker_readonly_pola,
    check_worker_test_lock,
    handle_edit,
    handle_manage_task,
    handle_read_or_executor_op,
    handle_schedule,
    handle_subagent,
    handle_workflow,
    infer_claude_last_user_input,
    is_gemini_parent,
    is_handoff_git_command,
    is_parent_executor,
    resolve_transcript_path,
)
from .quota import (
    cached_exhaustion_still_valid,
    claude_pool_exhausted,
    effective_builder_xhigh_floors,
    gemini_headroom_ok,
    gemini_remaining_fraction,
    gpt_pool_exhausted,
    handle_post_tool_use,
    parse_iso_utc,
    parse_pct_fraction,
    parse_reset_timestamp,
    poll_ls_for_quota,
    poll_transcripts_for_quota,
    read_quota_cache,
    refresh_quota_snapshot,
)
from .text import (
    BYPASS_TURN_FLAGS,
    CLEAN_ROOM_OVERRIDE_FLAGS,
    CODE_EXCLUSIVITY_FLAGS,
    EXCLUSIVITY_FLAGS,
    EXHAUSTED_FLAGS,
    INLINE_EDIT_TURN_FLAGS,
    LONG_WORKER_OVERRIDE_FLAGS,
    MONITOR_OVERRIDE_FLAGS,
    PARENT_READ_OVERRIDE_FLAGS,
    QUARANTINED_SCOUT_TAGS,
    RED_AUDIT_OVERRIDE_FLAGS,
    REREAD_OVERRIDE_FLAGS,
    SCHEDULE_OVERRIDE_FLAGS,
    SCOUT_TAGS,
    SPEC_AUDIT_OVERRIDE_FLAGS,
    STEPDOWN_OVERRIDE_FLAGS,
    TEST_EDIT_OVERRIDE_FLAGS,
    TEST_LOCK_TAGS,
    WORKER_EDIT_OVERRIDE_FLAGS,
    extract_turn_flags,
    extract_worker_tags,
    is_carbon_neon_exclusive,
    is_code_scoped_exclusive,
    mask_code_spans,
    scrub_negated_coding_markers,
    strip_code_spans,
)

if TYPE_CHECKING:
    from .audit_packet import (
        AuditPacket,
        build_audit_packet,
        format_audit_packet,
        resolve_audit_base_ref,
    )
    from .cli import decide, format_explanation
    from .replay import (
        ReplaySummary,
        discover_transcripts,
        format_replay_report,
        replay_transcripts,
    )

__version__ = "0.3.0"

_AUDIT_PACKET_EXPORTS: frozenset[str] = frozenset({
    "AuditPacket",
    "build_audit_packet",
    "format_audit_packet",
    "resolve_audit_base_ref",
})

_CLI_EXPORTS: frozenset[str] = frozenset({
    "decide",
    "format_explanation",
})

_REPLAY_EXPORTS: frozenset[str] = frozenset({
    "ReplaySummary",
    "discover_transcripts",
    "format_replay_report",
    "replay_transcripts",
})


def main(argv: list[str] | None = None) -> int:
    """Run the Eutectic CLI / PreToolUse hook entrypoint via the legacy `model_router` namespace."""
    from .cli import main as _cli_main

    return _cli_main(argv)


def __getattr__(name: str) -> Any:
    """Resolve optional CLI/analytics exports lazily so hot hooks keep audit_packet/replay unloaded."""
    if name in _CLI_EXPORTS:
        from . import cli

        val = getattr(cli, name)
        globals()[name] = val
        return val
    if name in _AUDIT_PACKET_EXPORTS:
        from . import audit_packet

        val = getattr(audit_packet, name)
        globals()[name] = val
        return val
    if name in _REPLAY_EXPORTS:
        from . import replay

        val = getattr(replay, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ALLOW",
    "BYPASS_TURN_FLAGS",
    "CLAUDE_CODE_EDIT_TOOLS",
    "CLAUDE_CODE_READ_TOOLS",
    "CLAUDE_CODE_SHELL_TOOLS",
    "CLEAN_ROOM_OVERRIDE_FLAGS",
    "CODE_EXCLUSIVITY_FLAGS",
    "DOC_EXTENSIONS",
    "EDIT_TOOLS",
    "EXCLUSIVITY_FLAGS",
    "EXECUTOR_OP_TOOLS",
    "EXHAUSTED_FLAGS",
    "INLINE_EDIT_TURN_FLAGS",
    "LONG_WORKER_OVERRIDE_FLAGS",
    "MODEL_PRESETS",
    "MONITOR_OVERRIDE_FLAGS",
    "PARENT_READ_OVERRIDE_FLAGS",
    "QUARANTINED_SCOUT_TAGS",
    "READ_TOOLS",
    "RED_AUDIT_OVERRIDE_FLAGS",
    "REREAD_OVERRIDE_FLAGS",
    "SCHEDULE_OVERRIDE_FLAGS",
    "SCOUT_TAGS",
    "SHELL_TOOLS",
    "SPEC_AUDIT_OVERRIDE_FLAGS",
    "STEPDOWN_OVERRIDE_FLAGS",
    "TEST_EDIT_OVERRIDE_FLAGS",
    "TEST_LOCK_TAGS",
    "WORKER_EDIT_OVERRIDE_FLAGS",
    "AlloyConfig",
    "AuditPacket",
    "ModelPool",
    "ReplaySummary",
    "RouteExplanation",
    "RouterConfig",
    "Thresholds",
    "__version__",
    "apply_route_state_update",
    "build_audit_packet",
    "cached_exhaustion_still_valid",
    "check_unchanged_duplicate_read",
    "check_worker_context_horizon",
    "check_worker_edit_trajectory",
    "check_worker_readonly_pola",
    "check_worker_test_lock",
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
    "gpt_pool_exhausted",
    "handle_claude_code_payload",
    "handle_edit",
    "handle_gemini_cli_payload",
    "handle_manage_task",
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
    "is_clean_room_audit_dispatch",
    "is_code_scoped_exclusive",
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
    "parse_iso_utc",
    "parse_pct_fraction",
    "parse_reset_timestamp",
    "poll_ls_for_quota",
    "poll_transcripts_for_quota",
    "prose_audit_state_path",
    "quota_cache_path",
    "read_quota_cache",
    "refresh_quota_snapshot",
    "replay_transcripts",
    "resolve_audit_base_ref",
    "resolve_transcript_path",
    "scrub_negated_coding_markers",
    "strip_code_spans",
    "turn_edits_state_path",
    "worker_roster_state_path",
]
