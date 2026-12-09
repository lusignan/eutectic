---
name: alloy-build
description: >-
  Run Protocol B: the 4-Stage Build & Verification Loop (Spec -> Build ->
  Verify || Audit -> Deliver) under Eutectic with quota-aware failover,
  batching discipline, Layer-3 POLA locks, and zero coding-loop burn.
---

# Protocol B: 4-Stage Build & Verification Loop (`Spec -> Build -> Verify || Audit -> Deliver`)

> *This runbook is an optional, composable workflow layered on top of `eutectic`'s deterministic `PreToolUse`/`PostToolUse` hook control plane across **Claude Code**, **Google Antigravity**, and **Gemini CLI**. Under multi-provider presets (`antigravity` [`quota_arbitrage`], `cost-optimal` [`api_cost`, selectable via `EUTECTIC_PRESET=cost-optimal` or `--preset cost-optimal`], `multi-provider`), build and review span different model families (`Family(Builder) != Family(Auditor)`) so no model grades its own work and **blind spots are less correlated**; under the single-provider `claude-code` preset, roles tier cleanly across `opus`, `sonnet`, and `haiku` within Anthropic's family (both `architect` and `forensic` map to `opus` unless paired with an external cross-family `architect`). Run `eutectic install-workspace-hooks --root <repo>` (and verify with `eutectic --doctor`) so child swarm workers inherit full 5-stage control-plane hooks in `<repo>/.agents/hooks.json`.*

## Overview

Once an unambiguous mathematical and file-level specification is locked (via Plan Mode or **`research-dyad`**), execute production delivery through four strictly separated stages governed by **Eutectic** (`eutectic.alloy`):

```text
[1. Architect Spec] -> [2. Builder Implementation + Canary] -> [3. Fast Verifier Sweep || 4. Gatekeeper Audit] -> [3b. Grunt Export & Commit]
```

This skill explicitly authorizes invoking `swarm(action="add", ...)` for each stage worker below (or `Task` / `Agent` subagent calls under Claude Code with the `claude-code` preset).

> **Vendor-neutral tags & turn flags:** Every worker header accepts vendor-neutral role tags (`[architect]`, `[architect-dyad]`, `[architect-build]`, `[cross-audit]`, `[triad-audit]`, `[builder]`, `[builder-xhigh]`, `[builder-high]`, `[builder-research]`, `[builder-dyad]`, `[scout]`, `[q-scout]`, `[scout-low]`, `[locked-tests]`, `[ratchet]`, `[grunt]`, `[grunt-low]`, `[forensic]`) alongside legacy aliases (`[carbon*]`, `[neon*]`, `[opus]`). Parent turns accept `[architect-builder-only]` (`[carbon-neon]`), `[architect-builder-code]` (`[carbon-neon-code]`), `[primary-exhausted]` (`[claude-exhausted]`), `[allow-inline]` (`[allow-gemini]`, `[inline-gemini]` -- bypasses parent inline edit caps only while keeping worker routing, horizons, POLA, test locks, and trajectory guards active), `[allow-stepdown]`, `[allow-reread]`, `[allow-worker-edit]`, `[allow-test-edit]`, `[allow-spec-audit]`, `[allow-red-audit]`, `[allow-fork]`, `[allow-rationale]`, `[allow-long-worker]`, `[allow-empty-wait]`, `[allow-unmentioned-post]`, `[allow-monitor]`, `[allow-schedule]`, `[allow-parent-reads]`, and `[bypass-eutectic]` (`[bypass-router]`).

## Sequential-vs-Parallel Contingency Gate

Do not spawn multi-worker swarms by default on tightly coupled edits:
- **Keep Coupled Sequential Tasks Solo:** When a task touches `<= 4` coupled files with shared call-site dependencies on a lean parent thread, execute it directly in a single surgical turn (`T0`/`T1`) or assign it to a single Builder worker rather than paying multi-worker handoff and merge overhead.
- **Reserve Multi-Worker Fan-Out For Structural Concurrency:** Spawn multiple workers only when at least one of the following holds:
  1. Strictly disjoint file sets (`files_A ∩ files_B = ∅`) that can implement and unit-test concurrently.
  2. Concurrent **Stage 3 Verify || Stage 4 Audit** on a frozen build.
  3. Heavy (`>= 1 MB`) parent threads where inline code loops would trigger frontier context rebilling, or `>= 250 KB` parent threads offloading bulk reads to `[scout]`/`[q-scout]`.

## The Four Stages

### Stage 1: Architect Spec (`architect` slot, default `gemini-4-carbon-high`)
Lock every design decision **before** editing code (`[architect]` / `[architect-build]`; legacy: `[carbon]` / `[carbon-build]`):
- Governing mathematical equations, invariants, and edge-case semantics (zero heuristic step-function cliffs, zero silent fallbacks, zero post-hoc output patches).
- Exact file list, public signatures, schema contracts, and acceptance tests.
- **Pre-Build Specification-Audit Convergence (`max_spec_audit_rounds = 2`):** Scope optional pre-build `[cross-audit]` spec reviews strictly to non-mechanical mathematical, causal, and boundary invariants (`<= 2` rounds max before Stage 2 `.py` implementation). Mechanical AST, call-site, and fixture alignment is verified deterministically in Stage 2/3 (`compileall && preflight && pytest`) and audited once on the real `git diff` via `--audit-packet --base auto` in Stage 4. Additional pre-build spec-only audits without an intervening code-mutating Builder wave are denied (`audit.spec_audit_loop_denied`, override `[allow-spec-audit]`); doc-only spec revisions, `[scout]`, and read-only research/dyad dispatches (`is_doc_only_revision_dispatch`) do not reset audit counters.
- On heavy threads (`>= 1 MB` transcript), the Architect may only perform a surgical inline edit if the entire fix fits in **1 parallel batch of `<= 4` files** (unless `[allow-inline]` / `[bypass-eutectic]` / `[bypass-router]` / `[allow-gemini]` is set on the turn); anything larger goes directly to Stage 2.

### Stage 2: Primary Code Build (`builder_xhigh` / `builder_high` 3-tier policy; `antigravity` default `gemini-4-neon-xhigh` / `gemini-4-neon-high`; `cost-optimal` preset `claude-sonnet-5-5-high` stepping trivial single-file briefs down to `claude-sonnet-5-5-low`)
Dispatch core module, numerical kernel, simulation, and pipeline implementation across the 3-tier Builder policy (default `0.02` floors with pace-deficit convexity in `effective_builder_xhigh_floors`: when remaining window horizon $u \ge 0.25$ and remaining quota $q_{\text{rem}} < 0.50 u$, Tier B `dyn_sub` rises smoothly via $\gamma = 0.35$ while Tier A retains the `0.02` fast lane; under `cost-optimal` / `api_cost` objective, effective cost per resolved task accounts for turn count and output-token verbosity, routing builds to `claude-sonnet-5-5-high`, trivial single-file edits and `[grunt]` to `claude-sonnet-5-5-low`, and `[grunt-low]` to `gemini-4-hydrogen-low`):
- **Tier A (`builder_xhigh`):** `[builder-xhigh]` / `[builder-research]` / `[builder-dyad]` / `[neon-kernel]` / `[neon-research]` / `[neon-dyad]` / `neon_xhigh_keywords` (heavy numerical kernels, full-repo X-ray, dyad sweeps).
- **Tier B (`builder_xhigh`):** `[builder]` / `[neon]` and untagged substantive code builds (`core_code_build_keywords`, `carbon_code_loop_markers`).
- **Tier C (`builder_high` always):** `[scout]` (`scout.tag_high` for disposable `1M`-context structural digests), explicit `[builder-high]` / `[neon-high]`, small untagged tweaks without substantive build keywords, and exclusivity plumbing. (Quarantined `[q-scout]`/`[scout-low]` routes to `failover_grunt_low` via `scout.tag_quarantined_low`; Pareto-dominated `gemini-4-hydrogen-xhigh` auto-rewrites via `hydrogen.xhigh_pareto_rewrite`.)
- **Role-Calibrated Worker Horizons, Diff Circuit Breaker, Cache Hysteresis & Closed-Loop Escalation:** Spawned workers across Claude Code, Google Antigravity, and Gemini CLI are capped across edits, shell, and `READ_TOOLS` (`worker.context_horizon_exceeded`, turn-scoped override `[allow-long-worker]`) by role: **`20`** turns for `[scout]`/`[q-scout]`/`[scout-low]`, **`24`** turns for auditors/`[forensic]`, **`25`** turns for `[grunt*]`, and **`50`** turns for builders/dyad (plus `max_worker_transcript_bytes`). All builders (including `builder_xhigh` and `[ratchet]`) are also protected by the diff-blast-radius and single-file churn circuit breaker (`worker.diff_blast_radius_exceeded` / `worker.single_file_churn_exceeded`, override `[allow-large-diff]` / `[allow-long-worker]`), halting runaway diff expansion or single-file thrash for a frontier Stage 1 re-plan around an existing first-class mechanism. Lower-tier workers (`builder_high`, `grunt_*`) hitting `max_worker_test_failures` (`1`) consecutive failed verification/build outputs are halted (`trajectory.escalate_to_xhigh`) so `@coordinator` can escalate upward in-place via `swarm(action="model")` (`swarm.model_escalation`). Trivial single-file briefs step down from `builder_xhigh` to `builder_high` (`neon.short_task_stepdown`) unless explicitly tagged or escalated. Conversely, downward `swarm(action="model")` step-downs on warm (`>= 64 KB`) transcripts are vetoed (`swarm.cache_hysteresis_veto`, override `[allow-stepdown]`) to avoid cold KV-cache rebuilds -- spawn a fresh `[grunt]` or `[builder-high]` worker instead. In-place Builder/Grunt -> Auditor switches remain blocked (`audit.model_switch_self_grade_denied`).
- Never run multi-turn Python edit-test-fix loops on the Architect (`carbon.coding_loop_redirect`) or drain Grunt quota on core numerical/modeling builds (`sonnet.code_redirect`).
- Run fast syntax/compile checks, 1-unit canaries, and targeted unit tests during build; leave full slow multi-suite regression sweeps to Stage 3 so heavy suites execute once rather than twice.

### Stage 3: Parallelized Verification Sweep & Grunt Plumbing (`grunt_high`/`grunt_low` <-> `failover_grunt_*`)
Once Stage 2 freezes code and outputs, run Stage 3's parallelized verification sweep (`[grunt]`) **concurrently** with Stage 4's read-only Gatekeeper audit (`[architect]` / `[carbon]`), then finish mechanical repository plumbing once both pass:
- `[grunt]` (`grunt_high`, auto-failing over to `failover_grunt_high` when primary quota `<= 2%` or `[primary-exhausted]` / `[claude-exhausted]` is set): executes the single parallelized full `compileall && unittest/pytest && guards` verification sweep concurrently with Stage 4's audit, then runs docs/ledger/status synchronization and HTML/CSV export scripts once both Stage 3 verification and Stage 4 audit pass.
- `[grunt-low]` (`grunt_low`, auto-failing over to `failover_grunt_low`): linting, formatting, log tailing, and atomic `git commit`s once both Stage 3 verification and Stage 4 audit pass.
- Under `[architect-builder-only]` (`[carbon-neon]`) exclusivity, Stage 3 verification and plumbing route to `builder_high` (Tier C). Under `[architect-builder-code]` (`[carbon-neon-code]`) code-scoped exclusivity, core builds and audits stay locked to Architect/Builder while light mechanical `[grunt-low]` commits offload cleanly (`grunt.code_exclusivity_light_offload`).

### Stage 4: Gatekeeper Audit (`architect` or symmetric cross-family `[cross-audit]`/`[triad-audit]`)
Dispatched **concurrently** with Stage 3's parallelized verification sweep once Stage 2 freezes outputs, **Architect** (`[architect]` / `[carbon]`) or a symmetric cross-family **Cross-Audit Reviewer** (`[cross-audit]` / `[triad-audit]`, enforcing `Family(Builder) != Family(Auditor)`: when Builder is Gemini under `antigravity`, routes to Claude `forensic` via `cross_audit.forensic` or `claude-sonnet-5-5-high` via `cross_audit.sonnet_fallback` if `[opus-exhausted]`, falling back to `architect` via `cross_audit.dyad_fallback` on full Claude exhaustion; under `cost-optimal`, routes to non-frontier cross-family `gemini-4-neon-high` via `cross_audit.non_frontier` when healthy and `cross_audit.dyad_fallback` during Claude 429 failover onto `gemini-4-hydrogen-*`; under `claude-code` with a cross-family `architect`, routes to `architect` via `cross_audit.architect` and never to Claude Builder) performs a read-only audit of:
1. Full `git diff` against the Stage 1 locked specification via `eutectic --audit-packet --base auto`.
2. Evaluation scorecard and quantitative test outputs.
3. Tail, boundary, and subgroup diagnostic slices (including Parquet/OOS subgroup audits in quantitative repos) to confirm zero subtle shortcuts, silent defaults, or leakage slipped into the implementation.
4. **Blocking P1 Architectural Mechanism Drift Gate:** If a diff introduces heavy custom subsystem surgery (manual refcount, join, graph, or protocol machinery, `> 80` net source LOC) OR alters observable structural contracts (SQL subquery wrapping, wire protocol headers, public return shapes) where an existing first-class codebase mechanism solves the task idiomatically, Stage 4 **MUST return `FAIL (P1: Architectural Mechanism Drift)`** naming the exact existing mechanism rather than downgrading to non-blocking P2.

**Layer-3 POLA Read-Only Locks, Clean-Room Isolation & `--audit-packet --base auto`:**
- **Layer-3 POLA (`worker.readonly_pola_denied`):** `[scout]`, `[q-scout]`/`[scout-low]`, `[cross-audit]`, `[triad-audit]`, and clean-room `[architect]` audit workers are deterministically blocked at `PreToolUse` from editing workspace files or running mutating shell commands (`git commit`/`reset`/`merge`/`checkout`, `rm`, `mv`, `sed -i`, `perl -i`, `tee`, file redirects outside `/dev/null` and `/tmp/`, override `[allow-worker-edit]`; `/brain/` and artifact writes remain permitted).
- **Bidirectional `Builder != Auditor` & Clean-Room Gates:** Stage 4 audit dispatches block `fork`/`resume` (`audit.clean_room_fork_denied`, override `[allow-fork]`), embedded Builder narrative rationales (`audit.clean_room_rationale_denied`, override `[allow-rationale]`), unverified red builds (`audit.unverified_red_build_denied`, override `[allow-red-audit]`), and in-place Builder/Grunt -> Auditor model switches (`audit.model_switch_self_grade_denied`). Exhausted third-party auditors fail over to `architect` (`claude.exhausted_failover`), and consecutive Architect prose audits exceeding `max_prose_audit_rounds` (`2`) overflow to `forensic` (`carbon.prose_audit_cap_redirect`) when healthy until a code-mutating Builder wave resets both `count` and `spec_count`.
- **`eutectic --audit-packet --base auto`:** Auto-resolves the nearest branch merge-base (`origin/main`/`main`), `HEAD~1` on a clean trunk, or `HEAD` on a dirty working tree, auto-detects repository virtualenv Python (`.venv`, `venv`, `$VIRTUAL_ENV`), and packages changed files, enclosing Python **AST symbol bodies** (`changed_symbol_bodies`), **Runnable Verification Command**, **Un-Anchored Spec-Fork & Sibling-Method Checklist** (failing closed on static-only `PASS` when runnable tests were skipped for missing environments, and enforcing the **Blocking P1 Architectural Mechanism Drift Gate**), **Diff Blast-Radius Metrics** (warning above `150` net source LOC), **anti-Goodhart static exploit warnings** (`exploit_warnings`: `sys.exit(0)`, trivial `def __eq__`, `@pytest.mark.skip`, weakened `atol`/`rtol`), bounded diff excerpts, locked spec excerpts, and deterministic verification output with zero Builder narrative rationale.
- **Anti-Deadlock, Anti-Polling & Re-Read Dedup:** Same-turn `swarm(add)+swarm_wait` (`swarm.wait_same_turn_add_denied`), unread or paginated-board `swarm_wait` (`swarm.wait_unread_board_denied` -- always page `read_board(since=<max_read_seq>)` all the way to `head` before sleeping), worker silent sleep with an unanswered assignment (`swarm.wait_unanswered_assignment_denied` -- reply via `post_message` or delegate via `swarm(action="add")` first), unmentioned worker `post_message` (`swarm.post_missing_mention_denied` -- include an unbackticked `@coordinator`, `@all`, or `@<peer>` mention so sleeping agents wake, override `[allow-unmentioned-post]`), zero-working-worker `swarm_wait` (`swarm.wait_without_active_worker_denied`, override `[allow-empty-wait]`), standing polling monitors (`swarm.polling_monitor_denied`), short/unconditional polling `schedule` timers (`executor.polling_schedule_denied` -- optional zero-cost reactive deadlock watchdogs with `DurationSeconds >= 300` and `TimerCondition="any"` or a specific sender ID, e.g. `DurationSeconds=600, TimerCondition="any"`, are allowed), and `> 2` consecutive `manage_task(Action="status")` polls on the same `TaskId` (`executor.task_status_poll_denied`) are enforced in favor of reactive `swarm_wait` and `NotificationTimeoutSeconds`. Unchanged re-reads `> 160` lines of `>= 8 KB` files (`read.unchanged_duplicate_denied`) and identical read-only shell command repeats (`shell.unchanged_duplicate_denied`) within `20` turns are denied (override `[allow-reread]`).

Once both Stage 3 verification and Stage 4 audit pass, `[grunt]` / `[grunt-low]` (or `builder_high` under full exclusivity) completes export/ledger synchronization and atomic commit.

## Optional `[ratchet]` (`[locked-tests]`) Inner-Loop Protocol

For iterative empirical optimization, numerical tuning, or benchmark refinement where an evaluation harness must stay immutable during candidate exploration:
1. **Strong-First Exploration -> Fast Local Refinement:** Start Wave 1 with `builder_xhigh` (`[builder-xhigh] [ratchet]`) to establish the right structural mechanism and basin of attraction, then transition subsequent clean-slate local refinement waves to `builder_high` (or `failover_grunt_high` / `gemini-4-hydrogen-high` when primary Grunt is exhausted).
2. **`PreToolUse` Test & Harness Write Locks (`worker.test_lock_denied`):** Tagging a worker with `[ratchet]` or `[locked-tests]` deterministically blocks edits to `tests/`, `test_*.py`, `*_test.py`, `conftest.py`, `prepare.py`, `autoresearch.sh`, `autoresearch.checks.sh`, and `benchmarks/` at `PreToolUse` (override `[allow-test-edit]` only when intentionally updating tests in a separate wave).
3. **Simplicity Criterion:** Keep a candidate edit only when its out-of-sample or benchmark improvement clearly exceeds measurement noise; reject LOC bloat, brittle special-casing, or extra hyperparameters that yield only noise-level metric ticks.
4. **Scheduled Clean-Slate Wave Flushes:** Flush iterative workers before hitting the `50`-turn horizon and launch a fresh worker carrying only the locked spec, best baseline metric, and a compact **Tail Falsification Ledger** (every dead hypothesis and reverted trial with its metric delta) so context stays sharp and dead branches are never retried.

## Batching, Log Redirection & Inline Edit Budget Discipline

| Target & Thread Size | Max Inline Edits / User Turn | Max Planner Batches / User Turn | Required Action When Exceeded |
|---|---|---|---|
| **Code - Lean (`< 1 MB`)** | `5` files | `2` batches | Dispatch `[builder]` (`[neon]`) builder |
| **Code - Heavy (`>= 1 MB`)** | `4` files | `1` parallel batch | Lock spec and dispatch `[builder]` (`[neon]`) builder immediately |
| **Docs / Governance (`.md`, `.mdx`, `.rst`, `.txt`)** | `10` files | `2` batches | Separate from code budget; dispatch `[grunt]` for bulk doc sweeps |

Always apply four execution habits inside every stage:
1. **Batch reads:** Group all upfront `read_file` / search calls into **1** parallel turn (avoid full-file re-reads `> 160` lines on unchanged `>= 8 KB` files; read narrow `<= 160`-line slices instead).
2. **Batch edits:** Group independent `edit_file` / `write_file` calls into **1-2** parallel turns.
3. **Chain verification:** Run `compileall && unittest/pytest && guards` in **1** shell command.
4. **Log Redirection Discipline:** Never flood worker or parent context with verbose test, build, or training stdout. Redirect noisy runs (`command > /tmp/verify.log 2>&1` or pass `-q --tb=short`) and inspect only the summary footer or trailing crash excerpt (`tail -n 60 /tmp/verify.log`).

## Parallelism, Selective Rebuild & Measured-Rate ETA Discipline

> *Optional reference discipline for quantitative and data-intensive repositories (not a hard requirement of the deterministic hook router itself):* conventions such as `<= 300` LOC thin-adapter probes, `1`-unit production canary timings, measured-rate ETA formulas, and Parquet/OOS subgroup audits are designed for compute-heavy modeling codebases and can be adopted selectively outside those domains.

1. **Disjoint-File Parallel Builds (`workspace="inherit"`):** When multiple `Builder` workers touch strictly disjoint file sets (`files_A ∩ files_B = ∅`), dispatch them in parallel so downstream module implementation and unit tests proceed simultaneously while upstream background jobs run; serialize only the final integration step.
2. **Full Authorized Core Saturation in Parameter Sweeps:** Multi-trial hyperparameter searches and multi-seed evaluations must saturate the project's authorized worker ceiling (`N_cores` isolated single-thread subprocesses) rather than running `batch_size=1` single-core loops.
3. **Selective Upstream Cache Invalidation:** Recompute only artifacts whose actual consumed inputs or schema versions changed; never force blanket cache invalidation across unaffected upstream stages.
4. **Measured-Rate Progress & ETA Formula:** Report every build/evaluation ETA strictly from `(measured_sec_per_unit * remaining_units / active_cores) + unedited_spec_files` verified against `git status` and live task logs, never static design-doc estimates.
5. **Tracked Async Execution & Multi-Core Test Fan-Out:** Never launch detached fire-and-forget background processes (`nohup ... &`, `setsid ... &`, `disown`) without `wait` before entering a board wait state, as untracked processes never emit completion wakeups; use harness-tracked async command calls or `(... & wait)` subshells, and fan independent read-only test suites across authorized worker cores rather than serial single-core loops.

## Quota Failover Regimes

Eutectic tracks dual-window quota state across `transcript_full.jsonl` (`swarm(action="models")` weekly snapshots, live `[quota]` low-quota warnings with `resets at <ISO>`, `<SYSTEM_MESSAGE>` third-party `429` alerts with `Resets in <duration>`, and `Swarm Worker (<name>)` HTTP 429 crashes resolved via `worker_roster.json`, polled before 5h RPC across `claude-*` and `gpt-*` pools) and Language Server `GetCascadeModelConfigData` (5h window) with `resetTime`-aware caching:

| Quota Regime | Condition | Grunt Routing | Builder Routing (3-Tier Policy) |
|---|---|---|---|
| **Normal** | Primary Grunt `> 2%`, Builder healthy (`q_rem >= 0.50 * u` or `u < 0.25`) | `grunt_high` / `grunt_low` | `builder_xhigh` (Tier A/B); `builder_high` (Tier C: `[scout]`, explicit `[builder-high]`/`[neon-high]`, small untagged tweaks) |
| **Pace-Deficit / Constrained** | Remaining window `u >= 0.25` and `q_rem < 0.50 * u` (or custom `sub_floor` active) | `grunt_high` / `grunt_low` | Tier B steps down to `builder_high` below `dyn_sub`; Tier A stays `builder_xhigh` down to `0.02` |
| **Primary / Third-Party Exhausted** | Primary Grunt or GPT `<= 2%` (before `reset_ts`) or `[primary-exhausted]` (`[claude-exhausted]`), Builder `> 2%` | `failover_grunt_high` / `failover_grunt_low` | `builder_xhigh` (Tier A/B subject to pace-deficit floor); `builder_high` (Tier C) |
| **Builder Exhausted** | Builder `< 2%` (`gemini_min_fallback_quota = 0.02`), Primary Grunt `> 2%` | `grunt_high` / `grunt_low` | Overflow to `grunt_high` |
| **Full Exclusivity (`[architect-builder-only]`)** | Flag, phrase, or config `"architect-builder-only"` active | Locked to `builder_high` (Tier C plumbing) | `builder_xhigh` (Tier A/B) / `builder_high` (Tier C `[scout]`/plumbing; zero Grunt/Failover overflow) |
| **Code-Scoped Exclusivity (`[architect-builder-code]`)** | Flag or config `"architect-builder-code"` active | Light `[grunt-low]` offloads to `grunt_low`; heavy builds locked | Core builds and reviews locked to `architect` / `builder_*` |

## Ready-to-Use Swarm Dispatch Templates (Antigravity Preset)

### Stage 2: Builder + Canary
```text
swarm(
  action="add",
  name="neon-builder",
  model="gemini-4-neon-xhigh",
  brief="@neon-builder [builder-xhigh]\nImplement the locked spec in <spec_path> across <files>. Batch reads and edits; redirect verbose logs (> /tmp/verify.log 2>&1) and run fast compileall, 1-unit canary, and targeted unit tests in one command; freeze outputs and report exact test counts and diff summary to @coordinator."
)
```

### Stage 3 & Stage 4 (Concurrent on Frozen Build): Verification Sweep || Gatekeeper Audit
```text
swarm(
  action="add",
  name="grunt-verify",
  model="claude-sonnet-5-5-high",
  workspace="inherit",
  brief="@grunt-verify [grunt]\nRun the single parallelized compileall, unittest/pytest (-q --tb=short), and repository guards on the frozen build without modifying tracked files; report exact pass/fail counts to @coordinator."
)

swarm(
  action="add",
  name="carbon-audit",
  model="gemini-4-carbon-high",
  workspace="inherit",
  brief="@carbon-audit [architect]\nConcurrently audit the frozen build via `eutectic --audit-packet --base auto --spec <spec_path>` plus evaluation/diagnostic slices. Verify zero silent fallbacks, zero step-function cliffs, zero anti-Goodhart static warnings, and strict boundary compliance. Do NOT call edit_file; post PASS or blocking defects to @coordinator."
)
```
*(Swap `[architect]` for `[cross-audit]` or `[triad-audit]` when requesting a third-family `forensic` gate audit with automatic `architect` fallback on third-party exhaustion.)*

### Stage 3b (Post-Audit Delivery): Docs/Ledger Sync & Atomic Commit
```text
swarm(
  action="add",
  name="grunt-deliver",
  model="claude-sonnet-5-5-low",
  brief="@grunt-deliver [grunt-low]\nUpdate STATUS.md / CHANGELOG.md with verified results, confirm git status is clean of temporary artifacts, stage only intended files, and create an atomic git commit."
)
```
