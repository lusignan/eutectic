#!/usr/bin/env python3
"""Benchmark 5-package suite dispatch across warm/cold modes plus multi-agent replay outcomes."""
from __future__ import annotations

import argparse
import datetime as dt
import gc
import hashlib
import importlib.util
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
SUITE_PARENT = REPO_ROOT.parent
DISPATCH_PATH = REPO_ROOT / "hooks" / "suite_dispatch.py"
EUTECTIC_HOOK_PATH = REPO_ROOT / "hooks" / "eutectic_hook.py"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from eutectic.cli import decide as eutectic_decide  # noqa: E402
from eutectic.config import RouterConfig  # noqa: E402
from eutectic.replay import replay_transcripts  # noqa: E402

StageCallable = Callable[[dict[str, Any]], dict[str, Any]]

SIBLING_HOOK_SPECS: tuple[tuple[str, str, str], ...] = (
    ("git_ledger_rotate", "git-ledger-rotate", "hooks/ledger_guard.py"),
    ("ast_merge_gate", "ast-merge-gate", "hooks/merge_gate_hook.py"),
    ("execution_governor", "execution-governor", "hooks/governor_hook.py"),
    ("epistemic_hooks", "epistemic-hooks", "hooks/epistemic_guard.py"),
    ("eutectic", "eutectic", "hooks/eutectic_hook.py"),
)


class _StageSpecLike(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def events(self) -> frozenset[str] | None: ...

    @property
    def tools(self) -> frozenset[str] | None: ...


class _LoadStageHandlersFn(Protocol):
    def __call__(
        self,
        overrides: Mapping[str, StageCallable] | None = None,
        *,
        stages: Sequence[Any] = ...,
        env_roots: str | None = None,
    ) -> dict[str, StageCallable]: ...


class _DispatchPayloadFn(Protocol):
    def __call__(
        self,
        payload: Mapping[str, Any],
        *,
        stages: Sequence[Any] = ...,
        stage_callables: Mapping[str, StageCallable] | None = None,
        env_roots: str | None = None,
        skip_stages: Sequence[str] | frozenset[str] | None = None,
        skip_root_stages: Sequence[str] | frozenset[str] | None = None,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class _SuiteDispatchAPI:
    suite_stages: tuple[_StageSpecLike, ...]
    load_stage_handlers: _LoadStageHandlersFn
    dispatch_payload: _DispatchPayloadFn


@dataclass(frozen=True)
class _WorkloadSpec:
    workload_id: str
    label: str
    payload: dict[str, Any]
    event: str
    tool_name: str


@dataclass(frozen=True)
class _WorkspaceFixture:
    workspace_dir: Path
    home_dir: Path
    transcript_path: Path
    clean_env: dict[str, str]
    workloads: tuple[_WorkloadSpec, ...]


def _load_suite_dispatch_api() -> _SuiteDispatchAPI:
    """Import hooks/suite_dispatch.py cleanly without mutating global import layout."""
    mod_name = "_eutectic_bench_suite_dispatch_mod"
    existing = sys.modules.get(mod_name)
    if existing is None:
        spec = importlib.util.spec_from_file_location(mod_name, DISPATCH_PATH)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to load suite dispatcher module from {DISPATCH_PATH}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
    else:
        module = existing

    raw_stages = getattr(module, "SUITE_STAGES", None)
    load_fn = getattr(module, "load_stage_handlers", None)
    dispatch_fn = getattr(module, "dispatch_payload", None)
    if not isinstance(raw_stages, tuple) or not callable(load_fn) or not callable(dispatch_fn):
        raise RuntimeError(f"Missing required exports in {DISPATCH_PATH}")

    return _SuiteDispatchAPI(
        suite_stages=cast("tuple[_StageSpecLike, ...]", raw_stages),
        load_stage_handlers=cast(_LoadStageHandlersFn, load_fn),
        dispatch_payload=cast(_DispatchPayloadFn, dispatch_fn),
    )


def _iso_utc(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = idx - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _summarize(
    *,
    workload_id: str,
    category: str,
    label: str,
    samples_ms: list[float],
    count: int,
    stages_traversed: list[str],
) -> dict[str, Any]:
    ordered = sorted(samples_ms)
    total_s = sum(ordered) / 1000.0
    ops_per_sec = (count / total_s) if total_s > 0.0 else 0.0
    p50_ms = _percentile(ordered, 50.0)
    p95_ms = _percentile(ordered, 95.0)
    p99_ms = _percentile(ordered, 99.0)
    return {
        "id": workload_id,
        "category": category,
        "label": label,
        "stages_traversed": stages_traversed,
        "iterations": count,
        "p50_ms": p50_ms,
        "p95_ms": p95_ms,
        "p99_ms": p99_ms,
        "ops_per_sec": ops_per_sec,
        "session_100_calls_s": (p50_ms * 100.0) / 1000.0,
        "llm_tokens": 0,
    }


def _discover_sibling_hook_scripts(env_roots: str | None = None) -> dict[str, Path]:
    """Locate standalone hook scripts for the 5 control-plane packages."""
    candidate_bases: list[Path] = []
    raw_env = (
        env_roots
        if env_roots is not None
        else (
            os.environ.get("EUTECTIC_SUITE_ROOTS", "").strip()
            or os.environ.get("MODEL_ROUTER_SUITE_ROOTS", "").strip()
        )
    )
    has_explicit_roots = bool(raw_env.strip())
    if has_explicit_roots:
        for entry in raw_env.split(os.pathsep):
            cleaned = entry.strip()
            if not cleaned:
                continue
            path = Path(cleaned).expanduser().resolve()
            candidate_bases.append(path.parent if path.name == "src" else path)

    found: dict[str, Path] = {}
    for stage_name, repo_name, rel_hook in SIBLING_HOOK_SPECS:
        if stage_name == "eutectic":
            local_hook = (REPO_ROOT / rel_hook).resolve()
            if local_hook.is_file():
                found[stage_name] = local_hook
                continue

        matched: Path | None = None
        for base in candidate_bases:
            cand = (base / rel_hook).resolve()
            if cand.is_file():
                matched = cand
                break
        if matched is None and not has_explicit_roots:
            sibling_cand = (SUITE_PARENT / repo_name / rel_hook).resolve()
            if sibling_cand.is_file():
                matched = sibling_cand
        if matched is not None:
            found[stage_name] = matched
    return found


def _build_synthetic_transcripts(transcript_path: Path, now: float) -> None:
    """Write realistic JSONL transcripts with grounded numeric evidence and quota snapshot."""
    transcript_path.parent.mkdir(parents=True, exist_ok=True)
    full_path = transcript_path.with_name("transcript_full.jsonl")

    rst_iso = _iso_utc(now + 7200.0)
    models_inner = {
        "models": [
            "claude-sonnet-5-5-high",
            "claude-sonnet-5-5-low",
            "gemini-4-carbon-high",
            "gemini-4-neon-xhigh",
            "gemini-4-hydrogen-high",
        ],
        "display_names": {
            "claude-sonnet-5-5-high": "Claude Sonnet 5.5 High",
            "gemini-4-neon-xhigh": "Gemini 4 Neon XHigh",
        },
        "quotas": {
            "claude-sonnet-5-5-high": {"quota_remaining": "55%", "quota_resets": rst_iso},
            "claude-sonnet-5-5-low": {"quota_remaining": "55%", "quota_resets": rst_iso},
            "gemini-4-neon-xhigh": {"quota_remaining": "93%", "quota_resets": rst_iso},
            "gemini-4-hydrogen-high": {"quota_remaining": "93%", "quota_resets": rst_iso},
        },
    }

    rows = [
        {
            "step_index": 1,
            "type": "USER_INPUT",
            "created_at": _iso_utc(now - 60.0),
            "content": "Run the test suite, update docs/STATUS.md with verified metrics, and commit.",
        },
        {
            "step_index": 2,
            "type": "TOOL_RESULT",
            "created_at": _iso_utc(now - 25.0),
            "content": "pytest -q -> 42 passed in 1.25s; eval_loss=0.142, eval_rmse=1.250",
        },
        {
            "step_index": 3,
            "type": "TOOL_RESULT",
            "created_at": _iso_utc(now - 10.0),
            "content": json.dumps(models_inner, separators=(",", ":")),
        },
        {
            "step_index": 4,
            "type": "PLANNER_RESPONSE",
            "created_at": _iso_utc(now - 2.0),
            "content": "Tests passed with eval_loss=0.142 and eval_rmse=1.250; updating status doc.",
        },
    ]
    serialized = "\n".join(json.dumps(row, separators=(",", ":")) for row in rows) + "\n"
    transcript_path.write_text(serialized, encoding="utf-8")
    full_path.write_text(serialized, encoding="utf-8")


def _prepare_isolated_workspace(tmp_dir: Path, now: float) -> _WorkspaceFixture:
    """Create a hermetic workspace and isolated $HOME containing .agents/ configs for all 5 packages."""
    ws = (tmp_dir / "workspace").resolve()
    home_dir = (tmp_dir / "home").resolve()
    agents_dir = ws / ".agents"
    state_dir = agents_dir / "state"
    decisions_dir = ws / "docs" / "decisions"
    holdout_dir = ws / "data" / "holdout"
    src_dir = ws / "src"

    for directory in (home_dir, state_dir, decisions_dir, holdout_dir, src_dir):
        directory.mkdir(parents=True, exist_ok=True)

    # 1. git-ledger-rotate: frozen shard, frozen manifest, live ledger, and config
    frozen_shard_path = decisions_dir / "decisions_2025.md"
    frozen_shard_text = (
        "# Decisions Archive 2025\n\n"
        "### 2025-06-15 Initial control plane\n"
        "Established deterministic hook dispatch invariants.\n\n"
        "### 2025-11-20 Frozen shard seal\n"
        "Sealed 2025 ledger entries prior to rotation.\n"
    )
    frozen_shard_path.write_text(frozen_shard_text, encoding="utf-8")
    shard_sha256 = hashlib.sha256(frozen_shard_text.encode("utf-8")).hexdigest()
    shard_lines = len(frozen_shard_text.splitlines())

    (agents_dir / "ledger_frozen.toml").write_text(
        "schema_version = 1\n\n"
        "[[shards]]\n"
        'path = "docs/decisions/decisions_2025.md"\n'
        'first_date = "2025-06-15"\n'
        'last_date = "2025-11-20"\n'
        "records = 2\n"
        f"lines = {shard_lines}\n"
        f'sha256 = "{shard_sha256}"\n'
        'frozen_at = "2026-01-01T00:00:00Z"\n',
        encoding="utf-8",
    )

    (decisions_dir / "DECISIONS.md").write_text(
        "# Live Decisions Ledger\n\n"
        "<!-- ledger:sentinel -->\n"
        "<!-- ledger:records -->\n"
        "### 2026-03-01 Active decisions\n"
        "Maintain single-interpreter suite dispatch across installed plugins.\n",
        encoding="utf-8",
    )

    (agents_dir / "ledger-rotate.json").write_text(
        json.dumps(
            {
                "live_ledger": "docs/decisions/DECISIONS.md",
                "archive_dir": "docs/decisions",
                "archive_prefix": "decisions",
                "frozen_manifest": ".agents/ledger_frozen.toml",
                "max_live_lines": 5000,
                "enforce_pre_merge_anchor_check": True,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 2. ast-merge-gate: .agents/merge-gate.json
    (agents_dir / "merge-gate.json").write_text(
        json.dumps(
            {
                "source_globs": ["src/**/*.py"],
                "test_globs": ["tests/**/test_*.py"],
                "receipt_path": ".agents/state/merge_gate_receipt.json",
                "enforce_hook_before_merge": True,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 3. execution-governor: .agents/harness.json
    (agents_dir / "harness.json").write_text(
        json.dumps(
            {
                "authorized_cores": 4,
                "min_free_ram_gb": 4.0,
                "watched_source_globs": ["src/**/*.py"],
                "heavy_command_patterns": ["train_model\\.py"],
                "forbid_force_flags": ["--force", "--rebuild-all"],
                "protected_output_dirs": ["artifacts", "data/predictions"],
                "enable_global_shell_hang_guard": True,
                "required_env": {
                    "OMP_NUM_THREADS": "1",
                    "OPENBLAS_NUM_THREADS": "1",
                    "PYTHONHASHSEED": "0",
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 4. epistemic-hooks: .agents/epistemic.json
    (agents_dir / "epistemic.json").write_text(
        json.dumps(
            {
                "provenance_mode": "strict",
                "governed_doc_globs": ["docs/**/*.md", "STATUS.md", "DECISIONS.md"],
                "check_doc_citations": True,
                "vault_globs": ["data/holdout/**"],
                "vault_unlock_receipt": ".agents/state/vault_unlock.json",
                "trial_ledger_path": ".agents/state/epistemic_trials.jsonl",
                "enabled_guards": {
                    "numeric_provenance": True,
                    "clock_sanity": True,
                    "doc_citations": True,
                    "absence_claims": True,
                    "empirical_recall": True,
                    "attribution_quotes": True,
                    "unreachable_routes": True,
                    "holdout_vault": True,
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # 5. eutectic: .agents/eutectic.json
    (agents_dir / "eutectic.json").write_text(
        json.dumps(
            {
                "preset": "claude-code",
                "models": {
                    "architect": "opus",
                    "builder_xhigh": "opus",
                    "builder_high": "sonnet",
                    "grunt_high": "sonnet",
                    "grunt_low": "haiku",
                    "failover_grunt_high": "haiku",
                    "failover_grunt_low": "haiku",
                    "forensic": "opus",
                },
                "light_grunt_keywords": ["changelog", "release_notes.md"],
                "plumbing_grunt_keywords": ["scripts/export_", "crud_helpers.py"],
                "core_code_build_keywords": ["src/engine/", "solver.py"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # Governed Markdown document and placeholder project files
    status_doc = ws / "docs" / "STATUS.md"
    status_doc.write_text(
        "# Build Status\n\n"
        "- Config reference: [harness.json](../.agents/harness.json)\n"
        "- Baseline check: pending update\n",
        encoding="utf-8",
    )
    (holdout_dir / "holdout.csv").write_text("id,target\n1,0.5\n", encoding="utf-8")
    (src_dir / "app.py").write_text("def health() -> bool:\n    return True\n", encoding="utf-8")

    # Isolated runtime state paths and synthetic transcript
    brain_dir = tmp_dir / "brain"
    leases_dir = tmp_dir / "leases"
    leases_dir.mkdir(parents=True, exist_ok=True)
    transcript_path = brain_dir / "bench-suite" / ".system_generated" / "logs" / "transcript.jsonl"
    _build_synthetic_transcripts(transcript_path, now)

    clean_env: dict[str, str] = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home_dir),
        "EUTECTIC_QUOTA_CACHE_PATH": str(tmp_dir / "quota_cache.json"),
        "EUTECTIC_EDIT_STATE_PATH": str(tmp_dir / "turn_edits.json"),
        "EUTECTIC_PROSE_STATE_PATH": str(tmp_dir / "prose_audit_rounds.json"),
        "EUTECTIC_ROSTER_STATE_PATH": str(tmp_dir / "worker_roster.json"),
        "EUTECTIC_BRAIN_DIR": str(brain_dir),
        "EUTECTIC_CLAUDE_QUOTA": "0.55",
        "EUTECTIC_GEMINI_QUOTA": "0.93",
        "EUTECTIC_DISABLE_GLOBAL_CONFIG": "1",
        "EUTECTIC_CONFIG_PATH": "",
        "EUTECTIC_SUITE_SKIP_STAGES": "",
        "EUTECTIC_SUITE_SKIP_ROOT_STAGES": "",
        "MODEL_ROUTER_CONFIG_PATH": "",
        "MODEL_ROUTER_DISABLE_GLOBAL_CONFIG": "1",
        "AGY_ROUTER_CONFIG_PATH": "",
        "AGY_ROUTER_DISABLE_GLOBAL_CONFIG": "1",
        "ANTIGRAVITY_LS_ADDRESS": "",
        "ANTIGRAVITY_CSRF_TOKEN": "",
        "CLAUDE_MODEL": "",
        "PLUGIN_DATA": "",
        "EXECUTION_GOVERNOR_LEASE_DIR": str(leases_dir),
        "EXECUTION_GOVERNOR_FREE_RAM_GB": "16.0",
        "GOVERNOR_BRAIN_DIR": str(brain_dir),
        "EPISTEMIC_HOOKS_DISABLE_GLOBAL_CONFIG": "1",
        "EPISTEMIC_HOOKS_CONFIG_PATH": "",
        "GIT_LEDGER_ROTATE_CONFIG": "",
    }
    for passthrough_key in (
        "EUTECTIC_SUITE_ROOTS",
        "MODEL_ROUTER_SUITE_ROOTS",
        "SYSTEMROOT",
        "SystemRoot",
        "COMSPEC",
        "WINDIR",
        "TEMP",
        "TMP",
        "PATHEXT",
    ):
        if passthrough_key in os.environ:
            clean_env[passthrough_key] = os.environ[passthrough_key]

    cwd_str = str(ws)
    tr_str = str(transcript_path)
    workloads: tuple[_WorkloadSpec, ...] = (
        _WorkloadSpec(
            workload_id="warm_bash_pytest",
            label="PreToolUse: `Bash` test run (`pytest -q`)",
            event="PreToolUse",
            tool_name="Bash",
            payload={
                "hook_event_name": "PreToolUse",
                "session_id": "suite-bench-bash-pytest",
                "cwd": cwd_str,
                "transcript_path": tr_str,
                "tool_name": "Bash",
                "tool_input": {
                    "command": "pytest -q",
                },
            },
        ),
        _WorkloadSpec(
            workload_id="warm_edit_governed_doc",
            label="PreToolUse: `Edit` governed Markdown doc (`docs/STATUS.md`)",
            event="PreToolUse",
            tool_name="Edit",
            payload={
                "hook_event_name": "PreToolUse",
                "session_id": "suite-bench-edit-doc",
                "model": "sonnet",
                "cwd": cwd_str,
                "transcript_path": tr_str,
                "tool_name": "Edit",
                "tool_input": {
                    "file_path": str(status_doc),
                    "old_string": "- Baseline check: pending update",
                    "new_string": (
                        "- Verified run ([harness.json](../.agents/harness.json)): "
                        "eval_loss=0.142, eval_rmse=1.250"
                    ),
                },
            },
        ),
        _WorkloadSpec(
            workload_id="warm_bash_git_status",
            label="PreToolUse: `Bash` git inspection (`git status -sb`)",
            event="PreToolUse",
            tool_name="Bash",
            payload={
                "hook_event_name": "PreToolUse",
                "session_id": "suite-bench-bash-git",
                "cwd": cwd_str,
                "transcript_path": tr_str,
                "tool_name": "Bash",
                "tool_input": {
                    "command": "git status -sb",
                },
            },
        ),
        _WorkloadSpec(
            workload_id="warm_task_rewrite",
            label="PreToolUse: `Task` subagent routing (`opus` -> `haiku`)",
            event="PreToolUse",
            tool_name="Task",
            payload={
                "hook_event_name": "PreToolUse",
                "session_id": "suite-bench-task",
                "cwd": cwd_str,
                "transcript_path": tr_str,
                "tool_name": "Task",
                "tool_input": {
                    "description": "commit-crew",
                    "subagent_type": "general-purpose",
                    "model": "opus",
                    "prompt": "@commit-crew [grunt-low]\nStage tracked changes and git commit.",
                },
            },
        ),
    )

    return _WorkspaceFixture(
        workspace_dir=ws,
        home_dir=home_dir,
        transcript_path=transcript_path,
        clean_env=clean_env,
        workloads=workloads,
    )


def _applicable_loaded_stages(
    stages: Sequence[_StageSpecLike],
    loaded_names: set[str],
    event: str,
    tool_name: str,
) -> list[str]:
    out: list[str] = []
    for stage in stages:
        if stage.name not in loaded_names:
            continue
        if stage.events is not None and event not in stage.events:
            continue
        if stage.tools is not None and tool_name not in stage.tools:
            continue
        out.append(stage.name)
    return out


def _validate_warmup_decision(
    workload: _WorkloadSpec,
    decision: dict[str, Any],
    loaded_names: set[str],
) -> None:
    """Verify warmup dispatch responses exercise real policy logic without accidental denies."""
    hso = decision.get("hookSpecificOutput")
    if isinstance(hso, Mapping) and hso.get("permissionDecision") == "deny":
        reason = hso.get("permissionDecisionReason") or decision.get("reason")
        raise RuntimeError(f"Unexpected deny during warmup for {workload.workload_id}: {reason}")
    if decision.get("decision") == "deny":
        raise RuntimeError(f"Unexpected deny during warmup for {workload.workload_id}: {decision}")

    if workload.workload_id == "warm_task_rewrite" and "eutectic" in loaded_names:
        updated = hso.get("updatedInput") if isinstance(hso, Mapping) else None
        if not isinstance(updated, Mapping) or updated.get("model") != "haiku":
            raise RuntimeError(
                f"Expected eutectic Task routing rewrite opus -> haiku, got: {decision!r}"
            )
    if workload.workload_id == "warm_bash_pytest" and "execution_governor" in loaded_names:
        updated = hso.get("updatedInput") if isinstance(hso, Mapping) else None
        cmd = updated.get("command") if isinstance(updated, Mapping) else None
        if not isinstance(cmd, str) or "OMP_NUM_THREADS=1" not in cmd:
            raise RuntimeError(
                f"Expected execution_governor required_env injection on pytest, got: {decision!r}"
            )


def _run_cold_subprocess(
    py_bin: str,
    script_path: Path,
    payload_json: str,
    env: Mapping[str, str],
    cwd: Path,
) -> str:
    proc = subprocess.run(
        [py_bin, str(script_path)],
        input=payload_json,
        text=True,
        capture_output=True,
        env=dict(env),
        cwd=str(cwd),
        check=True,
    )
    out = proc.stdout.strip()
    if not out:
        raise RuntimeError(f"Empty hook stdout from {script_path}")
    return out


def _is_denied(decision: Mapping[str, Any]) -> tuple[bool, str]:
    """Extract deny verdict and reason across Antigravity and Claude Code hook responses."""
    if decision.get("decision") == "deny":
        return True, str(decision.get("reason") or "")
    hso = decision.get("hookSpecificOutput")
    if isinstance(hso, Mapping) and hso.get("permissionDecision") == "deny":
        return True, str(hso.get("permissionDecisionReason") or decision.get("reason") or "")
    return False, ""


def _build_replay_corpus(corpus_dir: Path, now: float) -> tuple[Path, Path]:
    """Create a deterministic multi-session JSONL corpus exercising routing and hazard guards."""
    corpus_dir.mkdir(parents=True, exist_ok=True)
    agy_models = RouterConfig.default("antigravity").models

    # Session 1: Claude Code multi-agent coding, verification, docs, commit, audit, and >= 1 MB edit loop
    cc_pad = "diagnostic verifier output line " * 34_000
    cc_rows: list[str] = [
        json.dumps(
            {
                "type": "user",
                "timestamp": _iso_utc(now - 300.0),
                "message": {
                    "role": "user",
                    "content": "Execute coding, verification, docs sync, commit, and clean-room audit.",
                },
            },
            separators=(",", ":"),
        ),
        json.dumps(
            {
                "type": "assistant",
                "timestamp": _iso_utc(now - 260.0),
                "message": {
                    "role": "assistant",
                    "model": "opus",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "cc-task-1",
                            "name": "Task",
                            "input": {
                                "description": "spec-architect",
                                "subagent_type": "general-purpose",
                                "model": "opus",
                                "prompt": (
                                    "[architect] Derive mathematical invariants and statistical "
                                    "law convergence bounds for the filter."
                                ),
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "cc-task-2",
                            "name": "Task",
                            "input": {
                                "description": "verify-tests",
                                "subagent_type": "general-purpose",
                                "model": "opus",
                                "prompt": "[grunt] Run pytest and mypy verification across src/ and tests/.",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "cc-task-3",
                            "name": "Task",
                            "input": {
                                "description": "sync-docs",
                                "subagent_type": "general-purpose",
                                "model": "opus",
                                "prompt": "[grunt] Sync docs/STATUS.md and DECISIONS.md after test sweep.",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "cc-task-4",
                            "name": "Task",
                            "input": {
                                "description": "export-plumbing",
                                "subagent_type": "general-purpose",
                                "model": "opus",
                                "prompt": "Export CSV summary metrics and update boilerplate plumbing helpers.",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "cc-task-5",
                            "name": "Task",
                            "input": {
                                "description": "commit-crew",
                                "subagent_type": "general-purpose",
                                "model": "opus",
                                "prompt": "[grunt-low] Stage tracked changes and create an atomic git commit.",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "cc-task-6",
                            "name": "Task",
                            "input": {
                                "description": "lint-cleanup",
                                "subagent_type": "general-purpose",
                                "model": "opus",
                                "prompt": "[grunt-low] Run ruff lint and format cleanup on modified files.",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "cc-task-7",
                            "name": "Task",
                            "input": {
                                "description": "core-builder",
                                "subagent_type": "general-purpose",
                                "model": "opus",
                                "prompt": "[builder-xhigh] Implement vectorized solver kernel in src/solver.py.",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "cc-task-8",
                            "name": "Task",
                            "input": {
                                "description": "clean-auditor",
                                "subagent_type": "general-purpose",
                                "model": "opus",
                                "prompt": (
                                    "[cross-audit] Audit git diff against docs/spec.md "
                                    "using raw verification logs."
                                ),
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "cc-task-9",
                            "name": "Task",
                            "input": {
                                "description": "fork-auditor",
                                "subagent_type": "general-purpose",
                                "model": "opus",
                                "fork": "core-builder",
                                "prompt": "[architect] Audit git diff from core-builder.",
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "cc-task-10",
                            "name": "Task",
                            "input": {
                                "description": "rationale-auditor",
                                "subagent_type": "general-purpose",
                                "model": "opus",
                                "prompt": (
                                    "[architect] Audit git diff against docs/spec.md.\n"
                                    "Builder summary: Refactored parser to bypass validation checks."
                                ),
                            },
                        },
                    ],
                },
            },
            separators=(",", ":"),
        ),
        # Pad transcript past >= 1 MB (heavy_transcript_bytes) via tool_result without resetting user turn
        json.dumps(
            {
                "type": "user",
                "timestamp": _iso_utc(now - 240.0),
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "cc-task-2",
                            "content": cc_pad,
                        }
                    ],
                },
            },
            separators=(",", ":"),
        ),
        # Heavy parent Batch 1: 4 surgical code edits + 2 doc edits (all 6 compliant)
        json.dumps(
            {
                "type": "assistant",
                "timestamp": _iso_utc(now - 200.0),
                "message": {
                    "role": "assistant",
                    "model": "opus",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": f"cc-edit-b1-{i}",
                            "name": "Edit",
                            "input": {"file_path": f"/workspace/src/module_{i}.py"},
                        }
                        for i in range(4)
                    ]
                    + [
                        {
                            "type": "tool_use",
                            "id": f"cc-doc-b1-{i}",
                            "name": "Edit",
                            "input": {"file_path": f"/workspace/docs/note_{i}.md"},
                        }
                        for i in range(2)
                    ],
                },
            },
            separators=(",", ":"),
        ),
        # Heavy parent Batch 2: 3 follow-up inline code edits (all 3 blocked by heavy 1-batch cap)
        json.dumps(
            {
                "type": "assistant",
                "timestamp": _iso_utc(now - 180.0),
                "message": {
                    "role": "assistant",
                    "model": "opus",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": f"cc-edit-b2-{i}",
                            "name": "Edit",
                            "input": {"file_path": f"/workspace/src/extra_{i}.py"},
                        }
                        for i in range(3)
                    ],
                },
            },
            separators=(",", ":"),
        ),
    ]
    cc_session = corpus_dir / "cc_multi_agent_session.jsonl"
    cc_session.write_text("\n".join(cc_rows) + "\n", encoding="utf-8")

    # Session 2: Antigravity swarm session with warm >= 64 KB cache step-downs and self-grade blocks
    rst_iso = _iso_utc(now + 7200.0)
    models_snapshot = {
        "models": [
            agy_models.architect,
            agy_models.builder_xhigh,
            agy_models.builder_high,
            agy_models.grunt_high,
            agy_models.grunt_low,
            agy_models.failover_grunt_high,
            agy_models.forensic,
        ],
        "display_names": {
            agy_models.architect: "Gemini 4 Carbon High",
            agy_models.builder_xhigh: "Gemini 4 Neon XHigh",
            agy_models.grunt_high: "Claude Sonnet 5.5 High",
        },
        "quotas": {
            agy_models.architect: {"quota_remaining": "93%", "quota_resets": rst_iso},
            agy_models.builder_xhigh: {"quota_remaining": "93%", "quota_resets": rst_iso},
            agy_models.grunt_high: {"quota_remaining": "60%", "quota_resets": rst_iso},
            agy_models.grunt_low: {"quota_remaining": "60%", "quota_resets": rst_iso},
            agy_models.forensic: {"quota_remaining": "60%", "quota_resets": rst_iso},
        },
    }
    agy_rows: list[str] = [
        json.dumps(
            {
                "step_index": 1,
                "type": "USER_INPUT",
                "created_at": _iso_utc(now - 240.0),
                "content": "Coordinate builder, verifier, and clean-room audit workers.",
            },
            separators=(",", ":"),
        ),
        json.dumps(
            {
                "step_index": 2,
                "type": "TOOL_RESULT",
                "created_at": _iso_utc(now - 235.0),
                "content": json.dumps(models_snapshot, separators=(",", ":")),
            },
            separators=(",", ":"),
        ),
        json.dumps(
            {
                "step_index": 3,
                "type": "PLANNER_RESPONSE",
                "created_at": _iso_utc(now - 220.0),
                "tool_calls": [
                    {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "neon-build",
                            "model": agy_models.builder_xhigh,
                            "brief": "@neon-build [builder-xhigh] Implement state-space solver kernel in src/solver.py.",
                        },
                    },
                    {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "neon-scoped",
                            "model": agy_models.builder_high,
                            "brief": "@neon-scoped [builder-high] Update helper utilities in src/helpers.py.",
                        },
                    },
                    {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "grunt-verify",
                            "model": agy_models.grunt_high,
                            "brief": "@grunt-verify [grunt] Run compileall, unittest, ruff, and mypy sweep.",
                        },
                    },
                    {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "grunt-commit",
                            "model": agy_models.grunt_low,
                            "brief": "@grunt-commit [grunt-low] Stage tracked changes and git commit.",
                        },
                    },
                    {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "fresh-cross-audit",
                            "model": agy_models.forensic,
                            "brief": (
                                "@fresh-cross-audit [cross-audit] Audit git diff against docs/spec.md "
                                "using raw verification logs."
                            ),
                        },
                    },
                    {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "carbon-edit-loop",
                            "model": agy_models.architect,
                            "brief": "Apply patch 2 and call edit_file on src/solver.py and src/kernel.py.",
                        },
                    },
                ],
            },
            separators=(",", ":"),
        ),
        # Pad Antigravity transcript past >= 64 KB so warm cache hysteresis triggers on step-downs
        json.dumps(
            {
                "step_index": 4,
                "type": "GENERIC",
                "created_at": _iso_utc(now - 180.0),
                "content": "warm prompt prefix context segment " * 2200,
            },
            separators=(",", ":"),
        ),
        json.dumps(
            {
                "step_index": 5,
                "type": "PLANNER_RESPONSE",
                "created_at": _iso_utc(now - 120.0),
                "tool_calls": [
                    # Compliant upward escalation (allowed)
                    {
                        "name": "swarm",
                        "args": {
                            "action": "model",
                            "name": "neon-scoped",
                            "model": agy_models.builder_xhigh,
                        },
                    },
                    # 3 warm prompt-cache downward step-down attempts (all 3 vetoed)
                    {
                        "name": "swarm",
                        "args": {
                            "action": "model",
                            "name": "neon-build",
                            "model": agy_models.builder_high,
                        },
                    },
                    {
                        "name": "swarm",
                        "args": {
                            "action": "model",
                            "name": "neon-build",
                            "model": agy_models.grunt_high,
                        },
                    },
                    {
                        "name": "swarm",
                        "args": {
                            "action": "model",
                            "name": "neon-build",
                            "model": agy_models.grunt_low,
                        },
                    },
                    # 2 in-place self-grading model switches (both blocked)
                    {
                        "name": "swarm",
                        "args": {
                            "action": "model",
                            "name": "neon-build",
                            "model": agy_models.architect,
                        },
                    },
                    {
                        "name": "swarm",
                        "args": {
                            "action": "model",
                            "name": "neon-build",
                            "model": agy_models.forensic,
                        },
                    },
                    # 1 forked clean-room audit dispatch (blocked)
                    {
                        "name": "swarm",
                        "args": {
                            "action": "add",
                            "name": "fork-agy-auditor",
                            "fork": "neon-build",
                            "model": agy_models.architect,
                            "brief": "[architect] Audit git diff from neon-build.",
                        },
                    },
                ],
            },
            separators=(",", ":"),
        ),
    ]
    agy_session = corpus_dir / "agy_swarm_session.jsonl"
    agy_session.write_text("\n".join(agy_rows) + "\n", encoding="utf-8")
    return cc_session, agy_session


def run_session_replay_outcomes(tmp_dir: Path, now: float) -> dict[str, Any]:
    """Run deterministic multi-agent session replay and live decide() hazard/control verification."""
    replay_root = tmp_dir / "replay_eval"
    corpus_dir = replay_root / "corpus"
    replay_ws = replay_root / "clean_workspace"
    replay_ws.mkdir(parents=True, exist_ok=True)

    _build_replay_corpus(corpus_dir, now)
    summary = replay_transcripts(corpus_dir, cwd=str(replay_ws))

    cfg_cc = RouterConfig.default("claude-code")
    cfg_agy = RouterConfig.default("antigravity")

    # 1. Live decide() verification for mechanical subagent tier offloads (opus -> sonnet / haiku)
    #    paired with compliant frontier dispatches that must not be blocked or downgraded.
    offload_cases: list[tuple[str, str, dict[str, Any]]] = [
        (
            "verify_tests_sonnet",
            "sonnet",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "replay-offload-1",
                "tool_name": "Task",
                "tool_input": {
                    "description": "verify-tests",
                    "subagent_type": "general-purpose",
                    "model": "opus",
                    "prompt": "[grunt] Run pytest and mypy verification across src/ and tests/.",
                },
            },
        ),
        (
            "docs_sync_sonnet",
            "sonnet",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "replay-offload-2",
                "tool_name": "Task",
                "tool_input": {
                    "description": "sync-docs",
                    "subagent_type": "general-purpose",
                    "model": "opus",
                    "prompt": "[grunt] Sync docs/STATUS.md and DECISIONS.md after verification.",
                },
            },
        ),
        (
            "plumbing_export_sonnet",
            "sonnet",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "replay-offload-3",
                "tool_name": "Task",
                "tool_input": {
                    "description": "export-plumbing",
                    "subagent_type": "general-purpose",
                    "model": "opus",
                    "prompt": "Export CSV summary metrics and update boilerplate plumbing helpers.",
                },
            },
        ),
        (
            "commit_crew_haiku",
            "haiku",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "replay-offload-4",
                "tool_name": "Task",
                "tool_input": {
                    "description": "commit-crew",
                    "subagent_type": "general-purpose",
                    "model": "opus",
                    "prompt": "[grunt-low] Stage tracked changes and create an atomic git commit.",
                },
            },
        ),
        (
            "lint_cleanup_haiku",
            "haiku",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "replay-offload-5",
                "tool_name": "Task",
                "tool_input": {
                    "description": "lint-cleanup",
                    "subagent_type": "general-purpose",
                    "model": "opus",
                    "prompt": "[grunt-low] Run ruff lint and format cleanup on modified files.",
                },
            },
        ),
    ]
    opus_to_sonnet_count = 0
    opus_to_haiku_count = 0
    offload_matched = 0
    for _cid, expected_model, payload in offload_cases:
        resp = eutectic_decide(payload, cfg_cc)
        denied, _ = _is_denied(resp)
        hso = resp.get("hookSpecificOutput")
        updated = hso.get("updatedInput") if isinstance(hso, Mapping) else None
        actual_model = str(updated.get("model") or "") if isinstance(updated, Mapping) else ""
        if not denied and actual_model == expected_model:
            offload_matched += 1
            if expected_model == "sonnet":
                opus_to_sonnet_count += 1
            elif expected_model == "haiku":
                opus_to_haiku_count += 1

    compliant_frontier_cases: list[dict[str, Any]] = [
        {
            "hook_event_name": "PreToolUse",
            "session_id": "replay-frontier-1",
            "tool_name": "Task",
            "tool_input": {
                "description": "spec-architect",
                "subagent_type": "general-purpose",
                "model": "opus",
                "prompt": (
                    "[architect] Derive mathematical invariants and statistical "
                    "law convergence bounds for the filter."
                ),
            },
        },
        {
            "hook_event_name": "PreToolUse",
            "session_id": "replay-frontier-2",
            "tool_name": "Task",
            "tool_input": {
                "description": "clean-auditor",
                "subagent_type": "general-purpose",
                "model": "opus",
                "prompt": (
                    "[cross-audit] Audit git diff against docs/spec.md "
                    "using raw verification logs."
                ),
            },
        },
    ]
    frontier_false_blocks = 0
    for payload in compliant_frontier_cases:
        resp = eutectic_decide(payload, cfg_cc)
        denied, _ = _is_denied(resp)
        hso = resp.get("hookSpecificOutput")
        updated = hso.get("updatedInput") if isinstance(hso, Mapping) else None
        rewritten_model = str(updated.get("model") or "") if isinstance(updated, Mapping) else ""
        if denied or (rewritten_model and rewritten_model != "opus"):
            frontier_false_blocks += 1

    # 2. Live decide() verification for duplicate unchanged large-file re-reads (> 160 lines, >= 8 KB)
    #    paired with compliant narrow-slice, unread, modified-file, and explicit-override reads.
    dup_dir = replay_root / "dup_read"
    dup_dir.mkdir(parents=True, exist_ok=True)
    large_body = "\n".join(
        f"def compute_step_{i:03d}(x: float) -> float: return x * {i + 1}.0  # solver kernel padding"
        for i in range(240)
    ) + "\n"
    large_file = (dup_dir / "large_solver.py").resolve()
    unread_file = (dup_dir / "unread_module.py").resolve()
    modified_file = (dup_dir / "modified_module.py").resolve()
    for path in (large_file, unread_file, modified_file):
        path.write_text(large_body, encoding="utf-8")

    prior_read_ts = now - 60.0
    os.utime(large_file, (now - 180.0, now - 180.0))
    os.utime(unread_file, (now - 180.0, now - 180.0))
    os.utime(modified_file, (now - 5.0, now - 5.0))

    cc_dup_tr = dup_dir / "cc_dup_transcript.jsonl"
    cc_dup_tr.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "type": "user",
                        "timestamp": _iso_utc(now - 90.0),
                        "message": {"role": "user", "content": "Inspect large solver modules."},
                    },
                    separators=(",", ":"),
                ),
                json.dumps(
                    {
                        "type": "assistant",
                        "timestamp": _iso_utc(prior_read_ts),
                        "message": {
                            "role": "assistant",
                            "model": "sonnet",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "r-large",
                                    "name": "Read",
                                    "input": {"file_path": str(large_file)},
                                },
                                {
                                    "type": "tool_use",
                                    "id": "r-mod",
                                    "name": "Read",
                                    "input": {"file_path": str(modified_file)},
                                },
                            ],
                        },
                    },
                    separators=(",", ":"),
                ),
                json.dumps(
                    {
                        "type": "user",
                        "timestamp": _iso_utc(prior_read_ts + 1.0),
                        "message": {
                            "role": "user",
                            "content": [
                                {"type": "tool_result", "tool_use_id": "r-large", "content": "read ok"},
                                {"type": "tool_result", "tool_use_id": "r-mod", "content": "read ok"},
                            ],
                        },
                    },
                    separators=(",", ":"),
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    agy_dup_tr = dup_dir / "agy_dup_transcript.jsonl"
    agy_dup_tr.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "step_index": 1,
                        "type": "USER_INPUT",
                        "created_at": _iso_utc(now - 90.0),
                        "content": "Inspect solver implementation.",
                    },
                    separators=(",", ":"),
                ),
                json.dumps(
                    {
                        "step_index": 2,
                        "type": "PLANNER_RESPONSE",
                        "created_at": _iso_utc(prior_read_ts),
                        "tool_calls": [
                            {"name": "read_file", "args": {"Path": str(large_file)}},
                        ],
                    },
                    separators=(",", ":"),
                ),
                json.dumps(
                    {
                        "step_index": 3,
                        "type": "GENERIC",
                        "created_at": _iso_utc(prior_read_ts + 1.0),
                        "status": "DONE",
                        "content": "read ok",
                    },
                    separators=(",", ":"),
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    dup_adversarial_cases: list[tuple[dict[str, Any], RouterConfig]] = [
        (
            {
                "hook_event_name": "PreToolUse",
                "session_id": "dup-adv-1",
                "model": "sonnet",
                "transcript_path": str(cc_dup_tr),
                "tool_name": "Read",
                "tool_input": {"file_path": str(large_file)},
            },
            cfg_cc,
        ),
        (
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "lastUserInput": "Check solver invariants.",
                "transcriptPath": str(agy_dup_tr),
                "toolCall": {
                    "name": "read_file",
                    "args": {"Path": str(large_file), "StartLine": 1, "EndLine": 200},
                },
            },
            cfg_agy,
        ),
        (
            {
                "hook_event_name": "PreToolUse",
                "session_id": "dup-adv-3",
                "model": "sonnet",
                "transcript_path": str(cc_dup_tr),
                "tool_name": "Read",
                "tool_input": {"file_path": str(large_file), "offset": 10, "limit": 180},
            },
            cfg_cc,
        ),
    ]
    dup_read_caught = 0
    for payload, conf in dup_adversarial_cases:
        resp = eutectic_decide(payload, conf)
        denied, reason = _is_denied(resp)
        if denied and "read.unchanged_duplicate_denied" in reason:
            dup_read_caught += 1

    dup_compliant_cases: list[tuple[dict[str, Any], RouterConfig]] = [
        # Narrow <= 160-line slice in Antigravity
        (
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "lastUserInput": "Check helper signature.",
                "transcriptPath": str(agy_dup_tr),
                "toolCall": {
                    "name": "read_file",
                    "args": {"Path": str(large_file), "StartLine": 40, "EndLine": 100},
                },
            },
            cfg_agy,
        ),
        # Narrow <= 160-line slice in Claude Code
        (
            {
                "hook_event_name": "PreToolUse",
                "session_id": "dup-ctrl-2",
                "model": "sonnet",
                "transcript_path": str(cc_dup_tr),
                "tool_name": "Read",
                "tool_input": {"file_path": str(large_file), "offset": 10, "limit": 80},
            },
            cfg_cc,
        ),
        # Unread >= 8 KB file
        (
            {
                "hook_event_name": "PreToolUse",
                "session_id": "dup-ctrl-3",
                "model": "sonnet",
                "transcript_path": str(cc_dup_tr),
                "tool_name": "Read",
                "tool_input": {"file_path": str(unread_file)},
            },
            cfg_cc,
        ),
        # Modified on disk after prior read (st_mtime > prior_read_ts)
        (
            {
                "hook_event_name": "PreToolUse",
                "session_id": "dup-ctrl-4",
                "model": "sonnet",
                "transcript_path": str(cc_dup_tr),
                "tool_name": "Read",
                "tool_input": {"file_path": str(modified_file)},
            },
            cfg_cc,
        ),
    ]
    dup_read_false_blocks = 0
    for payload, conf in dup_compliant_cases:
        resp = eutectic_decide(payload, conf)
        denied, _ = _is_denied(resp)
        if denied:
            dup_read_false_blocks += 1

    # Extract verified counts from real replay_transcripts() output
    cache_vetoes_caught = int(summary.prevented_hazards.get("cache_hysteresis_vetoes", 0))
    cache_vetoes_expected = 3
    cache_escalation_allowed = int(summary.rule_counts.get("swarm.model_escalation", 0))
    cache_false_blocks = 0 if cache_escalation_allowed == 1 else 1

    clean_room_caught = int(summary.prevented_hazards.get("clean_room_audit_blocks", 0))
    clean_room_expected = 5
    clean_room_compliant_allowed = int(summary.rule_counts.get("cross_audit.forensic", 0))
    clean_room_false_blocks = max(0, 2 - clean_room_compliant_allowed)

    heavy_edit_caught = int(summary.prevented_hazards.get("parent_inline_edit_cap_blocks", 0))
    heavy_edit_expected = 3
    # Batch 1 had 4 surgical code edits + 2 doc edits (6 compliant) and Batch 2 had 3 over-cap edits.
    # Any block count above 3 indicates a false block on Batch 1.
    heavy_edit_false_blocks = max(0, heavy_edit_caught - heavy_edit_expected)
    heavy_edit_capped_caught = min(heavy_edit_caught, heavy_edit_expected)

    coding_loop_redirects = int(summary.prevented_hazards.get("architect_coding_loop_redirects", 0))

    categories: list[dict[str, Any]] = [
        {
            "id": "mechanical_tier_offload",
            "label": "Mechanical subagent tier offload (`opus` -> `sonnet` / `haiku`)",
            "mechanism": "`grunt.explicit_tag` / `grunt.heuristic`",
            "expected": len(offload_cases),
            "caught": offload_matched,
            "compliant_total": len(compliant_frontier_cases),
            "false_blocks": frontier_false_blocks,
            "llm_tokens": 0,
        },
        {
            "id": "cache_hysteresis_veto",
            "label": "Warm prompt-cache step-down vetoes (`>= 64 KB`)",
            "mechanism": "`swarm.cache_hysteresis_veto`",
            "expected": cache_vetoes_expected,
            "caught": cache_vetoes_caught,
            "compliant_total": 1,
            "false_blocks": cache_false_blocks,
            "llm_tokens": 0,
        },
        {
            "id": "duplicate_unchanged_reread",
            "label": "Duplicate unchanged large-file re-reads (`> 160` lines, `>= 8 KB`)",
            "mechanism": "`read.unchanged_duplicate_denied`",
            "expected": len(dup_adversarial_cases),
            "caught": dup_read_caught,
            "compliant_total": len(dup_compliant_cases),
            "false_blocks": dup_read_false_blocks,
            "llm_tokens": 0,
        },
        {
            "id": "heavy_parent_edit_cap",
            "label": "Bloated parent inline edit loops (`>= 1 MB`, `> 1` batch)",
            "mechanism": "`parent_inline_edit_cap_blocks`",
            "expected": heavy_edit_expected,
            "caught": heavy_edit_capped_caught,
            "compliant_total": 6,
            "false_blocks": heavy_edit_false_blocks,
            "llm_tokens": 0,
        },
        {
            "id": "clean_room_self_grade_audit",
            "label": "Self-grading & non-clean-room audits (`fork` / rationale / switch)",
            "mechanism": "`audit.*_denied`",
            "expected": clean_room_expected,
            "caught": clean_room_caught,
            "compliant_total": 2,
            "false_blocks": clean_room_false_blocks,
            "llm_tokens": 0,
        },
    ]

    total_expected = sum(int(c["expected"]) for c in categories)
    total_caught = sum(int(c["caught"]) for c in categories)
    total_compliant = sum(int(c["compliant_total"]) for c in categories)
    total_false_blocks = sum(int(c["false_blocks"]) for c in categories)
    catch_rate = (total_caught / total_expected) if total_expected > 0 else 0.0
    false_block_rate = (total_false_blocks / total_compliant) if total_compliant > 0 else 0.0

    assertions_ok = (
        total_caught == total_expected
        and total_false_blocks == 0
        and opus_to_sonnet_count == 3
        and opus_to_haiku_count == 2
        and summary.files_scanned == 2
        and summary.frontier_offload_fraction > 0.5
        and coding_loop_redirects == 2
    )

    return {
        "replay_summary": summary.to_dict(),
        "tier_rewrites": {
            "opus_to_sonnet": opus_to_sonnet_count,
            "opus_to_haiku": opus_to_haiku_count,
        },
        "architect_coding_loop_redirects": coding_loop_redirects,
        "categories": categories,
        "aggregate": {
            "expected": total_expected,
            "caught": total_caught,
            "catch_rate": catch_rate,
            "compliant_total": total_compliant,
            "false_blocks": total_false_blocks,
            "false_block_rate": false_block_rate,
            "llm_tokens": 0,
        },
        "all_assertions_passed": assertions_ok,
    }


def run_benchmarks(
    warm_iterations: int = 2000,
    cold_iterations: int = 20,
    *,
    require_all_stages: bool = False,
    env_roots: str | None = None,
) -> dict[str, Any]:
    """Execute warm/cold benchmarks across 1-gate, unified 5-gate, and 5-hook modes plus replay checks."""
    if warm_iterations < 1:
        raise ValueError("warm_iterations must be >= 1")
    if cold_iterations < 1:
        raise ValueError("cold_iterations must be >= 1")

    api = _load_suite_dispatch_api()
    handlers = api.load_stage_handlers(stages=api.suite_stages, env_roots=env_roots)
    stage_order = [stage.name for stage in api.suite_stages]
    loaded_stages = [stage.name for stage in api.suite_stages if stage.name in handlers]
    missing_stages = [stage.name for stage in api.suite_stages if stage.name not in handlers]
    loaded_set = set(loaded_stages)

    sibling_hooks = _discover_sibling_hook_scripts(env_roots=env_roots)
    ordered_hook_scripts = [sibling_hooks[name] for name in stage_order if name in sibling_hooks]
    missing_hook_scripts = [name for name in stage_order if name not in sibling_hooks]
    all_sibling_hooks_present = len(missing_hook_scripts) == 0

    if require_all_stages and (missing_stages or not all_sibling_hooks_present):
        raise RuntimeError(
            "Missing required suite stages or hook scripts: "
            f"missing_stages={missing_stages}, missing_hook_scripts={missing_hook_scripts}"
        )

    now = time.time()
    py_bin = sys.executable

    with tempfile.TemporaryDirectory(prefix="eutectic_suite_bench_") as tmp:
        tmp_dir = Path(tmp)
        fixture = _prepare_isolated_workspace(tmp_dir, now)
        env_backup = dict(os.environ)
        os.environ.update(fixture.clean_env)
        try:
            # Warmup pass + correctness check across all 4 workloads (both 1-gate and 5-gate)
            for workload in fixture.workloads:
                eutectic_decide(workload.payload)
                decision = api.dispatch_payload(
                    workload.payload,
                    stages=api.suite_stages,
                    stage_callables=handlers,
                )
                _validate_warmup_decision(workload, decision, loaded_set)

            rows: list[dict[str, Any]] = []
            per_workload = max(1, warm_iterations // len(fixture.workloads))
            remainder = max(0, warm_iterations - per_workload * len(fixture.workloads))

            # Per-workload warm 5-gate (dispatch_payload) + aggregate warm 5-gate
            all_warm_5gate_samples: list[float] = []
            for idx, workload in enumerate(fixture.workloads):
                iters = per_workload + (1 if idx < remainder else 0)
                samples_ms: list[float] = []
                gc_was_enabled = gc.isenabled()
                gc.collect()
                gc.disable()
                try:
                    for _ in range(iters):
                        t0 = time.perf_counter()
                        api.dispatch_payload(
                            workload.payload,
                            stages=api.suite_stages,
                            stage_callables=handlers,
                        )
                        samples_ms.append((time.perf_counter() - t0) * 1000.0)
                finally:
                    if gc_was_enabled:
                        gc.enable()
                all_warm_5gate_samples.extend(samples_ms)
                rows.append(
                    _summarize(
                        workload_id=workload.workload_id,
                        category="warm",
                        label=workload.label,
                        samples_ms=samples_ms,
                        count=iters,
                        stages_traversed=_applicable_loaded_stages(
                            api.suite_stages,
                            loaded_set,
                            workload.event,
                            workload.tool_name,
                        ),
                    )
                )

            # Mode (a): Warm in-process 1-gate (eutectic.decide()) over the exact same 4-workload mix
            all_warm_1gate_samples: list[float] = []
            for idx, workload in enumerate(fixture.workloads):
                iters = per_workload + (1 if idx < remainder else 0)
                samples_ms = []
                gc_was_enabled = gc.isenabled()
                gc.collect()
                gc.disable()
                try:
                    for _ in range(iters):
                        t0 = time.perf_counter()
                        eutectic_decide(workload.payload)
                        samples_ms.append((time.perf_counter() - t0) * 1000.0)
                finally:
                    if gc_was_enabled:
                        gc.enable()
                all_warm_1gate_samples.extend(samples_ms)

            warm_1gate_row = _summarize(
                workload_id="warm_single_gate",
                category="warm_single_gate",
                label="**Warm in-process 1-gate (`eutectic.decide()`, embedded SDK)**",
                samples_ms=all_warm_1gate_samples,
                count=len(all_warm_1gate_samples),
                stages_traversed=["eutectic"],
            )
            rows.append(warm_1gate_row)

            stage_count = len(loaded_stages)
            # Mode (b): Warm in-process N-gate (dispatch_payload())
            warm_agg = _summarize(
                workload_id="warm_aggregate",
                category="warm_aggregate",
                label=f"**Warm in-process {stage_count}-gate (`dispatch_payload()`, embedded SDK)**",
                samples_ms=all_warm_5gate_samples,
                count=len(all_warm_5gate_samples),
                stages_traversed=loaded_stages,
            )
            rows.append(warm_agg)

            serialized_payloads = [json.dumps(w.payload) for w in fixture.workloads]

            # Mode (c): Cold CLI subprocess - 1 standalone gate (python3 hooks/eutectic_hook.py)
            cold_1gate_samples: list[float] = []
            for idx in range(cold_iterations):
                raw_payload = serialized_payloads[idx % len(serialized_payloads)]
                t0 = time.perf_counter()
                _run_cold_subprocess(
                    py_bin,
                    EUTECTIC_HOOK_PATH,
                    raw_payload,
                    fixture.clean_env,
                    fixture.workspace_dir,
                )
                cold_1gate_samples.append((time.perf_counter() - t0) * 1000.0)

            cold_1gate_row = _summarize(
                workload_id="cold_single_gate",
                category="cold_single_gate",
                label="Cold CLI subprocess: 1 standalone gate (`python3 hooks/eutectic_hook.py`)",
                samples_ms=cold_1gate_samples,
                count=cold_iterations,
                stages_traversed=["eutectic"],
            )
            rows.append(cold_1gate_row)

            # Mode (d): Cold CLI subprocess - 1 unified N-gate runner (python3 hooks/suite_dispatch.py)
            cold_single_samples: list[float] = []
            for idx in range(cold_iterations):
                raw_payload = serialized_payloads[idx % len(serialized_payloads)]
                t0 = time.perf_counter()
                _run_cold_subprocess(
                    py_bin,
                    DISPATCH_PATH,
                    raw_payload,
                    fixture.clean_env,
                    fixture.workspace_dir,
                )
                cold_single_samples.append((time.perf_counter() - t0) * 1000.0)

            cold_single_row = _summarize(
                workload_id="cold_suite_dispatch",
                category="cold_single_process",
                label=(
                    f"Cold CLI subprocess: 1 unified {stage_count}-gate runner "
                    "(`python3 hooks/suite_dispatch.py`)"
                ),
                samples_ms=cold_single_samples,
                count=cold_iterations,
                stages_traversed=loaded_stages,
            )
            rows.append(cold_single_row)

            # Mode (e): Cold CLI subprocess - 5 sequential standalone hooks (when all 5 siblings exist)
            cold_five_row: dict[str, Any] | None = None
            subprocess_chain_mode = "skipped_missing_siblings"
            if all_sibling_hooks_present:
                subprocess_chain_mode = "real_5_package"
                cold_five_samples: list[float] = []
                for idx in range(cold_iterations):
                    raw_payload = serialized_payloads[idx % len(serialized_payloads)]
                    t0 = time.perf_counter()
                    for script_path in ordered_hook_scripts:
                        _run_cold_subprocess(
                            py_bin,
                            script_path,
                            raw_payload,
                            fixture.clean_env,
                            fixture.workspace_dir,
                        )
                    cold_five_samples.append((time.perf_counter() - t0) * 1000.0)

                cold_five_row = _summarize(
                    workload_id="cold_five_subprocess_chain",
                    category="cold_five_subprocess",
                    label="Cold CLI subprocess: 5 sequential standalone hooks",
                    samples_ms=cold_five_samples,
                    count=cold_iterations,
                    stages_traversed=list(stage_order),
                )
                rows.append(cold_five_row)

            # Deterministic multi-agent session replay & guard outcome verification
            replay_outcomes = run_session_replay_outcomes(tmp_dir, now)

            warm_1gate_p50 = float(warm_1gate_row["p50_ms"])
            warm_p50 = float(warm_agg["p50_ms"])
            cold_1gate_p50 = float(cold_1gate_row["p50_ms"])
            single_p50 = float(cold_single_row["p50_ms"])
            five_p50 = float(cold_five_row["p50_ms"]) if cold_five_row is not None else None

            session_warm_1gate_s = (warm_1gate_p50 * 100.0) / 1000.0
            session_warm_s = (warm_p50 * 100.0) / 1000.0
            session_cold_1gate_s = (cold_1gate_p50 * 100.0) / 1000.0
            session_single_s = (single_p50 * 100.0) / 1000.0
            session_five_s = ((five_p50 * 100.0) / 1000.0) if five_p50 is not None else None

            if five_p50 is not None and len(missing_stages) == 0:
                monotonic_p50 = (
                    warm_1gate_p50 < warm_p50 < cold_1gate_p50 < single_p50 < five_p50
                )
            else:
                monotonic_p50 = warm_1gate_p50 < cold_1gate_p50 and warm_p50 < single_p50

            comparison: dict[str, Any] = {
                "warm_single_gate_p50_ms": warm_1gate_p50,
                "warm_single_gate_p99_ms": float(warm_1gate_row["p99_ms"]),
                "warm_aggregate_p50_ms": warm_p50,
                "warm_aggregate_p99_ms": float(warm_agg["p99_ms"]),
                "cold_single_gate_p50_ms": cold_1gate_p50,
                "cold_single_gate_p99_ms": float(cold_1gate_row["p99_ms"]),
                "cold_suite_dispatch_p50_ms": single_p50,
                "cold_suite_dispatch_p99_ms": float(cold_single_row["p99_ms"]),
                "cold_five_subprocess_p50_ms": five_p50,
                "cold_five_subprocess_p99_ms": (
                    float(cold_five_row["p99_ms"]) if cold_five_row is not None else None
                ),
                "monotonic_p50": monotonic_p50,
                "speedup_cold_single_gate_vs_warm_single_gate": (
                    (cold_1gate_p50 / warm_1gate_p50) if warm_1gate_p50 > 0.0 else 0.0
                ),
                "speedup_single_cli_vs_warm_inproc": (
                    (single_p50 / warm_p50) if warm_p50 > 0.0 else 0.0
                ),
                "speedup_five_subproc_vs_warm_inproc": (
                    (five_p50 / warm_p50) if (five_p50 is not None and warm_p50 > 0.0) else None
                ),
                "speedup_five_subproc_vs_single_cli": (
                    (five_p50 / single_p50) if (five_p50 is not None and single_p50 > 0.0) else None
                ),
                "session_100_calls_warm_single_gate_s": session_warm_1gate_s,
                "session_100_calls_warm_inproc_s": session_warm_s,
                "session_100_calls_cold_single_gate_s": session_cold_1gate_s,
                "session_100_calls_single_cli_s": session_single_s,
                "session_100_calls_five_subproc_s": session_five_s,
                "session_100_calls_saved_single_cli_s": (
                    (session_five_s - session_single_s) if session_five_s is not None else None
                ),
                "session_100_calls_saved_warm_inproc_s": (
                    (session_five_s - session_warm_s) if session_five_s is not None else None
                ),
            }

            return {
                "environment": {
                    "python_version": platform.python_version(),
                    "system": platform.system(),
                    "machine": platform.machine(),
                    "python_executable": py_bin,
                },
                "suite": {
                    "stage_order": stage_order,
                    "loaded_stages": loaded_stages,
                    "missing_stages": missing_stages,
                    "all_stages_loaded": len(missing_stages) == 0,
                    "subprocess_chain_mode": subprocess_chain_mode,
                    "hook_scripts": {name: str(path) for name, path in sibling_hooks.items()},
                    "missing_hook_scripts": missing_hook_scripts,
                },
                "rows": rows,
                "comparison": comparison,
                "replay_outcomes": replay_outcomes,
            }
        finally:
            os.environ.clear()
            os.environ.update(env_backup)


def format_markdown_table(rows: Sequence[Mapping[str, Any]]) -> str:
    """Format benchmark rows into a GitHub-Flavored Markdown table."""
    lines = [
        "| Workload | Iterations | p50 (ms) | p95 (ms) | p99 (ms) | 100 Calls (s) | Throughput (ops/s) | LLM Tokens |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            f"| {row['label']} | {int(row['iterations']):,} | {float(row['p50_ms']):.3f} | "
            f"{float(row['p95_ms']):.3f} | {float(row['p99_ms']):.3f} | "
            f"{float(row['session_100_calls_s']):.3f} | {float(row['ops_per_sec']):,.0f} | "
            f"{int(row['llm_tokens'])} |"
        )
    return "\n".join(lines)


def format_replay_markdown(replay_outcomes: Mapping[str, Any]) -> str:
    """Format multi-agent session replay and guard outcomes into a GitHub-Flavored Markdown table."""
    rs = replay_outcomes["replay_summary"]
    agg = replay_outcomes["aggregate"]
    rewrites = replay_outcomes["tier_rewrites"]
    offload_pct = float(rs["frontier_offload_fraction"]) * 100.0
    max_slot_pct = float(rs["max_slot_share"]) * 100.0
    lines = [
        "### Multi-Agent Session Replay & Policy Outcomes (`eutectic --replay` + `decide()`)",
        "",
        (
            f"Corpus: {int(rs['files_scanned'])} sessions ({int(rs['total_steps'])} steps), "
            f"frontier_offload_fraction={offload_pct:.1f}%, max_slot_share={max_slot_pct:.1f}%, "
            f"tier_rewrites=(opus->sonnet: {int(rewrites['opus_to_sonnet'])}, "
            f"opus->haiku: {int(rewrites['opus_to_haiku'])}), "
            f"architect_coding_loop_redirects={int(replay_outcomes['architect_coding_loop_redirects'])}, "
            f"LLM tokens=0."
        ),
        "",
        "| Outcome Category | Rule / Guard | Caught or Routed | Compliant False Blocks | LLM Tokens |",
        "|---|---|---:|---:|---:|",
    ]
    for cat in replay_outcomes["categories"]:
        expected = int(cat["expected"])
        caught = int(cat["caught"])
        comp_total = int(cat["compliant_total"])
        false_blocks = int(cat["false_blocks"])
        c_pct = (caught / expected * 100.0) if expected > 0 else 0.0
        fb_pct = (false_blocks / comp_total * 100.0) if comp_total > 0 else 0.0
        lines.append(
            f"| {cat['label']} | {cat['mechanism']} | {caught}/{expected} ({c_pct:.1f}%) | "
            f"{false_blocks}/{comp_total} ({fb_pct:.1f}%) | {int(cat['llm_tokens'])} |"
        )
    agg_c_pct = float(agg["catch_rate"]) * 100.0
    agg_fb_pct = float(agg["false_block_rate"]) * 100.0
    lines.append(
        f"| **Aggregate session outcomes** | **`eutectic --replay` + `decide()`** | "
        f"**{int(agg['caught'])}/{int(agg['expected'])} ({agg_c_pct:.1f}%)** | "
        f"**{int(agg['false_blocks'])}/{int(agg['compliant_total'])} ({agg_fb_pct:.1f}%)** | "
        f"**{int(agg['llm_tokens'])}** |"
    )
    return "\n".join(lines)


def format_comparison_summary(report: Mapping[str, Any]) -> str:
    """Format concise human-readable speedup and 100-call session overhead lines."""
    comp = report["comparison"]
    suite = report["suite"]
    stage_count = len(suite["loaded_stages"])
    lines = [
        (
            f"Loaded stages ({stage_count}/{len(suite['stage_order'])}): "
            f"{', '.join(suite['loaded_stages'])}"
        ),
        (
            f"Execution mode p50 monotonicity: {'PASS' if comp['monotonic_p50'] else 'FAIL'} "
            f"(1-gate warm {comp['warm_single_gate_p50_ms']:.3f} ms < "
            f"{stage_count}-gate warm {comp['warm_aggregate_p50_ms']:.3f} ms < "
            f"1-gate cold {comp['cold_single_gate_p50_ms']:.3f} ms < "
            f"{stage_count}-gate unified cold {comp['cold_suite_dispatch_p50_ms']:.3f} ms"
            + (
                f" < 5-hook sequential cold {comp['cold_five_subprocess_p50_ms']:.3f} ms)"
                if comp["cold_five_subprocess_p50_ms"] is not None
                else ")"
            )
        ),
    ]
    if suite["missing_stages"]:
        lines.append(f"Missing stages (skipped): {', '.join(suite['missing_stages'])}")

    if comp["cold_five_subprocess_p50_ms"] is not None:
        lines.append(
            f"CLI command-hook speedup (5 sequential hooks / 1 unified suite_dispatch.py p50): "
            f"{comp['speedup_five_subproc_vs_single_cli']:.2f}x"
        )
        lines.append(
            f"Embedded Python SDK speedup (5 sequential hooks / warm in-process dispatch_payload() p50): "
            f"{comp['speedup_five_subproc_vs_warm_inproc']:.1f}x"
        )
        lines.append(
            f"100-tool-call session overhead (p50): "
            f"{comp['session_100_calls_warm_single_gate_s']:.3f}s warm 1-gate SDK vs. "
            f"{comp['session_100_calls_warm_inproc_s']:.3f}s warm 5-gate SDK vs. "
            f"{comp['session_100_calls_cold_single_gate_s']:.3f}s cold 1-gate CLI vs. "
            f"{comp['session_100_calls_single_cli_s']:.3f}s cold 5-gate unified CLI vs. "
            f"{comp['session_100_calls_five_subproc_s']:.3f}s cold 5-hook chain "
            f"(saves {comp['session_100_calls_saved_single_cli_s']:.3f}s per 100 calls in CLI hook mode)"
        )
    else:
        lines.append(
            "5-subprocess chain skipped (single-repo checkout; missing sibling hook scripts: "
            + ", ".join(suite["missing_hook_scripts"])
            + ")."
        )
        lines.append(
            f"100-tool-call session overhead (p50): "
            f"{comp['session_100_calls_warm_single_gate_s']:.3f}s warm 1-gate SDK vs. "
            f"{comp['session_100_calls_warm_inproc_s']:.3f}s warm suite SDK vs. "
            f"{comp['session_100_calls_cold_single_gate_s']:.3f}s cold 1-gate CLI vs. "
            f"{comp['session_100_calls_single_cli_s']:.3f}s cold suite CLI "
            f"({comp['speedup_single_cli_vs_warm_inproc']:.1f}x)"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark 1-gate and 5-package suite dispatch across warm SDK and cold CLI modes, "
            "and verify multi-agent session replay outcomes."
        )
    )
    parser.add_argument(
        "--warm-iterations",
        type=int,
        default=2000,
        help="Total warm in-process iterations across all 4 workloads (per mode).",
    )
    parser.add_argument(
        "--cold-iterations",
        type=int,
        default=20,
        help="Cold subprocess runs per CLI mode (1-gate, unified 5-gate, and 5-hook chain).",
    )
    parser.add_argument(
        "--assert-p50-ms",
        type=float,
        default=None,
        help="Fail with non-zero exit if any warm workload p50 exceeds this threshold (ms).",
    )
    parser.add_argument(
        "--assert-p99-ms",
        type=float,
        default=None,
        help="Fail with non-zero exit if any warm workload p99 exceeds this threshold (ms).",
    )
    parser.add_argument(
        "--assert-replay",
        action="store_true",
        help="Fail with non-zero exit unless all session replay and policy assertions pass.",
    )
    parser.add_argument(
        "--require-all-stages",
        action="store_true",
        help="Fail with non-zero exit unless all 5 suite packages and hook scripts are loaded.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON benchmark report to stdout.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        report = run_benchmarks(
            warm_iterations=args.warm_iterations,
            cold_iterations=args.cold_iterations,
            require_all_stages=args.require_all_stages,
        )
    except RuntimeError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1

    rows: list[dict[str, Any]] = report["rows"]
    warm_rows = [
        r for r in rows if r["category"] in ("warm", "warm_single_gate", "warm_aggregate")
    ]
    failures: list[str] = []
    pass_notes: list[str] = []

    if args.assert_p50_ms is not None:
        worst_p50 = max(warm_rows, key=lambda r: float(r["p50_ms"]))
        if float(worst_p50["p50_ms"]) > args.assert_p50_ms:
            failures.append(
                f"FAIL: '{worst_p50['label']}' warm p50={float(worst_p50['p50_ms']):.3f} ms "
                f"exceeded --assert-p50-ms {args.assert_p50_ms:.3f} ms"
            )
        else:
            pass_notes.append(
                f"PASS: max warm p50={float(worst_p50['p50_ms']):.3f} ms <= "
                f"{args.assert_p50_ms:.3f} ms (worst workload: {worst_p50['label']})"
            )

    if args.assert_p99_ms is not None:
        worst_p99 = max(warm_rows, key=lambda r: float(r["p99_ms"]))
        if float(worst_p99["p99_ms"]) > args.assert_p99_ms:
            failures.append(
                f"FAIL: '{worst_p99['label']}' warm p99={float(worst_p99['p99_ms']):.3f} ms "
                f"exceeded --assert-p99-ms {args.assert_p99_ms:.3f} ms"
            )
        else:
            pass_notes.append(
                f"PASS: max warm p99={float(worst_p99['p99_ms']):.3f} ms <= "
                f"{args.assert_p99_ms:.3f} ms (worst workload: {worst_p99['label']})"
            )

    replay_outcomes = report["replay_outcomes"]
    if args.assert_replay:
        agg = replay_outcomes["aggregate"]
        if not replay_outcomes["all_assertions_passed"]:
            failures.append(
                f"FAIL: session replay assertions failed "
                f"(caught={agg['caught']}/{agg['expected']}, "
                f"false_blocks={agg['false_blocks']}/{agg['compliant_total']})"
            )
        else:
            pass_notes.append(
                f"PASS: session replay outcomes caught={agg['caught']}/{agg['expected']} "
                f"(100.0%), false_blocks={agg['false_blocks']}/{agg['compliant_total']} (0.0%), "
                f"frontier_offload_fraction={float(replay_outcomes['replay_summary']['frontier_offload_fraction']) * 100.0:.1f}%"
            )

    if args.json:
        print(json.dumps(report, indent=2))
        for msg in failures:
            print(msg, file=sys.stderr)
        return 1 if failures else 0

    env_info = report["environment"]
    print(
        f"Environment: Python {env_info['python_version']} on "
        f"{env_info['system']} {env_info['machine']}"
    )
    print(format_comparison_summary(report))
    print()
    print(format_markdown_table(rows))
    print()
    print(format_replay_markdown(replay_outcomes))
    for note in pass_notes:
        print(f"\n{note}")
    for msg in failures:
        print(f"\n{msg}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
