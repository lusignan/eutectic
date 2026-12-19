"""Immutable RouterConfig, role-slot ModelPool presets, layered JSON overrides, and state paths."""
from __future__ import annotations

import contextlib
import json
import os
import stat
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

DEFAULT_LIGHT_GRUNT_KEYWORDS: tuple[str, ...] = (
    "lint",
    "format",
    "git commit",
    "atomic commit",
    "stage and commit",
    "commit in ",
    "cleanup",
    "tail log",
    "hook guard",
    "worktree prune",
)

DEFAULT_PLUMBING_NAME_TOKENS: tuple[str, ...] = (
    "grunt",
    "plumb",
    "export",
    "doc",
    "sync",
    "status",
    "ledger",
    "roadmap",
    "registry",
    "commit",
    "guard",
    "pytest",
    "lint",
)

DEFAULT_PLUMBING_GRUNT_KEYWORDS: tuple[str, ...] = (
    "state.json",
    "decisions.md",
    "status.md",
    "readme",
    "changelog",
    "docs/readme",
    "sync docs/",
    "doc-sync",
    "docs-sync",
    "sync-docs",
    "sync-status",
    "status-sync",
    "ledger-sync",
    "sync-ledger",
    "registry-sync",
    "sync-registry",
    "roadmap-sync",
    "sync-roadmap",
    "decision ledger",
    "decision registry",
    "update ledger",
    "update registry",
    "update status",
    "project status",
    "sync status",
    "sync ledger",
    "sync registry",
    "sync docs",
    "governance persistence",
    "export html",
    "export csv",
    "html/csv",
    "html + csv",
    "html and csv",
    "csv and html",
    "html dashboard",
    "html report",
    "html tables",
    "csv export",
    "csv summary",
    "csv metrics",
    "run pytest",
    "py_compile",
    "compileall",
    "unittest discover",
    "run unittest",
    "guard suite",
    "repo guards",
    "boilerplate",
    "plumbing",
)

DEFAULT_CORE_CODE_BUILD_KEYWORDS: tuple[str, ...] = (
    "implement",
    "refactor",
    "vectorize",
    "quadrature",
    "kalman",
    "state-space",
    "monte carlo",
    "qmc",
    "kernel",
    "cholesky",
    "logsumexp",
    "einsum",
    "hessian",
    "jacobian",
    "copula",
    "competing-risks",
    "changepoint",
    "bocpd",
    "polars",
    "endpoint",
    "migration",
    "schema",
    "parser",
    "adapter",
    "serializer",
    "middleware",
    "state machine",
    "concurrency",
    "compiler",
    "dispatcher",
)

DEFAULT_CARBON_SPEC_RESEARCH_AUDIT_KEYWORDS: tuple[str, ...] = (
    "statistical law",
    "mathematical",
    "prior",
    "likelihood",
    "posterior",
    "identifiab",
    "causal",
    "hierarchical bayes",
    "empirical bayes",
    "certainty equivalent",
    "derivation",
    "math audit",
    "adversarial",
    "audit",
    "review",
    "forensic",
    "literature",
    "research",
    "hypothesis",
    "directive",
    "spec",
    "brief",
    "censoring",
    "survivorship",
    "selection bias",
    "competing-risks",
    "changepoint",
    "red-team",
    "falsification",
    "dyad",
    "architecture spec",
    "system invariant",
    "invariant",
    "threat model",
    "security audit",
    "race condition",
    "deadlock",
    "consistency model",
    "protocol spec",
)

DEFAULT_CARBON_CODE_LOOP_MARKERS: tuple[str, ...] = (
    "core-patches",
    "code-builder",
    "patch ",
    "patches ",
    "edit_file",
    "write_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
    "implement wave",
    "implement phase",
    "regenerate all",
)

DEFAULT_NEON_XHIGH_KEYWORDS: tuple[str, ...] = (
    "quadrature",
    "gauss-hermite",
    "kalman",
    "rts smoother",
    "state-space",
    "cholesky",
    "logsumexp",
    "einsum",
    "monte carlo",
    "qmc",
    "vectoriz",
    "tensor",
    "numerical",
    "hessian",
    "jacobian",
    "copula",
    "competing-risks",
    "changepoint",
    "bocpd",
    "code x-ray",
    "chain-xray",
    "code-xray",
    "parquet",
    "ablation",
    "falsification",
    "cross-repo",
    "500k",
    "1m context",
    "research partner",
    "empirical sweep",
    "oos regression",
    "full-repo",
    "codebase audit",
    "call-graph",
    "call graph",
    "benchmark sweep",
    "distributed",
    "lock-free",
)

DEFAULT_OPUS_FORENSIC_KEYWORDS: tuple[str, ...] = (
    "root cause",
    "unknown bug",
    "forensic",
)

DEFAULT_SPECIALIST_SUBAGENTS: tuple[str, ...] = (
    "browser",
    "image-generator",
)

_KEYWORD_FIELDS: tuple[str, ...] = (
    "light_grunt_keywords",
    "plumbing_name_tokens",
    "plumbing_grunt_keywords",
    "core_code_build_keywords",
    "carbon_spec_research_audit_keywords",
    "carbon_code_loop_markers",
    "neon_xhigh_keywords",
    "opus_forensic_keywords",
    "specialist_subagents",
)

_MODEL_FIELDS: frozenset[str] = frozenset({
    "carbon",
    "neon_xhigh",
    "neon_high",
    "sonnet_high",
    "sonnet_low",
    "hydrogen_high",
    "hydrogen_low",
    "opus",
    "failover_builder_xhigh",
    "failover_builder_high",
})

_MODEL_ROLE_ALIASES: dict[str, str] = {
    "architect": "carbon",
    "builder_xhigh": "neon_xhigh",
    "builder_high": "neon_high",
    "grunt_high": "sonnet_high",
    "grunt_low": "sonnet_low",
    "failover_grunt_high": "hydrogen_high",
    "failover_grunt_low": "hydrogen_low",
    "helium_high": "hydrogen_high",
    "helium_low": "hydrogen_low",
    "failover_builder_xhigh": "failover_builder_xhigh",
    "failover_builder_high": "failover_builder_high",
    "forensic": "opus",
}

_KNOWN_TOP_LEVEL_KEYS: frozenset[str] = frozenset({
    "preset",
    "optimization_objective",
    "exclusivity",
    "models",
    "model_efficiency_profiles",
    "thresholds",
    "tokens_per_turn",
    *_KEYWORD_FIELDS,
})

_VALID_OPTIMIZATION_OBJECTIVES: frozenset[str] = frozenset({
    "quota_arbitrage",
    "api_cost",
})

PRESET_OPTIMIZATION_OBJECTIVES: dict[str, str] = {
    "antigravity": "quota_arbitrage",
    "cost-optimal": "api_cost",
    "claude-code": "quota_arbitrage",
    "multi-provider": "quota_arbitrage",
}

_INT_THRESHOLD_FIELDS: frozenset[str] = frozenset({
    "max_inline_edits_lean",
    "max_inline_batches_lean",
    "max_inline_edits_heavy",
    "max_inline_batches_heavy",
    "max_inline_doc_edits",
    "max_inline_doc_batches",
    "max_prose_audit_rounds",
    "max_spec_audit_rounds",
    "max_worker_test_failures",
    "max_worker_edit_mismatches",
    "max_worker_turns",
    "max_worker_transcript_bytes",
    "allow_long_worker_turn_increment",
    "allow_long_worker_byte_increment",
    "hard_max_worker_turns",
    "hard_max_worker_transcript_bytes",
    "max_worker_context_tokens",
    "max_worker_context_delta_tokens",
    "allow_long_worker_context_token_increment",
    "hard_max_worker_context_delta_tokens",
    "hard_max_worker_context_tokens",
    "max_scout_worker_turns",
    "max_auditor_worker_turns",
    "max_grunt_worker_turns",
    "scout_offload_transcript_bytes",
    "cache_hysteresis_transcript_bytes",
    "min_duplicate_read_bytes",
    "duplicate_read_window_turns",
    "max_narrow_read_lines",
    "max_status_read_lines",
    "max_consecutive_task_polls",
    "max_window_task_polls",
    "task_poll_window_turns",
    "max_parent_reads_heavy",
    "max_parent_read_batches_heavy",
    "max_executor_ops_heavy",
    "max_executor_ops_batches_heavy",
    "allow_polling_monitors",
    "heavy_transcript_bytes",
    "transcript_quota_scan_bytes",
    "opus_spec_len_max",
    "state_ttl_seconds",
    "max_shell_output_advisory_bytes",
    "max_worker_diff_net_loc",
    "max_worker_single_file_edits",
    "max_worker_single_file_churn",
    "audit_packet_blast_radius_loc",
    "short_task_max_brief_chars",
})

_BOOL_THRESHOLD_FIELDS: frozenset[str] = frozenset({
    "respect_ai_credits_overage",
})

_FLOAT_THRESHOLD_FIELDS: frozenset[str] = frozenset({
    "quota_cache_ttl_seconds",
    "legacy_exhausted_grace_seconds",
    "capacity_429_cooldown_seconds",
    "transient_429_cooldown_seconds",
    "claude_exhausted_threshold",
    "gemini_min_fallback_quota",
    "gemini_healthy_specialist_quota",
    "gemini_neon_xhigh_floor",
    "quota_rolling_window_seconds",
    "quota_weekly_window_seconds",
    "pace_deficit_gamma",
})


@dataclass(frozen=True)
class ModelPool:
    """Canonical model identifiers and role-slot accessors for each stage of the Alloy stack."""

    carbon: str = "gemini-4-carbon-high"
    neon_xhigh: str = "gemini-4-neon-xhigh"
    neon_high: str = "gemini-helium-high"
    sonnet_high: str = "claude-sonnet-5-5-high"
    sonnet_low: str = "claude-sonnet-5-5-low"
    hydrogen_high: str = "gemini-helium-high"
    hydrogen_low: str = "gemini-helium-low"
    opus: str = "claude-opus-5-5-high"
    failover_builder_xhigh: str = "gemini-4-neon-xhigh"
    failover_builder_high: str = "gemini-helium-high"

    @property
    def architect(self) -> str:
        """Role-slot alias for the Architect / Gatekeeper model."""
        return self.carbon

    @property
    def builder_xhigh(self) -> str:
        """Role-slot alias for the primary high-capacity code builder & 1M research partner."""
        return self.neon_xhigh

    @property
    def builder_high(self) -> str:
        """Role-slot alias for the light-module code builder."""
        return self.neon_high

    @property
    def grunt_high(self) -> str:
        """Role-slot alias for the primary plumbing / verification grunt model."""
        return self.sonnet_high

    @property
    def grunt_low(self) -> str:
        """Role-slot alias for the mechanical / commit / monitor grunt model."""
        return self.sonnet_low

    @property
    def failover_grunt_high(self) -> str:
        """Role-slot alias for the failover plumbing grunt model when primary grunt quota is exhausted."""
        return self.hydrogen_high

    @property
    def failover_grunt_low(self) -> str:
        """Role-slot alias for the failover mechanical grunt model when primary grunt quota is exhausted."""
        return self.hydrogen_low

    @property
    def forensic(self) -> str:
        """Role-slot alias for the gated unspec'd root-cause specialist."""
        return self.opus


@dataclass(frozen=True)
class ModelEfficiencyProfile:
    """Empirical turn count, output verbosity, and nominal API pricing profile for a model."""

    model_id: str
    empirical_turns_ratio: float
    empirical_output_tokens_per_turn: float
    input_usd_per_mtok: float
    cached_input_usd_per_mtok: float
    output_usd_per_mtok: float


MODEL_EFFICIENCY_PROFILES: dict[str, ModelEfficiencyProfile] = {
    "claude-sonnet-5-5-high": ModelEfficiencyProfile(
        model_id="claude-sonnet-5-5-high",
        empirical_turns_ratio=1.00,
        empirical_output_tokens_per_turn=1_200.0,
        input_usd_per_mtok=3.00,
        cached_input_usd_per_mtok=0.30,
        output_usd_per_mtok=15.00,
    ),
    "claude-sonnet-5-5-low": ModelEfficiencyProfile(
        model_id="claude-sonnet-5-5-low",
        empirical_turns_ratio=0.85,
        empirical_output_tokens_per_turn=650.0,
        input_usd_per_mtok=3.00,
        cached_input_usd_per_mtok=0.30,
        output_usd_per_mtok=15.00,
    ),
    "claude-opus-5-5-high": ModelEfficiencyProfile(
        model_id="claude-opus-5-5-high",
        empirical_turns_ratio=0.95,
        empirical_output_tokens_per_turn=1_600.0,
        input_usd_per_mtok=15.00,
        cached_input_usd_per_mtok=1.50,
        output_usd_per_mtok=75.00,
    ),
    "gemini-4-neon-xhigh": ModelEfficiencyProfile(
        model_id="gemini-4-neon-xhigh",
        empirical_turns_ratio=1.90,
        empirical_output_tokens_per_turn=3_800.0,
        input_usd_per_mtok=2.00,
        cached_input_usd_per_mtok=0.20,
        output_usd_per_mtok=12.00,
    ),
    "gemini-4-neon-high": ModelEfficiencyProfile(
        model_id="gemini-4-neon-high",
        empirical_turns_ratio=1.45,
        empirical_output_tokens_per_turn=2_400.0,
        input_usd_per_mtok=2.00,
        cached_input_usd_per_mtok=0.20,
        output_usd_per_mtok=12.00,
    ),
    "gemini-4-carbon-high": ModelEfficiencyProfile(
        model_id="gemini-4-carbon-high",
        empirical_turns_ratio=1.15,
        empirical_output_tokens_per_turn=2_200.0,
        input_usd_per_mtok=15.00,
        cached_input_usd_per_mtok=1.50,
        output_usd_per_mtok=75.00,
    ),
    "gemini-4-hydrogen-xhigh": ModelEfficiencyProfile(
        model_id="gemini-4-hydrogen-xhigh",
        empirical_turns_ratio=1.55,
        empirical_output_tokens_per_turn=2_200.0,
        input_usd_per_mtok=0.80,
        cached_input_usd_per_mtok=0.08,
        output_usd_per_mtok=4.00,
    ),
    "gemini-4-hydrogen-high": ModelEfficiencyProfile(
        model_id="gemini-4-hydrogen-high",
        empirical_turns_ratio=1.25,
        empirical_output_tokens_per_turn=1_400.0,
        input_usd_per_mtok=0.80,
        cached_input_usd_per_mtok=0.08,
        output_usd_per_mtok=4.00,
    ),
    "gemini-4-hydrogen-low": ModelEfficiencyProfile(
        model_id="gemini-4-hydrogen-low",
        empirical_turns_ratio=1.00,
        empirical_output_tokens_per_turn=700.0,
        input_usd_per_mtok=0.30,
        cached_input_usd_per_mtok=0.03,
        output_usd_per_mtok=2.50,
    ),
    "gemini-helium-xhigh": ModelEfficiencyProfile(
        model_id="gemini-helium-xhigh",
        empirical_turns_ratio=1.55,
        empirical_output_tokens_per_turn=1_320.0,
        input_usd_per_mtok=1.50,
        cached_input_usd_per_mtok=0.15,
        output_usd_per_mtok=7.55,
    ),
    "gemini-helium-high": ModelEfficiencyProfile(
        model_id="gemini-helium-high",
        empirical_turns_ratio=1.25,
        empirical_output_tokens_per_turn=840.0,
        input_usd_per_mtok=1.50,
        cached_input_usd_per_mtok=0.15,
        output_usd_per_mtok=7.55,
    ),
    "gemini-helium-medium": ModelEfficiencyProfile(
        model_id="gemini-helium-medium",
        empirical_turns_ratio=1.12,
        empirical_output_tokens_per_turn=630.0,
        input_usd_per_mtok=1.50,
        cached_input_usd_per_mtok=0.15,
        output_usd_per_mtok=7.55,
    ),
    "gemini-helium-low": ModelEfficiencyProfile(
        model_id="gemini-helium-low",
        empirical_turns_ratio=1.00,
        empirical_output_tokens_per_turn=420.0,
        input_usd_per_mtok=1.50,
        cached_input_usd_per_mtok=0.15,
        output_usd_per_mtok=7.55,
    ),
    "sonnet": ModelEfficiencyProfile(
        model_id="sonnet",
        empirical_turns_ratio=1.00,
        empirical_output_tokens_per_turn=1_200.0,
        input_usd_per_mtok=3.00,
        cached_input_usd_per_mtok=0.30,
        output_usd_per_mtok=15.00,
    ),
    "claude-sonnet-4-5": ModelEfficiencyProfile(
        model_id="claude-sonnet-4-5",
        empirical_turns_ratio=1.00,
        empirical_output_tokens_per_turn=1_200.0,
        input_usd_per_mtok=3.00,
        cached_input_usd_per_mtok=0.30,
        output_usd_per_mtok=15.00,
    ),
    "opus": ModelEfficiencyProfile(
        model_id="opus",
        empirical_turns_ratio=0.95,
        empirical_output_tokens_per_turn=1_600.0,
        input_usd_per_mtok=15.00,
        cached_input_usd_per_mtok=1.50,
        output_usd_per_mtok=75.00,
    ),
    "claude-opus-4-6": ModelEfficiencyProfile(
        model_id="claude-opus-4-6",
        empirical_turns_ratio=0.95,
        empirical_output_tokens_per_turn=1_600.0,
        input_usd_per_mtok=15.00,
        cached_input_usd_per_mtok=1.50,
        output_usd_per_mtok=75.00,
    ),
    "haiku": ModelEfficiencyProfile(
        model_id="haiku",
        empirical_turns_ratio=1.10,
        empirical_output_tokens_per_turn=700.0,
        input_usd_per_mtok=0.80,
        cached_input_usd_per_mtok=0.08,
        output_usd_per_mtok=4.00,
    ),
    "claude-haiku-4-5": ModelEfficiencyProfile(
        model_id="claude-haiku-4-5",
        empirical_turns_ratio=1.10,
        empirical_output_tokens_per_turn=700.0,
        input_usd_per_mtok=0.80,
        cached_input_usd_per_mtok=0.08,
        output_usd_per_mtok=4.00,
    ),
    "o3": ModelEfficiencyProfile(
        model_id="o3",
        empirical_turns_ratio=1.10,
        empirical_output_tokens_per_turn=2_400.0,
        input_usd_per_mtok=10.00,
        cached_input_usd_per_mtok=2.50,
        output_usd_per_mtok=40.00,
    ),
    "gemini-2.5-pro": ModelEfficiencyProfile(
        model_id="gemini-2.5-pro",
        empirical_turns_ratio=1.60,
        empirical_output_tokens_per_turn=2_800.0,
        input_usd_per_mtok=1.25,
        cached_input_usd_per_mtok=0.31,
        output_usd_per_mtok=10.00,
    ),
    "gemini-2.5-flash": ModelEfficiencyProfile(
        model_id="gemini-2.5-flash",
        empirical_turns_ratio=1.15,
        empirical_output_tokens_per_turn=1_000.0,
        input_usd_per_mtok=0.30,
        cached_input_usd_per_mtok=0.075,
        output_usd_per_mtok=2.50,
    ),
}

_EFFICIENCY_DISPLAY_ALIASES: dict[str, str] = {
    "gemini 4 neon (xhigh)": "gemini-4-neon-xhigh",
    "gemini 4 neon (high)": "gemini-4-neon-high",
    "orchestrator (neon)": "gemini-4-neon-high",
    "gemini-pro-orchestrator-neon": "gemini-4-neon-high",
    "gemini 4 carbon (high)": "gemini-4-carbon-high",
    "orchestrator (carbon)": "gemini-4-carbon-high",
    "gemini-pro-orchestrator": "gemini-4-carbon-high",
    "gemini 4 hydrogen (xhigh)": "gemini-4-hydrogen-xhigh",
    "gemini 4 hydrogen (high)": "gemini-4-hydrogen-high",
    "gemini 4 hydrogen (low)": "gemini-4-hydrogen-low",
    "gemini helium (xhigh)": "gemini-helium-xhigh",
    "gemini helium (high)": "gemini-helium-high",
    "gemini helium (medium)": "gemini-helium-medium",
    "gemini helium (low)": "gemini-helium-low",
}


def model_family(model_id: str) -> str:
    """Return canonical provider family ('claude', 'gemini', 'openai', or 'other') for a model ID."""
    low = (model_id or "").strip().lower()
    if not low:
        return "other"
    if any(tok in low for tok in ("claude", "sonnet", "opus", "haiku")):
        return "claude"
    if any(tok in low for tok in ("gemini", "carbon", "neon", "hydrogen", "helium", "argon")):
        return "gemini"
    if low.startswith(("gpt-", "o1", "o3", "o4")) or "openai" in low:
        return "openai"
    return "other"


def get_model_efficiency_profile(
    model_id: str,
    profiles: Mapping[str, ModelEfficiencyProfile] | None = None,
) -> ModelEfficiencyProfile | None:
    """Look up the empirical efficiency profile for a model ID or display alias."""
    norm = (model_id or "").strip().lower()
    if not norm:
        return None
    canonical = _EFFICIENCY_DISPLAY_ALIASES.get(norm, norm)
    table = MODEL_EFFICIENCY_PROFILES if profiles is None else profiles
    if canonical in table:
        return table[canonical]
    if norm in table:
        return table[norm]
    if profiles is not None and canonical in MODEL_EFFICIENCY_PROFILES:
        return MODEL_EFFICIENCY_PROFILES[canonical]
    return None


def effective_task_cost_usd(
    model_id: str,
    *,
    baseline_turns: float = 20.0,
    input_tokens_per_turn: float = 40_000.0,
    cache_hit_rate: float = 0.80,
    profiles: Mapping[str, ModelEfficiencyProfile] | None = None,
    profile: ModelEfficiencyProfile | None = None,
) -> float:
    """Estimate effective API USD cost per resolved task accounting for turn ratio and output verbosity."""
    prof = profile if profile is not None else get_model_efficiency_profile(model_id, profiles=profiles)
    if prof is None:
        return 0.0
    turns = max(0.0, float(baseline_turns)) * max(0.0, prof.empirical_turns_ratio)
    hit_rate = max(0.0, min(1.0, float(cache_hit_rate)))
    total_input = turns * max(0.0, float(input_tokens_per_turn))
    uncached_input = total_input * (1.0 - hit_rate)
    cached_input = total_input * hit_rate
    total_output = turns * max(0.0, prof.empirical_output_tokens_per_turn)
    cost = (
        (uncached_input / 1_000_000.0) * prof.input_usd_per_mtok
        + (cached_input / 1_000_000.0) * prof.cached_input_usd_per_mtok
        + (total_output / 1_000_000.0) * prof.output_usd_per_mtok
    )
    return round(cost, 6)


def compare_effective_task_costs(
    selected_model: str,
    reference_models: Sequence[str] | str = (),
    *,
    baseline_turns: float = 20.0,
    input_tokens_per_turn: float = 40_000.0,
    cache_hit_rate: float = 0.80,
    profiles: Mapping[str, ModelEfficiencyProfile] | None = None,
) -> dict[str, Any]:
    """Compare effective USD cost per resolved task across selected and reference models."""
    norm_sel = (selected_model or "").strip().lower()
    sel_canonical = _EFFICIENCY_DISPLAY_ALIASES.get(norm_sel, norm_sel)

    if isinstance(reference_models, str):
        refs: list[str] = [reference_models] if reference_models.strip() else []
    else:
        refs = [str(m).strip() for m in reference_models if str(m).strip()]

    if not refs:
        if sel_canonical in (
            "claude-sonnet-5-5-high",
            "claude-sonnet-5-5-low",
            "gemini-4-neon-xhigh",
            "gemini-4-neon-high",
            "gemini-helium-xhigh",
            "gemini-helium-high",
        ):
            refs = [
                "claude-sonnet-5-5-high",
                "claude-sonnet-5-5-low",
                "gemini-4-neon-xhigh",
                "gemini-4-neon-high",
                "gemini-helium-high",
            ]
        elif sel_canonical in ("gemini-4-carbon-high", "claude-opus-5-5-high"):
            refs = ["gemini-4-carbon-high", "claude-opus-5-5-high", "claude-sonnet-5-5-high"]
        else:
            refs = [
                "claude-sonnet-5-5-high",
                "gemini-4-neon-xhigh",
                "gemini-helium-xhigh",
                "gemini-helium-high",
                "gemini-helium-low",
                "gemini-4-hydrogen-xhigh",
                "gemini-4-hydrogen-high",
                "gemini-4-hydrogen-low",
            ]

    ordered_candidates: list[str] = []
    seen: set[str] = set()
    for cand in (selected_model, *refs):
        c_norm = _EFFICIENCY_DISPLAY_ALIASES.get(cand.strip().lower(), cand.strip().lower())
        if c_norm and c_norm not in seen:
            seen.add(c_norm)
            ordered_candidates.append(c_norm)

    sel_cost = effective_task_cost_usd(
        selected_model,
        baseline_turns=baseline_turns,
        input_tokens_per_turn=input_tokens_per_turn,
        cache_hit_rate=cache_hit_rate,
        profiles=profiles,
    )

    rows: list[dict[str, Any]] = []
    for cand in ordered_candidates:
        prof = get_model_efficiency_profile(cand, profiles=profiles)
        if prof is None:
            continue
        cost = effective_task_cost_usd(
            cand,
            baseline_turns=baseline_turns,
            input_tokens_per_turn=input_tokens_per_turn,
            cache_hit_rate=cache_hit_rate,
            profile=prof,
        )
        eff_turns = round(baseline_turns * prof.empirical_turns_ratio, 2)
        eff_out_toks = round(eff_turns * prof.empirical_output_tokens_per_turn, 1)
        rel = round(cost / sel_cost, 3) if sel_cost > 0.0 else 1.0
        rows.append(
            {
                "model_id": prof.model_id,
                "family": model_family(prof.model_id),
                "nominal_input_usd_per_mtok": prof.input_usd_per_mtok,
                "nominal_cached_input_usd_per_mtok": prof.cached_input_usd_per_mtok,
                "nominal_output_usd_per_mtok": prof.output_usd_per_mtok,
                "empirical_turns_ratio": prof.empirical_turns_ratio,
                "empirical_output_tokens_per_turn": prof.empirical_output_tokens_per_turn,
                "effective_turns": eff_turns,
                "effective_output_tokens": eff_out_toks,
                "effective_cost_usd": round(cost, 4),
                "relative_to_selected": rel,
            }
        )

    rows.sort(key=lambda item: (float(item["effective_cost_usd"]), str(item["model_id"])))
    cheapest = str(rows[0]["model_id"]) if rows else sel_canonical

    divergence_summary = ""
    sel_row = next((r for r in rows if r["model_id"] == sel_canonical), None)
    ordered_cheap = [sel_row, *[r for r in rows if r is not sel_row]] if sel_row is not None else rows
    for cheap_row in ordered_cheap:
        for exp_row in reversed(rows):
            if (
                float(cheap_row["effective_cost_usd"]) < float(exp_row["effective_cost_usd"])
                and float(cheap_row["nominal_output_usd_per_mtok"])
                > float(exp_row["nominal_output_usd_per_mtok"])
            ):
                ratio = (
                    float(exp_row["effective_cost_usd"]) / float(cheap_row["effective_cost_usd"])
                    if float(cheap_row["effective_cost_usd"]) > 0.0
                    else 1.0
                )
                divergence_summary = (
                    f"{cheap_row['model_id']} costs ${float(cheap_row['effective_cost_usd']):.4f}/task "
                    f"vs {exp_row['model_id']} at ${float(exp_row['effective_cost_usd']):.4f}/task "
                    f"({ratio:.2f}x): despite higher nominal $/MTok "
                    f"(${float(cheap_row['nominal_output_usd_per_mtok']):.2f} vs "
                    f"${float(exp_row['nominal_output_usd_per_mtok']):.2f} out), lower turn ratio "
                    f"({float(cheap_row['empirical_turns_ratio']):.2f}x vs "
                    f"{float(exp_row['empirical_turns_ratio']):.2f}x) and lower output verbosity "
                    f"({int(cheap_row['empirical_output_tokens_per_turn'])} vs "
                    f"{int(exp_row['empirical_output_tokens_per_turn'])} tok/turn) yield lower effective task cost."
                )
                break
        if divergence_summary:
            break

    return {
        "selected_model": sel_canonical,
        "selected_effective_cost_usd": round(sel_cost, 4),
        "baseline_turns": baseline_turns,
        "input_tokens_per_turn": input_tokens_per_turn,
        "cache_hit_rate": cache_hit_rate,
        "cheapest_model": cheapest,
        "divergence_summary": divergence_summary,
        "models": rows,
    }


MODEL_PRESETS: dict[str, ModelPool] = {
    "antigravity": ModelPool(),
    "cost-optimal": ModelPool(
        carbon="gemini-4-carbon-high",
        neon_xhigh="claude-sonnet-5-5-high",
        neon_high="claude-sonnet-5-5-high",
        sonnet_high="claude-sonnet-5-5-low",
        sonnet_low="gemini-helium-low",
        hydrogen_high="gemini-helium-high",
        hydrogen_low="gemini-helium-low",
        opus="claude-opus-5-5-high",
        failover_builder_xhigh="gemini-helium-xhigh",
        failover_builder_high="gemini-helium-high",
    ),
    "claude-code": ModelPool(
        carbon="opus",
        neon_xhigh="sonnet",
        neon_high="sonnet",
        sonnet_high="sonnet",
        sonnet_low="haiku",
        hydrogen_high="haiku",
        hydrogen_low="haiku",
        opus="opus",
        failover_builder_xhigh="sonnet",
        failover_builder_high="sonnet",
    ),
    "multi-provider": ModelPool(
        carbon="o3",
        neon_xhigh="gemini-2.5-pro",
        neon_high="gemini-2.5-pro",
        sonnet_high="claude-sonnet-4-5",
        sonnet_low="claude-haiku-4-5",
        hydrogen_high="gemini-2.5-flash",
        hydrogen_low="gemini-2.5-flash",
        opus="claude-opus-4-6",
        failover_builder_xhigh="o3",
        failover_builder_high="gemini-2.5-pro",
    ),
}


@dataclass(frozen=True)
class Thresholds:
    """Numeric thresholds controlling edit caps, quota floors, and scan windows."""

    max_inline_edits_lean: int = 5
    max_inline_batches_lean: int = 2
    max_inline_edits_heavy: int = 4
    max_inline_batches_heavy: int = 1
    heavy_transcript_bytes: int = 1_000_000
    transcript_quota_scan_bytes: int = 8_388_608
    opus_spec_len_max: int = 1800
    state_ttl_seconds: int = 21600
    quota_cache_ttl_seconds: float = 30.0
    legacy_exhausted_grace_seconds: float = 1800.0
    capacity_429_cooldown_seconds: float = 180.0
    transient_429_cooldown_seconds: float = 900.0
    claude_exhausted_threshold: float = 0.02
    gemini_min_fallback_quota: float = 0.02
    gemini_healthy_specialist_quota: float = 0.02
    gemini_neon_xhigh_floor: float = 0.02
    max_inline_doc_edits: int = 10
    max_inline_doc_batches: int = 2
    max_prose_audit_rounds: int = 2
    max_spec_audit_rounds: int = 2
    max_worker_test_failures: int = 1
    max_worker_edit_mismatches: int = 2
    max_worker_turns: int = 50
    max_worker_transcript_bytes: int = 2_500_000
    allow_long_worker_turn_increment: int = 25
    allow_long_worker_byte_increment: int = 2_500_000
    hard_max_worker_turns: int = 120
    hard_max_worker_transcript_bytes: int = 12_582_912
    max_worker_context_tokens: int = 220_000
    max_worker_context_delta_tokens: int = 180_000
    allow_long_worker_context_token_increment: int = 40_000
    hard_max_worker_context_delta_tokens: int = 300_000
    hard_max_worker_context_tokens: int = 400_000
    max_scout_worker_turns: int = 20
    max_auditor_worker_turns: int = 24
    max_grunt_worker_turns: int = 25
    scout_offload_transcript_bytes: int = 250_000
    cache_hysteresis_transcript_bytes: int = 64_000
    min_duplicate_read_bytes: int = 8_192
    duplicate_read_window_turns: int = 20
    max_narrow_read_lines: int = 160
    max_status_read_lines: int = 120
    max_consecutive_task_polls: int = 2
    max_window_task_polls: int = 4
    task_poll_window_turns: int = 20
    max_parent_reads_heavy: int = 12
    max_parent_read_batches_heavy: int = 2
    max_executor_ops_heavy: int = 8
    max_executor_ops_batches_heavy: int = 3
    allow_polling_monitors: int = 0
    quota_rolling_window_seconds: float = 18000.0
    quota_weekly_window_seconds: float = 604800.0
    pace_deficit_gamma: float = 0.35
    max_shell_output_advisory_bytes: int = 24_576
    max_worker_diff_net_loc: int = 350
    max_worker_single_file_edits: int = 12
    max_worker_single_file_churn: int = 250
    audit_packet_blast_radius_loc: int = 150
    short_task_max_brief_chars: int = 240
    respect_ai_credits_overage: bool = True


@dataclass(frozen=True)
class RouterConfig:
    """Complete immutable configuration for routing, quota polling, and guards."""

    models: ModelPool = ModelPool()
    thresholds: Thresholds = Thresholds()
    preset: str = "antigravity"
    optimization_objective: str = "quota_arbitrage"
    light_grunt_keywords: tuple[str, ...] = DEFAULT_LIGHT_GRUNT_KEYWORDS
    plumbing_name_tokens: tuple[str, ...] = DEFAULT_PLUMBING_NAME_TOKENS
    plumbing_grunt_keywords: tuple[str, ...] = DEFAULT_PLUMBING_GRUNT_KEYWORDS
    core_code_build_keywords: tuple[str, ...] = DEFAULT_CORE_CODE_BUILD_KEYWORDS
    carbon_spec_research_audit_keywords: tuple[str, ...] = DEFAULT_CARBON_SPEC_RESEARCH_AUDIT_KEYWORDS
    carbon_code_loop_markers: tuple[str, ...] = DEFAULT_CARBON_CODE_LOOP_MARKERS
    neon_xhigh_keywords: tuple[str, ...] = DEFAULT_NEON_XHIGH_KEYWORDS
    opus_forensic_keywords: tuple[str, ...] = DEFAULT_OPUS_FORENSIC_KEYWORDS
    specialist_subagents: tuple[str, ...] = DEFAULT_SPECIALIST_SUBAGENTS
    sources: tuple[str, ...] = ("defaults",)
    exclusivity: str = ""
    config_warnings: tuple[str, ...] = ()
    tokens_per_turn: tuple[tuple[str, float], ...] = ()
    model_efficiency_profiles: tuple[tuple[str, ModelEfficiencyProfile], ...] = ()

    def efficiency_profiles_map(self) -> dict[str, ModelEfficiencyProfile]:
        """Return default ModelEfficiencyProfile map merged with any configured overrides."""
        merged = dict(MODEL_EFFICIENCY_PROFILES)
        if self.model_efficiency_profiles:
            merged.update(dict(self.model_efficiency_profiles))
        return merged

    def token_weight(self, slot_or_model: str) -> float:
        """Return configured relative tokens_per_turn verbosity weight for a role slot or model ID."""
        if not self.tokens_per_turn or not slot_or_model:
            return 1.0
        lookup = dict(self.tokens_per_turn)
        norm = slot_or_model.strip().lower()
        if norm in lookup:
            return lookup[norm]
        canonical = _MODEL_ROLE_ALIASES.get(norm, norm)
        if canonical in lookup:
            return lookup[canonical]
        for role_alias, field_name in _MODEL_ROLE_ALIASES.items():
            if getattr(self.models, field_name, "").strip().lower() == norm:
                if role_alias in lookup:
                    return lookup[role_alias]
                if field_name in lookup:
                    return lookup[field_name]
        return 1.0

    @classmethod
    def default(cls, preset: str = "antigravity") -> RouterConfig:
        """Return a fresh default configuration instance for a named preset."""
        norm = preset.strip().lower() if preset else "antigravity"
        if norm in MODEL_PRESETS:
            return cls(
                models=MODEL_PRESETS[norm],
                preset=norm,
                optimization_objective=PRESET_OPTIMIZATION_OBJECTIVES.get(norm, "quota_arbitrage"),
            )
        return cls()


AlloyConfig = RouterConfig


def _union_keywords(existing: tuple[str, ...], additions: Any) -> tuple[str, ...]:
    """Union lowercase keyword strings preserving order without duplicates."""
    if not isinstance(additions, list):
        return existing
    seen: set[str] = set(existing)
    merged: list[str] = list(existing)
    for item in additions:
        if not isinstance(item, str):
            continue
        norm = item.strip().lower()
        if norm and norm not in seen:
            seen.add(norm)
            merged.append(norm)
    return tuple(merged)


def _merge_override(
    cfg: RouterConfig,
    raw: dict[str, Any],
    source_label: str,
    allow_preset_change: bool = True,
    allow_model_override: bool = True,
) -> RouterConfig:
    """Merge a validated JSON override dictionary into an immutable RouterConfig."""
    preset = cfg.preset
    optimization_objective = cfg.optimization_objective
    models = cfg.models
    exclusivity = cfg.exclusivity
    warnings: list[str] = list(cfg.config_warnings)
    seen_warnings: set[str] = set(warnings)

    def _warn(msg: str) -> None:
        if msg not in seen_warnings:
            seen_warnings.add(msg)
            warnings.append(msg)

    for raw_key in sorted(raw.keys()):
        if raw_key not in _KNOWN_TOP_LEVEL_KEYS:
            _warn(f"{source_label}: unknown top-level key '{raw_key}'")

    if "preset" in raw:
        raw_preset = raw.get("preset")
        if isinstance(raw_preset, str):
            norm_preset = raw_preset.strip().lower()
            if norm_preset in MODEL_PRESETS:
                if allow_preset_change:
                    preset = norm_preset
                    models = MODEL_PRESETS[norm_preset]
                    optimization_objective = PRESET_OPTIMIZATION_OBJECTIVES.get(
                        norm_preset, "quota_arbitrage"
                    )
            else:
                valid_presets = ", ".join(sorted(MODEL_PRESETS.keys()))
                _warn(f"{source_label}: unknown preset '{raw_preset}' (valid: {valid_presets})")
        else:
            _warn(f"{source_label}: invalid preset value {raw_preset!r} (expected string)")

    if "optimization_objective" in raw:
        raw_obj = raw.get("optimization_objective")
        if isinstance(raw_obj, str):
            norm_obj = raw_obj.strip().lower().replace("-", "_")
            if norm_obj in _VALID_OPTIMIZATION_OBJECTIVES:
                if allow_preset_change or norm_obj == optimization_objective:
                    optimization_objective = norm_obj
            else:
                valid_objs = ", ".join(sorted(_VALID_OPTIMIZATION_OBJECTIVES))
                _warn(
                    f"{source_label}: unknown optimization_objective '{raw_obj}' (valid: {valid_objs})"
                )
        else:
            _warn(
                f"{source_label}: invalid optimization_objective value {raw_obj!r} (expected string)"
            )

    if "exclusivity" in raw:
        raw_excl = raw.get("exclusivity")
        if raw_excl is True:
            exclusivity = "architect-builder-only"
        elif raw_excl is False or raw_excl is None:
            exclusivity = ""
        elif isinstance(raw_excl, str):
            norm_excl = raw_excl.strip().lower().replace("_", "-")
            if norm_excl in ("architect-builder-only", "carbon-neon"):
                exclusivity = "architect-builder-only"
            elif norm_excl in ("architect-builder-code", "carbon-neon-code"):
                exclusivity = "architect-builder-code"
            elif norm_excl in ("", "none", "off", "false"):
                exclusivity = ""
            else:
                _warn(
                    f"{source_label}: unknown exclusivity '{raw_excl}' "
                    "(expected 'architect-builder-only', 'carbon-neon', "
                    "'architect-builder-code', 'carbon-neon-code', 'none', or boolean)"
                )
        else:
            _warn(
                f"{source_label}: invalid exclusivity value {raw_excl!r} "
                "(expected 'architect-builder-only', 'carbon-neon', "
                "'architect-builder-code', 'carbon-neon-code', 'none', or boolean)"
            )

    raw_models = raw.get("models")
    if allow_model_override and isinstance(raw_models, dict):
        model_updates: dict[str, str] = {}
        for raw_key, val in raw_models.items():
            if not isinstance(raw_key, str) or not isinstance(val, str):
                continue
            canonical_key = _MODEL_ROLE_ALIASES.get(raw_key.strip().lower(), raw_key.strip().lower())
            if canonical_key in _MODEL_FIELDS and val.strip():
                model_updates[canonical_key] = val.strip()
        if model_updates:
            models = replace(models, **model_updates)

    thresholds = cfg.thresholds
    raw_thresholds = raw.get("thresholds")
    if isinstance(raw_thresholds, dict):
        int_updates: dict[str, int] = {}
        float_updates: dict[str, float] = {}
        bool_updates: dict[str, bool] = {}
        for field_name in _BOOL_THRESHOLD_FIELDS:
            bval = raw_thresholds.get(field_name)
            if isinstance(bval, bool):
                bool_updates[field_name] = bval
        for field_name in _INT_THRESHOLD_FIELDS:
            val = raw_thresholds.get(field_name)
            if isinstance(val, int) and not isinstance(val, bool):
                int_updates[field_name] = int(val)
        for field_name in _FLOAT_THRESHOLD_FIELDS:
            val = raw_thresholds.get(field_name)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                float_updates[field_name] = float(val)
        if (
            "capacity_429_cooldown_seconds" in float_updates
            and "transient_429_cooldown_seconds" not in float_updates
        ):
            float_updates["transient_429_cooldown_seconds"] = float_updates[
                "capacity_429_cooldown_seconds"
            ]
        elif (
            "transient_429_cooldown_seconds" in float_updates
            and "capacity_429_cooldown_seconds" not in float_updates
        ):
            float_updates["capacity_429_cooldown_seconds"] = float_updates[
                "transient_429_cooldown_seconds"
            ]
        if int_updates or float_updates or bool_updates:
            thresholds = Thresholds(
                max_inline_edits_lean=int_updates.get(
                    "max_inline_edits_lean", thresholds.max_inline_edits_lean
                ),
                max_inline_batches_lean=int_updates.get(
                    "max_inline_batches_lean", thresholds.max_inline_batches_lean
                ),
                max_inline_edits_heavy=int_updates.get(
                    "max_inline_edits_heavy", thresholds.max_inline_edits_heavy
                ),
                max_inline_batches_heavy=int_updates.get(
                    "max_inline_batches_heavy", thresholds.max_inline_batches_heavy
                ),
                heavy_transcript_bytes=int_updates.get(
                    "heavy_transcript_bytes", thresholds.heavy_transcript_bytes
                ),
                transcript_quota_scan_bytes=int_updates.get(
                    "transcript_quota_scan_bytes", thresholds.transcript_quota_scan_bytes
                ),
                opus_spec_len_max=int_updates.get("opus_spec_len_max", thresholds.opus_spec_len_max),
                state_ttl_seconds=int_updates.get("state_ttl_seconds", thresholds.state_ttl_seconds),
                quota_cache_ttl_seconds=float_updates.get(
                    "quota_cache_ttl_seconds", thresholds.quota_cache_ttl_seconds
                ),
                legacy_exhausted_grace_seconds=float_updates.get(
                    "legacy_exhausted_grace_seconds", thresholds.legacy_exhausted_grace_seconds
                ),
                capacity_429_cooldown_seconds=float_updates.get(
                    "capacity_429_cooldown_seconds", thresholds.capacity_429_cooldown_seconds
                ),
                transient_429_cooldown_seconds=float_updates.get(
                    "transient_429_cooldown_seconds", thresholds.transient_429_cooldown_seconds
                ),
                claude_exhausted_threshold=float_updates.get(
                    "claude_exhausted_threshold", thresholds.claude_exhausted_threshold
                ),
                gemini_min_fallback_quota=float_updates.get(
                    "gemini_min_fallback_quota", thresholds.gemini_min_fallback_quota
                ),
                gemini_healthy_specialist_quota=float_updates.get(
                    "gemini_healthy_specialist_quota", thresholds.gemini_healthy_specialist_quota
                ),
                gemini_neon_xhigh_floor=float_updates.get(
                    "gemini_neon_xhigh_floor", thresholds.gemini_neon_xhigh_floor
                ),
                max_inline_doc_edits=int_updates.get(
                    "max_inline_doc_edits", thresholds.max_inline_doc_edits
                ),
                max_inline_doc_batches=int_updates.get(
                    "max_inline_doc_batches", thresholds.max_inline_doc_batches
                ),
                max_prose_audit_rounds=int_updates.get(
                    "max_prose_audit_rounds", thresholds.max_prose_audit_rounds
                ),
                max_spec_audit_rounds=int_updates.get(
                    "max_spec_audit_rounds", thresholds.max_spec_audit_rounds
                ),
                max_worker_test_failures=int_updates.get(
                    "max_worker_test_failures", thresholds.max_worker_test_failures
                ),
                max_worker_edit_mismatches=int_updates.get(
                    "max_worker_edit_mismatches", thresholds.max_worker_edit_mismatches
                ),
                max_worker_turns=int_updates.get(
                    "max_worker_turns", thresholds.max_worker_turns
                ),
                max_worker_transcript_bytes=int_updates.get(
                    "max_worker_transcript_bytes", thresholds.max_worker_transcript_bytes
                ),
                allow_long_worker_turn_increment=int_updates.get(
                    "allow_long_worker_turn_increment",
                    thresholds.allow_long_worker_turn_increment,
                ),
                allow_long_worker_byte_increment=int_updates.get(
                    "allow_long_worker_byte_increment",
                    thresholds.allow_long_worker_byte_increment,
                ),
                hard_max_worker_turns=int_updates.get(
                    "hard_max_worker_turns", thresholds.hard_max_worker_turns
                ),
                hard_max_worker_transcript_bytes=int_updates.get(
                    "hard_max_worker_transcript_bytes",
                    thresholds.hard_max_worker_transcript_bytes,
                ),
                max_worker_context_tokens=int_updates.get(
                    "max_worker_context_tokens", thresholds.max_worker_context_tokens
                ),
                max_worker_context_delta_tokens=int_updates.get(
                    "max_worker_context_delta_tokens",
                    thresholds.max_worker_context_delta_tokens,
                ),
                allow_long_worker_context_token_increment=int_updates.get(
                    "allow_long_worker_context_token_increment",
                    thresholds.allow_long_worker_context_token_increment,
                ),
                hard_max_worker_context_delta_tokens=int_updates.get(
                    "hard_max_worker_context_delta_tokens",
                    thresholds.hard_max_worker_context_delta_tokens,
                ),
                hard_max_worker_context_tokens=int_updates.get(
                    "hard_max_worker_context_tokens",
                    thresholds.hard_max_worker_context_tokens,
                ),
                max_scout_worker_turns=int_updates.get(
                    "max_scout_worker_turns", thresholds.max_scout_worker_turns
                ),
                max_auditor_worker_turns=int_updates.get(
                    "max_auditor_worker_turns", thresholds.max_auditor_worker_turns
                ),
                max_grunt_worker_turns=int_updates.get(
                    "max_grunt_worker_turns", thresholds.max_grunt_worker_turns
                ),
                scout_offload_transcript_bytes=int_updates.get(
                    "scout_offload_transcript_bytes", thresholds.scout_offload_transcript_bytes
                ),
                cache_hysteresis_transcript_bytes=int_updates.get(
                    "cache_hysteresis_transcript_bytes", thresholds.cache_hysteresis_transcript_bytes
                ),
                min_duplicate_read_bytes=int_updates.get(
                    "min_duplicate_read_bytes", thresholds.min_duplicate_read_bytes
                ),
                duplicate_read_window_turns=int_updates.get(
                    "duplicate_read_window_turns", thresholds.duplicate_read_window_turns
                ),
                max_narrow_read_lines=int_updates.get(
                    "max_narrow_read_lines", thresholds.max_narrow_read_lines
                ),
                max_status_read_lines=int_updates.get(
                    "max_status_read_lines", thresholds.max_status_read_lines
                ),
                max_consecutive_task_polls=int_updates.get(
                    "max_consecutive_task_polls", thresholds.max_consecutive_task_polls
                ),
                max_window_task_polls=int_updates.get(
                    "max_window_task_polls", thresholds.max_window_task_polls
                ),
                task_poll_window_turns=int_updates.get(
                    "task_poll_window_turns", thresholds.task_poll_window_turns
                ),
                max_parent_reads_heavy=int_updates.get(
                    "max_parent_reads_heavy", thresholds.max_parent_reads_heavy
                ),
                max_parent_read_batches_heavy=int_updates.get(
                    "max_parent_read_batches_heavy", thresholds.max_parent_read_batches_heavy
                ),
                max_executor_ops_heavy=int_updates.get(
                    "max_executor_ops_heavy", thresholds.max_executor_ops_heavy
                ),
                max_executor_ops_batches_heavy=int_updates.get(
                    "max_executor_ops_batches_heavy", thresholds.max_executor_ops_batches_heavy
                ),
                allow_polling_monitors=int_updates.get(
                    "allow_polling_monitors", thresholds.allow_polling_monitors
                ),
                quota_rolling_window_seconds=float_updates.get(
                    "quota_rolling_window_seconds", thresholds.quota_rolling_window_seconds
                ),
                quota_weekly_window_seconds=float_updates.get(
                    "quota_weekly_window_seconds", thresholds.quota_weekly_window_seconds
                ),
                pace_deficit_gamma=float_updates.get(
                    "pace_deficit_gamma", thresholds.pace_deficit_gamma
                ),
                max_shell_output_advisory_bytes=int_updates.get(
                    "max_shell_output_advisory_bytes", thresholds.max_shell_output_advisory_bytes
                ),
                max_worker_diff_net_loc=int_updates.get(
                    "max_worker_diff_net_loc", thresholds.max_worker_diff_net_loc
                ),
                max_worker_single_file_edits=int_updates.get(
                    "max_worker_single_file_edits", thresholds.max_worker_single_file_edits
                ),
                max_worker_single_file_churn=int_updates.get(
                    "max_worker_single_file_churn", thresholds.max_worker_single_file_churn
                ),
                audit_packet_blast_radius_loc=int_updates.get(
                    "audit_packet_blast_radius_loc", thresholds.audit_packet_blast_radius_loc
                ),
                short_task_max_brief_chars=int_updates.get(
                    "short_task_max_brief_chars", thresholds.short_task_max_brief_chars
                ),
                respect_ai_credits_overage=bool_updates.get(
                    "respect_ai_credits_overage", thresholds.respect_ai_credits_overage
                ),
            )

    tokens_map: dict[str, float] = dict(cfg.tokens_per_turn)
    if "tokens_per_turn" in raw:
        raw_tpt = raw.get("tokens_per_turn")
        if isinstance(raw_tpt, dict):
            for raw_k, raw_v in raw_tpt.items():
                if not isinstance(raw_k, str) or not raw_k.strip():
                    continue
                if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool) and float(raw_v) > 0.0:
                    tokens_map[raw_k.strip().lower()] = float(raw_v)
                else:
                    _warn(
                        f"{source_label}: invalid tokens_per_turn value for '{raw_k}' "
                        f"({raw_v!r}; expected positive number)"
                    )
        else:
            _warn(f"{source_label}: invalid tokens_per_turn value {raw_tpt!r} (expected object)")

    profiles_map: dict[str, ModelEfficiencyProfile] = dict(cfg.model_efficiency_profiles)
    if "model_efficiency_profiles" in raw:
        raw_profs = raw.get("model_efficiency_profiles")
        if isinstance(raw_profs, dict):
            for raw_mid, raw_entry in raw_profs.items():
                if not isinstance(raw_mid, str) or not raw_mid.strip() or not isinstance(raw_entry, dict):
                    _warn(f"{source_label}: invalid model_efficiency_profiles entry for '{raw_mid}'")
                    continue
                mid_norm = raw_mid.strip().lower()
                base_prof = profiles_map.get(mid_norm) or MODEL_EFFICIENCY_PROFILES.get(mid_norm)
                try:
                    turns_ratio = float(
                        raw_entry.get(
                            "empirical_turns_ratio",
                            base_prof.empirical_turns_ratio if base_prof else 1.0,
                        )
                    )
                    out_tok = float(
                        raw_entry.get(
                            "empirical_output_tokens_per_turn",
                            base_prof.empirical_output_tokens_per_turn if base_prof else 1_200.0,
                        )
                    )
                    in_usd = float(
                        raw_entry.get(
                            "input_usd_per_mtok",
                            base_prof.input_usd_per_mtok if base_prof else 3.0,
                        )
                    )
                    cached_usd = float(
                        raw_entry.get(
                            "cached_input_usd_per_mtok",
                            base_prof.cached_input_usd_per_mtok if base_prof else 0.3,
                        )
                    )
                    out_usd = float(
                        raw_entry.get(
                            "output_usd_per_mtok",
                            base_prof.output_usd_per_mtok if base_prof else 15.0,
                        )
                    )
                    if turns_ratio <= 0.0 or out_tok < 0.0 or in_usd < 0.0 or cached_usd < 0.0 or out_usd < 0.0:
                        raise ValueError("negative or non-positive profile metric")
                    profiles_map[mid_norm] = ModelEfficiencyProfile(
                        model_id=mid_norm,
                        empirical_turns_ratio=turns_ratio,
                        empirical_output_tokens_per_turn=out_tok,
                        input_usd_per_mtok=in_usd,
                        cached_input_usd_per_mtok=cached_usd,
                        output_usd_per_mtok=out_usd,
                    )
                except (TypeError, ValueError):
                    _warn(f"{source_label}: invalid numeric fields in model_efficiency_profiles['{raw_mid}']")
        else:
            _warn(
                f"{source_label}: invalid model_efficiency_profiles value {raw_profs!r} (expected object)"
            )

    kw_updates: dict[str, tuple[str, ...]] = {}
    for field_name in _KEYWORD_FIELDS:
        if field_name in raw:
            kw_updates[field_name] = _union_keywords(getattr(cfg, field_name), raw.get(field_name))

    return replace(
        cfg,
        models=models,
        thresholds=thresholds,
        preset=preset,
        optimization_objective=optimization_objective,
        sources=(*cfg.sources, source_label),
        exclusivity=exclusivity,
        config_warnings=tuple(warnings),
        tokens_per_turn=tuple(sorted(tokens_map.items())),
        model_efficiency_profiles=tuple(sorted(profiles_map.items())),
        **kw_updates,
    )


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    """Read a JSON object from disk, failing open to None on OSError or invalid JSON."""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return loaded
    except (OSError, ValueError):
        return None
    return None


_CONFIG_FILENAMES: tuple[str, ...] = ("alloy.json", "model-router.json", "eutectic.json")


def _env_first(*names: str) -> str:
    """Return the first non-empty stripped environment variable value in precedence order."""
    for name in names:
        val = os.environ.get(name)
        if val is not None and val.strip() != "":
            return val.strip()
    return ""


def _global_config_candidates() -> list[tuple[Path, bool]]:
    """Resolve global JSON override file paths as (path, is_explicit) tuples."""
    explicit = _env_first(
        "EUTECTIC_CONFIG_PATH",
        "MODEL_ROUTER_CONFIG_PATH",
        "AGY_ROUTER_CONFIG_PATH",
    )
    if explicit:
        if explicit.lower() == "none":
            return []
        return [(Path(explicit).expanduser(), True)]

    if (
        _env_first(
            "EUTECTIC_DISABLE_GLOBAL_CONFIG",
            "MODEL_ROUTER_DISABLE_GLOBAL_CONFIG",
            "AGY_ROUTER_DISABLE_GLOBAL_CONFIG",
        )
        == "1"
    ):
        return []

    candidates: list[tuple[Path, bool]] = []
    plugin_data = os.environ.get("PLUGIN_DATA", "").strip()
    if plugin_data:
        pd = Path(plugin_data).expanduser()
        for filename in _CONFIG_FILENAMES:
            candidates.append((pd / filename, False))
    try:
        home = Path.home()
        # Merge ~/.config/model-router before ~/.config/eutectic so eutectic overrides win.
        for base_dir in (
            home / ".config" / "model-router",
            home / ".config" / "eutectic",
            home / ".gemini",
            home / ".gemini" / "config",
        ):
            for filename in _CONFIG_FILENAMES:
                candidates.append((base_dir / filename, False))
    except (OSError, RuntimeError):
        pass
    return candidates


def _resolve_worktree_main_repo(git_file: Path) -> Path | None:
    """Resolve the main repository root from a git worktree's .git pointer file."""
    try:
        if not git_file.is_file():
            return None
        first_line = ""
        for line in git_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if stripped:
                first_line = stripped
                break
        if not first_line.lower().startswith("gitdir:"):
            return None
        raw_gitdir = first_line.split(":", 1)[1].strip()
        if not raw_gitdir:
            return None
        gitdir_cand = Path(raw_gitdir)
        gitdir = (
            gitdir_cand.resolve()
            if gitdir_cand.is_absolute()
            else (git_file.parent / gitdir_cand).resolve()
        )

        common_dir: Path | None = None
        commondir_file = gitdir / "commondir"
        if commondir_file.is_file():
            raw_common = commondir_file.read_text(encoding="utf-8", errors="ignore").strip()
            if raw_common:
                cand_common = Path(raw_common)
                common_dir = (
                    cand_common.resolve()
                    if cand_common.is_absolute()
                    else (gitdir / cand_common).resolve()
                )
        elif gitdir.parent.name == "worktrees":
            common_dir = gitdir.parent.parent.resolve()

        if common_dir is None or common_dir.name != ".git" or not common_dir.is_dir():
            return None
        main_repo = common_dir.parent.resolve()
        wt_root = git_file.parent.resolve()
        if main_repo == wt_root or not main_repo.is_dir():
            return None
        return main_repo
    except OSError:
        return None


def _workspace_config_candidates(cwd: str = "", workspace_paths: Sequence[str] = ()) -> list[Path]:
    """Walk upward from cwd or workspace_paths[0] up to .git (inclusive) for workspace configs."""
    start_raw = cwd.strip() if cwd else ""
    if not start_raw:
        for wp in workspace_paths:
            if isinstance(wp, str) and wp.strip():
                start_raw = wp.strip()
                break
    if not start_raw:
        return []

    try:
        start_path = Path(start_raw).expanduser()
        if start_path.exists():
            current = start_path.resolve() if start_path.is_dir() else start_path.parent.resolve()
        else:
            current = start_path
    except OSError:
        return []

    levels_bottom_up: list[list[Path]] = []
    visited: set[Path] = set()
    while current not in visited:
        visited.add(current)
        agents_dir = current / ".agents"
        try:
            has_agents_dir = agents_dir.is_dir()
        except OSError:
            has_agents_dir = False
        if has_agents_dir:
            level_hits: list[Path] = []
            # Merge alloy.json -> model-router.json -> eutectic.json at each directory so eutectic.json wins.
            for filename in _CONFIG_FILENAMES:
                candidate = agents_dir / filename
                try:
                    if candidate.is_file():
                        level_hits.append(candidate)
                except OSError:
                    continue
            if level_hits:
                levels_bottom_up.append(level_hits)
        git_entry = current / ".git"
        try:
            git_st = os.stat(git_entry)
            has_git = True
            is_git_file = stat.S_ISREG(git_st.st_mode)
        except FileNotFoundError:
            has_git = False
            is_git_file = False
        except OSError:
            break
        if is_git_file:
            main_repo = _resolve_worktree_main_repo(git_entry)
            if main_repo is not None:
                main_agents = main_repo / ".agents"
                try:
                    has_main_agents = main_agents.is_dir()
                except OSError:
                    has_main_agents = False
                if has_main_agents:
                    main_hits: list[Path] = []
                    for filename in _CONFIG_FILENAMES:
                        candidate = main_agents / filename
                        try:
                            if candidate.is_file():
                                main_hits.append(candidate)
                        except OSError:
                            continue
                    if main_hits:
                        levels_bottom_up.append(main_hits)
        if has_git:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent

    levels_bottom_up.reverse()
    out: list[Path] = []
    for level_hits in levels_bottom_up:
        out.extend(level_hits)
    return out


def load_config(
    cwd: str = "",
    workspace_paths: Sequence[str] = (),
    preset_override: str = "",
    default_preset: str = "antigravity",
) -> RouterConfig:
    """Load default RouterConfig merged with optional global, workspace, env, and CLI preset overrides."""
    norm_cli_override = preset_override.strip().lower() if preset_override else ""
    env_preset_raw = _env_first("EUTECTIC_PRESET", "MODEL_ROUTER_PRESET")
    norm_env_preset = env_preset_raw.strip().lower() if env_preset_raw else ""

    extra_warnings: list[str] = []
    extra_sources: list[str] = []
    norm_override = ""
    if norm_cli_override:
        if norm_cli_override in MODEL_PRESETS:
            norm_override = norm_cli_override
        else:
            valid_presets = ", ".join(sorted(MODEL_PRESETS.keys()))
            extra_warnings.append(
                f"preset_override: unknown preset '{preset_override}' (valid: {valid_presets})"
            )
    elif norm_env_preset:
        if norm_env_preset in MODEL_PRESETS:
            norm_override = norm_env_preset
            extra_sources.append("env:EUTECTIC_PRESET")
        else:
            valid_presets = ", ".join(sorted(MODEL_PRESETS.keys()))
            extra_warnings.append(
                f"env:EUTECTIC_PRESET: unknown preset '{env_preset_raw}' (valid: {valid_presets})"
            )

    has_preset_override = norm_override in MODEL_PRESETS
    if has_preset_override:
        initial_preset = norm_override
    else:
        norm_default = default_preset.strip().lower() if default_preset else "antigravity"
        initial_preset = norm_default if norm_default in MODEL_PRESETS else "antigravity"
    cfg = RouterConfig.default(initial_preset)
    if extra_warnings or extra_sources:
        cfg = replace(
            cfg,
            sources=(*cfg.sources, *extra_sources),
            config_warnings=(*cfg.config_warnings, *extra_warnings),
        )
    seen_resolved: set[str] = set()

    ordered_paths: list[tuple[Path, bool]] = list(_global_config_candidates())
    for wp in _workspace_config_candidates(cwd, workspace_paths):
        ordered_paths.append((wp, True))

    for path, is_explicit_or_workspace in ordered_paths:
        try:
            key = str(path.resolve()) if path.exists() else str(path)
        except OSError:
            key = str(path)
        if key in seen_resolved:
            continue
        raw = _read_json_dict(path)
        if raw is None:
            continue
        seen_resolved.add(key)

        # When CLI --preset or EUTECTIC_PRESET overrides the preset, do not let a file targeting a
        # different preset overwrite the overridden preset's ModelPool.
        raw_preset = str(raw.get("preset") or "").strip().lower()
        allow_models = True
        if has_preset_override:
            if not is_explicit_or_workspace:
                allow_models = raw_preset == norm_override
            elif raw_preset and raw_preset != norm_override:
                allow_models = False

        cfg = _merge_override(
            cfg,
            raw,
            str(path),
            allow_preset_change=not has_preset_override,
            allow_model_override=allow_models,
        )

    return cfg


def _uid_tag() -> str:
    """Return a cross-platform per-user tag for fallback temp files."""
    if hasattr(os, "getuid"):
        return str(os.getuid())
    try:
        import getpass

        return getpass.getuser()
    except Exception:
        return "user"


def _resolve_state_path(env_vars: tuple[str, ...], filename: str, tmp_prefix: str) -> Path:
    """Resolve persistent cache/state path across env overrides, PLUGIN_DATA, home cache, or tempdir."""
    for env_var in env_vars:
        custom = os.environ.get(env_var, "").strip()
        if custom:
            return Path(custom).expanduser()

    plugin_data = os.environ.get("PLUGIN_DATA", "").strip()
    if plugin_data:
        return Path(plugin_data).expanduser() / filename

    try:
        cache_dir = Path.home() / ".gemini" / "antigravity" / "cache" / "eutectic"
        cache_dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(cache_dir, 0o700)
        if os.access(cache_dir, os.W_OK):
            return cache_dir / filename
    except (OSError, RuntimeError):
        pass

    return Path(tempfile.gettempdir()) / f"{tmp_prefix}_{_uid_tag()}.json"


def quota_cache_path() -> Path:
    """Return the cross-platform path for the shared quota cache JSON."""
    return _resolve_state_path(
        ("EUTECTIC_QUOTA_CACHE_PATH", "MODEL_ROUTER_QUOTA_CACHE_PATH", "AGY_ROUTER_QUOTA_CACHE_PATH"),
        "quota_cache.json",
        "eutectic_quota_cache",
    )


def turn_edits_state_path() -> Path:
    """Return the cross-platform path for the inline edit-budget state JSON."""
    return _resolve_state_path(
        ("EUTECTIC_EDIT_STATE_PATH", "MODEL_ROUTER_EDIT_STATE_PATH", "AGY_ROUTER_EDIT_STATE_PATH"),
        "turn_edits.json",
        "eutectic_turn_edits",
    )


def prose_audit_state_path() -> Path:
    """Return the cross-platform path for per-conversation Architect prose-audit round tracking."""
    return _resolve_state_path(
        ("EUTECTIC_PROSE_STATE_PATH", "MODEL_ROUTER_PROSE_STATE_PATH", "AGY_ROUTER_PROSE_STATE_PATH"),
        "prose_audit_rounds.json",
        "eutectic_prose_rounds",
    )


def worker_roster_state_path() -> Path:
    """Return the cross-platform path for per-conversation swarm worker roster state."""
    return _resolve_state_path(
        ("EUTECTIC_ROSTER_STATE_PATH", "MODEL_ROUTER_ROSTER_STATE_PATH", "AGY_ROUTER_ROSTER_STATE_PATH"),
        "worker_roster.json",
        "eutectic_worker_roster",
    )


def worker_diff_baselines_dir() -> Path:
    """Return the cross-platform directory for per-worker working-tree diff baselines."""
    for env_var in (
        "EUTECTIC_CACHE_DIR",
        "MODEL_ROUTER_CACHE_DIR",
        "AGY_ROUTER_CACHE_DIR",
    ):
        custom = os.environ.get(env_var, "").strip()
        if custom:
            return Path(custom).expanduser() / "worker_diff_baselines"

    plugin_data = os.environ.get("PLUGIN_DATA", "").strip()
    if plugin_data:
        return Path(plugin_data).expanduser() / "worker_diff_baselines"

    try:
        cache_dir = Path.home() / ".gemini" / "antigravity" / "cache" / "eutectic"
        cache_dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(cache_dir, 0o700)
        if os.access(cache_dir, os.W_OK):
            return cache_dir / "worker_diff_baselines"
    except (OSError, RuntimeError):
        pass

    return Path(tempfile.gettempdir()) / f"eutectic_worker_diff_baselines_{_uid_tag()}"


def state_hmac_key_path() -> Path:
    """Return the out-of-band path for the control-plane state HMAC-SHA256 signing key."""
    for env_var in (
        "EUTECTIC_STATE_HMAC_KEY_PATH",
        "MODEL_ROUTER_STATE_HMAC_KEY_PATH",
        "AGY_ROUTER_STATE_HMAC_KEY_PATH",
    ):
        custom = os.environ.get(env_var, "").strip()
        if custom:
            return Path(custom).expanduser()

    try:
        home = Path.home()
        cfg_dir = home / ".config" / "eutectic"
        key_file = cfg_dir / "state_hmac.key"
        if cfg_dir.is_dir():
            if os.access(cfg_dir, os.W_OK) or key_file.is_file():
                return key_file
        elif (cfg_dir.parent.is_dir() and os.access(cfg_dir.parent, os.W_OK)) or (
            home.is_dir() and os.access(home, os.W_OK)
        ):
            return key_file
    except (OSError, RuntimeError):
        pass

    return Path(tempfile.gettempdir()) / f"eutectic_state_hmac_{_uid_tag()}.key"
