# Eutectic Policy (`Architect` · `Builder` · `Fast Verifier / Grunt`)

`eutectic` (`src/eutectic/`) is a zero-dependency `PreToolUse`/`PostToolUse` (`BeforeTool`/`AfterTool`) control plane for **Antigravity**, **Claude Code**, and **Gemini CLI** (presets: `antigravity`, `claude-code`, `multi-provider`; see `docs/ARCHITECTURE.md`). Multi-provider presets split build and review across model families so no model grades itself.

## Role Matrix (Antigravity Default)

| Role Slot | Default | Scope & Tags |
|---|---|---|
| `architect` (`carbon`) | `gemini-4-carbon-high` | Math/causal specs, dyad lead, surgical fixes, Stage 4 audits (`[architect]`, `[architect-dyad]`, `[architect-build]`; legacy `[carbon*]`). Coding loops redirect to `builder_xhigh`. |
| `builder_xhigh` | `gemini-4-neon-xhigh` | Tier A/B builds, kernels, `1M` X-ray, literature, OOS ablations (`[builder]`, `[builder-xhigh]`, `[builder-research]`, `[builder-dyad]`; legacy `[neon*]`, `[dyad]`). Pace-deficit convex floors keep Tier A down to `2%`. |
| `builder_high` | `gemini-4-neon-high` | Tier C `[scout]` digests, `[builder-high]`/`[neon-high]`, light tweaks, `[architect-builder-only]` plumbing. |
| `grunt_high` / `grunt_low` | `claude-sonnet-5-5-high/low` | Verification (`compileall && unittest/pytest && guards`), docs/exports, lint, commits (`[grunt]`, `[grunt-low]`). |
| `failover_grunt_high/low` | `gemini-4-hydrogen-high/low` | `resetTime`-aware failover at `<= 2%` primary Grunt quota; `[q-scout]`/`[scout-low]` untrusted log/HTML extraction (`failover_grunt_low`). `argon`/`hydrogen-xhigh` auto-rewrite. |
| `forensic` (`opus`) | `claude-opus-5-5-high` | Gated `[forensic]` (`[opus]`) `< 1,800`-char root-cause briefs, `[cross-audit]`/`[triad-audit]` (falls back to `architect` on exhaustion), healthy `max_prose_audit_rounds` (`2`) overflow. |

## Operating Protocols

- **Protocol A (`skills/research-dyad/SKILL.md`):** Pre-spec dyad. Run blinded Round-0 independent framing (`[architect-dyad]`) and empirical X-ray (`[builder-dyad]`), cross-examine on the board, require effective source independence ($U_{\text{eff}} \ge 2$), and lock a spec with `Unresolved Conflicts` + `Null / Reverted Trials`. Isolate untrusted external parsing in `[q-scout]`.
- **Protocol B (`skills/alloy-build/SKILL.md`):** `Spec -> Build -> Verify || Audit -> Deliver`. Keep coupled `<= 4`-file tasks solo; fan out only for disjoint files, concurrent `Verify || Audit`, or heavy (`>= 1 MB`) parents. Cap pre-build `[cross-audit]` spec checks at `2` rounds (`audit.spec_audit_loop_denied`, reset only by code-mutating Builder waves). Redirect verbose logs (`> /tmp/verify.log 2>&1` or `-q --tb=short`). Optional `[locked-tests]`/`[ratchet]` enables test-locked refinement.

## Control-Plane Guards & Invariants

1. **Worker Horizons & Escalation:** Role turn caps apply across edits, shell, and `READ_TOOLS` (`worker.context_horizon_exceeded`): **`20`** (`[scout]`/`[q-scout]`/`[scout-low]`), **`24`** (auditors/`[forensic]`), **`25`** (`[grunt*]`), **`50`** (builders/dyad). Lower-tier edit failure streaks (`1`) halt (`trajectory.escalate_to_xhigh`) for upward `swarm(action="model")` escalation; warm (`>= 64 KB`) downward step-downs are vetoed (`swarm.cache_hysteresis_veto`; spawn a fresh worker).
2. **Layer-3 POLA & Test Locks:** `[scout]`, `[q-scout]`/`[scout-low]`, `[cross-audit]`, `[triad-audit]`, and clean-room `[architect]` audits cannot edit workspace files or run mutating shell (`worker.readonly_pola_denied`). `[locked-tests]`/`[ratchet]` builders cannot edit tests, `conftest.py`, `prepare.py`, `autoresearch*.sh`, or `benchmarks/` (`worker.test_lock_denied`).
3. **Clean-Room Stage 4 & `--audit-packet --base auto`:** Enforce `Builder != Auditor` (including `action="model"`), fresh context (no `fork`/`resume`, no Builder rationale), and green builds (`audit.unverified_red_build_denied`). Build packets (diff + AST symbol bodies + anti-Goodhart static warnings) via `eutectic --audit-packet --base auto`.
4. **Anti-Polling, Re-Read Dedup & Parent Offload:** Deny standing monitors (`swarm.polling_monitor_denied`), polling `schedule` timers (`executor.polling_schedule_denied`), and `> 2` consecutive `manage_task(Action="status")` polls on one `TaskId` (`executor.task_status_poll_denied`); use `swarm_wait`/`NotificationTimeoutSeconds`. Deny `> 160`-line re-reads of unchanged `>= 8 KB` files within `20` turns (`read.unchanged_duplicate_denied`). Heavy (`>= 250 KB`) parents cap Architect reads at `12`/`2` batches (`parent.scout_offload_required` -> `[scout]`; `<= 120`-line status/log slices exempt) and Executor ops at `8`/`3` batches (`executor.parent_drift_denied`). No unmanaged `invoke_subagent` (except `browser`/`image-generator`) or `run_workflow` `agent(...)` from a Gemini parent.
5. **Batching & Inline Caps:** Batch reads/searches in `1` turn; batch edits in `1-2` turns (`<= 5` code files/`2` batches lean `< 1 MB`; `<= 4`/`1` batch heavy `>= 1 MB`; separate `<= 10`/`2` batches for `.md`/`.mdx`/`.rst`/`.txt`); chain `compileall && unittest/pytest && guards` in `1` command.
6. **Turn Flags (Outside Code Spans):**
   - Routing: `[bypass-eutectic]` (`[bypass-router]`), `[allow-inline]` (parent edit cap only; legacy `[allow-gemini]`, `[inline-gemini]`), `[primary-exhausted]` (`[claude-exhausted]`), `[architect-builder-only]` (`[carbon-neon]`), `[architect-builder-code]` (`[carbon-neon-code]`, allows `[grunt-low]` offload).
   - Overrides: `[allow-stepdown]`, `[allow-reread]`, `[allow-worker-edit]`, `[allow-test-edit]`, `[allow-spec-audit]`, `[allow-red-audit]`, `[allow-fork]`, `[allow-rationale]`, `[allow-long-worker]`, `[allow-monitor]`, `[allow-schedule]`, `[allow-parent-reads]`.
7. **Optional Quantitative Conventions:** Thin adapters (`<= 300` LOC) import `src/`; specs state `1`-unit canary timings and selective cache invalidation; disjoint-file builders (`files_A ∩ files_B = ∅`) run in parallel; sweeps saturate cores; ETAs use `(measured_sec_per_unit * remaining_units / active_cores) + unedited_spec_files`; audits check Parquet/OOS tails; background fan-outs use tracked async tasks or `(... & wait)`.
