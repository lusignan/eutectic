---
name: alloy-build
description: >-
  Protocol B build loop for Claude Code, Google Antigravity, and Gemini CLI
  with AST compilation, obligations, POLA locks, and cost ledger.
---

# Protocol B: 4-stage build loop

Delivery workflow on `eutectic` for **Claude Code, Google Antigravity, Gemini CLI** (`antigravity`, `cost-optimal`, `claude-code`, `multi-provider`). Wire hooks via `eutectic install-workspace-hooks --root <repo>` (`eutectic --doctor`). Authorizes `swarm(action="add", ...)` (`Task`/`Agent` on Claude Code).

## Contingency gate and fast paths

- Keep `<= 4` coupled files solo; fan out for disjoint files, `Verify || Audit`, `>= 1 MB` parents, or `>= 250 KB` `[scout]`/`[q-scout]` read offload.
- Run `ProcedureLibrary.try_execute` before build loops; run `ContextCompiler.compile_packet`; settle disputes in `1` turn via `DisagreementResolver` (`spec_sha256` in `CurriculumStore`).

## Four stages

1. **Stage 1 spec (`[architect]`/`[architect-build]`):** Lock invariants and `spec_sha256`. Cap `[cross-audit]` spec checks at `2` rounds (`audit.spec_audit_loop_denied`). On `>= 1 MB` parents, cap inline edits to 1 batch (`<= 4` files).
2. **Stage 2 build (`[builder-xhigh]`/`[builder]`/`[builder-high]`/`[builder-dyad]`/`[builder-research]`):** Inject `StructuralObligationMemory.project_focus`. Apply 3-tier builder routing (pace-deficit floors, `<= 2%` failover). Batch reads (1 turn) and edits (1-2 turns); redirect logs (`> /tmp/verify.log 2>&1` or `-q --tb=short`). Lock tests via `[ratchet]`/`[locked-tests]` (`worker.test_lock_denied`).
3. **Stage 3 verify/deliver (`[grunt]`/`[grunt-low]`):** Run `compileall && pytest && guards` alongside Stage 4; then sync docs, log units in `LifecycleLedger`, and commit.
4. **Stage 4 audit (`[architect]`/`[cross-audit]`/`[triad-audit]`/`[forensic]`):** Clean-room `Family(Builder) != Family(Auditor)` and Layer-3 POLA (`worker.readonly_pola_denied`), blocking fork, rationale, red builds, and self-grading. Run `eutectic --audit-packet --base auto` (venv Python, `detect_structural_obligations`, `exploit_warnings`, fail-closed static gate, `> 150` LOC warn). **P1 gate:** surgery (`> 80` net LOC) or contract drift bypassing an existing mechanism MUST return `FAIL (P1: Architectural Mechanism Drift)` naming it.

## Guards, horizons, and flags

- **Caps:** Horizons (`worker.context_horizon_exceeded`): `20` `[scout]`/`[q-scout]`/`[scout-low]`, `24` auditors/`[forensic]`, `25` `[grunt*]`, `50` builders/dyad; diff/churn breakers; `swarm.cache_hysteresis_veto`; `trajectory.escalate_to_xhigh`; full `read_board` before `swarm_wait`; `@mention` wakeups; read dedup.
- **Zero-approval-friction rule:** Coordinators and workers must **never** ask the human user to type internal turn flags (`[allow-parent-reads]`, `[allow-inline]`, `[allow-large-diff]`, `[allow-long-worker]`, `[primary-exhausted]`, `[opus-exhausted]`). Heavy parents offload reads automatically via `swarm(action="add")` `[scout]`; coordinators pass `[allow-large-diff]`/`[allow-long-worker]` directly in worker briefs when needed; per-pool `429` cooldowns cascade automatically; plain-English human directives (`use neon`, `use hydrogen`, `use gemini`, `use carbon`, `skip opus`/`claude`, `instead of opus`/`claude`) allow same-family clean-room `[cross-audit]`/`[triad-audit]` routing directly.
- **Flags:** Legacy `[carbon*]`, `[neon*]`, `[opus]`; `[architect-builder-only]` (`[carbon-neon]`), `[architect-builder-code]` (`[carbon-neon-code]`), `[primary-exhausted]`, `[allow-inline]`, `[allow-stepdown]`, `[allow-reread]`, `[allow-worker-edit]`, `[allow-test-edit]`, `[allow-spec-audit]`, `[allow-red-audit]`, `[allow-fork]`, `[allow-rationale]`, `[allow-long-worker]`, `[allow-large-diff]`, `[allow-empty-wait]`, `[allow-unmentioned-post]`, `[allow-monitor]`, `[allow-schedule]`, `[allow-parent-reads]`, `[bypass-eutectic]`.
