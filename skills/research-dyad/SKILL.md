---
name: research-dyad
description: >-
  Run Protocol A: the Research & Audit Dyad (Architect <-> 1M Empirical
  Partner, e.g., Carbon <-> Neon XHigh) on the swarm board to diagnose model
  misses, audit mathematical invariants, harvest primary-source literature, and
  falsify hypotheses across large codebases and datasets before locking a spec.
---

# Protocol A: Research & Audit Dyad (`Architect` <-> `1M Empirical Partner`)

> *This runbook is an optional, composable workflow layered on top of `eutectic`'s deterministic `PreToolUse`/`PostToolUse` hook control plane. Use it before locking a specification when causal/empirical falsification across large codebases is needed. Quantitative and compute-heavy conventions below (`<= 300` LOC thin-adapter probes, `1`-unit production canary timings, `(measured_sec_per_unit * remaining_units / active_cores) + unedited_spec_files` ETAs, and Parquet/OOS subgroup audits) are an **optional reference discipline for quantitative and data-intensive repositories**, not hard requirements of the deterministic hook router itself.*

## When to Invoke vs. Direct Build

Invoke this skill **before** writing production code whenever any of the following hold:
- You are diagnosing a forecast miss, calibration drift, subgroup residual anomaly, or silent selection/censoring bias.
- You are auditing numerical, statistical, or causal mechanisms spanning multiple modules where no locked specification exists yet.
- You need primary-source domain/statistical literature reconciled directly against whole-codebase call graphs and out-of-sample data slices.

Skip this skill and go straight to **`alloy-build`** (`Protocol B`) when an unambiguous, mathematically verified file-level specification is already locked.

## Why Cognitive Asymmetry Beats Homogeneous Ensembles

Spawning two copies of the same model produces heavily correlated blind spots and redundant token burn. Pairing the **Architect** (`architect` slot) with the **1M Empirical Partner** (`builder_xhigh` slot) exploits complementary strengths: under **multi-provider presets** (`antigravity`, `multi-provider`, e.g., `gemini-4-carbon-high` <-> `gemini-4-neon-xhigh` or `o3` <-> `gemini-2.5-pro`), cross-family pairing ensures **blind spots are less correlated**, while under the single-provider `claude-code` preset the dyad tiers `opus` framing/review against `sonnet` exploration and empirical checks. For triad red-team gates, tag an independent review worker with `[cross-audit]` or `[triad-audit]` to route to the third-family `forensic` slot when healthy (`cross_audit.forensic`) and automatically fall back to `architect` (`cross_audit.dyad_fallback`) on exhaustion or exclusivity; bidirectional `Builder != Auditor` rules also fail exhausted third-party auditors (`[forensic]`/`opus`, untagged `gpt-*` audits) over to `architect` and overflow `max_prose_audit_rounds` to `forensic` rather than self-grading on `builder_*` when healthy.

For untrusted external log, web-scrape, or raw HTML extraction during literature and evidence gathering, dispatch a quarantined **`[q-scout]`** (alias: `[scout-low]`), which routes to `failover_grunt_low` (`gemini-4-hydrogen-low` on Antigravity) under Layer-3 POLA read-only locks (`worker.readonly_pola_denied`: zero workspace edits and zero mutating shell commands) and a `20`-turn read horizon (`worker.context_horizon_exceeded`):

| Dimension | Architect (`[architect-dyad]` / `[carbon-dyad]`) | Empirical Partner (`[builder-dyad]` / `[builder-research]` / `[neon-dyad]` / `[neon-research]`) |
|---|---|---|
| **Primary Strength** | Causal identification, hierarchical Bayesian / non-stationary state-space derivations, censoring & survivorship traps, hostile red-teaming | `1M`-token simultaneous full-repository code X-ray, primary-source literature extraction, multi-million-row Parquet/OOS empirical ablations |
| **Failure Mode Caught by Partner** | Over-theorizing an unverified code assumption without reading every downstream consumer | Accepting an empirical correlation or quick patch that masks selection bias, leakage, or a hidden discontinuity |
| **Forbidden Work** | Multi-turn Python implementation loops or broad mechanical data-wrangling | Inventing post-hoc output caps, heuristic step gates, unverified causal claims, or `> 1`-candidate / full-benchmark monkeypatch harnesses inside read-only Protocol A |

## Protocol A Scope Cap & Real-Worktree Verification Rule

Read-only Protocol A is strictly capped to **fast diagnostic X-rays plus 1 locked specification**:
- **No Multi-Candidate or Full-Benchmark Monkeypatch Harnesses in Protocol A:** Do NOT construct `> 1`-candidate experimental matrices, in-memory monkeypatch shims, or full-benchmark clones inside read-only Protocol A. Synthetic in-memory monkeypatches drift from production call sites and hide multi-file integration bugs.
- **Verify Behavioral Edits on a Real `workspace="share"` Worktree Branch:** As soon as diagnostic X-rays isolate the root mechanism and 1 specification is locked, transition immediately to Protocol B (`alloy-build`) and verify multi-file behavioral edits directly against real production modules on a `workspace="share"` worktree branch.

## Authorization for Swarm Dispatch

This skill explicitly authorizes invoking `swarm(action="add", ...)` to spawn the paired dyad workers (`carbon-dyad` and `neon-dyad`) -- plus optional `[scout]` / `[q-scout]` reconnaissance helpers -- on the shared swarm message board.

- Pass `workspace="inherit"` for read-only research/audit dyads (no working-tree edits).
- Pass `workspace="share"` only if an empirical probe requires isolated scratch build artifacts.
- To prevent any Grunt/Failover leakage during a high-stakes research sprint, include `[architect-builder-only]` (legacy alias: `[carbon-neon]`) in the parent turn or worker header, or `[architect-builder-code]` (`[carbon-neon-code]`) when light mechanical `[grunt-low]` offload is still desired.

## Exact Swarm Board Ping-Pong Loop (Blinded Round-0 -> Cross-Exam -> Red-Team -> Lock Spec)

Do not run isolated monologues or allow one partner to anchor the other before empirical grounding. Route the dyad through a blinded Round-0 followed by structured board exchanges where partners `@mention` each other directly:

### Round 0: Blinded Independent Recon & Assumption Inversion
Launch **`[architect-dyad]`** and **`[builder-dyad]`** in parallel **without** feeding one partner's conclusions into the other's initial brief:
- **`[architect-dyad]` (Theoretical Frame & Prior):** Independently writes the mechanistic hypotheses, governing equations, censoring/leakage traps, explicit **falsifiable predictions**, and an **assumption-inversion checklist** (which structural assumptions would break the hypothesis if contradicted by code or data).
- **`[builder-dyad]` (Unanchored Empirical X-Ray):** Independently maps the live codebase call graph, upstream/downstream consumers, raw residual anomalies, and primary-source literature facts **before** reading the Architect's prior so empirical discovery is never confirmation-biased.
- **Untrusted External Extraction (`[q-scout]`):** When extracting facts from raw external HTML, third-party logs, or untrusted text dumps, isolate parsing inside `[q-scout]` (`failover_grunt_low` / `gemini-4-hydrogen-low`), which is hard-locked against workspace writes and mutating shell commands (`worker.readonly_pola_denied`).

### Step 1 & Step 2: Cross-Examination, Assumption Inversion & Empirical Ablation (`[architect-dyad]` <-> `[builder-dyad]`)
Once both Round-0 posts land on the board, partners cross-examine directly:
1. `@neon-dyad` reconciles its unanchored code X-ray against `@carbon-dyad`'s falsifiable predictions and assumption-inversion checklist, running targeted OOS/Parquet diagnostics and reporting:
   - Verified `file:line` traces of every upstream producer and downstream consumer (confirming liveness and zero silent fallbacks).
   - Quantitative diagnostic tables (subgroup splits, tail quantiles, ablation deltas, and uncertainty intervals; never anecdotal examples).
   - Direct `PASS` / `FAIL` status against each Architect prediction, explicitly flagging where empirical facts invert a theoretical assumption.
   - Thin-adapter probe discipline (`<= 300` LOC, optional reference discipline for quantitative/data-intensive repos): import production modules (`src/...`) directly and isolate only the candidate mechanism in a thin adapter rather than cloning `1,000+`-line standalone pipeline copies that must be re-ported from scratch in Protocol B.
2. **Effective Source Independence ($U_{\text{eff}} \ge 2$):** Never treat multiple scouts, citations, or secondary summaries derived from the same mirror, fork, or cached table as independent confirmation. Require at least **$U_{\text{eff}} \ge 2$ distinct canonical upstream origins or independent datasets** before marking a multi-scout or literature finding as independently replicated; flag single-origin echoes explicitly as $U_{\text{eff}} = 1$.

### Step 3: Hostile Red-Team & Subgroup/Tail Audit (`[architect-dyad]` / `[carbon-dyad]`)
The Architect actively tries to break the empirical findings:
1. Checks for time-boundary leakage, survivorship/truncation bias, duplicate joins, zero-variance/dead wires, or step-function cliffs.
2. Either requests **one targeted follow-up falsification test** from `@neon-dyad` (returning to Step 2) or certifies that the mechanism survives adversarial scrutiny.

### Step 4: Locked Specification & World-Model Handoff (`[architect-dyad]` -> `@coordinator`)
Once Step 3 passes with zero open falsification traps, the Architect writes the locked specification / synthesis handoff artifact containing:
- Exact governing equations and parameter/identifiability constraints.
- File-by-file change list and invariants (`no-step-gate`, `as-of` boundary, zero output patches).
- Mandatory acceptance tests and tail/subgroup audit gates for **Protocol B (`alloy-build`)**.
- **Mandatory `Unresolved Conflicts` section:** Every remaining disagreement between sources, datasets, code paths, or partners (even if scoped out of the current wave), with concrete evidence and owner/deferral criteria -- never silently smoothed over.
- **Mandatory `Null / Reverted Trials` section:** Every falsified hypothesis, null ablation, and reverted probe with its exact metric delta and failure mode so downstream Builder waves never re-test dead branches.
- **Pre-Build Specification-Audit Convergence (`max_spec_audit_rounds = 2`):** Scope any optional pre-build `[cross-audit]` specification review strictly to non-mechanical mathematical, causal, and boundary invariants (`<= 2` rounds maximum before Stage 2 `.py` implementation). Leave AST, call-site, and fixture alignment to deterministic Stage 2/3 verification (`compileall && preflight && pytest`) and audit once on the real `git diff` via `--audit-packet --base auto` in Stage 4. Eutectic enforces `max_spec_audit_rounds = 2` (`audit.spec_audit_loop_denied`, override `[allow-spec-audit]`), and doc-only spec revisions, `[scout]`, and read-only research/dyad workers (`is_doc_only_revision_dispatch`) never reset the counter until a real code-mutating Builder wave runs.
- **1-Unit Production Canary Timing (optional for quantitative/compute-heavy repos):** Time `1` real unit (`1` partition, `1` shard, or `1` trial) through the **actual production entry point** before stating any rebuild or sweep schedule (`(measured_sec_per_unit * remaining_units / active_cores) + unedited_spec_files`); never extrapolate production schedules from simplified prototype shortcuts.
- **Selective Cache-Invalidation Scope:** Name the exact upstream/downstream artifacts whose consumed inputs or schema versions changed and forbid blanket cache invalidation across unaffected stages.

## Structured Dispatch & Board Templates

### Spawning the Blinded Round-0 Dyad (`swarm(action="add", ...)`)

```text
swarm(
  action="add",
  name="carbon-dyad",
  model="gemini-4-carbon-high",
  workspace="inherit",
  brief="@carbon-dyad [architect-dyad]\nBlinded Round-0: Independently frame the causal/statistical hypotheses for <problem>, state falsifiable OOS predictions, and list assumption-inversion checks before reading @neon-dyad's X-ray. Do NOT call edit_file; reconcile with @neon-dyad in Step 2 and lock the final spec."
)

swarm(
  action="add",
  name="neon-dyad",
  model="gemini-4-neon-xhigh",
  workspace="inherit",
  brief="@neon-dyad [builder-dyad]\nBlinded Round-0: Independently X-ray <modules> and summarize raw empirical anomalies and primary-source references without waiting for @carbon-dyad's prior. Once both Round-0 posts land, cross-examine @carbon-dyad's predictions with quantitative tables and file:line traces."
)
```

> **Eutectic guarantee:** Even if a coordinator passes `builder_high` (`gemini-4-neon-high`) with `[builder-dyad]`, `[builder-research]`, `[builder-xhigh]`, `[neon-dyad]`, `[neon-research]`, or `[dyad]`, Eutectic's Alloy policy automatically upgrades it to `builder_xhigh` (`neon.dyad_or_kernel_upgrade`). Negated prohibitions such as `"do NOT call edit_file"` or `"Audit patch 2"` in the Architect's brief are scrubbed safely so the Architect is never falsely redirected.

### Board Ping-Pong Post Formats

**Round-0 / Step 1 (`carbon-dyad` -> `@neon-dyad`):**
```markdown
@neon-dyad [round-0-frame]
- Hypothesis H1: <mechanistic equation / bias mechanism>
- Falsifiable prediction P1: <exact quantitative sign/magnitude on held-out slice S>
- Assumption inversions to test: <conditions that would falsify H1>
- Empirical check requested: <exact ablation / subgroup table>
```

**Round-0 / Step 2 (`neon-dyad` -> `@carbon-dyad`):**
```markdown
@carbon-dyad [step-2-evidence]
- Unanchored code X-ray: <file:line findings, dead/live wire confirmation>
- Source independence: <U_eff count and distinct canonical upstream origins/datasets>
- Prediction P1 verdict: PASS | FAIL (<exact table with N, metric, CI>)
- Surprises / assumption inversions: <unexpected subgroup or tail behavior>
- Null / reverted probes: <dead hypotheses and exact metrics>
```

**Step 3/4 (`carbon-dyad` -> `@coordinator`):**
```markdown
@coordinator [done] [spec-locked]
- Mechanism verified: <1-sentence summary; U_eff >= 2 origins cited>
- Falsification checks passed: <list>
- Unresolved Conflicts: <open disagreements, evidence, and deferral criteria; or explicit None>
- Null / Reverted Trials: <falsified hypotheses and reverted probes with metric deltas>
- Locked spec path: <path/to/spec.md>
- Ready for Protocol B (`alloy-build`): dispatch Builder against locked spec.
```

## Strict Exclusivity Mode & Vendor-Neutral Tags

When a research/audit sprint must run **exclusively** on the Architect and Builder pools with zero Grunt or Failover leakage, set `"exclusivity": "architect-builder-only"` in `.agents/eutectic.json` (or legacy `.agents/model-router.json`) or include `[architect-builder-only]` (legacy alias: `[carbon-neon]`) in the turn or worker header (or state *"Carbon and Neon exclusively"*). To lock core implementation and reviews to Architect/Builder while still offloading light mechanical `[grunt-low]` tasks (lint/commits), use `"exclusivity": "architect-builder-code"` or `[architect-builder-code]` (`[carbon-neon-code]`). Once parent threads reach `250 KB`, offload large multi-file source-code reads and broad shell inspection to a disposable `[scout]` (`builder_high`, `20`-turn read horizon, Layer-3 POLA read-only) or `[q-scout]` (`failover_grunt_low`, quarantined external extraction) worker (`parent.scout_offload_required`). Bounded `<= 120`-line reads of summary, spec, log, diff, and config files (`.md`, `.log`, `.txt`, `.json`, `.yaml`, `.yml`, `.toml`, `.diff`, `.patch`) are exempt both when explicitly sliced (`EndLine`/`limit <= 120`) and when the file on disk is `<= 120` lines total, while full source-file reads stay offloaded to `[scout]`. Rely on reactive `swarm_wait` (only on a subsequent turn after `swarm(action="add")` confirms active working workers) rather than standing polling monitors (`swarm.polling_monitor_denied`).

All vendor-neutral worker tags (`[architect]`, `[architect-dyad]`, `[architect-build]`, `[cross-audit]`, `[triad-audit]`, `[builder]`, `[builder-xhigh]`, `[builder-high]`, `[builder-research]`, `[builder-dyad]`, `[scout]`, `[q-scout]`, `[scout-low]`, `[locked-tests]`, `[ratchet]`, `[forensic]`) and parent turn flags (`[architect-builder-only]`, `[architect-builder-code]`, `[primary-exhausted]`, `[allow-inline]`, `[allow-parent-reads]`, `[allow-long-worker]`, `[allow-monitor]`, `[allow-schedule]`, `[allow-red-audit]`, `[allow-spec-audit]`, `[allow-stepdown]`, `[allow-reread]`, `[allow-worker-edit]`, `[allow-test-edit]`, `[allow-fork]`, `[allow-rationale]`, and `[bypass-eutectic]`) work interchangeably with legacy aliases (`[carbon*]`, `[neon*]`, `[opus]`, `[carbon-neon]`, `[carbon-neon-code]`, `[claude-exhausted]`, `[allow-gemini]`, `[inline-gemini]`, `[bypass-router]`).
