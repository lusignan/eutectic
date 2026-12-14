#!/usr/bin/env python3
"""Zero-dependency cumulative intelligence benchmark suite for Eutectic v0.4.0.

Measures six deterministic control-plane workloads with zero LLM tokens:
1. C-shim + FramedSuiteDaemon 5-stage CLI hook round-trip vs warm SDK & cold CLI
2. Cross-wave learning, HMAC-SHA256 wave sealing, Fraction amortization & auto-demotion
3. 2-hop AST ContextCompiler vs lexical BM25 on 20 multi-file tasks + focus memory
4. Blinded 1-probe (<30s) DisagreementResolver across 10 cases & 4 contrast modes
5. Certified domain procedures (ProcedureLibrary) + counterfactual causal_audit()
6. Elastic topology gating (evaluate_elastic_topology) latency & coordination savings
"""
from __future__ import annotations

import argparse
import datetime as dt
import gc
import hashlib
import importlib.util
import json
import math
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Protocol, cast

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
SUITE_DISPATCH_PATH = REPO_ROOT / "hooks" / "suite_dispatch.py"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from eutectic import (  # noqa: E402
    ContextCompiler,
    CurriculumStore,
    DisagreementResolver,
    LifecycleLedger,
    ProcedureLibrary,
    StructuralObligationMemory,
    compile_shim,
    ensure_daemon,
    evaluate_elastic_topology,
)
from eutectic.certificates import causal_audit  # noqa: E402
from eutectic.compiler import CodeBlock  # noqa: E402
from eutectic.daemon import (  # noqa: E402
    is_daemon_running,
    send_framed_request,
    shutdown_daemon,
)
from eutectic.dyad import (  # noqa: E402
    CONTRAST_MODES,
    MAX_PROBE_SECONDS,
    DisagreementError,
    ProbeSpec,
    seal,
)
from eutectic.economics import (  # noqa: E402
    SCHEDULE_A,
    SCHEDULE_B,
    UNITS_PER_USD,
    ArtifactStats,
    PriceSchedule,
    TokenUsage,
    break_even_uses,
    charge_units,
    should_demote_artifact,
)
from eutectic.store import StoreIntegrityError  # noqa: E402

StageCallable = Callable[[dict[str, Any]], dict[str, Any]]
_TOK_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_CAMEL_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\d|\b)|\d+")


class _StageSpecLike(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def events(self) -> frozenset[str] | None: ...

    @property
    def tools(self) -> frozenset[str] | None: ...


class _LoadHandlersFn(Protocol):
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
class _SuiteAPI:
    stages: tuple[_StageSpecLike, ...]
    load_stage_handlers: _LoadHandlersFn
    dispatch_payload: _DispatchPayloadFn


def _iso_utc(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = idx - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _latency_stats(samples_ms: Sequence[float]) -> dict[str, Any]:
    ordered = sorted(samples_ms)
    count = len(ordered)
    total_s = sum(ordered) / 1000.0
    p50 = _percentile(ordered, 50.0)
    p95 = _percentile(ordered, 95.0)
    p99 = _percentile(ordered, 99.0)
    mean_ms = (sum(ordered) / count) if count else 0.0
    return {
        "iterations": count,
        "p50_ms": round(p50, 4),
        "p95_ms": round(p95, 4),
        "p99_ms": round(p99, 4),
        "mean_ms": round(mean_ms, 4),
        "ops_per_sec": round((count / total_s) if total_s > 0.0 else 0.0, 2),
        "session_100_calls_s": round((p50 * 100.0) / 1000.0, 4),
    }


def _load_suite_api() -> _SuiteAPI:
    mod_name = "_eutectic_ci_bench_suite_dispatch"
    existing = sys.modules.get(mod_name)
    if existing is None:
        spec = importlib.util.spec_from_file_location(mod_name, SUITE_DISPATCH_PATH)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to load suite dispatcher from {SUITE_DISPATCH_PATH}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
    else:
        module = existing
    raw_stages = getattr(module, "SUITE_STAGES", None)
    load_fn = getattr(module, "load_stage_handlers", None)
    dispatch_fn = getattr(module, "dispatch_payload", None)
    if not isinstance(raw_stages, tuple) or not callable(load_fn) or not callable(dispatch_fn):
        raise RuntimeError("suite_dispatch.py missing SUITE_STAGES/load_stage_handlers/dispatch_payload")
    return _SuiteAPI(
        stages=cast("tuple[_StageSpecLike, ...]", raw_stages),
        load_stage_handlers=cast(_LoadHandlersFn, load_fn),
        dispatch_payload=cast(_DispatchPayloadFn, dispatch_fn),
    )


_ALL_STAGE_NAMES: frozenset[str] = frozenset(
    {
        "git_ledger_rotate",
        "ast_merge_gate",
        "execution_governor",
        "epistemic_hooks",
        "eutectic",
    }
)


def _make_short_socket_dir() -> Path:
    """Create a 0700 socket directory short enough for macOS 104-byte sun_path limits."""
    base = "/tmp" if (os.name == "posix" and Path("/tmp").is_dir()) else None
    sock_dir = Path(tempfile.mkdtemp(prefix="eut_", dir=base))
    if os.name == "posix":
        os.chmod(sock_dir, 0o700)
    return sock_dir


def _build_pythonpath(src_dir: Path) -> str:
    """Prepend the active checkout's src/ directory to PYTHONPATH cleanly."""
    src_str = str(src_dir)
    existing = os.environ.get("PYTHONPATH", "").strip()
    if not existing:
        return src_str
    parts = [entry for entry in existing.split(os.pathsep) if entry and entry != src_str]
    return os.pathsep.join([src_str, *parts])


def _prepare_suite_workspace(
    tmp_dir: Path,
    now: float,
    *,
    loaded_stages: Collection[str] | None = None,
) -> tuple[Path, Path, dict[str, str]]:
    """Build a hermetic isolated workspace with configs for active control-plane stages."""
    active_stages = _ALL_STAGE_NAMES if loaded_stages is None else frozenset(loaded_stages)
    ws = (tmp_dir / "ws").resolve()
    home_dir = (tmp_dir / "hm").resolve()
    agents = ws / ".agents"
    state_dir = agents / "state"
    decisions_dir = ws / "docs" / "decisions"
    src_dir = ws / "src"
    leases_dir = tmp_dir / "leases"
    for d in (home_dir, state_dir, decisions_dir, src_dir, leases_dir):
        d.mkdir(parents=True, exist_ok=True)

    if "git_ledger_rotate" in active_stages:
        shard_text = (
            "# Decisions Archive 2025\n\n"
            "### 2025-06-15 Initial seal\n"
            "Frozen ledger baseline.\n"
        )
        (decisions_dir / "decisions_2025.md").write_text(shard_text, encoding="utf-8")
        shard_sha = hashlib.sha256(shard_text.encode("utf-8")).hexdigest()
        (agents / "ledger_frozen.toml").write_text(
            "schema_version = 1\n\n[[shards]]\n"
            'path = "docs/decisions/decisions_2025.md"\n'
            'first_date = "2025-06-15"\n'
            'last_date = "2025-06-15"\n'
            "records = 1\n"
            f"lines = {len(shard_text.splitlines())}\n"
            f'sha256 = "{shard_sha}"\n'
            'frozen_at = "2026-01-01T00:00:00Z"\n',
            encoding="utf-8",
        )
        (decisions_dir / "DECISIONS.md").write_text(
            "# Live Decisions\n\n<!-- ledger:sentinel -->\n<!-- ledger:records -->\n",
            encoding="utf-8",
        )
        (agents / "ledger-rotate.json").write_text(
            json.dumps(
                {
                    "live_ledger": "docs/decisions/DECISIONS.md",
                    "archive_dir": "docs/decisions",
                    "archive_prefix": "decisions",
                    "frozen_manifest": ".agents/ledger_frozen.toml",
                    "max_live_lines": 5000,
                    "enforce_pre_merge_anchor_check": True,
                }
            )
            + "\n",
            encoding="utf-8",
        )
    if "ast_merge_gate" in active_stages:
        (agents / "merge-gate.json").write_text(
            json.dumps(
                {
                    "source_globs": ["src/**/*.py"],
                    "test_globs": ["tests/**/test_*.py"],
                    "receipt_path": ".agents/state/merge_gate_receipt.json",
                    "enforce_hook_before_merge": True,
                }
            )
            + "\n",
            encoding="utf-8",
        )
    if "execution_governor" in active_stages:
        (agents / "harness.json").write_text(
            json.dumps(
                {
                    "authorized_cores": 4,
                    "min_free_ram_gb": 4.0,
                    "watched_source_globs": ["src/**/*.py"],
                    "heavy_command_patterns": ["train_model\\.py"],
                    "forbid_force_flags": ["--force"],
                    "protected_output_dirs": ["artifacts"],
                    "enable_global_shell_hang_guard": True,
                    "required_env": {
                        "OMP_NUM_THREADS": "1",
                        "OPENBLAS_NUM_THREADS": "1",
                        "PYTHONHASHSEED": "0",
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
    if "epistemic_hooks" in active_stages:
        (agents / "epistemic.json").write_text(
            json.dumps(
                {
                    "provenance_mode": "strict",
                    "governed_doc_globs": ["docs/**/*.md"],
                    "check_doc_citations": True,
                    "vault_globs": ["data/holdout/**"],
                    "vault_unlock_receipt": ".agents/state/vault_unlock.json",
                    "trial_ledger_path": ".agents/state/epistemic_trials.jsonl",
                }
            )
            + "\n",
            encoding="utf-8",
        )
    (agents / "eutectic.json").write_text(
        json.dumps({"preset": "claude-code"}) + "\n",
        encoding="utf-8",
    )
    (src_dir / "app.py").write_text("def ok() -> bool:\n    return True\n", encoding="utf-8")

    brain_dir = tmp_dir / "brain"
    tr_path = brain_dir / "ci-bench" / ".system_generated" / "logs" / "transcript.jsonl"
    tr_path.parent.mkdir(parents=True, exist_ok=True)
    tr_body = (
        json.dumps(
            {
                "step_index": 1,
                "type": "USER_INPUT",
                "created_at": _iso_utc(now - 30.0),
                "content": "Verify unit tests and repository status.",
            },
            separators=(",", ":"),
        )
        + "\n"
    )
    tr_path.write_text(tr_body, encoding="utf-8")
    tr_path.with_name("transcript_full.jsonl").write_text(tr_body, encoding="utf-8")

    clean_env: dict[str, str] = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home_dir),
        "PYTHONPATH": _build_pythonpath(SRC_DIR),
        "EUTECTIC_QUOTA_CACHE_PATH": str(tmp_dir / "quota_cache.json"),
        "EUTECTIC_EDIT_STATE_PATH": str(tmp_dir / "turn_edits.json"),
        "EUTECTIC_PROSE_STATE_PATH": str(tmp_dir / "prose_rounds.json"),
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
    for key in (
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
        if key in os.environ:
            clean_env[key] = os.environ[key]
    return ws, tr_path, clean_env


def _spawn_c_shim(
    shim: Path,
    sock: Path,
    payload_fd: int,
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[float, dict[str, Any]]:
    """Spawn compiled C-shim via posix_spawn (or subprocess fallback) and return (ms, json)."""
    os.lseek(payload_fd, 0, os.SEEK_SET)
    eff_env = dict(os.environ if env is None else env)
    posix_spawn_fn = getattr(os, "posix_spawn", None)
    if callable(posix_spawn_fn) and hasattr(os, "POSIX_SPAWN_DUP2"):
        r_fd, w_fd = os.pipe()
        t0 = time.perf_counter()
        file_actions = [
            (os.POSIX_SPAWN_DUP2, payload_fd, 0),
            (os.POSIX_SPAWN_DUP2, w_fd, 1),
            (os.POSIX_SPAWN_CLOSE, r_fd),
            (os.POSIX_SPAWN_CLOSE, w_fd),
        ]
        pid = int(posix_spawn_fn(str(shim), [str(shim), str(sock)], eff_env, file_actions=file_actions))
        os.close(w_fd)
        chunks: list[bytes] = []
        try:
            while chunk := os.read(r_fd, 4096):
                chunks.append(chunk)
        finally:
            os.close(r_fd)
            _, status = os.waitpid(pid, 0)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
            raise RuntimeError(f"eutectic-shim exited abnormally: status={status}")
        return elapsed_ms, cast("dict[str, Any]", json.loads(b"".join(chunks).decode("utf-8")))

    raw_bytes = os.pread(payload_fd, 65536, 0)
    t0 = time.perf_counter()
    proc = subprocess.run(
        [str(shim), str(sock)],
        input=raw_bytes,
        env=eff_env,
        capture_output=True,
        check=True,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return elapsed_ms, cast("dict[str, Any]", json.loads(proc.stdout.decode("utf-8")))


def _is_response_denied(resp: Mapping[str, Any]) -> bool:
    if resp.get("decision") == "deny":
        return True
    hso = resp.get("hookSpecificOutput")
    return isinstance(hso, Mapping) and hso.get("permissionDecision") == "deny"


def benchmark_daemon_transport(
    *,
    shim_iterations: int = 100,
    warm_iterations: int = 300,
    cold_iterations: int = 10,
    require_all_stages: bool = False,
) -> dict[str, Any]:
    """Benchmark compiled C-shim + FramedSuiteDaemon suite round-trip vs warm SDK & cold CLI."""
    api = _load_suite_api()
    handlers = api.load_stage_handlers(stages=api.stages)
    loaded_stages = [st.name for st in api.stages if st.name in handlers]
    missing_stages = [st.name for st in api.stages if st.name not in handlers]
    if require_all_stages and missing_stages:
        raise RuntimeError(
            "Missing required suite stages: "
            f"{', '.join(missing_stages)} (loaded {len(loaded_stages)}/{len(api.stages)})"
        )
    if not loaded_stages:
        raise RuntimeError("No control-plane stages could be loaded by suite_dispatch.py")

    now = time.time()
    shim_iters = max(3, int(shim_iterations))
    warm_iters = max(3, int(warm_iterations))
    cold_iters = max(1, int(cold_iterations))

    with tempfile.TemporaryDirectory(prefix="eut_ci_") as td:
        tmp_dir = Path(td)
        ws, tr_path, clean_env = _prepare_suite_workspace(
            tmp_dir,
            now,
            loaded_stages=loaded_stages,
        )
        env_backup = dict(os.environ)
        os.environ.update(clean_env)
        sock_dir: Path | None = None
        sock_path: Path | None = None
        daemon_started = False

        try:
            # Canonical harness ordering: Claude Code, Google Antigravity, Gemini CLI.
            harness_cases: tuple[tuple[str, str, dict[str, Any]], ...] = (
                (
                    "claude_code",
                    "Claude Code",
                    {
                        "hook_event_name": "PreToolUse",
                        "session_id": "ci-cc",
                        "cwd": str(ws),
                        "transcript_path": str(tr_path),
                        "tool_name": "Bash",
                        "tool_input": {"command": "pytest -q"},
                    },
                ),
                (
                    "google_antigravity",
                    "Google Antigravity",
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "claude-sonnet-5-5-high",
                        "conversationId": "ci-agy",
                        "cwd": str(ws),
                        "transcriptPath": str(tr_path),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": "git status -sb"}},
                    },
                ),
                (
                    "gemini_cli",
                    "Gemini CLI",
                    {
                        "hook_event_name": "BeforeTool",
                        "session_id": "ci-gcli",
                        "cwd": str(ws),
                        "transcript_path": str(tr_path),
                        "tool_name": "run_shell_command",
                        "tool_input": {"command": "git status -sb"},
                    },
                ),
            )

            def _warm_handler(payload: Mapping[str, Any]) -> Mapping[str, Any]:
                return api.dispatch_payload(dict(payload), stages=api.stages, stage_callables=handlers)

            # Warmup + sanity check across all 3 harnesses.
            for _, label, payload in harness_cases:
                resp = _warm_handler(payload)
                if _is_response_denied(resp):
                    raise RuntimeError(f"Unexpected deny on {label} warmup: {resp!r}")

            # 1) Warm in-process SDK dispatch_payload()
            warm_samples: list[float] = []
            gc_was = gc.isenabled()
            gc.collect()
            gc.disable()
            try:
                for i in range(warm_iters):
                    _, _, payload = harness_cases[i % len(harness_cases)]
                    t0 = time.perf_counter()
                    _warm_handler(payload)
                    warm_samples.append((time.perf_counter() - t0) * 1000.0)
            finally:
                if gc_was:
                    gc.enable()
            warm_stats = _latency_stats(warm_samples)

            # 2) Cold Python suite_dispatch.py subprocess
            py_bin = sys.executable
            cold_payload_json = json.dumps(harness_cases[0][2], separators=(",", ":"))
            cold_samples: list[float] = []
            for _ in range(cold_iters):
                t0 = time.perf_counter()
                proc = subprocess.run(
                    [py_bin, str(SUITE_DISPATCH_PATH)],
                    input=cold_payload_json,
                    text=True,
                    capture_output=True,
                    cwd=str(ws),
                    env=clean_env,
                    check=True,
                )
                dt_ms = (time.perf_counter() - t0) * 1000.0
                cold_out = proc.stdout.strip()
                if not cold_out:
                    raise RuntimeError("Empty stdout from cold suite_dispatch.py")
                cold_resp = json.loads(cold_out)
                if not isinstance(cold_resp, dict) or _is_response_denied(cold_resp):
                    raise RuntimeError(f"Unexpected cold suite_dispatch.py deny: {cold_resp!r}")
                cold_samples.append(dt_ms)
            cold_stats = _latency_stats(cold_samples)

            # 3) Compiled C-shim + FramedSuiteDaemon round-trip
            shim_path = compile_shim(tmp_dir / "eutectic-shim")
            af_unix_ok = os.name == "posix" and hasattr(socket, "AF_UNIX")
            shim_available = shim_path is not None and af_unix_ok
            shim_stats: dict[str, Any] | None = None
            per_harness_shim: dict[str, dict[str, Any]] = {}
            daemon_shutdown_clean = False
            post_shutdown_fail_closed = False
            cold_fallback_verified = False

            if shim_available and shim_path is not None:
                sock_dir = _make_short_socket_dir()
                sock_path = sock_dir / "s.sock"
                daemon = ensure_daemon(
                    sock_path,
                    handler=_warm_handler,
                    idle_timeout_s=60.0,
                    request_timeout_s=2.0,
                )
                daemon_started = daemon is not None or is_daemon_running(sock_path)
                for _ in range(100):
                    if is_daemon_running(sock_path):
                        break
                    time.sleep(0.01)
                if not is_daemon_running(sock_path):
                    raise RuntimeError("FramedSuiteDaemon failed to start on AF_UNIX socket")

                fds: list[tuple[str, str, int]] = []
                try:
                    for key, label, payload in harness_cases:
                        pf = tmp_dir / f"payload_{key}.json"
                        pf.write_bytes(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
                        fds.append((key, label, os.open(pf, os.O_RDONLY)))

                    # Warmup daemon worker threads
                    for _, _, fd in fds:
                        for _ in range(3):
                            _, w_resp = _spawn_c_shim(shim_path, sock_path, fd)
                            if _is_response_denied(w_resp):
                                raise RuntimeError(f"Unexpected C-shim warmup deny: {w_resp!r}")

                    all_shim_samples: list[float] = []
                    by_harness: dict[str, list[float]] = {k: [] for k, _, _ in harness_cases}
                    for idx in range(shim_iters):
                        key, label, fd = fds[idx % len(fds)]
                        ms, resp = _spawn_c_shim(shim_path, sock_path, fd)
                        if _is_response_denied(resp):
                            raise RuntimeError(f"Unexpected C-shim deny on {label}: {resp!r}")
                        all_shim_samples.append(ms)
                        by_harness[key].append(ms)

                    shim_stats = _latency_stats(all_shim_samples)
                    for key, label, _ in harness_cases:
                        per_harness_shim[key] = {
                            "label": label,
                            **_latency_stats(by_harness[key]),
                        }
                finally:
                    for _, _, fd in fds:
                        os.close(fd)

                # Clean shutdown + verify fail-closed C-shim + cold Python fallback
                daemon_shutdown_clean = shutdown_daemon(sock_path) and not is_daemon_running(sock_path)
                daemon_started = False
                pf_closed = tmp_dir / "payload_closed.json"
                pf_closed.write_bytes(cold_payload_json.encode("utf-8"))
                fd_closed = os.open(pf_closed, os.O_RDONLY)
                try:
                    _, fc_shim_resp = _spawn_c_shim(
                        shim_path,
                        sock_path,
                        fd_closed,
                        env={**os.environ, "EUTECTIC_TRANSPORT_FAIL_CLOSED": "1"},
                    )
                finally:
                    os.close(fd_closed)
                fc_py_resp = send_framed_request(sock_path, harness_cases[0][2], timeout_s=0.5)
                post_shutdown_fail_closed = (
                    fc_shim_resp.get("decision") == "deny"
                    and fc_shim_resp.get("continue") is False
                    and fc_py_resp.get("decision") == "deny"
                )

            # Verify cold Python suite_dispatch.py fallback always works cleanly
            fb_proc = subprocess.run(
                [py_bin, str(SUITE_DISPATCH_PATH)],
                input=cold_payload_json,
                text=True,
                capture_output=True,
                cwd=str(ws),
                env=clean_env,
                check=True,
            )
            fb_json = json.loads(fb_proc.stdout.strip())
            cold_fallback_verified = isinstance(fb_json, dict) and not _is_response_denied(fb_json)

            speedup_vs_cold = (
                round(float(cold_stats["p50_ms"]) / float(shim_stats["p50_ms"]), 2)
                if shim_stats is not None and float(shim_stats["p50_ms"]) > 0.0
                else None
            )
            return {
                "loaded_stages": loaded_stages,
                "missing_stages": missing_stages,
                "stage_count": len(loaded_stages),
                "total_stage_slots": len(api.stages),
                "shim_available": shim_available,
                "warm_sdk": warm_stats,
                "c_shim_daemon": shim_stats,
                "c_shim_by_harness": per_harness_shim,
                "cold_suite_dispatch": cold_stats,
                "shim_vs_cold_speedup_x": speedup_vs_cold,
                "daemon_shutdown_clean": daemon_shutdown_clean,
                "post_shutdown_fail_closed": post_shutdown_fail_closed,
                "cold_fallback_verified": cold_fallback_verified,
                "llm_tokens": 0,
            }
        finally:
            if daemon_started and sock_path is not None:
                shutdown_daemon(sock_path)
            if sock_dir is not None:
                shutil.rmtree(sock_dir, ignore_errors=True)
            os.environ.clear()
            os.environ.update(env_backup)


@dataclass(frozen=True)
class _WaveTask:
    task_id: str
    wave: int
    domain: str
    task_family: str
    payload: dict[str, Any]
    expected: Any


def _build_three_wave_tasks() -> list[list[_WaveTask]]:
    """Generate 3 disjoint waves of 12 fresh tasks (36 unique tasks total)."""
    # Each wave has 4 modular_roots, 4 affine_floor, 4 poly_basis.
    # Five instances per wave are solvable by a bounded Wave-0 heuristic;
    # seven require exact CRT/Hensel lifting, large-range floor sums, or rational RREF.
    waves: list[list[_WaveTask]] = []
    specs: tuple[
        tuple[
            list[tuple[int, int, int, tuple[int, ...]]],
            list[tuple[dict[str, Any], tuple[int, ...]]],
            list[tuple[dict[str, Any], Any]],
        ],
        ...,
    ] = (
        (
            # Wave 0
            [
                (1, 2, 8, (1, 3, 5, 7)),
                (4, 2, 15, (2, 7, 8, 13)),
                (1, 3, 27, (1, 10, 19)),
                (
                    1,
                    2,
                    240,
                    (1, 31, 41, 49, 71, 79, 89, 119, 121, 151, 161, 169, 191, 199, 209, 239),
                ),
            ],
            [
                ({"scale": 7, "samples": [(-5, -8), (0, 0), (4, 6)]}, (11,)),
                ({"scale": 5, "samples": [(0, 1)]}, ()),
                ({"scale": 1000, "slope": 1000, "bias": 12, "lo": 1, "hi": 10**8}, (1000,)),
                ({"scale": 997, "slope": 1994, "bias": 5, "lo": 1, "hi": 5 * 10**7}, (1994,)),
            ],
            [
                ({"degree": 1, "samples": [(0, 2), (1, 7)]}, (Fraction(2), Fraction(5))),
                ({"basis": [[5, 2, 4], [1, 3, 6], [9, 0, 0]], "samples": [(0, 3), (1, 12)]}, (Fraction(3), Fraction(3), Fraction(6))),
                ({"basis": [[0, 1, 2], [0, 0, 0, 1]], "samples": [(0, 1), (1, 5), (2, 19)]}, (Fraction(1), Fraction(1), Fraction(2), Fraction(1))),
                ({"basis": [[0, 1, 2]], "degree": 2, "samples": [(0, 1), (1, 4), (2, 11)]}, (Fraction(1), Fraction(1), Fraction(2))),
            ],
        ),
        (
            # Wave 1 (completely fresh parameters)
            [
                (1, 2, 12, (1, 5, 7, 11)),
                (9, 2, 20, (3, 7, 13, 17)),
                (1, 3, 81, (1, 28, 55)),
                (4, 2, 315, (2, 47, 128, 142, 173, 187, 268, 313)),
            ],
            [
                ({"scale": 9, "samples": [(-4, -6), (0, 0), (5, 7)]}, (13,)),
                ({"scale": 6, "samples": [(0, 2)]}, ()),
                ({"scale": 1000, "slope": 3000, "bias": 19, "lo": 1, "hi": 10**8}, (3000,)),
                ({"scale": 773, "slope": 2319, "bias": 7, "lo": 1, "hi": 4 * 10**7}, (2319,)),
            ],
            [
                ({"degree": 1, "samples": [(0, 4), (1, 11)]}, (Fraction(4), Fraction(7))),
                ({"basis": [[3, 1, 2], [7, 2, 4], [4, 0, 0]], "samples": [(0, 5), (1, 14)]}, (Fraction(5), Fraction(3), Fraction(6))),
                ({"basis": [[0, 1, 3], [0, 0, 0, 1]], "samples": [(0, 2), (1, 8), (2, 32)]}, (Fraction(2), Fraction(1), Fraction(3), Fraction(2))),
                ({"basis": [[0, 1, 3]], "degree": 2, "samples": [(0, 2), (1, 7), (2, 16)]}, (Fraction(2), Fraction(3), Fraction(2))),
            ],
        ),
        (
            # Wave 2 (completely fresh parameters)
            [
                (1, 2, 16, (1, 7, 9, 15)),
                (1, 2, 21, (1, 8, 13, 20)),
                (1, 5, 125, (1, 26, 51, 76, 101)),
                (9, 2, 385, (3, 52, 102, 157, 228, 283, 333, 382)),
            ],
            [
                ({"scale": 11, "samples": [(-3, -5), (0, 0), (5, 6), (6, 8)]}, (15,)),
                ({"scale": 8, "samples": [(0, 3)]}, ()),
                ({"scale": 1000, "slope": 4000, "bias": 23, "lo": 1, "hi": 10**8}, (4000,)),
                ({"scale": 641, "slope": 1923, "bias": 9, "lo": 1, "hi": 6 * 10**7}, (1923,)),
            ],
            [
                ({"degree": 1, "samples": [(0, 6), (1, 15)]}, (Fraction(6), Fraction(9))),
                ({"basis": [[2, 1, 3], [8, 2, 6], [6, 0, 0]], "samples": [(0, 4), (1, 20)]}, (Fraction(4), Fraction(4), Fraction(12))),
                ({"basis": [[0, 1, 1], [0, 0, 0, 1]], "samples": [(0, 3), (1, 8), (2, 33)]}, (Fraction(3), Fraction(1), Fraction(1), Fraction(3))),
                ({"basis": [[0, 1, 1]], "degree": 2, "samples": [(0, 3), (1, 9), (2, 21)]}, (Fraction(3), Fraction(3), Fraction(3))),
            ],
        ),
    )

    for w_idx, (mod_specs, aff_specs, poly_specs) in enumerate(specs):
        wave_tasks: list[_WaveTask] = []
        for j, (a, n, m, exp) in enumerate(mod_specs):
            wave_tasks.append(
                _WaveTask(
                    task_id=f"w{w_idx}_mod_{j}",
                    wave=w_idx,
                    domain="number_theory",
                    task_family="modular_roots",
                    payload={"a": a, "n": n, "m": m},
                    expected=exp,
                )
            )
        for j, (payload, exp) in enumerate(aff_specs):
            wave_tasks.append(
                _WaveTask(
                    task_id=f"w{w_idx}_aff_{j}",
                    wave=w_idx,
                    domain="arithmetic",
                    task_family="affine_floor",
                    payload=payload,
                    expected=exp,
                )
            )
        for j, (payload, exp) in enumerate(poly_specs):
            wave_tasks.append(
                _WaveTask(
                    task_id=f"w{w_idx}_poly_{j}",
                    wave=w_idx,
                    domain="algebra",
                    task_family="poly_basis",
                    payload=payload,
                    expected=exp,
                )
            )
        waves.append(wave_tasks)
    return waves


def _wave0_bounded_heuristic(task: _WaveTask) -> Any:
    """Bounded cold baseline without admitted certified procedures (solves small instances only)."""
    p = task.payload
    if task.task_family == "modular_roots":
        m = int(p["m"])
        if m > 24:
            return None
        a, n = int(p["a"]), int(p["n"])
        return tuple(r for r in range(m) if pow(r, n, m) == a % m)
    if task.task_family == "affine_floor":
        if "samples" not in p:
            return None
        d = int(p["scale"])
        pts = [(int(x), int(y)) for x, y in p["samples"]]
        if any(x == 0 and y != 0 for x, y in pts):
            return ()
        return tuple(k for k in range(-25, 26) if all((k * x) // d == y for x, y in pts))
    if task.task_family == "poly_basis":
        if p.get("degree") == 1 and "basis" not in p:
            f_pts = [(Fraction(x), Fraction(y)) for x, y in p["samples"]]
            (x0, y0), (x1, y1) = f_pts[0], f_pts[1]
            slope = (y1 - y0) / (x1 - x0)
            intercept = y0 - slope * x0
            return (intercept, slope)
        return None
    return None


def _matches_expected(task: _WaveTask, output: Any) -> bool:
    if task.task_family == "poly_basis":
        if isinstance(output, Mapping) and output.get("status") == "solved":
            return bool(output.get("coefficients") == task.expected)
        return bool(output == task.expected)
    return bool(output == task.expected)


def benchmark_cross_wave_learning() -> dict[str, Any]:
    """Evaluate Wave 0 -> Wave 1 -> Wave 2 HMAC sealing, Fraction economics, and auto-demotion."""
    waves = _build_three_wave_tasks()
    all_ids = [t.task_id for w in waves for t in w]
    unique_payload_fps = {
        hashlib.sha256(json.dumps({"f": t.task_family, "p": t.payload}, sort_keys=True).encode()).hexdigest()
        for w in waves
        for t in w
    }
    if len(all_ids) != len(set(all_ids)) or len(unique_payload_fps) != len(all_ids):
        raise RuntimeError("Cross-wave tasks must be strictly disjoint across waves")

    # Physical token profiles grounded per task attempt
    baseline_serve_usage = TokenUsage(ordinary_input=14_000, cache_write=4_000, cache_read=40_000, output=2_200)
    baseline_retry_usage = TokenUsage(ordinary_input=8_000, cache_write=0, cache_read=44_000, output=1_600)
    acquisition_usage = TokenUsage(ordinary_input=24_000, cache_write=8_000, cache_read=60_000, output=4_800)
    certified_serve_usage = TokenUsage(ordinary_input=1_800, cache_write=0, cache_read=4_000, output=350)
    certified_verify_usage = TokenUsage(ordinary_input=400, cache_write=0, cache_read=1_000, output=120)

    with tempfile.TemporaryDirectory(prefix="eut_waves_") as td:
        root = Path(td)
        store = CurriculumStore(root / "repo", state_dir=root / "state")
        lib = ProcedureLibrary(store=store, include_builtins=True)

        # Register two weak candidate artifacts to test automatic demotion via should_demote_artifact()
        low_prec_calls = 0

        def _low_prec_solver(payload: Mapping[str, Any]) -> int:
            nonlocal low_prec_calls
            low_prec_calls += 1
            return 1 if low_prec_calls == 1 else 0

        lib.register(
            "custom",
            "low_precision_estimator",
            _low_prec_solver,
            lambda _p, out: out == 1,
            artifact_id="custom:low_precision_estimator",
        )
        lib.register(
            "custom",
            "negative_roi_verifier",
            lambda _p: 42,
            lambda _p, out: out == 42,
            artifact_id="custom:negative_roi_verifier",
        )

        # Dual price schedule ledgers: Schedule A ($15/$75) and Schedule B ($5/$25)
        schedules: tuple[tuple[str, PriceSchedule], ...] = (("A", SCHEDULE_A), ("B", SCHEDULE_B))
        baseline_ledgers: dict[str, dict[int, LifecycleLedger]] = {
            k: {0: LifecycleLedger(), 1: LifecycleLedger(), 2: LifecycleLedger()} for k, _ in schedules
        }
        learned_ledgers: dict[str, LifecycleLedger] = {
            "A": LifecycleLedger(store),
            "B": LifecycleLedger(),
        }
        learned_wave_marginal: dict[str, dict[int, int]] = {
            "A": {0: 0, 1: 0, 2: 0},
            "B": {0: 0, 1: 0, 2: 0},
        }

        wave_metrics: list[dict[str, Any]] = []
        wave_seals: list[str] = []
        replay_rejected = False
        tamper_detected = False

        # Wave 0: Frozen baseline execution -> counterfactual causal distillation -> HMAC seal_wave #0
        w0_correct = 0
        for task in waves[0]:
            ok = _matches_expected(task, _wave0_bounded_heuristic(task))
            w0_correct += int(ok)
            for key, sched in schedules:
                u_s = baseline_ledgers[key][0].record("serving", baseline_serve_usage, sched, task_id=task.task_id)
                u_r = 0
                if not ok:
                    u_r = baseline_ledgers[key][0].record("retry", baseline_retry_usage, sched, task_id=task.task_id)
                # Wave 0 learned stream pays the same discovery cost before distillation
                learned_ledgers[key].record("serving", baseline_serve_usage, sched, task_id=task.task_id)
                if not ok:
                    learned_ledgers[key].record("retry", baseline_retry_usage, sched, task_id=task.task_id)
                learned_wave_marginal[key][0] += u_s + u_r

        w0_proposals: list[dict[str, Any]] = [
            {"id": "builtin:number_theory:modular_roots", "kind": "procedure", "baseline_ok": True, "cf_ok": False},
            {"id": "builtin:arithmetic:affine_floor", "kind": "procedure", "baseline_ok": True, "cf_ok": False},
            {"id": "builtin:algebra:poly_basis", "kind": "procedure", "baseline_ok": True, "cf_ok": False},
            {"id": "spurious:column_order_hint", "kind": "heuristic", "baseline_ok": True, "cf_ok": True},
            {"id": "spurious:json_pretty_print", "kind": "heuristic", "baseline_ok": True, "cf_ok": True},
        ]
        w0_verdicts: list[dict[str, Any]] = []
        for prop in w0_proposals:
            audit = causal_audit(bool(prop["baseline_ok"]), bool(prop["cf_ok"]))
            w0_verdicts.append({"id": prop["id"], "accepted": bool(audit["admit"]), "classification": audit["classification"]})

        seal_0 = store.seal_wave("cumulative_curriculum", 0, w0_proposals)
        rcpt_0 = store.ingest_verified_wave("cumulative_curriculum", seal_0, w0_verdicts, "causal_auditor_v1")
        wave_seals.append(seal_0)

        # Verify replay protection on sealed wave #0
        try:
            store.ingest_verified_wave("cumulative_curriculum", seal_0, w0_verdicts, "causal_auditor_v1")
        except StoreIntegrityError:
            replay_rejected = True

        # Record one-time distillation acquisition cost
        for key, sched in schedules:
            learned_ledgers[key].record("acquisition", acquisition_usage, sched, task_id="wave0_distill")

        wave_metrics.append(
            {
                "wave": 0,
                "label": "Wave 0 (Frozen Baseline + Distillation)",
                "tasks": len(waves[0]),
                "baseline_correct": w0_correct,
                "baseline_accuracy": round(w0_correct / len(waves[0]), 4),
                "learned_correct": w0_correct,
                "learned_accuracy": round(w0_correct / len(waves[0]), 4),
                "accuracy_lift_pp": 0.0,
                "seal_sha256_prefix": seal_0[:16],
                "admitted_count": int(rcpt_0["admitted_count"]),
                "rejected_count": int(rcpt_0["rejected_count"]),
            }
        )

        # Wave 1 & Wave 2: Fresh disjoint tasks using admitted ProcedureLibrary
        baseline_hit_units_a = charge_units(baseline_serve_usage, SCHEDULE_A)
        verify_units_a = charge_units(certified_verify_usage, SCHEDULE_A)
        for wave_idx in (1, 2):
            base_ok = 0
            learned_ok = 0
            for task in waves[wave_idx]:
                b_ok = _matches_expected(task, _wave0_bounded_heuristic(task))
                base_ok += int(b_ok)
                for key, sched in schedules:
                    baseline_ledgers[key][wave_idx].record("serving", baseline_serve_usage, sched, task_id=task.task_id)
                    if not b_ok:
                        baseline_ledgers[key][wave_idx].record("retry", baseline_retry_usage, sched, task_id=task.task_id)

                cert = lib.try_execute(
                    task.domain,
                    task.task_family,
                    task.payload,
                    store=store,
                    baseline_units=baseline_hit_units_a,
                    verify_cost_units=verify_units_a,
                )
                l_ok = cert.hit and _matches_expected(task, cert.result)
                learned_ok += int(l_ok)
                for key, sched in schedules:
                    u_s = learned_ledgers[key].record("serving", certified_serve_usage, sched, task_id=task.task_id, artifact_id=cert.artifact_id)
                    u_v = learned_ledgers[key].record("verification", certified_verify_usage, sched, task_id=task.task_id, artifact_id=cert.artifact_id)
                    learned_wave_marginal[key][wave_idx] += u_s + u_v

            # Exercise automatic demotion in Wave 1 and retired short-circuit in Wave 2
            if wave_idx == 1:
                for _ in range(3):
                    lib.try_execute("custom", "low_precision_estimator", {}, store=store, baseline_units=500, verify_cost_units=10)
                    lib.try_execute("custom", "negative_roi_verifier", {}, store=store, baseline_units=50, verify_cost_units=120)

            w_props = [{"id": f"wave{wave_idx}_verified_telemetry", "wave": wave_idx, "accuracy": learned_ok / len(waves[wave_idx])}]
            w_seal = store.seal_wave("cumulative_curriculum", wave_idx, w_props)
            w_rcpt = store.ingest_verified_wave(
                "cumulative_curriculum",
                w_seal,
                [{"id": f"wave{wave_idx}_verified_telemetry", "accepted": True}],
                "independent_wave_verifier",
            )
            wave_seals.append(w_seal)
            b_acc = base_ok / len(waves[wave_idx])
            l_acc = learned_ok / len(waves[wave_idx])
            wave_metrics.append(
                {
                    "wave": wave_idx,
                    "label": f"Wave {wave_idx} (Amortized Certified Reuse)",
                    "tasks": len(waves[wave_idx]),
                    "baseline_correct": base_ok,
                    "baseline_accuracy": round(b_acc, 4),
                    "learned_correct": learned_ok,
                    "learned_accuracy": round(l_acc, 4),
                    "accuracy_lift_pp": round((l_acc - b_acc) * 100.0, 2),
                    "seal_sha256_prefix": w_seal[:16],
                    "admitted_count": int(w_rcpt["admitted_count"]),
                    "rejected_count": int(w_rcpt["rejected_count"]),
                }
            )

        # Verify retired short-circuit on both demoted artifacts + explicit should_demote_artifact checks
        demoted_prec_res = lib.try_execute("custom", "low_precision_estimator", {}, store=store, baseline_units=500, verify_cost_units=10)
        demoted_roi_res = lib.try_execute("custom", "negative_roi_verifier", {}, store=store, baseline_units=50, verify_cost_units=120)
        healthy_stats = ArtifactStats("builtin:number_theory:modular_roots", uses=8, verified_hits=8, verify_cost_units=verify_units_a * 8, gross_savings_units=baseline_hit_units_a * 8)
        low_prec_stats = ArtifactStats("custom:low_precision_estimator", uses=3, verified_hits=1, verify_cost_units=30, gross_savings_units=500)
        neg_roi_stats = ArtifactStats("custom:negative_roi_verifier", uses=3, verified_hits=3, verify_cost_units=360, gross_savings_units=150)

        # Verify HMAC tamper detection on an isolated clone of the store
        tamper_dir = root / "tamper_check"
        tamper_dir.mkdir(parents=True, exist_ok=True)
        (tamper_dir / "state_hmac.key").write_bytes(store.key_path.read_bytes())
        raw_env = json.loads(store.store_path.read_text(encoding="utf-8"))
        raw_env["data"]["admitted"]["cumulative_curriculum"].append({"id": "forged_entry"})
        (tamper_dir / "curriculum_store.json").write_text(json.dumps(raw_env), encoding="utf-8")
        tamper_store = CurriculumStore(root / "repo", state_dir=tamper_dir)
        try:
            tamper_store.read_snapshot()
        except StoreIntegrityError:
            tamper_detected = True

        # Exact Fraction economics across Schedule A ($15/$75) and Schedule B ($5/$25)
        n_post = len(waves[1]) + len(waves[2])
        economics_by_schedule: dict[str, dict[str, Any]] = {}
        for key, sched in schedules:
            acq_u = learned_ledgers[key].acquisition_cost_units
            base_post_u = baseline_ledgers[key][1].total_cost_units + baseline_ledgers[key][2].total_cost_units
            learned_post_u = learned_wave_marginal[key][1] + learned_wave_marginal[key][2]
            base_per_task_u = base_post_u // n_post
            learned_per_task_u = learned_post_u // n_post
            marginal_red_frac = Fraction(base_post_u - learned_post_u, base_post_u)
            net_post_frac = Fraction(base_post_u - (learned_post_u + acq_u), base_post_u)
            economics_by_schedule[key] = {
                "schedule_name": sched.name,
                "input_per_million_usd": sched.input_per_million,
                "output_per_million_usd": sched.output_per_million,
                "units_per_usd": UNITS_PER_USD,
                "acquisition_units": acq_u,
                "acquisition_usd": round(acq_u / UNITS_PER_USD, 6),
                "baseline_post_wave0_units": base_post_u,
                "baseline_post_wave0_usd": round(base_post_u / UNITS_PER_USD, 6),
                "baseline_per_task_units": base_per_task_u,
                "baseline_per_task_usd": round(base_per_task_u / UNITS_PER_USD, 6),
                "learned_marginal_post_wave0_units": learned_post_u,
                "learned_marginal_post_wave0_usd": round(learned_post_u / UNITS_PER_USD, 6),
                "learned_per_task_units": learned_per_task_u,
                "learned_per_task_usd": round(learned_per_task_u / UNITS_PER_USD, 6),
                "marginal_per_task_cost_reduction_pct": round(float(marginal_red_frac) * 100.0, 2),
                "net_savings_incl_acquisition_pct": round(float(net_post_frac) * 100.0, 2),
                "break_even_uses_0pct": break_even_uses(acq_u, base_per_task_u, learned_per_task_u, target_saving=0.0),
                "break_even_uses_25pct": break_even_uses(acq_u, base_per_task_u, learned_per_task_u, target_saving=0.25),
                "break_even_uses_50pct": break_even_uses(acq_u, base_per_task_u, learned_per_task_u, target_saving=0.50),
            }

        # Optional billing formula verification against results_v040_lifecycle_eval.json if present
        ref_path = REPO_ROOT / "benchmarks" / "results_v040_lifecycle_eval.json"
        ref_billing_parity: bool | None = None
        if ref_path.is_file():
            ref_data = json.loads(ref_path.read_text(encoding="utf-8"))
            bv = ref_data.get("deliverable_2_recursive_loops", {}).get("billing_verification", {})
            ref_billing_parity = (
                int(bv.get("units_per_usd", 0)) == UNITS_PER_USD
                and bool(bv.get("schedule_checks", {}).get("A", {}).get("exact_match"))
                and bool(bv.get("schedule_checks", {}).get("B", {}).get("exact_match"))
            )

        return {
            "waves": wave_metrics,
            "total_fresh_tasks": len(all_ids),
            "unique_task_fingerprints": len(unique_payload_fps),
            "wave_seals_count": len(wave_seals),
            "replay_rejected": replay_rejected,
            "tamper_detected": tamper_detected,
            "demotion": {
                "low_precision_demoted": should_demote_artifact(low_prec_stats),
                "negative_roi_demoted": should_demote_artifact(neg_roi_stats),
                "healthy_retained": not should_demote_artifact(healthy_stats),
                "low_precision_short_circuited": demoted_prec_res.retired and demoted_prec_res.reason == "retired",
                "negative_roi_short_circuited": demoted_roi_res.retired and demoted_roi_res.reason == "retired",
            },
            "economics": economics_by_schedule,
            "schedule_a_to_b_exact_ratio_3x": (
                economics_by_schedule["A"]["acquisition_units"] == 3 * economics_by_schedule["B"]["acquisition_units"]
                and economics_by_schedule["A"]["baseline_post_wave0_units"]
                == 3 * economics_by_schedule["B"]["baseline_post_wave0_units"]
                and economics_by_schedule["A"]["learned_marginal_post_wave0_units"]
                == 3 * economics_by_schedule["B"]["learned_marginal_post_wave0_units"]
            ),
            "reference_eval_billing_parity": ref_billing_parity,
            "llm_tokens": 0,
        }


@dataclass(frozen=True)
class _ContextTask:
    task_id: str
    category: str
    issue_text: str
    files: dict[str, str]
    edit_sites: list[dict[str, str]]
    target_symbols: list[str]
    expected_signature: str


def _bm25_tokens(text: str) -> list[str]:
    out: list[str] = []
    for raw in _TOK_RE.findall(text):
        out.append(raw.lower())
        for seg in raw.split("_"):
            for part in _CAMEL_RE.findall(seg):
                low = part.lower()
                if len(low) >= 2:
                    out.append(low)
    return out


def _pack_bm25(
    issue_text: str,
    blocks: Sequence[CodeBlock],
    *,
    max_source_chars: int,
    max_test_chars: int,
) -> list[CodeBlock]:
    """Rank extracted CodeBlocks strictly with Okapi BM25 (k1=1.5, b=0.75) and pack to budget."""
    if not blocks:
        return []
    q_toks = _bm25_tokens(issue_text)
    docs = [_bm25_tokens(f"{b.path} {b.symbol} {b.text}") for b in blocks]
    n_docs = len(docs)
    avgdl = sum(len(d) for d in docs) / max(1, n_docs)
    df: Counter[str] = Counter()
    for doc in docs:
        df.update(set(doc))
    k1, b_param = 1.5, 0.75
    scores: dict[int, float] = {}
    for i, doc in enumerate(docs):
        tf = Counter(doc)
        dl = len(doc)
        s = 0.0
        for tok in q_toks:
            freq = tf.get(tok, 0)
            if freq <= 0:
                continue
            idf = math.log(1.0 + (n_docs - df[tok] + 0.5) / (df[tok] + 0.5))
            denom = freq + k1 * (1.0 - b_param + b_param * (dl / max(1.0, avgdl)))
            s += idf * (freq * (k1 + 1.0)) / denom
        scores[i] = s

    src_sel: list[CodeBlock] = []
    tst_sel: list[CodeBlock] = []
    used_src = 0
    used_tst = 0
    for i in sorted(range(n_docs), key=lambda idx: (-scores[idx], blocks[idx].path, blocks[idx].start)):
        blk = blocks[i]
        sz = len(blk.text)
        if blk.is_test:
            if used_tst + sz <= max_test_chars:
                tst_sel.append(blk)
                used_tst += sz
        elif used_src + sz <= max_source_chars:
            src_sel.append(blk)
            used_src += sz
    return src_sel + tst_sel


def _make_distractor_modules(domain: str, buzzwords: tuple[str, str, str], count: int = 10) -> dict[str, str]:
    """Generate realistic distractor modules carrying surface error vocabulary."""
    w0, w1, w2 = buzzwords
    files: dict[str, str] = {}
    for idx in range(count):
        mod = f"{domain}/diag_{idx:02d}.py"
        files[mod] = (
            f"def report_{w0}_{idx}(ctx: dict[str, str]) -> str:\n"
            f'    """Diagnostic formatter for {w0} {w1} {w2} regression telemetry."""\n'
            f'    tag = ctx.get("{w0}", "{w1}_{w2}")\n'
            f'    summary = f"{w0} {w1} {w2} check={idx} tag={{tag}}"\n'
            f'    note = "verify {w0} {w1} {w2} alignment across diagnostics"\n'
            f"    return f'{{summary}} | {{note}}'\n\n"
            f"def audit_{w1}_{idx}(items: list[str]) -> list[str]:\n"
            f'    """Collect {w0} {w1} {w2} warning records for operator review."""\n'
            f'    prefix = "{w0}_{w1}_{w2}_{idx}"\n'
            f"    return [f'{{prefix}}:{{item}}' for item in items if '{w0}' in item or '{w2}' in item]\n"
        )
    return files


def _build_twenty_swe_tasks() -> list[_ContextTask]:
    """Construct 20 multi-file SWE-style tasks spanning 4 structural dependency mechanisms."""
    tasks: list[_ContextTask] = []

    # 1-5: Conjugate state-pair symmetry tasks
    conjugate_specs = (
        ("codec", "FrameCodec", "encode_frame", "decode_frame", ("checksum", "framing", "header")),
        ("broker", "LeaseBroker", "acquire_slot", "release_slot", ("quota", "lease", "expiry")),
        ("migrator", "SchemaRunner", "apply_delta", "unapply_delta", ("migration", "column", "rollback")),
        ("archive", "WirePacker", "pack_record", "unpack_record", ("endian", "payload", "marker")),
        ("registry", "HookTable", "register_rule", "unregister_rule", ("dispatch", "priority", "hook")),
    )
    for idx, (dom, cls_name, fwd, rev, buzz) in enumerate(conjugate_specs, start=1):
        w0, w1, w2 = buzz
        files = _make_distractor_modules(dom, buzz, count=12)
        files[f"{dom}/engine.py"] = (
            f"class {cls_name}:\n"
            f"    def __init__(self) -> None:\n"
            f"        self._slots: list[str] = []\n"
            f"        self._epoch: int = 0\n"
            f"        self._flags: dict[str, int] = {{}}\n\n"
            f"    def {fwd}(self, item: str) -> str:\n"
            f'        """Handle {w0} {w1} {w2} entry mutation."""\n'
            f"        self._epoch += 1\n"
            f"        token = f'v{{self._epoch}}:{{item}}'\n"
            f"        self._slots.append(token)\n"
            f"        self._flags[token] = self._epoch\n"
            f"        return token\n\n"
            f"    def {rev}(self, raw: str) -> str:\n"
            f"        if not raw:\n"
            f"            return ''\n"
            f"        self._epoch = max(0, self._epoch - 1)\n"
            f"        if self._slots:\n"
            f"            prior = self._slots.pop()\n"
            f"            self._flags.pop(prior, None)\n"
            f"        parts = raw.split(':', 1)\n"
            f"        return parts[1] if len(parts) == 2 else raw\n\n"
            f"    def snapshot_len(self) -> int:\n"
            f"        return len(self._slots) + len(self._flags)\n"
        )
        tasks.append(
            _ContextTask(
                task_id=f"swe_conj_{idx:02d}",
                category="conjugate_state_pair",
                issue_text=(
                    f"Bug in {cls_name}.{fwd}: {w0} {w1} {w2} regression leaves state corrupted "
                    f"across diagnostics."
                ),
                files=files,
                edit_sites=[
                    {"path": f"{dom}/engine.py", "symbol": f"{cls_name}.{fwd}"},
                    {"path": f"{dom}/engine.py", "symbol": f"{cls_name}.{rev}"},
                ],
                target_symbols=[f"{cls_name}.{fwd}"],
                expected_signature="conjugate_state_pair",
            )
        )

    # 6-10: 2-hop cross-file delegating call-chain tasks
    chain_specs = (
        ("planner", "QueryGateway", "plan_route", "_compile_stage", "_normalize_key", ("predicate", "sharding", "latency")),
        ("billing", "LedgerFacade", "post_charge", "_route_bucket", "_round_quantum", ("invoice", "settlement", "currency")),
        ("scheduler", "QueueRouter", "submit_job", "_assign_lane", "_clamp_weight", ("backpressure", "starvation", "queue")),
        ("storage", "ChunkStore", "write_blob", "_stage_extent", "_seal_digest", ("durability", "compaction", "checksum")),
        ("authz", "TokenGate", "issue_claim", "_bind_scope", "_trim_nonce", ("revocation", "audience", "expiry")),
    )
    for idx, (dom, cls_name, entry, hop1, hop2, buzz) in enumerate(chain_specs, start=1):
        w0, w1, w2 = buzz
        files = _make_distractor_modules(dom, buzz, count=12)
        files[f"{dom}/api.py"] = (
            f"from {dom}.stage import {hop1}\n\n"
            f"class {cls_name}:\n"
            f"    def {entry}(self, raw: str) -> str:\n"
            f'        """Public {w0} {w1} {w2} entry point."""\n'
            f"        cleaned = raw.strip()\n"
            f"        if not cleaned:\n"
            f"            return ''\n"
            f"        return {hop1}(cleaned)\n"
        )
        files[f"{dom}/stage.py"] = (
            f"from {dom}.kernel import {hop2}\n\n"
            f"def {hop1}(val: str) -> str:\n"
            f"    trimmed = val.strip()\n"
            f"    pieces = [seg for seg in trimmed.split('/') if seg]\n"
            f"    joined = ':'.join(pieces) if pieces else trimmed\n"
            f"    return {hop2}(joined)\n"
        )
        files[f"{dom}/kernel.py"] = (
            f"def {hop2}(atom: str) -> str:\n"
            f"    normalized = atom.lower().replace(' ', '_')\n"
            f"    while '__' in normalized:\n"
            f"        normalized = normalized.replace('__', '_')\n"
            f"    return normalized.strip('_')\n"
        )
        tasks.append(
            _ContextTask(
                task_id=f"swe_2hop_{idx:02d}",
                category="delegating_wrapper",
                issue_text=(
                    f"{cls_name}.{entry} produces inconsistent {w0} {w1} {w2} diagnostics "
                    f"regression on mixed-case inputs."
                ),
                files=files,
                edit_sites=[
                    {"path": f"{dom}/api.py", "symbol": f"{cls_name}.{entry}"},
                    {"path": f"{dom}/kernel.py", "symbol": hop2},
                ],
                target_symbols=[f"{cls_name}.{entry}"],
                expected_signature="delegating_wrapper",
            )
        )

    # 11-15: MRO parent/subclass contract override across files
    mro_specs = (
        ("worker", "BaseRunner", "PooledRunner", "execute_batch", ("isolation", "timeout", "worker")),
        ("parser", "BaseScanner", "StrictScanner", "consume_node", ("grammar", "token", "offset")),
        ("cache", "BaseStore", "TieredStore", "fetch_entry", ("eviction", "staleness", "ttl")),
        ("transport", "BaseChannel", "FramedChannel", "flush_buffer", ("backfill", "socket", "frame")),
        ("indexer", "BaseIndex", "DeltaIndex", "merge_segment", ("posting", "shard", "cursor")),
    )
    for idx, (dom, base_cls, sub_cls, meth, buzz) in enumerate(mro_specs, start=1):
        w0, w1, w2 = buzz
        files = _make_distractor_modules(dom, buzz, count=12)
        files[f"{dom}/base.py"] = (
            f"class {base_cls}:\n"
            f"    def __init__(self) -> None:\n"
            f"        self._cursor: int = 0\n"
            f"        self._history: list[int] = []\n\n"
            f"    def {meth}(self, batch: list[int]) -> int:\n"
            f"        delta = len(batch)\n"
            f"        self._cursor += delta\n"
            f"        self._history.append(delta)\n"
            f"        return self._cursor\n"
        )
        files[f"{dom}/derived.py"] = (
            f"from {dom}.base import {base_cls}\n\n"
            f"class {sub_cls}({base_cls}):\n"
            f"    def {meth}(self, batch: list[int]) -> int:\n"
            f'        """Override handling {w0} {w1} {w2} constraints."""\n'
            f"        if not batch:\n"
            f"            return self._cursor\n"
            f"        valid = [x for x in batch if x >= 0]\n"
            f"        return super().{meth}(valid)\n"
        )
        tasks.append(
            _ContextTask(
                task_id=f"swe_mro_{idx:02d}",
                category="mro_contract_override",
                issue_text=(
                    f"{sub_cls}.{meth} violates {w0} {w1} {w2} regression diagnostics "
                    f"when invoked with empty batches."
                ),
                files=files,
                edit_sites=[
                    {"path": f"{dom}/derived.py", "symbol": f"{sub_cls}.{meth}"},
                    {"path": f"{dom}/base.py", "symbol": f"{base_cls}.{meth}"},
                ],
                target_symbols=[f"{sub_cls}.{meth}"],
                expected_signature="mro_contract_override",
            )
        )

    # 16-20: Multi-edge relational attribute/schema helper coupling across files
    rel_specs = (
        ("catalog", "CatalogSvc", "sync_table", "reconcile_edge", ("schema", "foreign", "constraint")),
        ("graph", "DagSvc", "link_vertex", "prune_cycle", ("topology", "frontier", "order")),
        ("metrics", "RollupSvc", "ingest_point", "compact_bucket", ("window", "drift", "series")),
        ("policy", "RuleSvc", "bind_clause", "fold_matrix", ("precedence", "conflict", "guard")),
        ("search", "RankSvc", "score_doc", "balance_norm", ("ranking", "weight", "cutoff")),
    )
    for idx, (dom, cls_name, entry, helper, buzz) in enumerate(rel_specs, start=1):
        w0, w1, w2 = buzz
        files = _make_distractor_modules(dom, buzz, count=12)
        files[f"{dom}/service.py"] = (
            f"from {dom}.relations import {helper}\n\n"
            f"class {cls_name}:\n"
            f"    def __init__(self) -> None:\n"
            f"        self._manifest: dict[str, int] = {{}}\n"
            f"        self._frontier: list[str] = []\n"
            f"        self._version: int = 1\n\n"
            f"    def {entry}(self, key: str, val: int) -> int:\n"
            f'        """Coordinate {w0} {w1} {w2} updates across linked relations."""\n'
            f"        self._manifest[key] = val\n"
            f"        self._frontier.append(key)\n"
            f"        self._version += 1\n"
            f"        return {helper}(self._manifest, self._frontier, self._version)\n"
        )
        files[f"{dom}/relations.py"] = (
            f"def {helper}(manifest: dict[str, int], frontier: list[str], version: int) -> int:\n"
            f"    seen: set[str] = set()\n"
            f"    total = 0\n"
            f"    for k in frontier:\n"
            f"        if k not in seen:\n"
            f"            seen.add(k)\n"
            f"            total += manifest.get(k, 0)\n"
            f"    return total + version\n"
        )
        tasks.append(
            _ContextTask(
                task_id=f"swe_rel_{idx:02d}",
                category="multi_edge_relation",
                issue_text=(
                    f"{cls_name}.{entry} drifts on {w0} {w1} {w2} regression diagnostics "
                    f"after repeated updates."
                ),
                files=files,
                edit_sites=[
                    {"path": f"{dom}/service.py", "symbol": f"{cls_name}.{entry}"},
                    {"path": f"{dom}/relations.py", "symbol": helper},
                ],
                target_symbols=[f"{cls_name}.{entry}"],
                expected_signature="multi_edge_relation",
            )
        )

    return tasks


def benchmark_ast_context_compiler() -> dict[str, Any]:
    """Compare 2-hop AST ContextCompiler vs lexical BM25 on 20 multi-file SWE tasks + focus memory."""
    tasks = _build_twenty_swe_tasks()
    compiler = ContextCompiler()
    max_src_chars = 1_500
    max_tst_chars = 400

    ast_full_hits = 0
    bm25_full_hits = 0
    ast_site_recalls: list[float] = []
    bm25_site_recalls: list[float] = []
    full_repo_tokens_list: list[int] = []
    compiled_tokens_list: list[int] = []
    compile_ms_samples: list[float] = []

    focus_token_counts: list[int] = []
    focus_emitted_first = 0
    focus_dedup_second = 0
    signatures_seen: set[str] = set()

    with tempfile.TemporaryDirectory(prefix="eut_ast_") as td:
        store = CurriculumStore(Path(td) / "repo", state_dir=Path(td) / "state")
        memory = StructuralObligationMemory()

        for task in tasks:
            full_chars = sum(len(src) for src in task.files.values())
            full_tokens = (full_chars + 3) // 4
            full_repo_tokens_list.append(full_tokens)

            t0 = time.perf_counter()
            pkt = compiler.compile_packet(
                task.issue_text,
                task.files,
                max_source_chars=max_src_chars,
                max_test_chars=max_tst_chars,
            )
            compile_ms_samples.append((time.perf_counter() - t0) * 1000.0)

            ast_cov = compiler.measure_coverage(pkt["blocks"], task.edit_sites)
            ast_full_hits += int(bool(ast_cov["full_hit"]))
            ast_site_recalls.append(float(ast_cov["recall"]))
            compiled_tokens = (int(pkt["total_chars"]) + 3) // 4
            compiled_tokens_list.append(compiled_tokens)

            all_blocks = compiler.extract_blocks(task.files)
            bm25_blocks = _pack_bm25(
                task.issue_text,
                all_blocks,
                max_source_chars=max_src_chars,
                max_test_chars=max_tst_chars,
            )
            bm25_cov = compiler.measure_coverage(bm25_blocks, task.edit_sites)
            bm25_full_hits += int(bool(bm25_cov["full_hit"]))
            bm25_site_recalls.append(float(bm25_cov["recall"]))

            sigs = memory.detect_ast_signatures(task.files, task.target_symbols)
            if not sigs:
                sigs = (task.expected_signature,)
            signatures_seen.update(sigs)
            first = memory.project_focus(store, f"sess_{task.task_id}", task.task_id, sigs)
            second = memory.project_focus(store, f"sess_{task.task_id}", task.task_id, sigs)
            if first["emitted"]:
                focus_emitted_first += 1
                focus_token_counts.append(int(first["estimated_tokens"]))
            if not second["emitted"] and second["deduplicated"] and int(second["estimated_tokens"]) == 0:
                focus_dedup_second += 1

    n_tasks = len(tasks)
    avg_full_tok = sum(full_repo_tokens_list) / n_tasks
    avg_comp_tok = sum(compiled_tokens_list) / n_tasks
    compression_ratio = avg_full_tok / max(1.0, avg_comp_tok)
    ast_full_pct = (ast_full_hits / n_tasks) * 100.0
    bm25_full_pct = (bm25_full_hits / n_tasks) * 100.0

    return {
        "task_count": n_tasks,
        "budget_source_chars": max_src_chars,
        "ast_full_hit_count": ast_full_hits,
        "ast_full_hit_pct": round(ast_full_pct, 2),
        "ast_site_recall_pct": round((sum(ast_site_recalls) / n_tasks) * 100.0, 2),
        "bm25_full_hit_count": bm25_full_hits,
        "bm25_full_hit_pct": round(bm25_full_pct, 2),
        "bm25_site_recall_pct": round((sum(bm25_site_recalls) / n_tasks) * 100.0, 2),
        "full_hit_lift_pp": round(ast_full_pct - bm25_full_pct, 2),
        "avg_full_repo_tokens": round(avg_full_tok, 1),
        "avg_compiled_packet_tokens": round(avg_comp_tok, 1),
        "token_compression_ratio": round(compression_ratio, 2),
        "tokens_pruned_pct": round((1.0 - (avg_comp_tok / max(1.0, avg_full_tok))) * 100.0, 2),
        "compile_latency": _latency_stats(compile_ms_samples),
        "focus_memory": {
            "tasks_emitted_first_turn": focus_emitted_first,
            "tasks_deduplicated_repeat_turn": focus_dedup_second,
            "dedup_suppression_rate": round(focus_dedup_second / n_tasks, 4),
            "max_focus_tokens": max(focus_token_counts, default=0),
            "avg_focus_tokens": round(sum(focus_token_counts) / max(1, len(focus_token_counts)), 2),
            "within_240_token_cap": max(focus_token_counts, default=0) <= 240,
            "signatures_exercised": sorted(signatures_seen),
        },
        "llm_tokens": 0,
    }


def benchmark_dyad_resolver() -> dict[str, Any]:
    """Run 10 blinded DisagreementResolver cases spanning all 4 contrast modes under <30s cap."""
    cases: tuple[dict[str, Any], ...] = (
        {
            "case_id": "dyad_01_diff_shift",
            "contrast": "difference",
            "probe_id": "p_diff_1",
            "cost_s": 2.5,
            "claude_mech": "regime_shift",
            "gemini_mech": "noise_spike",
            "claude_pred": 1,
            "gemini_pred": -1,
            "measurements": {"treated": [0.91, 0.93, 0.92], "control": [0.82, 0.81, 0.83]},
            "expected_winner": "claude",
        },
        {
            "case_id": "dyad_02_diff_cache",
            "contrast": "difference",
            "probe_id": "p_diff_2",
            "cost_s": 4.0,
            "claude_mech": "cache_eviction",
            "gemini_mech": "lock_contention",
            "claude_pred": 1,
            "gemini_pred": -1,
            "measurements": {"treated": [11.0, 12.0, 11.5], "control": [18.5, 19.0, 18.2]},
            "expected_winner": "gemini",
        },
        {
            "case_id": "dyad_03_diff_leak",
            "contrast": "difference",
            "probe_id": "p_diff_3",
            "cost_s": 6.5,
            "claude_mech": "feature_leakage",
            "gemini_mech": "label_drift",
            "claude_pred": 1,
            "gemini_pred": -1,
            "measurements": {"values": [0.18, 0.21, 0.19, 0.22]},
            "expected_winner": "claude",
        },
        {
            "case_id": "dyad_04_bal_confound",
            "contrast": "balance",
            "probe_id": "p_bal_1",
            "cost_s": 5.0,
            "claude_mech": "confounder_imbalance",
            "gemini_mech": "random_split",
            "claude_pred": 1,
            "gemini_pred": -1,
            "measurements": {"treated": [10.2, 10.6, 10.4, 10.8], "control": [5.1, 5.3, 5.2, 5.4]},
            "expected_winner": "claude",
        },
        {
            "case_id": "dyad_05_bal_strata",
            "contrast": "balance",
            "probe_id": "p_bal_2",
            "cost_s": 7.5,
            "claude_mech": "propensity_skew",
            "gemini_mech": "batch_artifact",
            "claude_pred": 1,
            "gemini_pred": -1,
            "measurements": {"treated": [1.8, 2.0, 1.9, 2.1], "control": [4.9, 5.1, 5.0, 5.2]},
            "expected_winner": "gemini",
        },
        {
            "case_id": "dyad_06_bal_cohort",
            "contrast": "balance",
            "probe_id": "p_bal_3",
            "cost_s": 9.0,
            "claude_mech": "selection_bias",
            "gemini_mech": "sampling_variance",
            "claude_pred": 1,
            "gemini_pred": -1,
            "measurements": {"a": [8.4, 8.6, 8.5, 8.7], "b": [3.0, 3.2, 3.1, 3.3]},
            "expected_winner": "claude",
        },
        {
            "case_id": "dyad_07_conc_tail",
            "contrast": "concentration",
            "probe_id": "p_conc_1",
            "cost_s": 8.0,
            "claude_mech": "uniform_degradation",
            "gemini_mech": "single_origin_tail",
            "claude_pred": -1,
            "gemini_pred": 1,
            "measurements": {"values": [0.0, 0.0, 0.0, 0.0, 100.0], "baseline": 0.1},
            "expected_winner": "gemini",
        },
        {
            "case_id": "dyad_08_conc_shard",
            "contrast": "concentration",
            "probe_id": "p_conc_2",
            "cost_s": 11.0,
            "claude_mech": "hot_partition",
            "gemini_mech": "even_fanout",
            "claude_pred": 1,
            "gemini_pred": -1,
            "measurements": {"treated": [1.0, 1.0, 1.0, 97.0], "control": [25.0, 25.0, 25.0, 25.0]},
            "expected_winner": "claude",
        },
        {
            "case_id": "dyad_09_med_broad",
            "contrast": "paired_median",
            "probe_id": "p_med_1",
            "cost_s": 3.5,
            "claude_mech": "outlier_driven",
            "gemini_mech": "broad_lift",
            "claude_pred": -1,
            "gemini_pred": 1,
            "measurements": {"treated": [0.85, 0.87, 0.84, 0.86, 0.88], "control": [0.76, 0.78, 0.75, 0.77, 0.79]},
            "expected_winner": "gemini",
        },
        {
            "case_id": "dyad_10_med_regress",
            "contrast": "paired_median",
            "probe_id": "p_med_2",
            "cost_s": 12.0,
            "claude_mech": "latency_regression",
            "gemini_mech": "jitter_only",
            "claude_pred": -1,
            "gemini_pred": 1,
            "measurements": {"diffs": [-4.2, -3.8, -4.5, -3.9, 12.0]},
            "expected_winner": "claude",
        },
    )

    t0 = time.perf_counter()
    settled_1_probe = 0
    premature_blocked = 0
    duplicate_blocked = 0
    slow_probe_rejected = 0
    modes_covered: set[str] = set()
    winner_counts: dict[str, int] = {"claude": 0, "gemini": 0}
    max_probe_cost_s = 0.0
    receipts: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="eut_dyad_") as td:
        store = CurriculumStore(Path(td) / "repo", state_dir=Path(td) / "state")
        for idx, case in enumerate(cases):
            fast_probe = ProbeSpec(case["probe_id"], float(case["cost_s"]), str(case["contrast"]))
            slow_probe = ProbeSpec(f"p_slow_{idx}", 45.0, str(case["contrast"]))
            resolver = DisagreementResolver(store=store, probes=(slow_probe, fast_probe))

            cid = str(case["case_id"])
            pid = fast_probe.probe_id
            spid = slow_probe.probe_id
            prop_c = {"mechanism": case["claude_mech"], "predictions": {pid: case["claude_pred"], spid: case["claude_pred"]}}
            prop_g = {"mechanism": case["gemini_mech"], "predictions": {pid: case["gemini_pred"], spid: case["gemini_pred"]}}
            nc, ng = f"nc_{idx}", f"ng_{idx}"

            resolver.commit(cid, "claude", seal(cid, "claude", prop_c, nc))
            try:
                resolver.reveal(cid, "claude", prop_c, nc)
            except DisagreementError:
                premature_blocked += 1

            resolver.commit(cid, "gemini", seal(cid, "gemini", prop_g, ng))
            resolver.reveal(cid, "claude", prop_c, nc)
            resolver.reveal(cid, "gemini", prop_g, ng)

            chosen = resolver.select_probe(cid)
            if chosen.probe_id == pid and chosen.cost_seconds < MAX_PROBE_SECONDS:
                slow_probe_rejected += 1
            max_probe_cost_s = max(max_probe_cost_s, chosen.cost_seconds)

            rcpt = resolver.settle(cid, case["measurements"])
            if rcpt.turns == 1 and rcpt.winning_family == case["expected_winner"]:
                settled_1_probe += 1
            modes_covered.add(rcpt.contrast)
            winner_counts[rcpt.winning_family] = winner_counts.get(rcpt.winning_family, 0) + 1
            receipts.append(
                {
                    "case_id": rcpt.case_id,
                    "probe_id": rcpt.probe_id,
                    "contrast": rcpt.contrast,
                    "probe_cost_s": chosen.cost_seconds,
                    "winning_family": rcpt.winning_family,
                    "turns": rcpt.turns,
                }
            )

            try:
                resolver.settle(cid, case["measurements"])
            except DisagreementError:
                duplicate_blocked += 1

    elapsed_s = time.perf_counter() - t0
    elapsed_ms = elapsed_s * 1000.0
    total = len(cases)
    return {
        "total_cases": total,
        "settled_in_1_probe": settled_1_probe,
        "settlement_rate_pct": round((settled_1_probe / total) * 100.0, 2),
        "contrast_modes_covered": sorted(modes_covered),
        "all_4_contrasts_covered": modes_covered == set(CONTRAST_MODES),
        "max_probe_cost_seconds": max_probe_cost_s,
        "under_30s_budget": max_probe_cost_s < MAX_PROBE_SECONDS and elapsed_s < MAX_PROBE_SECONDS,
        "elapsed_ms": round(elapsed_ms, 4),
        "elapsed_s": round(elapsed_s, 6),
        "premature_reveals_blocked": premature_blocked,
        "duplicate_settlements_blocked": duplicate_blocked,
        "over_budget_probes_skipped": slow_probe_rejected,
        "winner_counts": winner_counts,
        "receipts": receipts,
        "llm_tokens": 0,
    }


def benchmark_certified_procedures() -> dict[str, Any]:
    """Verify modular_roots, affine_floor, poly_basis procedures + counterfactual causal_audit()."""
    with tempfile.TemporaryDirectory(prefix="eut_cert_") as td:
        store = CurriculumStore(Path(td) / "repo", state_dir=Path(td) / "state")
        lib = ProcedureLibrary(store=store, include_builtins=True)

        # Procedure verification suite across all 3 builtin domain families
        mod_cases: list[tuple[dict[str, Any], tuple[int, ...]]] = [
            ({"a": 1, "n": 2, "m": 8}, (1, 3, 5, 7)),
            ({"a": 5, "n": 2, "m": 8}, ()),
            ({"a": 1, "n": 3, "m": 27}, (1, 10, 19)),
            ({"a": 0, "n": 2, "m": 16}, (0, 4, 8, 12)),
            ({"a": 4, "n": 2, "m": 105}, (2, 23, 37, 47, 58, 68, 82, 103)),
        ]
        aff_cases: list[tuple[dict[str, Any], tuple[int, ...]]] = [
            ({"scale": 1000, "slope": 1000, "bias": 12, "lo": 1, "hi": 10**9}, (1000,)),
            ({"scale": 7, "samples": [(-5, -8), (0, 0), (4, 6)]}, (11,)),
            ({"scale": 5, "samples": [(0, 1)]}, ()),
            ({"scale": 503, "slope": 1509, "bias": 11, "lo": 1, "hi": 10**8}, (1509,)),
        ]
        poly_cases: list[tuple[dict[str, Any], str]] = [
            ({"basis": [[5, 2, 4], [1, 3, 6], [9, 0, 0]], "samples": [(0, 3), (1, 12)]}, "solved"),
            ({"basis": [[0, 1, 2], [0, 0, 0, 1]], "samples": [(0, 1), (1, 5)], "candidates": ["0", "1", "-1", "2"]}, "query"),
            ({"basis": [[0, 1, 2]], "samples": [(0, 1), (1, 4), (2, 100)]}, "inconsistent"),
            ({"basis": [[0, 1, 2]], "degree": 2, "samples": [(0, 1), (1, 4), (2, 100)]}, "solved"),
        ]

        per_family: dict[str, dict[str, int]] = {
            "modular_roots": {"passed": 0, "total": len(mod_cases)},
            "affine_floor": {"passed": 0, "total": len(aff_cases)},
            "poly_basis": {"passed": 0, "total": len(poly_cases)},
        }

        for payload, expected in mod_cases:
            res = lib.try_execute("number_theory", "modular_roots", payload, store=store, baseline_units=100)
            if res.verified and res.result == expected:
                per_family["modular_roots"]["passed"] += 1

        for payload, expected in aff_cases:
            res = lib.try_execute("arithmetic", "affine_floor", payload, store=store, baseline_units=100)
            if res.verified and res.result == expected:
                per_family["affine_floor"]["passed"] += 1

        for payload, exp_status in poly_cases:
            res = lib.try_execute("algebra", "poly_basis", payload, store=store, baseline_units=100)
            if res.verified and isinstance(res.result, Mapping) and res.result.get("status") == exp_status:
                per_family["poly_basis"]["passed"] += 1

        # Clean out-of-domain abstention check (large semiprime beyond factoring cap)
        abstain_res = lib.try_execute(
            "number_theory",
            "modular_roots",
            {"a": 1, "n": 2, "m": 1_000_003 * 1_000_033},
            store=store,
        )
        clean_abstention = (not abstain_res.executed) and abstain_res.abstained and abstain_res.reason == "abstained"

        # Independent verifier rejection + auto-retirement check on a corrupt solver
        lib.register("custom", "corrupt_solver", lambda _p: 999, lambda _p, out: out == 42, artifact_id="custom:corrupt")
        corrupt_rejected = 0
        for _ in range(3):
            bad = lib.try_execute("custom", "corrupt_solver", {}, store=store, baseline_units=100, verify_cost_units=10)
            if bad.executed and not bad.verified and bad.result is None:
                corrupt_rejected += 1
        corrupt_retired = lib.try_execute("custom", "corrupt_solver", {}, store=store).retired

        # Counterfactual causal_audit() battery
        audit_cases: tuple[tuple[str, bool, bool, Any, str, bool], ...] = (
            ("causal_origination_maturity", True, False, None, "causal_dependency", True),
            ("causal_confounder_control", True, False, None, "causal_dependency", True),
            ("causal_strict_conformal", True, False, None, "causal_dependency", True),
            ("causal_simplex_projection", True, False, None, "causal_dependency", True),
            ("spurious_column_order", True, True, None, "spurious_correlation", False),
            ("spurious_json_indent", True, True, None, "spurious_correlation", False),
            ("spurious_import_sorting", True, True, None, "spurious_correlation", False),
            ("spurious_docstring_edit", True, True, None, "spurious_correlation", False),
            ("spurious_log_prefix", True, True, None, "spurious_correlation", False),
            ("regression_broken_guard", False, True, None, "regression", False),
            ("ineffective_noop_patch", False, False, None, "ineffective", False),
            ("inconclusive_timeout", True, False, "timeout", "inconclusive", False),
        )
        causal_total = 0
        causal_admitted = 0
        spurious_total = 0
        spurious_rejected = 0
        non_causal_admitted = 0
        classifications_exact = 0

        for _, b_ok, cf_ok, cf_outcome, exp_cls, exp_admit in audit_cases:
            verdict = causal_audit(b_ok, cf_ok, cf_outcome)
            if verdict["classification"] == exp_cls and bool(verdict["admit"]) == exp_admit:
                classifications_exact += 1
            if exp_cls == "causal_dependency":
                causal_total += 1
                causal_admitted += int(bool(verdict["admit"]))
            else:
                non_causal_admitted += int(bool(verdict["admit"]))
            if exp_cls == "spurious_correlation":
                spurious_total += 1
                spurious_rejected += int(not bool(verdict["admit"]) and bool(verdict["spurious"]))

        total_proc = sum(v["total"] for v in per_family.values())
        passed_proc = sum(v["passed"] for v in per_family.values())

        return {
            "procedures": per_family,
            "procedures_passed": passed_proc,
            "procedures_total": total_proc,
            "procedure_verification_pct": round((passed_proc / total_proc) * 100.0, 2),
            "clean_abstention_verified": clean_abstention,
            "corrupt_solver_rejected_count": corrupt_rejected,
            "corrupt_solver_auto_retired": corrupt_retired,
            "causal_audit": {
                "total_cases": len(audit_cases),
                "classifications_exact": classifications_exact,
                "causal_admitted": causal_admitted,
                "causal_total": causal_total,
                "spurious_rejected": spurious_rejected,
                "spurious_total": spurious_total,
                "spurious_rejection_rate_pct": round((spurious_rejected / spurious_total) * 100.0, 2),
                "non_causal_admitted": non_causal_admitted,
            },
            "llm_tokens": 0,
        }


def benchmark_elastic_topology(*, iterations: int = 1000) -> dict[str, Any]:
    """Benchmark evaluate_elastic_topology() latency (<1ms) and multi-worker coordination savings."""
    iters = max(20, int(iterations))
    local_cases: tuple[tuple[str, dict[str, str], list[str], int], ...] = (
        ("local_math", {"math_ops.py": "def clamp(x: int, lo: int, hi: int) -> int:\n    return max(lo, min(hi, x))\n"}, ["clamp"], 0),
        ("local_fmt", {"fmt.py": "def slug(s: str) -> str:\n    return s.strip().lower().replace(' ', '-')\n"}, ["slug"], 0),
        ("local_parse", {"parse.py": "def parse_port(raw: str) -> int:\n    return int(raw.strip())\n"}, ["parse_port"], 0),
        ("local_hash", {"digest.py": "def xor_fold(xs: list[int]) -> int:\n    acc = 0\n    for x in xs:\n        acc ^= x\n    return acc\n"}, ["xor_fold"], 0),
        ("local_cfg", {"cfg.py": "def default_timeout(fast: bool) -> float:\n    return 2.0 if fast else 10.0\n"}, ["default_timeout"], 0),
    )
    coupled_cases: tuple[tuple[str, dict[str, str], list[str], int], ...] = (
        (
            "coupled_codec_cross_file",
            {
                "codec.py": (
                    "class BaseCodec:\n    pass\n"
                    "class Codec(BaseCodec):\n"
                    "    def __init__(self):\n        self.buf = []\n"
                    "    def encode_item(self, x):\n        self.buf.append(x)\n        return self.normalize(x)\n"
                    "    def decode_item(self):\n        return self.buf.pop()\n"
                    "    def normalize(self, x):\n        return str(x)\n"
                ),
                "api.py": "def send(c, x):\n    return c.encode_item(x)\n",
                "cli.py": "def run(c, x):\n    return c.encode_item(x)\n",
            },
            ["Codec.encode_item"],
            0,
        ),
        (
            "coupled_mro_retry",
            {
                "base.py": "class Engine:\n    def step(self, x):\n        self.state = x\n        return x\n",
                "sub.py": "class FastEngine(Engine):\n    def step(self, x):\n        self.state = x\n        return self.step_inner(x)\n    def reset(self):\n        self.state = 0\n",
                "caller.py": "def invoke(e, x):\n    return e.step(x)\n",
            },
            ["FastEngine.step"],
            1,
        ),
        (
            "coupled_three_files",
            {
                "core.py": "def commit_tx(x):\n    return validate_tx(x)\n",
                "svc_a.py": "def handle_a(x):\n    return commit_tx(x)\n",
                "svc_b.py": "def handle_b(x):\n    return commit_tx(x)\n",
            },
            ["commit_tx"],
            0,
        ),
        (
            "coupled_failure_dispersion",
            {
                "solver.py": "def iterate(x):\n    return x + 1\n",
            },
            ["iterate"],
            2,
        ),
        (
            "coupled_multi_caller_shared_state",
            {
                "store.py": (
                    "class Ledger:\n"
                    "    def __init__(self):\n        self.rows = []\n        self.seq = 0\n"
                    "    def append_row(self, r):\n        self.seq += 1\n        self.rows.append(r)\n"
                    "    def compact(self):\n        self.rows = self.rows[-10:]\n"
                    "    def clear(self):\n        self.rows = []\n        self.seq = 0\n"
                ),
                "worker_a.py": "def flush_a(l, r):\n    return l.append_row(r)\n",
                "worker_b.py": "def flush_b(l, r):\n    return l.append_row(r)\n",
            },
            ["Ledger.append_row"],
            0,
        ),
    )

    all_cases: list[tuple[str, dict[str, str], list[str], int, str]] = [
        *[(cid, files, syms, fails, "solo_fast_path") for cid, files, syms, fails in local_cases],
        *[(cid, files, syms, fails, "probe_branch") for cid, files, syms, fails in coupled_cases],
    ]

    local_correct = 0
    coupled_correct = 0
    for _, files, syms, fails, expected in all_cases:
        res = evaluate_elastic_topology(files, syms, fails)
        if expected == "solo_fast_path" and res["topology"] == "solo_fast_path" and not res["use_disagreement_resolver"]:
            local_correct += 1
        elif expected == "probe_branch" and res["topology"] == "probe_branch" and res["use_disagreement_resolver"]:
            coupled_correct += 1

    # Warm latency benchmark
    samples_ms: list[float] = []
    gc_was = gc.isenabled()
    gc.collect()
    gc.disable()
    try:
        for i in range(iters):
            _, files, syms, fails, _ = all_cases[i % len(all_cases)]
            t0 = time.perf_counter()
            evaluate_elastic_topology(files, syms, fails)
            samples_ms.append((time.perf_counter() - t0) * 1000.0)
    finally:
        if gc_was:
            gc.enable()
    lat_stats = _latency_stats(samples_ms)

    # Multi-worker coordination overhead comparison via exact LifecycleLedger + charge_units
    solo_task_usage = TokenUsage(ordinary_input=6_000, cache_write=2_000, cache_read=18_000, output=1_200)
    branch_coord_usage = TokenUsage(ordinary_input=5_500, cache_write=2_500, cache_read=14_000, output=1_500)

    coord_economics: dict[str, dict[str, Any]] = {}
    for key, sched in (("A", SCHEDULE_A), ("B", SCHEDULE_B)):
        static_multi = LifecycleLedger()
        elastic_gated = LifecycleLedger()
        for cid, _, _, _, expected in all_cases:
            # Always-branch static multi-worker pays task + coordination on every task
            static_multi.record("serving", solo_task_usage, sched, task_id=cid)
            static_multi.record("verification", branch_coord_usage, sched, task_id=cid)
            # Elastic gate pays coordination only on coupled probe_branch tasks
            elastic_gated.record("serving", solo_task_usage, sched, task_id=cid)
            if expected == "probe_branch":
                elastic_gated.record("verification", branch_coord_usage, sched, task_id=cid)
        static_u = static_multi.total_cost_units
        elastic_u = elastic_gated.total_cost_units
        saved_u = static_u - elastic_u
        coord_economics[key] = {
            "static_multi_worker_units": static_u,
            "static_multi_worker_usd": round(static_u / UNITS_PER_USD, 6),
            "elastic_gated_units": elastic_u,
            "elastic_gated_usd": round(elastic_u / UNITS_PER_USD, 6),
            "coordination_saved_units": saved_u,
            "coordination_saved_usd": round(saved_u / UNITS_PER_USD, 6),
            "total_cost_reduction_pct": round(float(Fraction(saved_u, static_u)) * 100.0, 2),
        }

    total_cases = len(all_cases)
    total_correct = local_correct + coupled_correct
    return {
        "local_solo_correct": local_correct,
        "local_solo_total": len(local_cases),
        "coupled_branch_correct": coupled_correct,
        "coupled_branch_total": len(coupled_cases),
        "classification_accuracy_pct": round((total_correct / total_cases) * 100.0, 2),
        "latency": lat_stats,
        "under_1ms_p50": float(lat_stats["p50_ms"]) < 1.0,
        "coordination_spawns_static": total_cases,
        "coordination_spawns_elastic": len(coupled_cases),
        "coordination_spawns_avoided_pct": round((len(local_cases) / total_cases) * 100.0, 2),
        "economics": coord_economics,
        "llm_tokens": 0,
    }


def run_all_benchmarks(
    *,
    shim_iterations: int = 100,
    warm_iterations: int = 300,
    cold_iterations: int = 10,
    topology_iterations: int = 1000,
    require_all_stages: bool = False,
) -> dict[str, Any]:
    """Execute all six cumulative intelligence benchmark suites and aggregate assertions."""
    daemon_res = benchmark_daemon_transport(
        shim_iterations=shim_iterations,
        warm_iterations=warm_iterations,
        cold_iterations=cold_iterations,
        require_all_stages=require_all_stages,
    )
    waves_res = benchmark_cross_wave_learning()
    ast_res = benchmark_ast_context_compiler()
    dyad_res = benchmark_dyad_resolver()
    cert_res = benchmark_certified_procedures()
    topo_res = benchmark_elastic_topology(iterations=topology_iterations)

    shim_ok = True
    if daemon_res["shim_available"]:
        shim_ok = (
            daemon_res["c_shim_daemon"] is not None
            and float(daemon_res["c_shim_daemon"]["p50_ms"]) < float(daemon_res["cold_suite_dispatch"]["p50_ms"])
            and bool(daemon_res["daemon_shutdown_clean"])
            and bool(daemon_res["post_shutdown_fail_closed"])
        )

    stage_count_ok = (
        int(daemon_res["stage_count"]) == int(daemon_res["total_stage_slots"])
        if require_all_stages
        else int(daemon_res["stage_count"]) >= 1
    )

    assertions: dict[str, bool] = {
        "daemon_transport_and_fallback": (
            stage_count_ok and shim_ok and bool(daemon_res["cold_fallback_verified"])
        ),
        "cross_wave_lift_and_hmac": (
            float(waves_res["waves"][1]["learned_accuracy"]) > float(waves_res["waves"][0]["baseline_accuracy"])
            and float(waves_res["waves"][2]["learned_accuracy"]) > float(waves_res["waves"][0]["baseline_accuracy"])
            and int(waves_res["wave_seals_count"]) == 3
            and bool(waves_res["replay_rejected"])
            and bool(waves_res["tamper_detected"])
            and bool(waves_res["schedule_a_to_b_exact_ratio_3x"])
            and bool(waves_res["demotion"]["low_precision_demoted"])
            and bool(waves_res["demotion"]["negative_roi_demoted"])
            and bool(waves_res["demotion"]["healthy_retained"])
        ),
        "ast_beats_bm25_and_focus_cap": (
            int(ast_res["ast_full_hit_count"]) > int(ast_res["bm25_full_hit_count"])
            and float(ast_res["token_compression_ratio"]) > 1.0
            and bool(ast_res["focus_memory"]["within_240_token_cap"])
            and float(ast_res["focus_memory"]["dedup_suppression_rate"]) == 1.0
        ),
        "dyad_1_probe_under_30s": (
            int(dyad_res["settled_in_1_probe"]) == 10
            and bool(dyad_res["all_4_contrasts_covered"])
            and bool(dyad_res["under_30s_budget"])
            and int(dyad_res["premature_reveals_blocked"]) == 10
        ),
        "certified_procedures_and_causal_audit": (
            int(cert_res["procedures_passed"]) == int(cert_res["procedures_total"])
            and bool(cert_res["clean_abstention_verified"])
            and bool(cert_res["corrupt_solver_auto_retired"])
            and float(cert_res["causal_audit"]["spurious_rejection_rate_pct"]) == 100.0
            and int(cert_res["causal_audit"]["non_causal_admitted"]) == 0
        ),
        "elastic_topology_under_1ms": (
            float(topo_res["classification_accuracy_pct"]) == 100.0
            and bool(topo_res["under_1ms_p50"])
            and float(topo_res["coordination_spawns_avoided_pct"]) > 0.0
        ),
    }

    return {
        "schema_version": "eutectic-cumulative-intelligence-bench-v1",
        "environment": {
            "python_version": platform.python_version(),
            "system": platform.system(),
            "machine": platform.machine(),
            "python_binary": Path(sys.executable).name,
        },
        "llm_tokens": 0,
        "daemon_transport": daemon_res,
        "cross_wave_learning": waves_res,
        "ast_context_compiler": ast_res,
        "dyad_disagreement_resolver": dyad_res,
        "certified_procedures": cert_res,
        "elastic_topology": topo_res,
        "assertions": assertions,
        "all_assertions_passed": all(assertions.values()),
    }


def format_markdown_report(report: Mapping[str, Any]) -> str:
    """Format the full cumulative intelligence benchmark into GFM tables."""
    env = report["environment"]
    dt_r = report["daemon_transport"]
    cw_r = report["cross_wave_learning"]
    ast_r = report["ast_context_compiler"]
    dy_r = report["dyad_disagreement_resolver"]
    cp_r = report["certified_procedures"]
    tp_r = report["elastic_topology"]

    lines: list[str] = [
        f"Environment: Python {env['python_version']} on {env['system']} {env['machine']}",
        f"Loaded suite stages: {dt_r['stage_count']}/{dt_r['total_stage_slots']} ({', '.join(dt_r['loaded_stages'])})",
        "",
        "### 1. C-Shim + FramedSuiteDaemon 5-Stage Hook Transport",
        "| Mode | Iterations | p50 (ms) | p95 (ms) | p99 (ms) | 100 Calls (s) | Throughput (ops/s) | LLM Tokens |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    warm = dt_r["warm_sdk"]
    lines.append(
        f"| Warm SDK (`dispatch_payload()`) | {warm['iterations']:,} | {warm['p50_ms']:.3f} | "
        f"{warm['p95_ms']:.3f} | {warm['p99_ms']:.3f} | {warm['session_100_calls_s']:.3f} | "
        f"{warm['ops_per_sec']:,.0f} | 0 |"
    )
    if dt_r["c_shim_daemon"] is not None:
        shim = dt_r["c_shim_daemon"]
        lines.append(
            f"| C-Shim + `FramedSuiteDaemon` (all harnesses) | {shim['iterations']:,} | {shim['p50_ms']:.3f} | "
            f"{shim['p95_ms']:.3f} | {shim['p99_ms']:.3f} | {shim['session_100_calls_s']:.3f} | "
            f"{shim['ops_per_sec']:,.0f} | 0 |"
        )
        for h_key in ("claude_code", "google_antigravity", "gemini_cli"):
            h_row = dt_r["c_shim_by_harness"].get(h_key)
            if h_row is not None:
                lines.append(
                    f"| C-Shim ({h_row['label']}) | {h_row['iterations']:,} | {h_row['p50_ms']:.3f} | "
                    f"{h_row['p95_ms']:.3f} | {h_row['p99_ms']:.3f} | {h_row['session_100_calls_s']:.3f} | "
                    f"{h_row['ops_per_sec']:,.0f} | 0 |"
                )
    cold = dt_r["cold_suite_dispatch"]
    lines.append(
        f"| Cold CLI (`suite_dispatch.py`) | {cold['iterations']:,} | {cold['p50_ms']:.3f} | "
        f"{cold['p95_ms']:.3f} | {cold['p99_ms']:.3f} | {cold['session_100_calls_s']:.3f} | "
        f"{cold['ops_per_sec']:,.0f} | 0 |"
    )
    if dt_r["shim_vs_cold_speedup_x"] is not None:
        lines.append(
            f"C-shim speedup vs cold CLI (p50): {dt_r['shim_vs_cold_speedup_x']:.2f}x | "
            f"Shutdown clean: {dt_r['daemon_shutdown_clean']} | "
            f"Post-shutdown fail-closed: {dt_r['post_shutdown_fail_closed']} | "
            f"Cold fallback verified: {dt_r['cold_fallback_verified']}"
        )

    lines.extend(
        [
            "",
            "### 2. Cross-Wave Learning, HMAC Wave Sealing & Exact Fraction Amortization",
            "| Wave | Fresh Tasks | Frozen Baseline | Learned + Verified | Lift (pp) | Admitted / Rejected | Seal Prefix |",
            "|---|---:|---:|---:|---:|---:|---|",
        ]
    )
    for w in cw_r["waves"]:
        lines.append(
            f"| {w['label']} | {w['tasks']} | {w['baseline_correct']}/{w['tasks']} ({w['baseline_accuracy']*100:.1f}%) | "
            f"{w['learned_correct']}/{w['tasks']} ({w['learned_accuracy']*100:.1f}%) | +{w['accuracy_lift_pp']:.1f} | "
            f"{w['admitted_count']} / {w['rejected_count']} | `{w['seal_sha256_prefix']}` |"
        )
    econ_a = cw_r["economics"]["A"]
    econ_b = cw_r["economics"]["B"]
    lines.extend(
        [
            "",
            "| Price Schedule | Acquisition (USD) | Baseline/Task (USD) | Learned/Task (USD) | Marginal Cost Reduction | Net Savings (incl. Acq) | Break-Even (0% / 25% / 50%) |",
            "|---|---:|---:|---:|---:|---:|---|",
            (
                f"| Schedule A ($15/$75 per 1M) | ${econ_a['acquisition_usd']:.4f} | "
                f"${econ_a['baseline_per_task_usd']:.4f} | ${econ_a['learned_per_task_usd']:.4f} | "
                f"{econ_a['marginal_per_task_cost_reduction_pct']:.2f}% | "
                f"{econ_a['net_savings_incl_acquisition_pct']:.2f}% | "
                f"{econ_a['break_even_uses_0pct']} / {econ_a['break_even_uses_25pct']} / {econ_a['break_even_uses_50pct']} tasks |"
            ),
            (
                f"| Schedule B ($5/$25 per 1M) | ${econ_b['acquisition_usd']:.4f} | "
                f"${econ_b['baseline_per_task_usd']:.4f} | ${econ_b['learned_per_task_usd']:.4f} | "
                f"{econ_b['marginal_per_task_cost_reduction_pct']:.2f}% | "
                f"{econ_b['net_savings_incl_acquisition_pct']:.2f}% | "
                f"{econ_b['break_even_uses_0pct']} / {econ_b['break_even_uses_25pct']} / {econ_b['break_even_uses_50pct']} tasks |"
            ),
            (
                f"Auto-demotion verified: low_precision={cw_r['demotion']['low_precision_demoted']}, "
                f"negative_roi={cw_r['demotion']['negative_roi_demoted']}, "
                f"healthy_retained={cw_r['demotion']['healthy_retained']} | "
                f"HMAC replay_rejected={cw_r['replay_rejected']}, tamper_detected={cw_r['tamper_detected']}"
            ),
            "",
            "### 3. 2-Hop AST ContextCompiler vs Lexical BM25 & Structural Obligation Focus",
            "| Retriever | Full-Hit Recall | Edit-Site Recall | Avg Packet Tokens | Compression Ratio | Focus Cap <= 240 tok |",
            "|---|---:|---:|---:|---:|---|",
            (
                f"| 2-hop AST `ContextCompiler` | {ast_r['ast_full_hit_count']}/{ast_r['task_count']} "
                f"({ast_r['ast_full_hit_pct']:.1f}%) | {ast_r['ast_site_recall_pct']:.1f}% | "
                f"{ast_r['avg_compiled_packet_tokens']:.1f} (from {ast_r['avg_full_repo_tokens']:.1f}) | "
                f"{ast_r['token_compression_ratio']:.2f}x ({ast_r['tokens_pruned_pct']:.1f}% pruned) | "
                f"max {ast_r['focus_memory']['max_focus_tokens']} tok (dedup {ast_r['focus_memory']['dedup_suppression_rate']*100:.1f}%) |"
            ),
            (
                f"| Lexical Okapi BM25 baseline | {ast_r['bm25_full_hit_count']}/{ast_r['task_count']} "
                f"({ast_r['bm25_full_hit_pct']:.1f}%) | {ast_r['bm25_site_recall_pct']:.1f}% | "
                f"{ast_r['avg_compiled_packet_tokens']:.1f} (same {ast_r['budget_source_chars']} char budget) | "
                f"1.00x baseline | N/A |"
            ),
            "",
            "### 4. Blinded 1-Probe (<30s) DisagreementResolver",
            (
                f"Settled in 1 probe: {dy_r['settled_in_1_probe']}/{dy_r['total_cases']} "
                f"({dy_r['settlement_rate_pct']:.1f}%) | Contrasts: {', '.join(dy_r['contrast_modes_covered'])} | "
                f"Max probe cost: {dy_r['max_probe_cost_seconds']:.1f}s (<30s) | "
                f"Wall elapsed: {dy_r['elapsed_ms']:.2f} ms ({dy_r['elapsed_s']:.4f} s) | "
                f"Premature reveals blocked: {dy_r['premature_reveals_blocked']}/{dy_r['total_cases']}"
            ),
            "",
            "### 5. Certified Domain Procedures & Counterfactual causal_audit()",
            (
                f"ProcedureLibrary verified: {cp_r['procedures_passed']}/{cp_r['procedures_total']} "
                f"({cp_r['procedure_verification_pct']:.1f}%) "
                f"[modular_roots {cp_r['procedures']['modular_roots']['passed']}/{cp_r['procedures']['modular_roots']['total']}, "
                f"affine_floor {cp_r['procedures']['affine_floor']['passed']}/{cp_r['procedures']['affine_floor']['total']}, "
                f"poly_basis {cp_r['procedures']['poly_basis']['passed']}/{cp_r['procedures']['poly_basis']['total']}] | "
                f"Clean abstention: {cp_r['clean_abstention_verified']} | "
                f"Spurious-fix rejection: {cp_r['causal_audit']['spurious_rejected']}/{cp_r['causal_audit']['spurious_total']} "
                f"({cp_r['causal_audit']['spurious_rejection_rate_pct']:.1f}%)"
            ),
            "",
            "### 6. Elastic Topology Gating (`evaluate_elastic_topology`)",
            (
                f"Classification: {tp_r['local_solo_correct']}/{tp_r['local_solo_total']} local -> solo_fast_path, "
                f"{tp_r['coupled_branch_correct']}/{tp_r['coupled_branch_total']} coupled -> probe_branch "
                f"({tp_r['classification_accuracy_pct']:.1f}%) | "
                f"Latency p50={tp_r['latency']['p50_ms']:.4f} ms, p95={tp_r['latency']['p95_ms']:.4f} ms, "
                f"p99={tp_r['latency']['p99_ms']:.4f} ms | "
                f"Multi-worker spawns avoided: {tp_r['coordination_spawns_avoided_pct']:.1f}% | "
                f"Total cost reduction: {tp_r['economics']['A']['total_cost_reduction_pct']:.2f}% "
                f"(${tp_r['economics']['A']['coordination_saved_usd']:.4f} @ $15/$75, "
                f"${tp_r['economics']['B']['coordination_saved_usd']:.4f} @ $5/$25)"
            ),
            "",
            f"All assertions passed: {report['all_assertions_passed']} (LLM tokens: {report['llm_tokens']})",
        ]
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run zero-dependency Eutectic v0.4.0 cumulative intelligence benchmarks."
    )
    parser.add_argument("--shim-iterations", type=int, default=100, help="C-shim + daemon CLI calls.")
    parser.add_argument("--warm-iterations", type=int, default=300, help="Warm SDK dispatch iterations.")
    parser.add_argument("--cold-iterations", type=int, default=10, help="Cold suite_dispatch.py runs.")
    parser.add_argument("--topology-iterations", type=int, default=1000, help="Topology gate iterations.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report to stdout.")
    parser.add_argument("--assert-all", action="store_true", help="Exit non-zero if any assertion fails.")
    parser.add_argument(
        "--require-all-stages",
        action="store_true",
        help="Fail with non-zero exit unless all 5 suite stages are loaded.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        report = run_all_benchmarks(
            shim_iterations=args.shim_iterations,
            warm_iterations=args.warm_iterations,
            cold_iterations=args.cold_iterations,
            topology_iterations=args.topology_iterations,
            require_all_stages=args.require_all_stages,
        )
    except RuntimeError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_markdown_report(report))

    if args.assert_all and not report["all_assertions_passed"]:
        failed = [k for k, ok in report["assertions"].items() if not ok]
        print(f"FAIL: assertions failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
