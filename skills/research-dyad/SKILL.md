---
name: research-dyad
description: >-
  Protocol A dyad for Claude Code, Google Antigravity, and Gemini CLI with
  blinded SHA-256 commitments and one <30s probe to lock a spec.
---

# Protocol A: research and audit dyad

Pre-spec `eutectic` workflow for **Claude Code, Google Antigravity, Gemini CLI**. Skip to `alloy-build` (Protocol B) if a spec is locked. Authorizes `swarm(action="add", ...)` (`workspace="inherit"` read; `workspace="share"` edits).

## Pre-dyad gate

- `ProcedureLibrary`: run `try_execute` before LLM loops; log savings in `LifecycleLedger`.
- `ContextCompiler` / `StructuralObligationMemory`: run `compile_packet` (AST closure) and `project_focus` (delegation/conjugate checks).
- Scope: X-ray plus 1 spec. Forbid `> 1`-candidate or full-benchmark monkeypatch suites here; verify multi-file edits on `workspace="share"` in Protocol B.

## Zero-debate resolution

Replace prose debate with `DisagreementResolver` blinded commitments and 1 probe turn:

1. **Round-0:** Spawn `[architect-dyad]` (`[carbon-dyad]`) and `[builder-dyad]`/`[builder-research]` (`[neon-dyad]`/`[neon-research]`) in parallel, unanchored. Quarantine external parsing in `[q-scout]` (`[scout-low]`, `worker.readonly_pola_denied`, `20`-turn cap). Commit `seal(case, family, proposal, nonce)` (`claude` vs `gemini` SHA-256) before reveal.
2. **Reveal:** `reveal` checks both commitments and SHA-256 hashes, requiring distinct mechanisms and `>= 1` opposite-sign prediction on registered probes.
3. **1-turn probe:** `select_probe` picks the cheapest opposite-sign probe (`< 30s`); `settle` runs contrast (`difference`, `balance`, `concentration`, `paired_median`), settles in `1` turn, and locks `spec_sha256` in `CurriculumStore`. Log costs in `LifecycleLedger`.

## Handoff, guards, and flags

- **Handoff:** Cite `U_eff >= 2` origins, selective cache invalidation, `Unresolved Conflicts`, and `Null / Reverted Trials`.
- **Guards:** Cap `[cross-audit]`/`[triad-audit]`/`[forensic]` spec checks at `2` rounds (`audit.spec_audit_loop_denied`). Offload `>= 250 KB` reads to `[scout]`/`[q-scout]` (`parent.scout_offload_required`); use `swarm_wait`.
- **Flags:** `[architect-builder-only]` (`[carbon-neon]`), `[architect-builder-code]` (`[carbon-neon-code]`), `[allow-spec-audit]`, `[bypass-eutectic]`.
