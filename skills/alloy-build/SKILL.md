---
name: alloy-build
description: >-
  Run Protocol B: the 4-Stage Build & Verification Loop (Spec -> Build ->
  Verify || Audit -> Deliver) under Model Router with quota-aware failover,
  batching discipline, and zero coding-loop burn.
---

# Protocol B: 4-Stage Build & Verification Loop (`Spec -> Build -> Verify || Audit -> Deliver`)

> *This runbook is an optional, composable workflow layered on top of `model-router`'s deterministic `PreToolUse`/`PostToolUse` hook control plane. Under multi-provider presets (`antigravity`, `multi-provider`), build and review span different model families so no model grades its own work and **blind spots are less correlated**; under the single-provider `claude-code` preset, roles tier cleanly across `opus`, `sonnet`, and `haiku` within Anthropic's family (both `architect` and `forensic` map to `opus` unless paired with an external reviewer).*

## Overview

Once an unambiguous mathematical and file-level specification is locked (via Plan Mode or **`research-dyad`**), execute production delivery through four strictly separated stages governed by **Model Router** (`model_router.alloy`):

```text
[1. Architect Spec] -> [2. Builder Implementation + Canary] -> [3. Fast Verifier Sweep || 4. Gatekeeper Audit] -> [3b. Grunt Export & Commit]
```

This skill explicitly authorizes invoking `swarm(action="add", ...)` for each stage worker below (or `Task` / `Agent` subagent calls under Claude Code with the `claude-code` preset).

> **Vendor-neutral tags & turn flags:** Every worker header accepts vendor-neutral role tags (`[architect]`, `[architect-dyad]`, `[architect-build]`, `[cross-audit]`, `[triad-audit]`, `[builder]`, `[builder-xhigh]`, `[builder-high]`, `[builder-research]`, `[builder-dyad]`, `[grunt]`, `[grunt-low]`, `[forensic]`) alongside legacy aliases (`[carbon*]`, `[neon*]`, `[opus]`). Parent turns accept `[architect-builder-only]` (`[carbon-neon]`), `[primary-exhausted]` (`[claude-exhausted]`), `[allow-inline]` (`[allow-gemini]`, `[inline-gemini]`) to bypass inline edit caps only while keeping worker routing enforced, and `[bypass-router]` for full turn-level bypass.

## The Four Stages

### Stage 1: Architect Spec (`architect` slot, default `gemini-4-carbon-high`)
Lock every design decision **before** editing code (`[architect]` / `[architect-build]`; legacy: `[carbon]` / `[carbon-build]`):
- Governing mathematical equations, invariants, and edge-case semantics (zero heuristic step-function cliffs, zero silent fallbacks, zero post-hoc output patches).
- Exact file list, public signatures, schema contracts, and acceptance tests.
- **Pre-Build Specification-Audit Convergence (`max_spec_audit_rounds = 2`):** Scope optional pre-build `[cross-audit]` spec reviews strictly to non-mechanical mathematical, causal, and boundary invariants (`<= 2` rounds max before Stage 2 `.py` implementation). Mechanical AST, call-site, and fixture alignment is verified deterministically in Stage 2/3 (`compileall && preflight && pytest`) and audited once on the real `git diff` via `--audit-packet` in Stage 4. Additional pre-build spec-only audits without an intervening code-mutating Builder wave are denied (`audit.spec_audit_loop_denied`, override `[allow-spec-audit]`); doc-only spec revisions, `[scout]`, and read-only research/dyad dispatches (`is_doc_only_revision_dispatch`) do not reset audit counters.
- On heavy threads (`>= 1 MB` transcript), the Architect may only perform a surgical inline edit if the entire fix fits in **1 parallel batch of `<= 4` files** (unless `[allow-inline]` / `[bypass-router]` / `[allow-gemini]` is set on the turn); anything larger goes directly to Stage 2.

### Stage 2: Primary Code Build (`builder_xhigh` / `builder_high` 3-tier policy, default `gemini-4-neon-xhigh` / `gemini-4-neon-high`)
Dispatch core module, numerical kernel, simulation, and pipeline implementation across the 3-tier Builder policy (default `0.02` floors in `v0.2.3`, dynamically modulated by remaining-horizon `resetTime` hazard floors via `effective_builder_xhigh_floors` when custom conservative floors are set):
- **Tier A (`builder_xhigh`):** `[builder-xhigh]` / `[builder-research]` / `[builder-dyad]` / `[neon-kernel]` / `[neon-research]` / `[neon-dyad]` / `neon_xhigh_keywords` (heavy numerical kernels, full-repo X-ray, dyad sweeps).
- **Tier B (`builder_xhigh`):** `[builder]` / `[neon]` and untagged substantive code builds (`core_code_build_keywords`, `carbon_code_loop_markers`).
- **Tier C (`builder_high` always):** `[scout]` (`scout.tag_high` for disposable `1M`-context structural digests), explicit `[builder-high]` / `[neon-high]`, small untagged tweaks without substantive build keywords, and exclusivity plumbing.
- **50-Turn Horizon Cap & Closed-Loop Escalation:** Spawned workers across all tiers are capped at `max_worker_turns` (`50`) turns before editing (`worker.context_horizon_exceeded`) so they post a compact `<= 4 KB` checkpoint to `@coordinator` for a fresh clean-slate wave (unless `[allow-long-worker]`). Lower-tier workers (`builder_high`, `grunt_*`) hitting `max_worker_test_failures` (`1`) consecutive failed verification/build outputs without convergence are halted before blind edit retries (`trajectory.escalate_to_xhigh`) so `@coordinator` can escalate the existing worker in-place via `swarm(action="model")` (`swarm.model_escalation`, or step down via `swarm.model_stepdown`), while blocking in-place Builder/Grunt -> Auditor switches (`audit.model_switch_self_grade_denied`).
- Never run multi-turn Python edit-test-fix loops on the Architect (Model Router intercepts Architect coding loops via `carbon.coding_loop_redirect` and rewrites them to the Builder tier).
- Never drain Grunt quota on core numerical/modeling builds (Model Router redirects non-grunt Claude builds via `sonnet.code_redirect` unless `[sonnet]` is explicitly requested).
- Run fast syntax/compile checks, 1-unit canaries, and targeted unit tests during build; leave full slow multi-suite regression sweeps to Stage 3 so heavy suites execute once rather than twice.

### Stage 3: Parallelized Verification Sweep & Grunt Plumbing (`grunt_high`/`grunt_low` <-> `failover_grunt_*`)
Once Stage 2 freezes code and outputs, run Stage 3's parallelized verification sweep (`[grunt]`) **concurrently** with Stage 4's read-only Gatekeeper audit (`[architect]` / `[carbon]`), then finish mechanical repository plumbing once both pass:
- `[grunt]` (`grunt_high`, auto-failing over to `failover_grunt_high` when primary quota `<= 2%` or `[primary-exhausted]` / `[claude-exhausted]` is set): executes the single parallelized full `compileall && unittest/pytest && guards` verification sweep concurrently with Stage 4's audit, then runs docs/ledger/status synchronization and HTML/CSV export scripts once both Stage 3 verification and Stage 4 audit pass.
- `[grunt-low]` (`grunt_low`, auto-failing over to `failover_grunt_low`): linting, formatting, log tailing, swarm monitoring/narration, and atomic `git commit`s once both Stage 3 verification and Stage 4 audit pass.
- Under `[architect-builder-only]` (`[carbon-neon]`) exclusivity, Stage 3 verification and plumbing route to `builder_high` (Tier C) rather than Grunt/Failover, keeping `builder_xhigh` reserved for Tier A/B builds.

### Stage 4: Gatekeeper Audit (`architect` or `[cross-audit]`/`[triad-audit]` -> `forensic`)
Dispatched **concurrently** with Stage 3's parallelized verification sweep once Stage 2 freezes outputs, **Architect** (`[architect]` / `[carbon]`) or a third-family **Cross-Audit Reviewer** (`[cross-audit]` / `[triad-audit]`, routing to `forensic` via `cross_audit.forensic` when healthy and falling back to `architect` via `cross_audit.dyad_fallback` on exhaustion or `exclusivity.carbon` under exclusivity) performs a read-only audit of:
1. Full `git diff` against the Stage 1 locked specification.
2. Evaluation scorecard and quantitative test outputs.
3. Tail, boundary, and subgroup diagnostic slices (including Parquet/OOS subgroup audits in quantitative repos) to confirm zero subtle shortcuts, silent defaults, or leakage slipped into the implementation.

**Bidirectional `Builder != Auditor` & Clean-Room Isolation:** Never grade a Builder's patch with the same Builder tier while an independent frontier auditor is available, never inject the Builder's narrative summary into an audit dispatch, and never dispatch Stage 4 on a red build. Stage 4 audit/review dispatches block `fork`/`resume` (`audit.clean_room_fork_denied`, unless `[allow-fork]`), embedded Builder rationale/summary blocks (`audit.clean_room_rationale_denied`, unless `[allow-rationale]`), and failing/red-build signals (`audit.unverified_red_build_denied`, unless `[allow-red-audit]`). Pre-build specification-only audits are bounded at `max_spec_audit_rounds` (default `2`, `audit.spec_audit_loop_denied`, override `[allow-spec-audit]`) and are distinct from Stage 4 post-build `git diff` / `--audit-packet` audits. Use `model-router --audit-packet` to generate compact clean-room packets (changed files, AST symbols, diff excerpt, spec excerpt, and verification output). `swarm(action="model")` blocks in-place Builder/Grunt -> Auditor switches (`audit.model_switch_self_grade_denied`), exhausted third-party auditors (`[forensic]`/`opus` and untagged `gpt-*` audit briefs) fail over to `architect` (`claude.exhausted_failover`) rather than `builder_*`, and consecutive Architect prose audits exceeding `max_prose_audit_rounds` (default `2`) overflow to `forensic` (`carbon.prose_audit_cap_redirect`) in healthy multi-provider sessions until an intervening code-mutating Builder wave resets the counters (doc-only revisions, `[scout]`, and read-only research/dyad workers classified by `is_doc_only_revision_dispatch` never reset `count` or `spec_count`). Standing polling monitors (`swarm.polling_monitor_denied`) and one-shot polling `schedule` timers (`executor.polling_schedule_denied`) are denied by default in favor of reactive `swarm_wait` and `NotificationTimeoutSeconds`.

Once both Stage 3 verification and Stage 4 audit pass, `[grunt]` / `[grunt-low]` (or `builder_high` under `[architect-builder-only]` / `[carbon-neon]` exclusivity) completes export/ledger synchronization and atomic commit.

## Batching & Inline Edit Budget Discipline

| Target & Thread Size | Max Inline Edits / User Turn | Max Planner Batches / User Turn | Required Action When Exceeded |
|---|---|---|---|
| **Code - Lean (`< 1 MB`)** | `5` files | `2` batches | Dispatch `[builder]` (`[neon]`) builder |
| **Code - Heavy (`>= 1 MB`)** | `4` files | `1` parallel batch | Lock spec and dispatch `[builder]` (`[neon]`) builder immediately |
| **Docs / Governance (`.md`, `.mdx`, `.rst`, `.txt`)** | `10` files | `2` batches | Separate from code budget; dispatch `[grunt]` for bulk doc sweeps |

Always apply three batching habits inside every stage:
1. Batch all upfront `read_file` / search calls into **1** parallel turn.
2. Batch independent `edit_file` / `write_file` calls into **1–2** parallel turns.
3. Chain `compileall && unittest/pytest && guards` into **1** shell command.

## Parallelism, Selective Rebuild & Measured-Rate ETA Discipline

> *Optional reference discipline for quantitative and data-intensive repositories (not a hard requirement of the deterministic hook router itself):* conventions such as `<= 300` LOC thin-adapter probes, `1`-unit production canary timings, measured-rate ETA formulas, and Parquet/OOS subgroup audits are designed for compute-heavy modeling codebases and can be adopted selectively outside those domains.

1. **Disjoint-File Parallel Builds (`workspace="inherit"`):** When multiple `Builder` workers touch strictly disjoint file sets (`files_A ∩ files_B = ∅`), dispatch them in parallel so downstream module implementation and unit tests proceed simultaneously while upstream background jobs run; serialize only the final integration step.
2. **Full Authorized Core Saturation in Parameter Sweeps:** Multi-trial hyperparameter searches and multi-seed evaluations must saturate the project's authorized worker ceiling (`N_cores` isolated single-thread subprocesses) rather than running `batch_size=1` single-core loops.
3. **Selective Upstream Cache Invalidation:** Recompute only artifacts whose actual consumed inputs or schema versions changed; never force blanket cache invalidation across unaffected upstream stages.
4. **Measured-Rate Progress & ETA Formula:** Report every build/evaluation ETA strictly from `(measured_sec_per_unit * remaining_units / active_cores) + unedited_spec_files` verified against `git status` and live task logs, never static design-doc estimates.
5. **Tracked Async Execution & Multi-Core Test Fan-Out:** Never launch detached fire-and-forget background processes (`nohup ... &`, `setsid ... &`, `disown`) without `wait` before entering a board wait state, as untracked processes never emit completion wakeups; use harness-tracked async command calls or `(... & wait)` subshells, and fan independent read-only test suites across authorized worker cores rather than serial single-core loops.

## Quota Failover Regimes

Model Router tracks dual-window quota state across `transcript_full.jsonl` (`swarm(action="models")` weekly snapshots and `<SYSTEM_MESSAGE>` third-party `429` alerts with `Resets in <duration>`, polled before 5h RPC across `claude-*` and `gpt-*` pools) and Language Server `GetCascadeModelConfigData` (5h window) with `resetTime`-aware caching:

| Quota Regime | Condition | Grunt Routing | Builder Routing (3-Tier Policy) |
|---|---|---|---|
| **Normal** | Primary Grunt `> 2%`, Builder `>= 2%` (default `0.02` floors) | `grunt_high` / `grunt_low` | `builder_xhigh` (Tier A/B); `builder_high` (Tier C: `[scout]`, explicit `[builder-high]`/`[neon-high]`, small untagged tweaks) |
| **Primary / Third-Party Exhausted** | Primary Grunt or GPT `<= 2%` (before `reset_ts`) or `[primary-exhausted]` (`[claude-exhausted]`), Builder `> 2%` | `failover_grunt_high` / `failover_grunt_low` | `builder_xhigh` (Tier A/B down to `2%` default); `builder_high` (Tier C or custom-floor step-down) |
| **Builder Constrained (Custom Floors)** | Optional custom floors configured (e.g. `0.05`/`0.15`/`0.35`) with `f_min <= Builder < sub_floor` | `grunt_high` / `grunt_low` | `builder_high` (Tier B/C step-down below custom `sub_floor`; Tier A stays `builder_xhigh` down to custom `spec_floor`) |
| **Builder Exhausted** | Builder `< 2%` (default `gemini_min_fallback_quota = 0.02`), Primary Grunt `> 2%` | `grunt_high` / `grunt_low` | Overflow to `grunt_high` |
| **Exclusivity (`[architect-builder-only]` / `[carbon-neon]` / config `"exclusivity"`)** | Flag, phrase, or config active | Locked to `builder_high` (Tier C plumbing) | `builder_xhigh` (Tier A/B down to `2%` default) / `builder_high` (Tier C `[scout]`/plumbing or custom-floor step-down; zero Grunt/Failover overflow) |

## Ready-to-Use Swarm Dispatch Templates (Antigravity Preset)

### Stage 2: Builder + Canary
```text
swarm(
  action="add",
  name="neon-builder",
  model="gemini-4-neon-xhigh",
  brief="@neon-builder [builder-xhigh]\nImplement the locked spec in <spec_path> across <files>. Batch reads and edits; run fast compileall, 1-unit canary, and targeted unit tests in one command; freeze outputs and report exact test counts and diff summary to @coordinator."
)
```

### Stage 3 & Stage 4 (Concurrent on Frozen Build): Verification Sweep || Gatekeeper Audit
```text
swarm(
  action="add",
  name="grunt-verify",
  model="claude-sonnet-5-5-high",
  workspace="inherit",
  brief="@grunt-verify [grunt]\nRun the single parallelized compileall, unittest/pytest suite, and repository guards on the frozen build without modifying tracked files; report exact pass/fail counts to @coordinator."
)

swarm(
  action="add",
  name="carbon-audit",
  model="gemini-4-carbon-high",
  workspace="inherit",
  brief="@carbon-audit [architect]\nConcurrently audit the frozen git diff and evaluation/diagnostic slices against <spec_path>. Verify zero silent fallbacks, zero step-function cliffs, and strict boundary compliance. Do NOT call edit_file; post PASS or blocking defects to @coordinator."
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
