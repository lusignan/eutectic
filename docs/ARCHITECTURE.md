# Model Router Architecture

This document specifies the internal architecture of `model-router`: its cross-harness hook adapter (**Google Antigravity** and **Claude Code**), its core **Model Alloy** (`model_router.alloy`) 8-stage routing policy, negation-safe text extraction, dual-window quota state machine, inline edit-budget guard, and cross-platform persistence contract.

---

## 1. Module Topology

`model-router` ships zero third-party runtime dependencies (pure Python 3.9+ stdlib, `mypy --strict` clean) and separates control-plane mechanics from routing policy across eight modules under `src/model_router/`:

| Module | Layer | Responsibility |
|---|---|---|
| `adapters.py` | Control Plane | Auto-detects hook schema (`antigravity` camelCase vs. `claude-code` snake_case), translates Claude Code `Task`/`Agent`/`*swarm*` rewrites into `hookSpecificOutput.updatedInput` while preserving all original keys, enforces split turn flags (`[bypass-router]` vs. `[allow-inline]`/`[allow-gemini]`/`[inline-gemini]`), gates Architect inline edits (`Edit`/`MultiEdit`/`Write`/`NotebookEdit`), and forwards `PostToolUse` `tool_response` 429 errors. |
| `config.py` | Control Plane | Immutable `RouterConfig` (`AlloyConfig` alias), `ModelPool` with semantic role-slot properties (`architect`, `builder_xhigh`, `builder_high`, `grunt_high`, `grunt_low`, `failover_grunt_high`, `failover_grunt_low`, `forensic`), named presets (`antigravity`, `claude-code`, `multi-provider`), `Thresholds` (including `max_worker_test_failures`, `quota_rolling_window_seconds`, `quota_weekly_window_seconds`), first-class `"exclusivity"` and `config_warnings` diagnostics, `load_config(..., default_preset=...)` fallback selection, layered JSON discovery (`.agents/model-router.json` & `.agents/alloy.json` with git worktree `.git`-file inheritance), and cross-platform state paths (including `worker_roster_state_path`). |
| `text.py` | Control Plane | Offset-preserving Markdown code-span masking (`mask_code_spans`, `strip_code_spans`), header-bounded worker tag extraction (`extract_worker_tags` supporting vendor-neutral and legacy aliases), split turn-flag sets (`BYPASS_TURN_FLAGS` vs. `INLINE_EDIT_TURN_FLAGS`), config + tag/phrase exclusivity detection, and negation/audit-noun scrubbing (`scrub_negated_coding_markers`). |
| `quota.py` | Control Plane | Dual-window `resetTime`-aware quota state machine: reverse-seek `transcript_full.jsonl` scanning (7-day horizon, up to 8 recent transcripts) for `swarm(models)` snapshots and `<SYSTEM_MESSAGE>` third-party 429 alerts (`until <ISO>` and `Resets in <duration>`), transcript-first reconciliation with lazy `urllib.request` Language Server `GetCascadeModelConfigData` 5h polling, `claude-*` and `gpt-*` third-party pool tracking (`gpt_pool_exhausted`), expired `gemini_reset_ts` replenishment (`_cached_effective_gemini_rem`), remaining-horizon hazard floors (`effective_builder_xhigh_floors`), and `PostToolUse` flush-race invalidation. |
| `guards.py` | Control Plane | `PreToolUse` guards: unmanaged `invoke_subagent` blocker (exempting configured specialists), `run_workflow` `agent(...)` blocker, lean/heavy inline Architect code edit caps plus an independent documentation/governance edit budget (`DOC_EXTENSIONS`: `.md`, `.mdx`, `.rst`, `.txt`), and the closed-loop worker failure-streak trajectory breaker (`check_worker_edit_trajectory` -> `trajectory.escalate_to_xhigh`). |
| `alloy.py` | Policy Engine | **The Model Alloy component**: 8-stage cognitive-asymmetry & Research & Audit Dyad classifier (including config-driven Stage 0 exclusivity, remaining-horizon elasticity-tiered Builder routing, clean-room Stage 4 audit `fork`/`resume` & rationale isolation, shared in-memory `apply_route_state_update` & stateful `swarm(action="model")` escalation/step-down via `worker_roster.json`, bidirectional `Builder != Auditor` anti-self-grading with `[cross-audit]`/`[triad-audit]`, `max_prose_audit_rounds` overflow, and Stage 7 `gpt-*` exhaustion failover) returning structured `RouteExplanation` records with stable `rule_id`s and `config_warnings`. |
| `replay.py` | Analytics | Strictly read-only streaming replay engine (`discover_transcripts`, `replay_transcripts`, `ReplaySummary`, `format_replay_report`) for historical Antigravity and Claude Code JSONL transcripts: simulates per-conversation prose-audit rounds, worker roster switches, inline `swarm(models)` / `SYSTEM_MESSAGE` 429 quota snapshots, parent inline edit caps, and lower-tier worker failure-streak escalations purely in-memory without reading or writing live state files. |
| `cli.py` / `__main__.py` | Control Plane | Harness-aware `decide()` (detects harness before config load so unconfigured Claude Code payloads select `default_preset="claude-code"`), `--explain [--preset] [--harness] [--pretty]` diagnostic CLI (printing `Config warnings` when non-empty and defaulting to `"claude-code"` when `--harness claude-code` is passed without `--preset`), `--replay <PATH> [--preset] [--cwd] [--max-files] [--json]` read-only transcript replay, and `--refresh-quota`. Fails open cleanly on malformed stdin (`{}` for Claude Code / `PostToolUse`, `{"decision":"allow"}` for Antigravity `PreToolUse`). |

The executable hook shim `hooks/model_stack_router.py` prepends `src/` to `sys.path`, re-exports the public API, and invokes `cli.main()`.

---

## 2. Multi-Harness Hook Adapter & `default_preset` Auto-Selection (`adapters.py`, `cli.py`, `config.py`)

`detect_harness(payload, harness_override="auto")` inspects top-level keys in constant time:
- `"toolCall"` or `"hookEventName"` -> `"antigravity"`
- `"tool_name"` or `"hook_event_name"` or `"tool_input"` -> `"claude-code"`

| Capability | Antigravity Hook Contract | Claude Code Hook Contract |
|---|---|---|
| **Worker dispatch tool** | `toolCall.name` matching `*swarm*` (`args.name`, `args.brief`, `args.model`) | `tool_name` in `("Task", "Agent")` (`tool_input.description`, `tool_input.prompt`, `tool_input.model`) or `*swarm*` |
| **Model rewrite response** | `{"decision": "allow", "overwrite": {"model": "<target>"}}` | `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow", "permissionDecisionReason": "...", "updatedInput": {...tool_input, "model": "<target>"}}}` |
| **Pass-through allow** | `{"decision": "allow"}` | `{}` |
| **Inline Architect edit cap** | `edit_file` / `write_file` / `replace_file_content` / `multi_replace_file_content` / `write_to_file` on Gemini parent | `Edit` / `MultiEdit` / `Write` / `NotebookEdit` when `payload.model` or `CLAUDE_MODEL` matches Architect tier (`opus`, `carbon`, `orchestrator`, `o3*`, or `cfg.models.architect`) |
| **PostToolUse 429 capture** | `payload.error` + `transcriptPath` | `payload.error`, `payload.tool_response.error`, or string `payload.tool_response` matching quota markers |

### Harness-Aware `default_preset` Resolution

`decide()` resolves the active harness before loading configuration and passes `default_preset="claude-code"` for Claude Code payloads (or `"antigravity"` for Antigravity payloads) into `load_config(cwd=..., workspace_paths=..., preset_override=..., default_preset=...)`:

1. If `--preset` (`preset_override`) is provided, that preset wins unconditionally.
2. Otherwise, `load_config()` starts from `RouterConfig.default(default_preset)` so unconfigured Claude Code hooks emit `opus`/`sonnet`/`haiku` decisions out of the box without requiring `.agents/model-router.json`.
3. Any explicit `"preset"` in global or workspace JSON overrides (such as `.agents/model-router.json`) still overrides `default_preset`.
4. On the CLI, `model-router --explain --harness claude-code` follows the same rule and defaults to `preset="claude-code"` whenever `--preset` is omitted.

---

## 3. Deterministic 8-Stage Model Alloy Precedence (`alloy.py`)

Every worker dispatch passes through `explain_swarm_route()` in strict top-down precedence so explicit user intent and safety invariants can never be overridden by body prose:

```mermaid
flowchart TD
    In["Normalized Worker Dispatch\n(Antigravity swarm / Claude Code Task)"] --> TF{"Turn flag\n[bypass-router]?"}
    TF -- "Yes" --> R_TF["ALLOW\nrule: turn_flag.allow_gemini"]
    TF -- "No" --> EX{"Stage 0: [architect-builder-only],\n[carbon-neon], or config exclusivity?"}
    EX -- "Yes + Authorized Architect" --> R_EC["Architect\nrule: exclusivity.carbon"]
    EX -- "Yes + Non-Architect" --> R_EN["Builder XHigh / High\nrule: exclusivity.neon"]
    EX -- "No" --> S1{"Stage 1: Header\n[grunt] / [grunt-low]?"}
    S1 -- "Yes" --> R_G1["Grunt <-> Failover\nrule: grunt.explicit_tag"]
    S1 -- "No" --> S2{"Stage 2: Superseded\nlegacy model ID?"}
    S2 -- "Yes" --> R_ARG["Alloy Classify\nrule: argon.superseded"]
    S2 -- "No" --> S3{"Stage 3: Untagged\nGrunt Task?"}
    S3 -- "Yes" --> R_G3["Grunt <-> Failover\nrule: grunt.heuristic"]
    S3 -- "No" --> S4{"Stage 4: [cross-audit]/[triad-audit],\nExplicit Architect, or [architect*]/[carbon*]?"}
    S4 -- "Cross-audit (healthy)" --> R_XA["Forensic Reviewer\nrule: cross_audit.forensic"]
    S4 -- "Cross-audit (exhausted)" --> R_XD["Architect Dyad Fallback\nrule: cross_audit.dyad_fallback"]
    S4 -- "Forensic Opus authorized" --> R_OP4["Forensic Specialist\nrule: opus.gated"]
    S4 -- "Authorized & Headroom OK (under cap)" --> R_C4["Architect\nrule: carbon.explicit_authorized / tag_authorized"]
    S4 -- "Prose-audit cap reached" --> R_CAP["Forensic (healthy) / Builder\nrule: carbon.prose_audit_cap_redirect"]
    S4 -- "Coding Loop Detected" --> R_CR["Builder XHigh\nrule: carbon.coding_loop_redirect"]
    S4 -- "No" --> S5{"Stage 5: Explicit Builder or\n[builder*]/[neon*]/[dyad]?"}
    S5 -- "Builder High + dyad/research/kernel" --> R_NU["Builder XHigh\nrule: neon.dyad_or_kernel_upgrade"]
    S5 -- "Explicit Builder / Tag" --> R_N5["Builder XHigh / High\nrule: neon.explicit_* / tag_xhigh / tag_high*"]
    S5 -- "No" --> S6{"Stage 6: Primary Grunt Exhausted\n([primary-exhausted] / quota <= 2%)?"}
    S6 -- "Yes" --> R_EXH["Architect (auditors) / Builder / Failover\nrule: claude.exhausted_failover"]
    S6 -- "No" --> S7{"Stage 7: Explicit\n[forensic]/Opus / Sonnet / GPT?"}
    S7 -- "Forensic gated" --> R_OP["Forensic Specialist\nrule: opus.gated"]
    S7 -- "Sonnet code build" --> R_SC["Builder XHigh\nrule: sonnet.code_redirect"]
    S7 -- "GPT pool exhausted" --> R_GEX["Architect (auditors) / Builder\nrule: claude.exhausted_failover"]
    S7 -- "No (Stage 8: Omitted)" --> R_DEF["Alloy Classify\nrule: default.alloy_classify"]
```

> **Preset role separation:** **Multi-provider presets** (`antigravity`, `multi-provider`, and custom cross-vendor configs) route build and adversarial/forensic review across different model families so no model grades its own work and **blind spots are less correlated**. The **single-provider `claude-code` preset** tiers roles cleanly across `opus`, `sonnet`, and `haiku` within Anthropic's family; both `architect` and `forensic` map to `opus` unless paired with an external reviewer in `.agents/model-router.json`.

### 3-Tier Elasticity, Hazard Floors & Oracle Builder Policy (`builder_xhigh` vs. `builder_high`)

To spend `builder_xhigh` only where deeper search compounds multiplicatively (preventing latent-state/spec drift or cutting full-pipeline rework) while preserving headroom before scarcity (`gemini_neon_xhigh_floor = 0.35`, `gemini_healthy_specialist_quota = 0.15`), `alloy.py` partitions Builder work across three tiers in both normal mode and Stage 0 exclusivity, modulated dynamically by `effective_builder_xhigh_floors()` (`quota.py`):

- **Remaining-Horizon `resetTime` Hazard Floors (`effective_builder_xhigh_floors` & expired `gemini_reset_ts` replenishment):** When `gemini_reset_ts` is known and active (`now < gemini_reset_ts`), `effective_builder_xhigh_floors()` computes remaining horizon `u = clamp((gemini_reset_ts - now) / window_s, 0, 1)` across `quota_rolling_window_seconds` (`18000s` / 5h) or `quota_weekly_window_seconds` (`604800s` / 7d), relaxing `dyn_sub` smoothly toward `gemini_min_fallback_quota` (`0.05`) near window expiry and tightening up to `f_cap` early in the window while preserving `f_min <= spec_floor <= sub_floor`. Once `now >= gemini_reset_ts`, `_cached_effective_gemini_rem()` replenishes cached Builder quota to `1.0` across `gemini_remaining_fraction()`, `gpt_pool_exhausted()`, transcript polling, and reconciliation while preserving active Claude/GPT exhaustion states.
- **Tier A (Specialist / Dyad / Numerical Kernels):** `[builder-xhigh]`, `[builder-research]`, `[builder-dyad]`, `[neon-kernel]`, `[neon-research]`, `[neon-dyad]`, `[dyad]`, or `neon_xhigh_keywords` (`is_neon_xhigh_task()`). Runs on `builder_xhigh` down to `spec_floor` (`15%` static baseline) and steps down to `builder_high` below `spec_floor`.
- **Tier B (Substantive Code Builds):** `[builder]`, `[neon]`, or untagged substantive briefs matching `core_code_build_keywords`, `carbon_code_loop_markers`, or `carbon_spec_research_audit_keywords` (`is_substantive_builder_task()`). Runs on `builder_xhigh` at `>= sub_floor` (`35%` static baseline, horizon-modulated by `effective_builder_xhigh_floors`) and steps down to `builder_high` across `spec_floor .. sub_floor` (and `< spec_floor`).
- **Tier C (Light Tweaks, Explicit High & Exclusivity Plumbing):** explicit `[builder-high]` / `[neon-high]` (`neon.tag_high`), untagged trivial tweaks without substantive build keywords, and plumbing/verification workers under `[architect-builder-only]` / `[carbon-neon]` exclusivity (including `[grunt]`/`[grunt-low]` even if `model=builder_xhigh` was passed). Always targets `builder_high` so `builder_xhigh` stays reserved for heavy builds and research dyads.

### Clean-Room Stage 4 Isolation, Closed-Loop Trajectory & `action="model"` Routing

To keep Stage 4 audits independent and recover stalled lower-tier builds without re-spawning from scratch:

- **Clean-Room Stage 4 Audit Isolation (`is_clean_room_audit_dispatch()`):** Before Stage 0/4 routing on `swarm(action="add")` (and Claude Code `Task`/`Agent`), Stage 4 audit/review dispatches must start in a fresh context without `fork`/`resume` (`audit.clean_room_fork_denied`, unless `[allow-fork]` is set) and without embedded Builder narrative rationales/summaries (`audit.clean_room_rationale_denied`, unless `[allow-rationale]` is set). Denied audit dispatches do not mutate `prose_audit_rounds.json` or `worker_roster.json`.
- **Closed-Loop Trajectory Breaker (`check_worker_edit_trajectory()` in `guards.py`):** On lower-tier workers (`builder_high`, `grunt_*`), `PreToolUse` edit calls scan the worker transcript (supporting both Antigravity `PLANNER_RESPONSE` positional `GENERIC`/`TOOL_RESULT` batches and Claude Code `assistant` `tool_use` -> non-`tool_result` `user` resets). Once `max_worker_test_failures` (default `3`) consecutive verification/build failures accumulate without convergence, edits are denied (`trajectory.escalate_to_xhigh`) so the worker reports to `@coordinator` for in-place escalation or `[cross-audit]`.
- **Stateful `swarm(action="model")` Routing (`worker_roster.json`):** Worker spawns record `(role_class, brief)` in `worker_roster.json` (`worker_roster_state_path()`). Subsequent `swarm(action="model")` calls resolve stored roster state to permit authorized mid-flight escalation (`swarm.model_escalation`) and Grunt/Builder step-down (`swarm.model_stepdown`), while blocking any in-place switch of a `tier_a`/`tier_b`/`tier_c`/`grunt` worker into an Auditor-only model (`audit.model_switch_self_grade_denied`).

### Bidirectional `Builder != Auditor` Anti-Self-Grading & Prose-Audit Cap

To prevent a Builder model from auditing its own code under both healthy and quota-exhausted regimes, `alloy.py` enforces bidirectional `Builder != Auditor` separation across Stages 0, 2, 4, 6, and 7:

- **`[cross-audit]` / `[triad-audit]` (Stage 4 & Stage 0):** Authorized review briefs carrying `[cross-audit]` or `[triad-audit]` route to the third-family `forensic` reviewer (`cross_audit.forensic`) whenever primary/third-party quota is healthy, fall back to `architect` (`cross_audit.dyad_fallback`) when exhausted and Architect headroom is healthy, lock to `architect` (`exclusivity.carbon`) under `[architect-builder-only]` / `[carbon-neon]` exclusivity, and redirect coding loops or plumbing-only names to `builder_*` (`carbon.coding_loop_redirect`).
- **Exhausted Third-Party Auditor Failover (Stages 6 & 7):** When primary/third-party quota (`claude-*` or `gpt-*`) is exhausted, `[forensic]` / `[opus]` workers (including omitted-model root-cause workers) and untagged audit/review briefs requesting `opus`, `forensic`, or `gpt-*` fail over to `architect` (`claude.exhausted_failover`) whenever Architect headroom is healthy (`>= 15%`), while coding briefs (`solver-dev`) still fail over to `builder_*`.
- **Prose-Audit Round Cap Overflow (`max_prose_audit_rounds`, default `2`):** Consecutive non-build Architect dispatches across `exclusivity.carbon`, `carbon.explicit_authorized`, `carbon.tag_authorized`, `cross_audit.forensic`, `cross_audit.dyad_fallback`, `opus.gated`, `claude.exhausted_failover`, `argon.superseded`, and `default.alloy_classify` (always gated on `effective_model == architect`, so distinct multi-provider `forensic` spawns never increment the counter) increment the per-conversation counter. Once the cap is reached, `_prose_cap_overflow_model()` overflows to `forensic` (`carbon.prose_audit_cap_redirect`) whenever normal mode is healthy and `forensic != architect` (`antigravity` and `multi-provider`), and falls back to `builder_*` only under third-party exhaustion, `[architect-builder-only]` exclusivity, or single-provider presets where `architect == forensic` (`claude-code`). Non-Builder and Grunt dispatches (`grunt.explicit_tag`, `grunt.heuristic`) never reset the counter; an intervening Builder spawn resets `count = 0`.

### Vendor-Neutral Tags & Turn Flags (with Legacy Aliases)

All routing tags and parent turn flags accept vendor-neutral names alongside legacy Antigravity aliases, and every stable `rule_id` (such as `argon.superseded`, `carbon.coding_loop_redirect`, and `turn_flag.allow_gemini`) remains unchanged for backward compatibility:

| Scope | Vendor-Neutral Token(s) | Legacy Alias(es) | Behavior |
|---|---|---|---|
| **Turn Flag (Full Bypass)** | `[bypass-router]` | *(none)* | Bypass all router overrides, subagent/workflow guards, and inline edit caps for the current user turn. |
| **Turn Flag (Inline Edits Only)** | `[allow-inline]` | `[allow-gemini]`, `[inline-gemini]` | Bypass inline edit caps and `run_workflow` script checks for the current turn while keeping worker routing (`swarm`/`Task`) active. |
| **Turn Flag** | `[primary-exhausted]` | `[claude-exhausted]` | Force primary Verifier/Grunt failover to `failover_grunt_*` for the current turn. |
| **Turn Flag / Header / Config** | `[architect-builder-only]` (`"exclusivity"`) | `[carbon-neon]` | Lock all dispatches strictly to `architect` and `builder_*` with zero Grunt/Failover overflow. |
| **Worker Tag** | `[architect]`, `[architect-dyad]`, `[architect-build]` | `[carbon]`, `[carbon-dyad]`, `[carbon-build]` | Route authorized architecture, dyad research, review, or explicit Architect build to `architect`. |
| **Worker Tag** | `[builder]`, `[builder-xhigh]`, `[builder-high]`, `[builder-research]`, `[builder-dyad]` | `[neon]`, `[neon-kernel]`, `[neon-high]`, `[neon-research]`, `[neon-dyad]` | Route core implementation, empirical X-ray, dyad partner, or explicit light-tier work across the 3-tier `builder_xhigh` / `builder_high` policy (`gemini_neon_xhigh_floor = 0.35`). |
| **Worker Tag** | `[grunt]`, `[grunt-low]` | `[grunt]`, `[grunt-low]` | Route verification, docs/exports, linting, and commits to `grunt_high` / `grunt_low` (with automatic failover). |
| **Worker Tag** | `[cross-audit]`, `[triad-audit]` | *(none)* | Route authorized reviews to third-family `forensic` when healthy (`cross_audit.forensic`), fall back to `architect` on exhaustion (`cross_audit.dyad_fallback`) or exclusivity (`exclusivity.carbon`), and redirect coding loops to `builder_*`. |
| **Worker Tag** | `[forensic]` | `[opus]` | Authorize gated unspec'd root-cause debugging on `forensic` when healthy, failing over to `architect` (when non-coding and headroom OK) on third-party exhaustion. |
| **Audit Guard Override** | `[allow-fork]`, `[allow-rationale]` | *(none)* | Explicitly permit `fork`/`resume` (`[allow-fork]`) or embedded Builder rationale (`[allow-rationale]`) on an otherwise clean-room Stage 4 audit dispatch (`audit.clean_room_fork_denied`, `audit.clean_room_rationale_denied`). |

---

## 4. Code-Span Isolation & Negation-Safe Scrubbing (`text.py`)

Naive substring classifiers suffer from three chronic false positives on engineering briefs:

1. **Quoted tags inside docs/sync briefs:** A `[grunt]` worker updating docs that quote `` `[builder]` `` or `` `[neon]` ``, or fenced blocks containing `[architect]` / `[carbon]`, would be misclassified as Architect/Builder.
   - **Fix:** `mask_code_spans()` blanks inline (`` `...` ``) and fenced (` ```...``` `) spans while preserving byte and line offsets. `extract_worker_tags()` inspects strictly `worker_name` plus the first non-empty line and first `240` masked characters of `brief`, and never reads worker role tags from `lastUserInput`.
2. **Untagged plumbing workers referencing modeling nouns:** Workers such as `sync-status` summarizing `kalman` and `cholesky` results stay on Grunt, while `sync-engine` implementing `kalman` routes to `builder_xhigh`.
   - **Fix:** `is_plumbing_grunt()` balances `plumbing_name_tokens` against `core_code_build_keywords`.
3. **Negated prohibitions & audit noun phrases in Architect briefs:** Briefs stating `"Audit patch 2 in filter.py; do NOT call edit_file"` or `"Review the patches; never invoke edit_file or write_file"` previously tripped `carbon_code_loop_markers`.
   - **Fix:** `scrub_negated_coding_markers()` strips negated tool/patch prohibitions (including conjunctions) and audit/review noun phrases matching `patch(?:es)?\b` before checking coding-loop markers, while leaving positive directives (`"Apply patch 2 and call edit_file"`) intact.

---

## 5. Dual-Window Quota State Machine & `PostToolUse` Flush-Race Resolution (`quota.py`)

### State Transitions

```mermaid
stateDiagram-v2
    [*] --> CacheCheck: "claude_pool_exhausted()"
    CacheCheck --> ReturnCached: "age <= 30s AND NOT (exhausted AND now >= claude_reset_ts)"
    CacheCheck --> PollTranscriptFirst: "cache miss / expired / ts == 0.0 / reset passed"
    PollTranscriptFirst --> ReconcileWithLS: "found newer swarm(models) or SYSTEM_MESSAGE 429 (7-day horizon)"
    PollTranscriptFirst --> PollLSOnly: "no newer transcript evidence (LS env present)"
    PollTranscriptFirst --> FallbackCache: "no newer transcript evidence (no LS env)"
    ReconcileWithLS --> WriteCache: "merge LS gemini_rem & 5h exhaustion, preserve active error_ts until claude_reset_ts"
    PollLSOnly --> PreserveWeekly: "LS healthy (5h) BUT cached weekly exhaustion still valid (now < claude_reset_ts)"
    PreserveWeekly --> WriteCache: "keep exhausted=true, update gemini_rem"
    PollLSOnly --> WriteCache: "otherwise write LS snapshot (preserve step_ts & error_ts)"
    FallbackCache --> ExpireReset: "cached exhausted AND now >= claude_reset_ts"
    ExpireReset --> WriteCache: "set exhausted=false"
    FallbackCache --> KeepExhausted: "cached exhausted AND now < claude_reset_ts"
    KeepExhausted --> WriteCache: "refresh ts=now, return true"
```

### Resolving the `PostToolUse` JSONL Disk-Flush Race & `<SYSTEM_MESSAGE>` 429s

In Antigravity, `PostToolUse` for `swarm(action="models")` can execute ~100-300 ms **before** the host flushes the newly completed `TOOL_RESULT` line (`created_at = t_step2 < t_post`) to `transcript_full.jsonl`. Separating **cache freshness (`ts`)** from **transcript watermarks (`step_ts`, `error_ts`)** and polling transcripts **before** 5h Language Server RPC prevents stale TTL locks and LS-vs-transcript preemption:

```mermaid
sequenceDiagram
    participant Host as Agent Host
    participant Disk as transcript_full.jsonl
    participant Hook as Model Router Hook
    participant Cache as quota_cache.json

    Note over Disk,Cache: Prior state: Step 1 (t_step1, Claude 55%), cache step_ts = t_step1
    Host->>Hook: PostToolUse(swarm models) at t_post (before Step 2 flushes)
    Hook->>Disk: poll_transcripts_for_quota(min_step_ts = t_step1)
    Disk-->>Hook: None (Step 2 not flushed yet)
    Hook->>Cache: atomic_write(step_ts = t_step1, ts = 0.0)
    Note over Cache: ts = 0.0 disarms 30s TTL without advancing step_ts!
    Host->>Disk: Flush Step 2 (created_at = t_step2 < t_post, Claude 0%)
    Host->>Hook: PreToolUse(swarm add) at t_post + 0.2s
    Hook->>Cache: Read cache (ts = 0.0 -> cache expired!)
    Hook->>Disk: poll_transcripts_for_quota(min_step_ts = t_step1) [BEFORE LS 5h RPC]
    Disk-->>Hook: Step 2 (t_step2 > t_step1, exhausted = true)
    Hook->>Cache: atomic_write(step_ts = t_step2, ts = now, exhausted = true)
    Hook-->>Host: Overwrite grunt worker -> failover_grunt_high
```

When `PostToolUse` carries a quota/429 error (on Antigravity or Claude Code `tool_response`), or when `poll_transcripts_for_quota()` detects a genuine `type == "SYSTEM_MESSAGE"` (`source in ("SYSTEM", "", None)`) third-party quota alert in `transcript_full.jsonl` (ignoring `USER_INPUT`/`PLANNER_RESPONSE` prose), `parse_reset_timestamp()` extracts either `until <ISO-8601>` or `Resets in <duration>` (for example `Resets in 98h45m24s`) and persists `error_ts`, `claude_reset_ts`, and `gpt_reset_ts` so older snapshots or 5h LS RPCs never mask an active weekly cap before reset.

---

## 6. Inline Edit Budget & Cross-Platform Persistence

### Architect Inline Edit Guard (`guards.py`)

- **Lean threads (`< 1 MB`):** up to `5` code file edits across up to `2` `PLANNER_RESPONSE` batches per user turn.
- **Heavy threads (`>= 1 MB`):** `1` parallel surgical batch of up to `4` code files; any 2nd planner batch is denied so multi-turn build loops move to an isolated Builder worker (`5-10x+` reduction in frontier rebilling).
- **Separate documentation / governance budget (`DOC_EXTENSIONS`: `.md`, `.mdx`, `.rst`, `.txt`):** tracked independently via `doc_count` / `doc_batches` (`<= 10` doc files across `<= 2` planner batches on both lean and heavy threads, configurable via `thresholds.max_inline_doc_edits` and `thresholds.max_inline_doc_batches`) so writing specs, docs, and status logs never consumes the code edit budget.
- **Exemptions:** Artifact writes, `/.gemini/` or `/brain/` paths, `[allow-inline]` / `[allow-gemini]` / `[inline-gemini]` / `[bypass-router]` turn flags, non-Architect parent sessions, and spawned swarm workers (`<swarm_worker>`, worker role header markers including `[cross-audit]` / `[triad-audit]`, or `step_index == 0, SYSTEM_MESSAGE`).

### Cross-Platform State File Paths (`config.py`)

1. Explicit env override (`MODEL_ROUTER_QUOTA_CACHE_PATH` / `AGY_ROUTER_QUOTA_CACHE_PATH`, `MODEL_ROUTER_EDIT_STATE_PATH` / `AGY_ROUTER_EDIT_STATE_PATH`, `MODEL_ROUTER_PROSE_STATE_PATH` / `AGY_ROUTER_PROSE_STATE_PATH`, and `MODEL_ROUTER_ROSTER_STATE_PATH` / `AGY_ROUTER_ROSTER_STATE_PATH`).
2. Plugin persistent storage (`$PLUGIN_DATA/quota_cache.json`, `$PLUGIN_DATA/turn_edits.json`, `$PLUGIN_DATA/prose_audit_rounds.json`, and `$PLUGIN_DATA/worker_roster.json`).
3. Per-user home cache (`~/.gemini/antigravity/cache/model_router/`, mode `0o700` on POSIX when writable).
4. Cross-platform fallback (`tempfile.gettempdir()` keyed by `os.getuid()` on POSIX or `getpass.getuser()` on Windows).

All state writes use sibling temporary files (`tempfile.mkstemp`) + `os.replace()`.

---

## 7. Measured Latency Profile (`benchmarks/bench_router.py`)

Measured on **Python 3.14.3 (`Darwin arm64`)**. Microsecond/sub-millisecond latencies (`0.018 ms` p50 `Task` rewrite; `0.028 ms` aggregate warm p50, `1.473 ms` p95, `2.019 ms` p99 across `2,000` calls) apply to **warm in-process `model_router.decide()`** calls, whereas standalone `PreToolUse`/`PostToolUse` CLI hook latency (`308.024 ms` p50, `382.833 ms` p95, `402.622 ms` p99) is dominated by cold Python process startup rather than routing evaluation:

| Workload | Iterations | p50 (ms) | p95 (ms) | p99 (ms) | Throughput (ops/s) | LLM Tokens |
|---|---:|---:|---:|---:|---:|---:|
| PreToolUse: Antigravity dyad upgrade (`[neon-dyad]`) | 286 | 0.020 | 0.031 | 0.072 | 43,530 | 0 |
| PreToolUse: Antigravity grunt (`[grunt]` + code spans) | 286 | 0.028 | 0.031 | 0.055 | 34,189 | 0 |
| PreToolUse: Architect coding-loop redirect | 286 | 0.031 | 0.040 | 0.061 | 30,460 | 0 |
| PreToolUse: Claude Code `Task` -> `updatedInput` | 286 | 0.018 | 0.019 | 0.026 | 55,988 | 0 |
| PreToolUse: inline heavy (`>=1 MB`) edit guard | 286 | 0.471 | 0.788 | 1.968 | 1,815 | 0 |
| PreToolUse: `invoke_subagent` guard | 285 | 0.003 | 0.003 | 0.004 | 333,114 | 0 |
| PostToolUse: `256 KB` JSONL transcript quota poll | 285 | 1.357 | 2.279 | 5.879 | 650 | 0 |
| **Aggregate warm in-process (`decide()`)** | **2,000** | **0.028** | **1.473** | **2.019** | **3,194** | **0** |
| Cold hook subprocess (`python3 ./hooks/model_stack_router.py`) | 20 | 308.024 | 382.833 | 402.622 | 3 | 0 |
