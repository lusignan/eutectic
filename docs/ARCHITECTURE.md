# `eutectic` architecture

This document specifies the internal architecture of `eutectic` (`v0.4.3`): its tri-harness hook adapter (**Claude Code**, **Google Antigravity**, and **Gemini CLI**), its core **Alloy** (`eutectic.alloy`) 8-stage routing policy and elastic topology selector, negation-safe text extraction, dual-window quota state machine with pace-deficit convexity and per-pool `900s` transient `429` cooldown isolation, Layer-3 POLA and Turn-1 delta context-hygiene guards, AST-enriched isolated audit packets, HMAC-authenticated cumulative intelligence (`store`, `economics`, `compiler`, `dyad`, `certificates`), zero-lockout `AF_UNIX` daemon transport (`daemon` / `eutectic_shim.c`), and cross-platform persistence contract.

---

## 1. Module Topology

`eutectic` ships zero third-party runtime dependencies (pure Python 3.9+ stdlib plus an optional POSIX C shim, `mypy --strict` clean) and separates control-plane mechanics, routing policy, and cumulative-intelligence verification across `src/eutectic/`:

| Module | Layer | Responsibility |
|---|---|---|
| `adapters.py` | Control Plane | Auto-detects tri-harness hook schema (`claude-code` snake_case, `antigravity` camelCase, `gemini-cli` `BeforeTool`/`AfterTool`/`BeforeToolSelection` via `handle_gemini_cli_payload`), infers active session model from transcript tail (`infer_transcript_model`), translates Claude Code `Task`/`Agent`/`*swarm*` rewrites into `hookSpecificOutput.updatedInput`, enforces role-calibrated worker horizons (across edits, shell, and `READ_TOOLS`), Layer-3 POLA (`worker.readonly_pola_denied`), test locks (`worker.test_lock_denied`), unchanged duplicate reads (`read.unchanged_duplicate_denied`), `[allow-inline]` isolation, `manage_task` poll caps, heavy parent read offload, Architect inline edit caps, and `PostToolUse`/`AfterTool` 429 error capture. |
| `config.py` | Control Plane | Immutable `RouterConfig` (`AlloyConfig` alias), `ModelPool` with semantic role-slot properties, named presets (`claude-code`, `antigravity`, `multi-provider`), `Thresholds` (including `0.02` Builder floors, `pace_deficit_gamma=0.35`, `transient_429_cooldown_seconds=900.0` aliased with `capacity_429_cooldown_seconds`, `max_prose_audit_rounds=2`, `max_spec_audit_rounds=2`, `max_worker_test_failures=1`, role-calibrated horizons `max_scout_worker_turns=20` / `max_auditor_worker_turns=24` / `max_grunt_worker_turns=25` / `max_worker_turns=50`, Turn-1 delta token horizons `max_worker_context_delta_tokens=180_000` / `hard_max_worker_context_delta_tokens=300_000` / `hard_max_worker_context_tokens=400_000` / `allow_long_worker_context_token_increment=40_000`, `cache_hysteresis_transcript_bytes=64_000`, `min_duplicate_read_bytes=8_192`, `duplicate_read_window_turns=20`, `max_narrow_read_lines=160`, `max_status_read_lines=120`, `max_consecutive_task_polls=2`, `scout_offload_transcript_bytes=250_000`, `max_parent_reads_heavy=12`, `max_parent_read_batches_heavy=2`, `max_executor_ops_heavy=8`, `max_executor_ops_batches_heavy=3`, `allow_polling_monitors=0`), validated `"exclusivity"` (`"architect-builder-only"` / `"architect-builder-code"`) and `config_warnings`, layered JSON discovery with git worktree `.git`-file inheritance, and cross-platform state paths. |
| `text.py` | Control Plane | Offset-preserving Markdown code-span masking (`mask_code_spans`, `strip_code_spans`), header-bounded worker tag extraction (`extract_worker_tags` including `[scout]`, `[q-scout]`/`[scout-low]`, `[locked-tests]`/`[ratchet]`, `[swarm-monitor]`, and all scoped override flags), split turn-flag sets (`BYPASS_TURN_FLAGS`, `INLINE_EDIT_TURN_FLAGS`, `SCOUT_TAGS`, `QUARANTINED_SCOUT_TAGS`, `CODE_EXCLUSIVITY_FLAGS`, `TEST_LOCK_TAGS`, `STEPDOWN_OVERRIDE_FLAGS`, `REREAD_OVERRIDE_FLAGS`, `WORKER_EDIT_OVERRIDE_FLAGS`, `TEST_EDIT_OVERRIDE_FLAGS`, `MONITOR_OVERRIDE_FLAGS`, `SCHEDULE_OVERRIDE_FLAGS`, `LONG_WORKER_OVERRIDE_FLAGS`, `PARENT_READ_OVERRIDE_FLAGS`, `RED_AUDIT_OVERRIDE_FLAGS`, `SPEC_AUDIT_OVERRIDE_FLAGS`, `CLEAN_ROOM_OVERRIDE_FLAGS`), exclusivity helpers (`is_carbon_neon_exclusive`, `is_code_scoped_exclusive`), plain-English human audit family override extraction (`extract_audit_family_override` outside code spans and negated clauses), and negation/audit-noun scrubbing. |
| `quota.py` | Control Plane | Dual-window `resetTime`-aware quota state machine: reverse-seek `transcript_full.jsonl` scanning (7-day horizon, up to 8 recent transcripts) for `swarm(models)` snapshots, live `[quota]` warnings (`<pct>% remaining, resets at <ISO>`), `Swarm Worker (<name>)` HTTP 429 crashes resolved against `worker_roster.json`, and `<SYSTEM_MESSAGE>` third-party 429 alerts (`until <ISO>` / `resets at <ISO>` / `Resets in <duration>`), per-pool `900s` transient 429 cooldown isolation (`TRANSIENT_429_POOLS`, `model_pool_for`, `active_429_pools`, `is_pool_in_429_cooldown`) immune to `100%` `swarm(models)` snapshots until window expiry, transcript-first reconciliation with lazy `urllib.request` Language Server `GetCascadeModelConfigData` 5h polling, `claude-*` and `gpt-*` third-party pool tracking (`gpt_pool_exhausted`), expired `gemini_reset_ts` replenishment, pace-deficit convex horizon floors (`effective_builder_xhigh_floors`), and `PostToolUse` flush-race invalidation. |
| `guards.py` | Control Plane | `PreToolUse` guards: `resolve_transcript_path()` (explicit priority plus path-traversal-safe `conversationId`/`session_id` fallback into `EUTECTIC_BRAIN_DIR` / `MODEL_ROUTER_BRAIN_DIR`), `_inspect_transcript_role()` root-coordinator protection across `USER_INPUT`/`USER_EXPLICIT`, `CHECKPOINT` compactions, and `enter_plan_mode` plan-review turns, multi-message human turn window extraction (`infer_active_human_turn_input` / `_extract_transcript_human_turn_window` across assistant `Stop` boundaries with stat/CRC-validated small-transcript caching), `/btw` `<side_question>` exemption (`_is_side_question_context`), unmanaged `invoke_subagent` and `run_workflow` blockers, lean/heavy inline Architect code edit caps plus separate doc edit budget (`DOC_EXTENSIONS`), heavy parent read offload (`parent.scout_offload_required` with bounded `<= 120`-line status/log exemptions) and Executor drift cap (`executor.parent_drift_denied`), one-shot polling schedule blocker (`executor.polling_schedule_denied`), `manage_task` consecutive status-poll cap (`handle_manage_task` -> `executor.task_status_poll_denied`), zero-write unchanged duplicate-read dedup (`check_unchanged_duplicate_read` -> `read.unchanged_duplicate_denied`), role-calibrated worker horizons with Turn-1 delta token ceilings (`+180K` soft / `+300K` hard / `400K` raw) and repo-free handoff prompts (`check_worker_context_horizon`), doc/scratch churn exemptions (`_is_diff_churn_exempt_path`) and `>= 100 KB` Python monolith extraction crediting (`check_worker_diff_blast_radius`), Layer-3 POLA read-only locks (`check_worker_readonly_pola`), `[locked-tests]`/`[ratchet]` test-file write locks (`check_worker_test_lock`), and closed-loop worker failure-streak breaker (`check_worker_edit_trajectory`). |
| `alloy.py` | Policy Engine | **The Model Alloy component**: 8-stage cognitive-asymmetry & Research & Audit Dyad classifier including warm-cache step-down hysteresis veto (`swarm.cache_hysteresis_veto`), automatic per-pool `429` `Opus -> Sonnet -> Architect` (`forensic -> grunt_high -> architect`, `cross_audit.sonnet_fallback` -> `cross_audit.dyad_fallback`) failover cascade, plain-English human audit family overrides (`_resolve_human_audit_family_override` -> `cross_audit.human_family_override` on authorized `[cross-audit]`/`[triad-audit]` dispatches), and per-pool grunt failover, Pareto-dominated `hydrogen-xhigh` rewrite (`hydrogen.xhigh_pareto_rewrite`), quarantined `[q-scout]`/`[scout-low]` routing (`scout.tag_quarantined_low` -> `failover_grunt_low`), code-scoped `"architect-builder-code"` exclusivity (`grunt.code_exclusivity_light_offload`), standing polling monitor blocking (`swarm.polling_monitor_denied`), isolated Stage 4 audit `fork`/`resume`, rationale, and red-build guards (`audit.unverified_red_build_denied`), pre-build specification-audit convergence cap (`max_spec_audit_rounds=2` -> `audit.spec_audit_loop_denied` with `is_doc_only_revision_dispatch` non-reset), `[scout]` Tier C `builder_high` routing (`scout.tag_high`), pace-deficit elasticity-tiered Builder routing, stateful `swarm(action="model")` escalation/step-down, bidirectional `Builder != Auditor` anti-self-grading, `max_prose_audit_rounds` overflow, elastic AST topology scoring (`evaluate_elastic_topology`: `solo_fast_path` vs `probe_branch`), and per-role outcome telemetry (`record_role_outcome`), returning structured `RouteExplanation` records. |
| `audit_packet.py` | Verification | Zero-dependency isolated-context Stage 4 Audit Packet builder (`AuditPacket`, `resolve_audit_base_ref`, `build_audit_packet`, `format_audit_packet`, `detect_structural_obligations`): resolves `--base auto` (branch merge-base / `HEAD~1` / `HEAD`), extracts changed & untracked files, line-exact AST-resolved Python symbols and bounded enclosing symbol bodies (`changed_symbol_bodies`), delegates AST structural obligation detection directly to `compiler.StructuralObligationMemory.detect_ast_signatures` and `_OBLIGATIONS`, runs anti-Goodhart static exploit detection (`exploit_warnings`), and packages bounded diffs, locked spec excerpts, and optional verification output with zero Builder narrative rationale. |
| `store.py` | Persistence | HMAC-SHA256 authenticated, `fcntl.flock`-serialized curriculum store (`CurriculumStore`, `StoreIntegrityError`, `canonical_json`, `sha256_json`) with `{version, data, hmac}` envelope verification, `O_NOFOLLOW` symlink checks, atomic sibling replacement, and cryptographic wave sealing (`seal_wave`, `ingest_verified_wave`) preventing unsealed or replayed wave admission. |
| `economics.py` | Economics | Exact integer-unit lifecycle cost accounting (`LifecycleLedger`, `PriceSchedule`, `TokenUsage`, `charge_units` via `Fraction` at `UNITS_PER_USD = 2_000_000_000`, `SCHEDULE_A` $15/$75 and `SCHEDULE_B` $5/$25 per 1M tokens with `1.25x` cache write and `0.10x` cache read weighting), `break_even_uses`, `ArtifactStats`, and `should_demote_artifact` retirement gating. |
| `compiler.py` | Intelligence | Tier-2 structural obligation memory (`StructuralObligationMemory`: `detect_ast_signatures`, `distill_from_verified_repair`, `project_focus` with `<= 240`-token caps and per-session SHA-256 deduplication) and Tier-3 AST closure context compiler (`ContextCompiler`, `CodeBlock`, `CompilerWeights`, `extract_blocks`, `build_structural_closure`, `compile_packet`, `measure_coverage`, `fit_leave_one_out`). |
| `daemon.py` / `eutectic_shim.c` | Transport | Zero-lockout `AF_UNIX` 4-byte length-prefixed (`MAX_FRAME_BYTES = 16 MiB`, `request_timeout_s = 10.0`) suite hook daemon (`FramedSuiteDaemon`, `compile_shim`, `ensure_daemon`, `send_framed_request`, `shutdown_daemon`, `is_daemon_running`, `default_socket_path`) with `0o700` socket-directory/UID verification, `st_ino`-guarded socket unlink on idle/`SIGTERM`/`atexit`, `.sha256` sidecar auto-recompile, and a compiled POSIX C11 client shim (`eutectic-shim`) supporting fallback `mkstemp` stdin spill and security fail-closed vs. default operational fail-open semantics. |
| `dyad.py` | Verification | Zero-debate cross-family (`claude` vs `gemini`) disagreement and consensus resolver (`DisagreementResolver`, `ProbeSpec`, `ResolutionReceipt`, `DisagreementError`, `seal`, `evaluate_contrast`, `register_null_baseline`) enforcing blinded SHA-256 commit/reveal before selecting the cheapest separating probe (`<= 30s`) across four contrast modes (`difference`, `balance`, `concentration`, `paired_median`), including blinded consensus settlement against an opposing `null_baseline`. |
| `certificates.py` / `_cert_solvers.py` | Verification | Independently verified solver procedure library (`ProcedureLibrary`, `CertifiedResult`, `BUILTIN_PROCEDURES`), counterfactual ablation auditor (`causal_audit`), automatic low-value artifact retirement via `economics.should_demote_artifact`, and three exact solver/verifier pairs (`modular_roots`, `affine_floor`, `poly_basis`). |
| `replay.py` | Analytics | Strictly read-only streaming replay engine (`discover_transcripts`, `replay_transcripts`, `ReplaySummary` with `max_slot_share`, `format_replay_report`) for historical Claude Code and Antigravity JSONL transcripts: simulates routing (passing `cooldown_pools_override=frozenset()` so replay never touches live `quota_cache.json`), inline `[quota]` and `Swarm Worker` 429 quota failovers, isolated/red-build/polling-monitor/polling-schedule/`manage_task` poll blocks, warm cache-hysteresis vetoes, Layer-3 POLA blocks, test-lock blocks, parent edit/read/Executor-drift caps, Turn-1 delta worker horizons, and failure-streak escalations purely in-memory without touching live state files. |
| `cli.py` / `__main__.py` | Control Plane | Tri-harness `decide()` (routing `swarm`, `invoke_subagent`, `run_workflow`, `schedule`, `manage_task`, `EDIT_TOOLS`, and `EXECUTOR_OP_TOOLS` with `resolve_transcript_path()` and `cwd` passed into horizon checks), `--explain --harness {auto,claude-code,antigravity,gemini-cli}`, lazy-imported `--replay`, `--audit-packet [--base auto|REF] [--spec] [--max-chars] [--verify-cmd] [--cwd] [--json]`, `--refresh-quota`, and cumulative-intelligence commands (`--compile-packet`, `--issue`, `--resolve-dyad` supporting single-case and `{"cases": [...]}` batch payloads, `--lifecycle-ledger`, `--ensure-daemon`, `--shutdown-daemon`, `--procedures`). Fails open cleanly on malformed stdin. |

The executable hook shim `hooks/eutectic_hook.py` prepends `src/` to `sys.path`, re-exports the public API, and invokes `cli.main()`. For multi-plugin deployments, `hooks/suite_dispatch.py` (see [`examples/claude-code-suite-settings.example.json`](../examples/claude-code-suite-settings.example.json)) reads stdin JSON once and evaluates all installed sibling plugins in-process in a single Python interpreter in deterministic safety order (`git_ledger_rotate` -> `ast_merge_gate` -> `execution_governor` -> `epistemic_hooks` -> `eutectic`, configurable via `EUTECTIC_SUITE_ROOTS` with `MODEL_ROUTER_SUITE_ROOTS` fallback and legacy `model_router` override-key support), short-circuiting on the first deny/block decision and composing Claude Code `updatedInput`, Google Antigravity `overwrite`, and Gemini CLI `tool_input` mutations across stages. When paired with `eutectic.daemon`, `build_warm_dispatcher()` pre-binds all installed stage handlers once so `eutectic-shim` dispatches every hook call over a local `AF_UNIX` socket without paying cold Python startup.

### Backward-Compatibility Shims

To avoid breaking existing hooks, scripts, or workspace configs during migration from `model-router` to `eutectic`, the repository preserves full compatibility layers:
- **Python package shim (`src/model_router/`):** Thin typed re-export modules (`py.typed` included) delegating to `eutectic.*` while preserving lazy `__getattr__` loading for `audit_packet` and `replay`.
- **Hook & CLI aliases:** `hooks/model_stack_router.py` delegates to `eutectic`, and `pyproject.toml` exposes both `eutectic` and `model-router` console scripts (plus `python3 -m model_router`).
- **Config & environment fallbacks:** Directory config discovery merges in ascending precedence (`alloy.json` < `model-router.json` < `eutectic.json`, across `.agents/`, `$PLUGIN_DATA`, `~/.config/{model-router,eutectic}`, and `~/.gemini/config/`). Every `EUTECTIC_*` environment variable falls back to `MODEL_ROUTER_*` and then `AGY_ROUTER_*`, and `[bypass-router]` remains accepted alongside `[bypass-eutectic]`.

---

## 2. Tri-Harness Hook Adapter, `resolve_transcript_path()` & `default_preset` (`adapters.py`, `guards.py`, `cli.py`)

`detect_harness(payload, harness_override="auto")` inspects top-level keys in constant time:
- `hook_event_name` or `event` in `("BeforeTool", "AfterTool", "BeforeToolSelection")` -> `"gemini-cli"`
- `"toolCall"` or `"hookEventName"` -> `"antigravity"`
- `"tool_name"` or `"hook_event_name"` or `"tool_input"` -> `"claude-code"`

| Capability | Claude Code Hook Contract | Google Antigravity Hook Contract | Gemini CLI Hook Contract |
|---|---|---|---|
| **Event names** | `PreToolUse` / `PostToolUse` | `PreToolUse` / `PostToolUse` | `BeforeTool` / `AfterTool` / `BeforeToolSelection` |
| **Worker dispatch tool** | `tool_name` in `("Task", "Agent")` (`tool_input.description`, `tool_input.prompt`, `tool_input.model`) or `*swarm*` | `toolCall.name` matching `*swarm*` (`args.name`, `args.brief`, `args.model`) | `tool_name` matching `*swarm*` (deny or pass-through `{}`) |
| **Model rewrite / deny response** | `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow\|deny", "permissionDecisionReason": "...", "updatedInput": {...}}}` | `{"decision": "allow", "overwrite": {"model": "<target>"}}` / `{"decision": "deny", "reason": "..."}` | `{"decision": "deny", "reason": "..."}` / `{}` |
| **Pass-through allow** | `{}` | `{"decision": "allow"}` | `{}` |
| **Edit / Read / Shell guards** | `CLAUDE_CODE_EDIT_TOOLS`, `CLAUDE_CODE_READ_TOOLS`, `CLAUDE_CODE_SHELL_TOOLS` (`Bash`) | `EDIT_TOOLS`, `READ_TOOLS`, `run_command`, `schedule`, `manage_task` | `write_file`/`replace`/`edit_file`, `read_file`/`read_many_files`/`grep_search`/`glob`, `run_shell_command`, `schedule`, `manage_task` |
| **Post-tool 429 capture** | `payload.error`, `payload.tool_response.error`, or string `tool_response` matching quota markers | `payload.error` + `resolve_transcript_path()` | `AfterTool` `payload.error` or `tool_response` matching quota markers |

### `resolve_transcript_path()` & Root-Parent Safety

`resolve_transcript_path(payload)` resolves the active JSONL transcript consistently across all three harnesses:
1. Checks explicit fields in strict priority order: `agentTranscriptPath` > `transcriptPath` > `transcript_path` > `agent_transcript_path`.
2. When no explicit path is supplied, resolves `conversationId` or `session_id` under `EUTECTIC_BRAIN_DIR` (falling back to `MODEL_ROUTER_BRAIN_DIR` / `AGY_ROUTER_BRAIN_DIR`, default `~/.gemini/antigravity/brain/<id>/.system_generated/logs/{transcript.jsonl,transcript_full.jsonl}`), rejecting empty IDs and any path-traversal characters (`/`, `\`, `..`).

`_inspect_transcript_role(transcript_path)` and `is_swarm_or_kernel_transcript(transcript_path)` protect root-coordinator conversations from false worker classification across initial prompts, compactions, and plan-review flows: transcripts with `type == "USER_INPUT"` or `source == "USER_EXPLICIT"`, `CHECKPOINT` compaction headers, `enter_plan_mode` plan-review rows, or coordinator `swarm` calls (and non-sidechain Claude Code parent user prompts) remain classified as `root_coordinator` (`False` for worker checks), even when user messages quote worker tags like `[builder-research]` or `[scout]`. Positive worker classification requires `/subagents/`, `isSidechain: true`, explicit step-0 `SYSTEM_MESSAGE` worker assignment framing, or `<swarm_worker>` framing. In addition, `_is_side_question_context()` detects non-code-span `<side_question>` tags from `/btw` side-question turns and exempts them from heavy parent read-offload caps.

### Harness-Aware `default_preset` Resolution

`decide()` resolves the active harness before loading configuration and passes `default_preset="claude-code"` for Claude Code payloads (or `"antigravity"` for Antigravity and Gemini CLI payloads) into `load_config()`:
1. `--preset` (`preset_override`) wins unconditionally when supplied.
2. Otherwise `load_config()` starts from `RouterConfig.default(default_preset)` so unconfigured Claude Code hooks emit `opus`/`sonnet`/`haiku` decisions out of the box.
3. Explicit `"preset"` in global or workspace `.agents/eutectic.json` (or legacy `.agents/model-router.json` / `.agents/alloy.json`) overrides `default_preset`.

---

## 3. Deterministic 8-Stage `eutectic` Alloy Precedence (`alloy.py`)

Every worker dispatch passes through `explain_swarm_route()` in strict top-down precedence so explicit user intent and safety invariants can never be overridden by body prose:

```mermaid
flowchart TD
    In["Normalized Worker Dispatch\n(Claude Code Task / Google Antigravity swarm / Gemini CLI)"] --> TF{"Turn flag\n[bypass-eutectic] / [bypass-router]?"}
    TF -- "Yes" --> R_TF["ALLOW\nrule: turn_flag.allow_gemini"]
    TF -- "No" --> EX{"Stage 0: [architect-builder-only],\n[architect-builder-code], or config exclusivity?"}
    EX -- "Code-excl + light [grunt-low]" --> R_CL["Grunt Low Offload\nrule: grunt.code_exclusivity_light_offload"]
    EX -- "Yes + Authorized Architect" --> R_EC["Architect\nrule: exclusivity.carbon"]
    EX -- "Yes + Non-Architect" --> R_EN["Builder XHigh / High\nrule: exclusivity.neon"]
    EX -- "No" --> S1{"Stage 1: Header\n[grunt] / [grunt-low] / [q-scout]?"}
    S1 -- "[q-scout] / [scout-low]" --> R_QS["Failover Grunt Low\nrule: scout.tag_quarantined_low"]
    S1 -- "[grunt*]" --> R_G1["Grunt <-> Failover\nrule: grunt.explicit_tag"]
    S1 -- "No" --> S2{"Stage 2: Superseded Argon,\nsuperseded Hydrogen, or Pareto-dominated Hydrogen XHigh?"}
    S2 -- "Argon" --> R_ARG["Alloy Classify\nrule: argon.superseded"]
    S2 -- "Hydrogen (Helium pool)" --> R_HS["Helium Tier Rewrite\nrule: hydrogen.superseded"]
    S2 -- "Hydrogen XHigh (legacy pool)" --> R_HX["Alloy Rewrite\nrule: hydrogen.xhigh_pareto_rewrite"]
    S2 -- "No" --> S3{"Stage 3: Untagged\nGrunt Task?"}
    S3 -- "Yes" --> R_G3["Grunt <-> Failover\nrule: grunt.heuristic"]
    S3 -- "No" --> S4{"Stage 4: [cross-audit]/[triad-audit],\nExplicit Architect, or [architect*]/[carbon*]?"}
    S4 -- "Cross-audit (healthy)" --> R_XA["Forensic Reviewer\nrule: cross_audit.forensic"]
    S4 -- "Cross-audit (exhausted)" --> R_XD["Architect Dyad Fallback\nrule: cross_audit.dyad_fallback"]
    S4 -- "Forensic Opus authorized" --> R_OP4["Forensic Specialist\nrule: opus.gated"]
    S4 -- "Authorized & Headroom OK (under cap)" --> R_C4["Architect\nrule: carbon.explicit_authorized / tag_authorized"]
    S4 -- "Prose-audit cap reached" --> R_CAP["Forensic (healthy) / Builder\nrule: carbon.prose_audit_cap_redirect"]
    S4 -- "Coding Loop Detected" --> R_CR["Builder XHigh\nrule: carbon.coding_loop_redirect"]
    S4 -- "No" --> S5{"Stage 5: Explicit Builder or\n[builder*]/[neon*]/[scout]/[dyad]?"}
    S5 -- "Builder High + dyad/research/kernel" --> R_NU["Builder XHigh\nrule: neon.dyad_or_kernel_upgrade"]
    S5 -- "Explicit Builder / Tag" --> R_N5["Builder XHigh / High\nrule: neon.explicit_* / tag_xhigh / scout.tag_high"]
    S5 -- "No" --> S6{"Stage 6: Primary Grunt Exhausted\n([primary-exhausted] / quota <= 2%)?"}
    S6 -- "Yes" --> R_EXH["Architect (auditors) / Builder / Failover\nrule: claude.exhausted_failover"]
    S6 -- "No" --> S7{"Stage 7: Explicit\n[forensic]/Opus / Sonnet / GPT?"}
    S7 -- "Forensic gated" --> R_OP["Forensic Specialist\nrule: opus.gated"]
    S7 -- "Sonnet code build" --> R_SC["Builder XHigh\nrule: sonnet.code_redirect"]
    S7 -- "GPT pool exhausted" --> R_GEX["Architect (auditors) / Builder\nrule: claude.exhausted_failover"]
    S7 -- "No (Stage 8: Omitted)" --> R_DEF["Alloy Classify\nrule: default.alloy_classify"]
```

### 3-Tier Builder Policy, Pace-Deficit Convexity & Cache Hysteresis

`alloy.py` and `quota.py` partition Builder work across three elasticity tiers in both normal mode and exclusivity:

- **Pace-Deficit Convex Horizon Floors (`effective_builder_xhigh_floors`):** Even under default `0.02` floors (`base_sub == f_min == 0.02`), when `gemini_reset_ts` is active (`now < gemini_reset_ts`), remaining window fraction $u = \mathrm{clamp}((\text{reset\_ts} - \text{now}) / W, 0, 1) \ge 0.25$, and remaining quota $q_{\text{rem}} < 0.50 u$, `effective_builder_xhigh_floors()` raises Tier B's threshold smoothly via `pace_deficit_gamma` ($\gamma = 0.35$):
  $$\text{pace\_sub} = \min\!\big(0.35,\; f_{\min} + \gamma \cdot (0.50 u - q_{\text{rem}})\big), \qquad \text{dyn\_sub} = \max(\text{horizon\_sub},\; \text{pace\_sub})$$
  This demotes routine Tier B builds to `builder_high` early during severe quota burn while keeping Tier A specialist/dyad work on `builder_xhigh` down to `0.02` and preserving monotonicity when custom conservative floors (`base_sub > f_min`) are configured alongside remaining-horizon relaxation toward `f_min` near window expiry. Once `now >= gemini_reset_ts`, `_cached_effective_gemini_rem()` replenishes cached Builder quota to `1.0`.
- **Tier A (Specialist / Dyad / Numerical Kernels):** `[builder-xhigh]`, `[builder-research]`, `[builder-dyad]`, `[neon-kernel]`, `[neon-research]`, `[neon-dyad]`, `[dyad]`, or `neon_xhigh_keywords` (`is_neon_xhigh_task()`). Runs on `builder_xhigh` down to `spec_floor` (`0.02`).
- **Tier B (Substantive Code Builds):** `[builder]`, `[neon]`, or untagged substantive briefs (`is_substantive_builder_task()`). Runs on `builder_xhigh` at `>= dyn_sub` and steps down to `builder_high` below `dyn_sub`.
- **Tier C (`[scout]`, Light Tweaks, Explicit High & Exclusivity Plumbing):** `[scout]` (`scout.tag_high` -> `builder_high`), explicit `[builder-high]`/`[neon-high]`, small untagged tweaks, and full-exclusivity plumbing. Quarantined `[q-scout]`/`[scout-low]` routes to `failover_grunt_low` (`scout.tag_quarantined_low`), and Pareto-dominated `gemini-4-hydrogen-xhigh` rewrites via `hydrogen.xhigh_pareto_rewrite`.
- **Warm-Cache Hysteresis Veto (`swarm.cache_hysteresis_veto`):** On `swarm(action="model")`, switching a warm worker (`transcript >= cache_hysteresis_transcript_bytes`, default `64 KB`) **downward** (for example `builder_xhigh` -> `builder_high` or `grunt_*`) is vetoed so hosts do not cold-rebuild KV caches mid-trajectory (override `[allow-stepdown]` or spawn a fresh worker instead). Cold (`< 64 KB`) step-downs (`swarm.model_stepdown`) and upward escalations (`swarm.model_escalation`, e.g. `builder_high` -> `builder_xhigh`) remain allowed, while in-place Builder/Grunt -> Auditor switches stay blocked (`audit.model_switch_self_grade_denied`).

### Gemini Helium Tiers, `hydrogen.superseded` & AI-Credits Overage (`config.py`, `alloy.py`, `quota.py`)

- **Helium presets & tiers:** The `antigravity` preset (`ModelPool` defaults) routes `builder_high` (`neon_high`), `failover_grunt_high` (`hydrogen_high`), `failover_grunt_low` (`hydrogen_low`), and `failover_builder_high` to `gemini-helium-high` / `gemini-helium-low`; `cost-optimal` pins the same Helium Grunt slots plus `sonnet_low` and `failover_builder_xhigh` (`gemini-helium-xhigh`). Helium exposes four tiers (`xhigh`, `high`, `medium`, `low`) with their own `ModelEfficiencyProfile` entries and display aliases (for example `Gemini Helium (Low)`). `_gemini_tier_rank()` orders capacity as carbon (6) > neon-xhigh (5) > neon-high (4) > helium-xhigh (3) > helium-high (2) > helium-medium (1) > helium-low (0), with legacy Hydrogen ranked alongside, so the warm-cache hysteresis veto still detects downward switches. A switch to a non-XHigh Helium ID is routed as a Grunt tier (`swarm.model_stepdown`).
- **`hydrogen.superseded` (Stage 2):** When the active pool uses Helium (`_pool_uses_helium()`), any legacy `gemini-4-hydrogen-<tier>` request is rewritten to the matching `gemini-helium-<tier>` (`_helium_successor_for_hydrogen()`). The rewrite is skipped for authorized `[cross-audit]` workers that explicitly request Hydrogen or Gemini as the isolated-context auditor. Pools that pin legacy Hydrogen IDs keep the original `hydrogen.xhigh_pareto_rewrite` behavior.
- **`respect_ai_credits_overage` (default `true`):** `ai_credits_overage_respected()` returns `True` when active AI-credits overage is observed (an explicit `ai_credits_active` argument wins over the cached `swarm(models)` observation). For `swarm` `add` / `model` actions without a bypass turn flag, `explain_swarm_route()` then treats the Gemini pool as healthy (`gem_rem = 1.0`), which suppresses percentage-based quota failover and pace-deficit floor downgrades. HTTP 429 cooldowns and explicit exhaustion turn flags stay authoritative. Set the threshold to `false` to restore pure quota-percentage routing.

### Layer-3 POLA, Context Hygiene, Isolated-Context Audits & Turn-1 Delta Horizons

- **Layer-3 POLA Read-Only Locks (`check_worker_readonly_pola` -> `worker.readonly_pola_denied`):** Workers tagged `[scout]`, `[q-scout]`/`[scout-low]`, `[cross-audit]`, `[triad-audit]`, or isolated `[architect]` audits are blocked at `PreToolUse` from editing workspace files and from running mutating shell commands (`git commit`/`reset`/`merge`/`checkout`, `rm`, `mv`, `sed -i`, `perl -i`, `tee`, or file redirections outside `/dev/null` and `/tmp/`). Artifact and `/brain/` writes remain allowed, with override via `[allow-worker-edit]`.
- **Test & Harness Write Locks (`check_worker_test_lock` -> `worker.test_lock_denied`):** Workers tagged `[locked-tests]` or `[ratchet]` are blocked from modifying test suites and evaluation harnesses (`tests/`, `test_*.py`, `*_test.py`, `conftest.py`, `prepare.py`, `autoresearch.sh`, `autoresearch.checks.sh`, `benchmarks/`) while implementation files under `src/` remain editable (override `[allow-test-edit]`).
- **Role-Calibrated Worker Horizons, Turn-1 Delta Token Ceilings & Churn Crediting (`check_worker_context_horizon`, `check_worker_diff_blast_radius`):** Workers are capped across edit, shell, and `READ_TOOLS` calls by role header (`20` turns for `[scout]`/`[q-scout]`/`[scout-low]`, `24` turns for auditors/`[forensic]`, `25` turns for `[grunt*]`, and `50` turns for builders/dyad, exempting internal `/brain/` and non-worktree `/.gemini/` reads) plus Turn-1 delta prompt-context token ceilings (`+180K` soft delta via `max_worker_context_delta_tokens`, `+40K` per `[allow-long-worker]` grant, `+300K` hard delta via `hard_max_worker_context_delta_tokens`, and `400K` raw absolute prompt-context ceiling via `hard_max_worker_context_tokens`, reset on `CHECKPOINT`). When `_find_git_root_for_path(cwd)` returns `None`, horizon-denial guidance emits repo-free handoff prompts omitting Git commands. Worker diff and churn checks exempt documentation and scratch paths (`_is_diff_churn_exempt_path`: `DOC_EXTENSIONS`, `/brain/`, `scratch/`, strictly excluding `.agents/state/` and control-plane state paths) and credit `>= 100 KB` Python monolith extractions across both shrink-first net-LOC reductions and create-first verbatim-overlap lines moved into newly created `.py` submodules. `[allow-inline]`/`[allow-gemini]`/`[inline-gemini]` bypasses parent inline edit caps **only** and never bypasses worker horizons, POLA, test locks, or trajectory failure-streak guards.
- **Unchanged Duplicate-Read Dedup (`check_unchanged_duplicate_read` -> `read.unchanged_duplicate_denied`):** Purely read-only (zero disk writes) transcript scan denying `> 160`-line (`max_narrow_read_lines`) re-reads of unchanged `>= 8 KB` (`min_duplicate_read_bytes`) files within `20` planner turns (`duplicate_read_window_turns`), reset immediately by intervening edits, shell commands referencing the basename, or newer file `mtime` (override `[allow-reread]`). On heavy (`>= 250 KB`) Architect parents (not Executors), governance/status files (`STATUS.md`, `DECISIONS.md`, `ROADMAP.md`, `CHANGELOG.md`, `REPORT.md`), bounded `<= 120`-line (`max_status_read_lines`) slices on `.log`/`.txt`/`.json`/`.md`, and `/btw` `<side_question>` threads remain exempt from `parent.scout_offload_required`.
- **Anti-Polling (`swarm.polling_monitor_denied`, `executor.polling_schedule_denied`, `executor.task_status_poll_denied`):** Standing polling monitors, one-shot polling `schedule` timers, and `> 2` consecutive `manage_task(Action="status")` calls on the same `TaskId` without an intervening non-`manage_task` tool call, `SYSTEM_MESSAGE`, or `USER_INPUT` are denied (override `[allow-monitor]` / `[allow-schedule]`).
- **Stage 4 Isolation & `--audit-packet --base auto` (`audit_packet.py`, `alloy.py`):** Stage 4 audits enforce `Builder != Auditor`, fresh context (`audit.clean_room_fork_denied`, `audit.clean_room_rationale_denied`), passing builds (`audit.unverified_red_build_denied`), and pre-build spec-audit convergence (`max_spec_audit_rounds = 2` -> `audit.spec_audit_loop_denied`, never reset by `is_doc_only_revision_dispatch`). `resolve_audit_base_ref(work_dir, "auto")` picks branch merge-base against `origin/main`/`origin/master`/`main`/`master` (up to `32` commits ahead), `HEAD~1` on a clean trunk, or `HEAD` on a dirty working tree. `build_audit_packet()` embeds bounded AST enclosing symbol bodies (`changed_symbol_bodies`, up to `100` lines/symbol and `10,000` chars) and scans tracked Python diffs and untracked Python files for anti-Goodhart static exploit signals (`exploit_warnings`: `sys.exit(0)`/`os._exit(0)`, trivial `def __eq__` returning `True`, `@pytest.mark.skip`/`xfail`/`unittest.skip`, and relaxed `atol >= 0.01` / `rtol >= 0.1`).

- **Scoped Guard Overrides & Zero-Approval-Friction Policy (`rules/AGENTS.md`, `skills/alloy-build/SKILL.md`):** `infer_active_human_turn_input()` aggregates all genuine human messages since the last assistant `Stop` boundary (never bleeding earlier turns across a `Stop` boundary) and feeds both turn-flag extraction and `_resolve_human_audit_family_override()`. On authorized `[cross-audit]` / `[triad-audit]` dispatches, `extract_audit_family_override()` recognizes plain-English human directives (`"use neon"`, `"use hydrogen"`, `"use gemini"`, `"use carbon"`, `"instead of opus/claude"`, `"skip opus/claude"`) outside code spans, `<SYSTEM_MESSAGE>` envelopes, worker-assignment boilerplate, and negated clauses, routing isolated reviews via `cross_audit.human_family_override` while ignoring spoofed worker briefs. Companion operating rules in `rules/AGENTS.md` and `skills/alloy-build/SKILL.md` enforce zero-prompt-for-bracket-flags operation so coordinators never ask users to type internal flags (`[allow-parent-reads]`, `[allow-inline]`, `[allow-large-diff]`, `[allow-long-worker]`, `[primary-exhausted]`, `[opus-exhausted]`).

### Vendor-Neutral Tags & Turn Flags (with Legacy Aliases)

| Scope | Vendor-Neutral Tokens | Legacy Aliases | Behavior |
|---|---|---|---|
| **Turn Flag (Full Bypass)** | `[bypass-eutectic]` | `[bypass-router]` | Bypass all router overrides, subagent/workflow guards, and edit/worker caps for the turn. |
| **Turn Flag (Parent Inline Edits)** | `[allow-inline]` | `[allow-gemini]`, `[inline-gemini]` | Bypass parent inline edit caps and `run_workflow` script checks only, while keeping worker routing, horizons, POLA, test locks, and trajectory guards enforced. |
| **Turn Flag** | `[primary-exhausted]` | `[claude-exhausted]` | Force primary Verifier/Grunt failover to `failover_grunt_*`. |
| **Exclusivity (Full)** | `[architect-builder-only]` (`"exclusivity": "architect-builder-only"`) | `[carbon-neon]` | Lock all dispatches strictly to `architect` and `builder_*` with zero Grunt/Failover overflow. |
| **Exclusivity (Code-Scoped)** | `[architect-builder-code]` (`"exclusivity": "architect-builder-code"`) | `[carbon-neon-code]` | Lock core builds/reviews to `architect` / `builder_*` while offloading light `[grunt-low]` tasks (`grunt.code_exclusivity_light_offload`). |
| **Worker Tag (Architect)** | `[architect]`, `[architect-dyad]`, `[architect-build]` | `[carbon*]`, `[carbon-dyad]`, `[carbon-build]` | Route authorized architecture, dyad research, review, or explicit Architect build to `architect`. |
| **Worker Tag (Builder / Scout)** | `[builder]`, `[builder-xhigh]`, `[builder-high]`, `[builder-research]`, `[builder-dyad]`, `[scout]`, `[q-scout]`/`[scout-low]` | `[neon*]`, `[dyad]` | Route core implementation, empirical X-ray, disposable `[scout]` digests (`builder_high`), or quarantined `[q-scout]` extraction (`failover_grunt_low`). |
| **Worker Tag (Grunt / Audit / Lock)** | `[grunt]`, `[grunt-low]`, `[cross-audit]`, `[triad-audit]`, `[forensic]`, `[locked-tests]`, `[ratchet]` | `[opus]` | Route verification/commits, third-family cross-audit, gated forensic debugging, and test-locked refinement loops. |
| **Scoped Guard Overrides** | `[allow-stepdown]`, `[allow-reread]`, `[allow-worker-edit]`, `[allow-test-edit]`, `[allow-spec-audit]`, `[allow-red-audit]`, `[allow-fork]`, `[allow-rationale]`, `[allow-long-worker]`, `[allow-monitor]`, `[allow-schedule]`, `[allow-parent-reads]` | *(none)* | Targeted single-guard overrides without disabling the rest of the control plane. |

---

## 4. Code-Span Isolation & Negation-Safe Scrubbing (`text.py`)

Naive substring classifiers suffer from three chronic false positives on engineering briefs:

1. **Quoted tags inside docs/sync briefs:** A `[grunt]` worker updating docs that quote `` `[builder]` `` or fenced `[architect]` blocks would be misclassified. `mask_code_spans()` blanks inline and fenced spans while preserving byte/line offsets, and `extract_worker_tags()` inspects strictly `worker_name` plus the first non-empty line and first `240` masked characters of `brief`, never reading worker role tags from `lastUserInput`.
2. **Untagged plumbing workers referencing modeling nouns:** `is_plumbing_grunt()` balances `plumbing_name_tokens` against `core_code_build_keywords` so `sync-status` summarizing `kalman` results stays on Grunt while `sync-engine` implementing `kalman` routes to `builder_xhigh`.
3. **Negated prohibitions & audit noun phrases in Architect briefs:** `scrub_negated_coding_markers()` strips negated tool/patch prohibitions (`do NOT call edit_file`) and audit noun phrases (`Audit patch 2`) before checking coding-loop markers while leaving positive directives intact.

---

## 5. Dual-Window Quota State Machine & `PostToolUse` Flush-Race Resolution (`quota.py`)

```mermaid
stateDiagram-v2
    [*] --> CacheCheck: "claude_pool_exhausted()"
    CacheCheck --> ReturnCached: "age <= 30s AND NOT (exhausted AND now >= claude_reset_ts)"
    CacheCheck --> PollTranscriptFirst: "cache miss / expired / ts == 0.0 / reset passed"
    PollTranscriptFirst --> ReconcileWithLS: "found newer swarm(models), [quota] warning, or SYSTEM_MESSAGE/Worker 429"
    PollTranscriptFirst --> PollLSOnly: "no newer transcript evidence (LS env present)"
    PollTranscriptFirst --> FallbackCache: "no newer transcript evidence (no LS env)"
    ReconcileWithLS --> WriteCache: "merge LS gemini_rem & 5h exhaustion, preserve active error_ts until reset_ts"
    PollLSOnly --> PreserveWeekly: "LS healthy (5h) BUT cached weekly exhaustion still valid (now < claude_reset_ts)"
    PreserveWeekly --> WriteCache: "keep exhausted=true, update gemini_rem"
    PollLSOnly --> WriteCache: "otherwise write LS snapshot (preserve step_ts & error_ts)"
    FallbackCache --> ExpireReset: "cached exhausted AND now >= claude_reset_ts"
    ExpireReset --> WriteCache: "set exhausted=false"
    FallbackCache --> KeepExhausted: "cached exhausted AND now < claude_reset_ts"
    KeepExhausted --> WriteCache: "refresh ts=now, return true"
```

In addition to `swarm(action="models")` weekly snapshots and `PostToolUse`/`AfterTool` HTTP 429 errors, `poll_transcripts_for_quota()` parses two live `SYSTEM_MESSAGE` signals in `transcript_full.jsonl` (ignoring `USER_INPUT`/`PLANNER_RESPONSE` prose):
1. **Live `[quota]` low-quota warnings:** extracts remaining fraction and `resets at <ISO>` timestamps (updating `gemini_rem` and `gemini_reset_ts` for pace-deficit convexity without waiting for a manual `models` poll).
2. **`Swarm Worker (<name>)` HTTP 429 crashes and per-pool `900s` transient cooldowns:** resolves `<name>` against `worker_roster.json` (`<conv_id>:<name>`) to attribute the 429 to the worker's exact model pool (`TRANSIENT_429_POOLS`: `claude-opus`, `claude-sonnet`, `claude-haiku`, `gpt`, `gemini`, normalized via `model_pool_for()`). Each pool tracks an isolated `900s` cooldown (`transient_429_cooldown_seconds`, queried via `active_429_pools()` and `is_pool_in_429_cooldown()`) that survives `100%` `swarm(models)` snapshots until the `900s` window expires and prunes cleanly on expiry without cross-blasting sibling pools. In `alloy.py`, active per-pool cooldowns trigger automatic **`Opus -> Sonnet -> Architect`** (`forensic -> grunt_high -> architect`) failover cascades on `[cross-audit]`, `[triad-audit]`, `[forensic]`, and stored Auditor switches (`cross_audit.sonnet_fallback` -> `cross_audit.dyad_fallback`) alongside per-pool grunt failover without manual flags.

Separating **cache freshness (`ts`)** from **transcript watermarks (`step_ts`, `error_ts`)** and polling transcripts **before** 5h Language Server RPC defeats the `PostToolUse` 100-300 ms JSONL disk-flush race:

```mermaid
sequenceDiagram
    participant Host as Agent Host
    participant Disk as transcript_full.jsonl
    participant Hook as Eutectic Hook
    participant Cache as quota_cache.json

    Note over Disk,Cache: Prior state: Step 1 (t_step1, Claude 55%), cache step_ts = t_step1
    Host->>Hook: PostToolUse(swarm models) at t_post (before Step 2 flushes)
    Hook->>Disk: poll_transcripts_for_quota(min_step_ts = t_step1)
    Disk-->>Hook: None (Step 2 not flushed yet)
    Hook->>Cache: atomic_write(step_ts = t_step1, ts = 0.0)
    Note over Cache: ts = 0.0 disarms 30s TTL without advancing step_ts
    Host->>Disk: Flush Step 2 (created_at = t_step2 < t_post, Claude 0%)
    Host->>Hook: PreToolUse(swarm add) at t_post + 0.2s
    Hook->>Cache: Read cache (ts = 0.0 -> cache expired)
    Hook->>Disk: poll_transcripts_for_quota(min_step_ts = t_step1) [BEFORE LS 5h RPC]
    Disk-->>Hook: Step 2 (t_step2 > t_step1, exhausted = true)
    Hook->>Cache: atomic_write(step_ts = t_step2, ts = now, exhausted = true)
    Hook-->>Host: Overwrite grunt worker -> failover_grunt_high
```

---

## 6. Inline Edit Budget, Replay Telemetry & Cross-Platform Persistence

### Architect Inline Edit Guard (`guards.py`)

- **Lean threads (`< 1 MB`):** up to `5` code file edits across up to `2` `PLANNER_RESPONSE` batches per user turn.
- **Heavy threads (`>= 1 MB`):** `1` parallel surgical batch of up to `4` code files. Any second planner batch is denied so multi-turn build loops move to an isolated Builder worker.
- **Separate documentation / governance budget (`DOC_EXTENSIONS`: `.md`, `.mdx`, `.rst`, `.txt`):** tracked independently via `doc_count` / `doc_batches` (`<= 10` doc files across `<= 2` planner batches on both lean and heavy threads).
- **Exemptions:** Artifact writes, `/.gemini/` or `/brain/` paths, `[allow-inline]` / `[bypass-eutectic]` (`[bypass-router]`) turn flags, non-Architect parent sessions, and verified spawned swarm workers.

### Historical Transcript Replay (`replay.py`)

`replay_transcripts()` streams historical Claude Code and Antigravity JSONL transcripts strictly in memory without reading or writing live state files, reporting per-rule counts, role-slot distribution, concentration metric `ReplaySummary.max_slot_share` (maximum fraction of allowed dispatches landing on any single role slot), and prevented-hazard counters (`architect_coding_loop_redirects`, `prose_audit_cap_overflows`, `clean_room_audit_blocks`, `unmanaged_subagent_blocks`, `unmanaged_workflow_blocks`, `parent_inline_edit_cap_blocks`, `worker_failure_streak_escalations`, `polling_monitor_blocks`, `parent_scout_offload_blocks`, `parent_executor_drift_blocks`, `polling_schedule_blocks`, `worker_horizon_cap_blocks`, `cache_hysteresis_vetoes`, `pola_readonly_blocks`, `test_lock_blocks`, and `task_poll_blocks`).

### Cross-Platform State File Paths (`config.py`)

1. Explicit env override (`EUTECTIC_QUOTA_CACHE_PATH`, `EUTECTIC_EDIT_STATE_PATH`, `EUTECTIC_PROSE_STATE_PATH`, `EUTECTIC_ROSTER_STATE_PATH`, with `MODEL_ROUTER_*` and `AGY_ROUTER_*` fallbacks).
2. Plugin persistent storage (`$PLUGIN_DATA/{quota_cache,turn_edits,prose_audit_rounds,worker_roster}.json`).
3. Per-user home cache (`~/.gemini/antigravity/cache/eutectic/`, mode `0o700` on POSIX when writable, using `eutectic_quota_cache`, `eutectic_turn_edits`, `eutectic_prose_rounds`, and `eutectic_worker_roster`).
4. Cross-platform fallback (`tempfile.gettempdir()` keyed by `os.getuid()` on POSIX or `getpass.getuser()` on Windows).

All state writes use sibling temporary files (`tempfile.mkstemp`) + `os.replace()`.

---

## 7. Cumulative Intelligence, Blinded Consensus & Low-Latency Transport (`v0.4.0` to `v0.4.3`)

### Authenticated Store & Exact Lifecycle Economics (`store.py`, `economics.py`)

- **`CurriculumStore` (`store.py`):** Persists workspace-scoped state in an HMAC-SHA256 authenticated `{version, data, hmac}` JSON envelope serialized under `fcntl.flock`, rejecting symlink tampering (`O_NOFOLLOW`) and unauthenticated edits (`StoreIntegrityError`). Wave updates follow a strict two-phase protocol (`seal_wave` -> `ingest_verified_wave`) so proposals are hash-sealed before evaluation and admitted at most once.
- **`LifecycleLedger` (`economics.py`):** Records every `acquisition`, `serving`, `verification`, `retry`, and `failed_trial` event in exact integer cost units (`UNITS_PER_USD = 2_000_000_000`, `1 unit = $5e-10`) using `fractions.Fraction` arithmetic across pricing schedules (`SCHEDULE_A`: $15/$75 per 1M tokens and `SCHEDULE_B`: $5/$25 per 1M tokens, both with `1.25x` cache write and `0.10x` cache read weighting). `break_even_uses()` computes exact amortization horizons, and `should_demote_artifact()` retires cached artifacts once `uses >= 3` with low verified hit rate or negative net savings.

### Context Compiler & Shared AST Obligation Memory (`compiler.py`, `audit_packet.py`)

- **`ContextCompiler` (`compiler.py`):** Extracts Python `CodeBlock` AST spans, computes 2-hop structural closure over class MRO edges, call graphs, shared attributes, and conjugate verb pairs (`_CONJ`), packs bounded source/test packets (`compile_packet`), and supports leave-one-out coordinate search (`fit_leave_one_out`).
- **Closed-loop cumulative memory (read side):** `CurriculumStore.record_lessons()` persists labeled `keep`/`discard` outcomes (deterministic `lesson_id`, idempotent) and `seed_curriculum_from_ratchet()` (`eutectic --seed-curriculum <repo>`) backfills them from `.agents/state/ratchet_state.json` read-only. `build_session_memory_brief()` renders verified wins, falsified dead-ends, and live trial count `K` (from `.agents/state/epistemic_trials.jsonl`) in `<= 240` tokens; the adapters emit it as `additionalContext` (Claude Code `UserPromptSubmit`, Gemini CLI `BeforeAgent`) or an `injectSteps` system message (Antigravity `PreInvocation`) exactly once per session id via an `O_EXCL` marker, so Turn 2+ adds zero text and the KV prefix cache stays valid. Workspaces without a store are a strict no-op that creates no state; `EUTECTIC_SESSION_MEMORY=0` disables injection. `compile_context_packet()` (`--compile-packet`) attaches up to `5` issue-overlapping `prior_lessons` (newest verified outcomes when nothing overlaps) within a `240`-token cap.
- **`StructuralObligationMemory` (`compiler.py`):** Single canonical AST obligation detector (`detect_ast_signatures`) covering `delegating_wrapper`, `conjugate_state_pair`, `multi_edge_relation`, and `mro_contract_override`. `audit_packet.detect_structural_obligations()` delegates directly to `StructuralObligationMemory.detect_ast_signatures` and `_OBLIGATIONS`, while `project_focus()` enforces a `<= 240`-token cap and per-session SHA-256 deduplication so repeated identical checks are suppressed.

### Blinded Disagreement, Consensus-vs-Null Settlement & Certified Solvers (`dyad.py`, `certificates.py`, `_cert_solvers.py`)

- **`DisagreementResolver` (`dyad.py`):** Replaces multi-round prose debate between `claude` and `gemini` with blinded SHA-256 commit/reveal (`seal`), deterministic cheapest-separating probe selection (`cost_seconds <= 30.0`), and single-turn settlement across four contrast modes (`difference`, `balance`, `concentration`, `paired_median`). In `v0.4.1`, `register_null_baseline()` and `allow_consensus=True` also allow blinded cross-family proposals that agree on direction to settle empirically against an opposing `null_baseline` in a single `< 30s` probe, while `eutectic --resolve-dyad` supports both single-case payloads and multi-case `{"cases": [...]}` batch settlement files (`{"count": N, "cases": [...]}`).
- **`ProcedureLibrary` (`certificates.py`, `_cert_solvers.py`):** Registers deterministic solver/verifier pairs (`modular_roots`, `affine_floor`, `poly_basis` in `_cert_solvers.py`), audits proposed rules via counterfactual ablation (`causal_audit`), tracks per-artifact economics in `CurriculumStore`, and automatically retires unproductive entries through `should_demote_artifact()`.

### Zero-Lockout `AF_UNIX` Daemon & Native C11 Shim (`daemon.py`, `eutectic_shim.c`)

- **`FramedSuiteDaemon` & `eutectic-shim`:** `daemon.py` runs a local `AF_UNIX` server inside a `0o700` owner-verified directory speaking 4-byte big-endian length-prefixed JSON frames (`MAX_FRAME_BYTES = 16 MiB`, `request_timeout_s = 10.0`) backed by `suite_dispatch.build_warm_dispatcher()`, unlinking its socket via `st_ino`/`st_dev` verification on idle exit, `SIGTERM`/`SIGINT`, and `atexit`. `compile_shim()` builds `eutectic_shim.c` (`cc -std=c11 -O3 -Wall -Wextra`) and writes a `.sha256` sidecar so source updates trigger automatic recompilation. `eutectic-shim` grows its request buffer dynamically up to `16 MiB`, enforces `0o700` directory and `S_ISSOCK`/UID security checks (failing closed on security violations or when `EUTECTIC_TRANSPORT_FAIL_CLOSED=1`), retries `ECONNREFUSED` once after `50 ms`, and on operational errors spills buffered stdin to an unlinked `mkstemp` fd to `execvp` a configured fallback command or fails open (`{}`) with a stderr warning. Measured live on Python 3.14.3 (`Darwin arm64`) in `benchmarks/bench_cumulative_intelligence.py`, `eutectic-shim` + `FramedSuiteDaemon` reduces 5-stage median hook latency from `103.893 ms` (cold `suite_dispatch.py`) to `2.455 ms` aggregate (`2.915 ms` p95, `3.055 ms` p99, `398` ops/s, a `42.32x` speedup), with per-harness medians of `2.484 ms` (Claude Code), `2.436 ms` (Google Antigravity), and `2.439 ms` (Gemini CLI).

---

## 8. Measured Latency Profile (`benchmarks/`)

Measured live on **Python 3.14.3 (`Darwin arm64`, `0` LLM tokens)** across `benchmarks/bench_router.py`, `benchmarks/bench_suite_dispatch.py --require-all-stages --assert-replay`, and `benchmarks/bench_cumulative_intelligence.py --assert-all` (`256` unit tests, `27,053` canonical `src/eutectic/` LOC plus `530` LOC across `11` `src/model_router/` shim files). Sub-millisecond latencies apply to **warm in-process `eutectic.decide()`** calls (`0.292 ms` p50, `0.501 ms` p95, `0.558 ms` p99, `3,739` ops/s, max workload p50 `0.496 ms`), while compiled C11 daemon CLI hooks (`eutectic-shim` + `FramedSuiteDaemon`) sustain `2.455 ms` p50 across all five control-plane stages (`42.32x` faster than cold `103.893 ms` Python CLI):

| Benchmark Harness and Workload | Iterations | Median (p50, ms) | p95 (ms) | p99 (ms) | Throughput or Speedup | LLM Tokens |
|---|---:|---:|---:|---:|---|---:|
| `bench_router.py`: aggregate warm in-process (`eutectic.decide()`) | 2,000 | **0.292** | 0.501 | 0.558 | `3,739` ops/s | 0 |
| `bench_cumulative_intelligence.py`: warm 5-stage SDK (`dispatch_payload()`) | 300 | **1.281** | 1.383 | 3.427 | `746` ops/s | 0 |
| `bench_suite_dispatch.py`: warm 5-stage SDK (`dispatch_payload()`) | 2,000 | **1.387** | 1.762 | 1.892 | `736` ops/s (`147.5x` vs. 5 cold hooks) | 0 |
| `bench_cumulative_intelligence.py`: 5-stage C11 daemon CLI (`eutectic-shim`) | 100 | **2.455** | **2.915** | **3.055** | **`398` ops/s (`42.32x` vs. cold CLI)** | **0** |
| `bench_router.py`: cold standalone hook (`hooks/eutectic_hook.py`) | 20 | 56.125 | 57.037 | 58.600 | `18` ops/s | 0 |
| `bench_cumulative_intelligence.py`: cold 5-stage CLI (`hooks/suite_dispatch.py`) | 10 | 103.893 | 104.181 | 104.184 | Cold baseline for `eutectic-shim` | 0 |
| `bench_suite_dispatch.py`: cold 5-stage unified CLI (`hooks/suite_dispatch.py`) | 20 | 105.111 | 111.464 | 111.841 | `1.95x` vs. 5 sequential hooks | 0 |
| `bench_suite_dispatch.py`: cold 5 sequential standalone hooks | 20 | 204.534 | 232.106 | 242.092 | Sequential cold baseline | 0 |

*Benchmark verification: Monotonicity checks pass across all five `bench_suite_dispatch.py` stages (`0.374 ms` 1-gate warm < `1.387 ms` 5-gate warm < `56.213 ms` 1-gate cold < `105.111 ms` 5-gate unified cold < `204.534 ms` 5-hook sequential cold), and `bench_cumulative_intelligence.py` passes all cumulative-intelligence invariants (`0.0332 ms` p50 elastic topology routing, `24.67 ms` blinded dyad settlement wall time).*
