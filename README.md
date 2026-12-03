<p align="left">
  <a href="#readme"><img alt="model-router" src="assets/logo-header.svg" height="60"></a>
</p>

**Zero-dependency, deterministic `PreToolUse`/`PostToolUse` subagent router, dual-window quota state machine, and parent-context edit-budget guard for Claude Code and Google Antigravity (0 LLM tokens on the routing hot path).**

<p align="left">
  <a href="https://github.com/lusignan/model-router/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/lusignan/model-router/ci.yml?branch=main&style=flat-square&label=ci&labelColor=1E292D&color=9FBBCD" alt="CI"></a>
  <a href="#30-second-quickstart"><img src="https://img.shields.io/badge/harnesses-Claude%20Code%20%7C%20Antigravity-9FBBCD?style=flat-square&labelColor=1E292D" alt="Harnesses: Claude Code | Antigravity"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.9%2B-9FBBCD?style=flat-square&labelColor=1E292D" alt="Python 3.9+"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/dependencies-0%20(stdlib%20only)-9FBBCD?style=flat-square&labelColor=1E292D" alt="Zero Dependencies"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-9FBBCD?style=flat-square&labelColor=1E292D" alt="MIT License"></a>
</p>

Built and battle-tested in production as a native **Google Antigravity** plugin (`swarm` routing + 5h RPC/weekly transcript quota reconciliation), with a built-in `PreToolUse`/`PostToolUse` hook adapter for **Claude Code** (`Task`/`Agent` `updatedInput` routing, parent edit-budget guard, HTTP 429 capture) and a pure-Python API (`model_router.decide`) for custom harnesses.

---

## How It Works (Deterministic, `0` LLM Tokens)

Every hook call reads one JSON event from `stdin` and emits one deterministic JSON decision on `stdout` using pure Python stdlib: zero network round-trips and zero LLM calls on the routing path.

### 1. Deterministic Subagent Model Routing

When a root orchestrator spawns an `opus` subagent just to stage files and create a git commit, `model-router` intercepts the `PreToolUse` `Task` event and rewrites `model` to the fast tier while preserving every original `tool_input` field:

**`stdin` (Claude Code `PreToolUse`):**
```json
{
  "hook_event_name": "PreToolUse",
  "tool_name": "Task",
  "tool_input": {
    "description": "commit-crew",
    "prompt": "Stage tracked changes and create an atomic git commit.",
    "model": "opus",
    "subagent_type": "general-purpose"
  }
}
```

**`stdout` (`claude-code` preset):**
```json
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "allow",
    "permissionDecisionReason": "Model Router [grunt.heuristic]: Untagged plumbing/mechanical worker routed to haiku (primary grunt tier).",
    "updatedInput": {
      "description": "commit-crew",
      "prompt": "Stage tracked changes and create an atomic git commit.",
      "model": "haiku",
      "subagent_type": "general-purpose"
    }
  }
}
```

> **Google Antigravity equivalent:** For a matching `swarm(action="add", ...)` hook payload under the default `antigravity` preset, `stdout` emits `{"decision": "allow", "overwrite": {"model": "claude-sonnet-5-5-low"}}`.

### 2. Blocking Oversized Inline Parent Edits

Once a heavy (`>= 1 MB`) Architect parent transcript exhausts its single surgical batch (`<= 4` files), the next inline `Edit` is denied so multi-file implementation moves to an isolated `Builder` subagent instead of polluting parent context:

**`stdin` (Claude Code `PreToolUse` after 4 edits in the active turn):**
```json
{
  "hook_event_name": "PreToolUse",
  "session_id": "sess-9a3f",
  "model": "opus",
  "transcript_path": "/path/to/transcript.jsonl",
  "tool_name": "Edit",
  "tool_input": {"file_path": "src/solver_kernel.py"}
}
```

**`stdout` (`claude-code` preset):**
```json
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "Model Router (Alloy policy): inline Architect edit limit (heavy >=1 MB thread (1100 KB; 1 parallel surgical batch / 4 files max)) reached. Architect owns specs, briefs, research, and adversarial review, never multi-turn edit-test loops. Write the exact spec, dispatch code building to Builder (\"sonnet\"), and route light mechanical or commit work to Grunt (\"[grunt-low]\", \"haiku\")."
  }
}
```

---

## 30-Second Quickstart

### 1. Install (`pip` or `uv`, zero runtime dependencies)

```bash
git clone https://github.com/lusignan/model-router.git && cd model-router
pip install -e .   # or: uv tool install .
```

### 2. Verify in One Line from Your Shell (No Harness Required)

Pipe raw Claude Code hook JSON directly into `stdin` (Claude Code payloads auto-select the `claude-code` preset and rewrite `opus` -> `haiku` with zero extra config):

```bash
printf '{"hook_event_name":"PreToolUse","tool_name":"Task","tool_input":{"description":"commit-crew","prompt":"Stage tracked changes and git commit.","model":"opus"}}\n' \
  | PYTHONPATH=src python3 -m model_router
```

Or inspect a routing decision and exact Claude Code hook output with `--explain --pretty` (`--harness claude-code` also defaults to the `claude-code` preset automatically when `--preset` is omitted; replace `model-router` with `PYTHONPATH=src python3 -m model_router` if running without `pip install -e .`):

```bash
model-router --explain --pretty \
  --harness claude-code \
  --name "commit-crew" \
  --model "opus" \
  --brief "Stage tracked changes and git commit."
```

Or run a strictly read-only historical replay across past Antigravity or Claude Code JSONL transcripts to audit routing rules, role-slot offload, and prevented hazards (zero writes or reads against live router state files):

```bash
model-router --replay ~/.claude/projects --max-files 100
model-router --replay ~/.gemini/antigravity/brain --preset antigravity --json
```

Or generate a clean-room Stage 4 audit packet (changed files, AST-extracted Python symbols, bounded unified diff, locked spec excerpt, and optional verification output with zero Builder narrative rationale):

```bash
model-router --audit-packet --base HEAD --spec docs/spec.md \
  --verify-cmd "python3 -m unittest discover -s tests -q"
```

### 3. Register in Claude Code (`.claude/settings.json` + Optional `.agents/model-router.json`)

Register the hook command in `.claude/settings.json` (complete template in [`examples/claude-code-settings.example.json`](examples/claude-code-settings.example.json); `.*swarm.*` covers optional MCP swarm servers while `swarm_wait` is ignored):

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Task|Agent|Edit|MultiEdit|Write|NotebookEdit|Read|Grep|Glob|.*swarm.*",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/model-router/hooks/model_stack_router.py",
            "timeout": 10
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "Task|Agent|.*swarm.*",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/model-router/hooks/model_stack_router.py",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

Claude Code payloads auto-select `"preset": "claude-code"` by default. Add an **optional** `.agents/model-router.json` at your repository root only when you want to switch presets (for example, to `"multi-provider"`), override role-slot models, or add repository-specific keywords:

```json
{
  "preset": "multi-provider",
  "core_code_build_keywords": ["finite-element", "autodiff"]
}
```

### 4. Install in Google Antigravity (`~/.gemini/config/plugins/model-router`)

```bash
git clone https://github.com/lusignan/model-router.git \
  ~/.gemini/config/plugins/model-router
```

Antigravity discovers `plugin.json`, root `hooks.json`, `rules/AGENTS.md`, and `skills/` with zero external dependencies. Note: `PreToolUse`/`PostToolUse` hook execution requires an Antigravity surface and version with plugin lifecycle hooks enabled.

---

## Why a "Model Alloy"?

HTTP proxy routers (`LiteLLM`, `RouteLLM`) dispatch individual API prompts for cost or latency; `model-router` runs inside the agent harness at `PreToolUse`/`PostToolUse` boundaries to govern subagent lifecycle roles, rolling and weekly quota windows, and parent edit budgets at `0` LLM tokens. Like metallurgy alloying distinct base metals so complementary strengths offset individual failure modes, [`src/model_router/alloy.py`](src/model_router/alloy.py) binds distinct model profiles to asymmetric lifecycle roles:

- **Uncorrelated cross-family review (`Builder != Auditor`):** Multi-provider presets (`antigravity`, `multi-provider`) separate architecture/audit, core implementation, and fast verification across distinct model families so no model grades its own work; the single-provider `claude-code` preset tiers `opus`, `sonnet`, and `haiku`.
- **Abstract role slots & remaining-horizon quota floors:** Rules target vendor-neutral slots (`architect`, `builder_xhigh`, `builder_high`, `grunt_*`, `forensic`) modulated by dual-window `resetTime` floors and configurable presets.
- **Compact parent contexts:** Capping inline parent edits and reads routes multi-file code loops and `1M`-context scouting into isolated workers.

| Role Slot (`models.*`) | Systems Role | `claude-code` *(Claude Code default)* | `antigravity` *(Antigravity default)* | `multi-provider` |
|---|---|---|---|---|
| `architect` (`carbon`) | **Architect & Gatekeeper**: specs, causal/math derivations, dyad lead, final diff audit | `opus` | `gemini-4-carbon-high` | `o3` |
| `builder_xhigh` (`neon_xhigh`) | **Builder / 1M Empirical Partner** *(Tier A/B)*: core implementation, numerical kernels, full-repo X-ray & ablations (default `0.02` floors; customizable hazard floors via `.agents/model-router.json`) | `sonnet` | `gemini-4-neon-xhigh` | `gemini-2.5-pro` |
| `builder_high` (`neon_high`) | **Builder / 1M Empirical Partner** *(Tier C / `[scout]`)*: disposable `[scout]` structural digests (`scout.tag_high`), binary-oracle exclusivity plumbing, explicit `[builder-high]`/`[neon-high]`, and small untagged tweaks | `sonnet` | `gemini-4-neon-high` | `gemini-2.5-pro` |
| `grunt_high` (`sonnet_high`) | **Fast Verifier / Grunt**: docs/ledger sync, HTML/CSV exports, `compileall`/test/guard sweeps | `sonnet` | `claude-sonnet-5-5-high` | `claude-sonnet-4-5` |
| `grunt_low` (`sonnet_low`) | **Fast Verifier / Grunt** *(light tier)*: linting, formatting, monitoring, atomic commits | `haiku` | `claude-sonnet-5-5-low` | `claude-haiku-4-5` |
| `failover_grunt_high` (`hydrogen_high`) | **Failover Verifier / Grunt**: automatic failover when primary verifier/grunt quota `<= 2%` | `haiku` | `gemini-4-hydrogen-high` | `gemini-2.5-flash` |
| `failover_grunt_low` (`hydrogen_low`) | **Failover Verifier / Grunt** *(light tier)*: automatic failover for light plumbing/commits | `haiku` | `gemini-4-hydrogen-low` | `gemini-2.5-flash` |
| `forensic` (`opus`) | **Forensic & Cross-Audit Specialist**: gated unspec'd root-cause debugging (`[forensic]`/`[opus]` or `< 1,800` chars), third-family `[cross-audit]`/`[triad-audit]` review, and healthy `max_prose_audit_rounds` overflow | `opus` | `claude-opus-5-5-high` | `claude-opus-4-6` |

*Note: `antigravity` lists native Google Antigravity pool IDs, while `multi-provider` illustrates direct vendor API model slugs that you can customize in `.agents/model-router.json`.*

---

## Control-Plane Deep Dive

Each control-plane component addresses a concrete production failure mode observed in long-running multi-agent coding sessions.

### 1. 8-Stage Deterministic Precedence Cascade (`alloy.py` & `text.py`)

Naive keyword or regex classifiers fail constantly on real engineering prompts because briefs quote file names, role tags, and negative constraints. `explain_swarm_route()` evaluates an 8-stage top-down cascade (`[architect-builder-only]` / `[carbon-neon]` exclusivity -> explicit `[grunt]` header -> superseded legacy model IDs -> untagged verifier/grunt heuristic -> Architect authorization vs. coding-loop redirect -> Builder / dyad upgrades -> quota exhaustion failover -> explicit specialist / default classification) on pre-cleaned text:

- **Code-span isolation (`mask_code_spans` / `strip_code_spans`):**
  Given worker `test-runner` with brief ``Do NOT redesign the architecture; just run pytest on `kalman_spec.py` ``, naive matching triggers on `"architecture"`, `"kalman"`, and `"spec"`, misrouting a test sweep to an Architect or `1M` Builder. `text.py` blanks backticked `` `kalman_spec.py` `` (and fenced code blocks) while preserving byte offsets, so `"run pytest"` routes cleanly via `grunt.heuristic` (`sonnet` on `claude-code` / `claude-sonnet-5-5-high` on `antigravity`) in `< 0.03 ms` warm in-process `model_router.decide()` at `0` LLM tokens.
- **Negation-safe scrubbing (`scrub_negated_coding_markers`):**
  Given worker `arch-review` with brief ``@arch-review [architect] Audit patch 2 in `kalman_filter.py`; do NOT call edit_file``, naive substring rules trip `"patch "` and `"edit_file"` as a coding loop and wrongly demote the Architect to a Builder. `scrub_negated_coding_markers()` strips negated tool prohibitions (`do NOT call edit_file`) and audit/review noun phrases (`Audit patch`) before checking coding-loop markers, keeping the Architect on review (`carbon.explicit_authorized`) while still redirecting positive directives like `"Apply patch 2 and call edit_file"` (`carbon.coding_loop_redirect`).
- **Bidirectional `Builder != Auditor` anti-self-grading (`[cross-audit]` / `[triad-audit]`):**
  Header tags `[cross-audit]` and `[triad-audit]` dispatch authorized reviews to the third-family `forensic` reviewer (`cross_audit.forensic`) when primary/third-party quota is healthy, fall back to `architect` (`cross_audit.dyad_fallback`) when exhausted (or `exclusivity.carbon` under `[architect-builder-only]` exclusivity), and still redirect coding loops to `builder_*` (`carbon.coding_loop_redirect`). In reverse, exhausted third-party auditors (`[forensic]`/`opus` and untagged `gpt-*` audit briefs) fail over to `architect` (`claude.exhausted_failover`, bounded by `max_prose_audit_rounds`) while exhausted coding tasks still fail over to `builder_*`. When consecutive Architect prose audits hit `max_prose_audit_rounds` (default `2`), healthy multi-provider sessions overflow to `forensic` rather than `builder_*` (falling back to `builder_*` only under exhaustion, exclusivity, or single-provider `architect == forensic`) until an intervening Builder spawn resets the counter.

### 2. Parent-Context Inline Edit-Budget Guard (`guards.py`)

Running a $K$-turn inline edit-test-fix loop inside a mature parent session (context $C_0 \approx 250{,}000$ tokens on a `1 MB` transcript, growing by $\Delta C$ per turn) triggers premature context compaction that degrades architectural reasoning and rebills the entire parent history on every turn. Capping heavy (`>= 1 MB`) Architect transcripts to `1` parallel surgical batch (`<= 4` code files; lean `< 1 MB` threads allow `<= 2` batches / `<= 5` code files) while giving documentation and governance files (`.md`, `.mdx`, `.rst`, `.txt`) an independent budget (`<= 10` doc files across `<= 2` batches on both lean and heavy threads) forces multi-file code implementation into an isolated `Builder` worker starting from a compact spec ($C_{\text{spec}} \ll C_0$) without blocking spec or status updates, leaving the Architect to spend only $2$ turns (spec + final diff audit $\Delta C_{\text{diff}}$):

$$T_{\text{monolith}}(K) = K C_0 + \frac{K(K-1)}{2}\Delta C \quad \text{vs.} \quad T_{\text{Architect}}^{\text{routed}} \approx 2 C_0 + \Delta C_{\text{diff}}$$

| Sequential Build Turns ($K$) | Parent Context ($C_0$) | Per-Turn Growth ($\Delta C$) | Monolithic Architect Input Tokens | Routed Architect Input Tokens | Frontier Pool Reduction |
|---:|---:|---:|---:|---:|---:|
| `10` | `250k` | `8k` | `2.86M` | `~510k` | **`5.6x`** |
| `16` | `250k` | `8k` | `4.96M` | `~510k` | **`9.7x`** |
| `20` | `250k` | `10k` | `6.90M` | `~515k` | **`13.4x`** |

### 3. Dual-Window `resetTime`-Aware Quota Failover State Machine (`quota.py`)

Unattended multi-hour runs fail in two subtle ways: rolling `5h` RPC snapshots (`GetCascadeModelConfigData`) can still read healthy while a fixed `weekly` third-party cap (`swarm(action="models")` or `<SYSTEM_MESSAGE>` third-party `429` alerts with `Resets in <duration>` in `transcript_full.jsonl`, or HTTP `429` in `PostToolUse`) is exhausted, and `PostToolUse` hooks can fire 100-300 ms before the host flushes the `TOOL_RESULT` line to disk. `quota.py` polls authoritative transcript snapshots and `<SYSTEM_MESSAGE>` `429` alerts **before** `5h` LS RPC (reconciling both windows asymmetrically across `claude-*` and `gpt-*` third-party pools and separating cache TTL `ts` from transcript watermarks `step_ts`/`error_ts` to defeat the flush race), fails over `Fast Verifier / Grunt` and exhausted `gpt-*` work automatically when quota drops to `<= 2%`, and recovers on exact `resetTime` boundaries:

```mermaid
stateDiagram-v2
    [*] --> Normal: "Primary Grunt > 2%, Builder >= 2% (default 0.02 floors)"
    Normal --> PrimaryExhausted: "swarm(models) <= 2% OR SYSTEM_MESSAGE/PostToolUse 429 (until ISO / Resets in ...)"
    Normal --> BuilderConstrained: "Optional custom floors: f_min <= Builder < sub_floor (Tier B steps down)"
    Normal --> BuilderExhausted: "Builder < 2% (Primary Grunt > 2%)"
    PrimaryExhausted --> PrimaryExhausted: "5h RPC healthy while now < claude_reset_ts\n(preserve exhausted=true, refresh builder_rem)"
    PrimaryExhausted --> Normal: "now >= claude_reset_ts OR newer step_ts > 2% (without active error_ts)"
    BuilderConstrained --> Normal: "Builder >= sub_floor"
    BuilderConstrained --> BuilderExhausted: "Builder < f_min"
    BuilderExhausted --> Normal: "Builder >= 2%"
    Normal --> ExclusivityMode: "[architect-builder-only] / [carbon-neon] / config exclusivity"
    PrimaryExhausted --> ExclusivityMode: "[architect-builder-only] / [carbon-neon] / config exclusivity"
    BuilderExhausted --> ExclusivityMode: "[architect-builder-only] / [carbon-neon] / config exclusivity\n(zero Verifier/Failover overflow)"
```

### 4. Multi-Harness Hook Adapters & Layered `.agents/model-router.json` Config (`adapters.py` & `config.py`)

`adapters.py` auto-detects the active hook schema in constant time: Claude Code snake_case payloads (`tool_name`/`tool_input` -> `hookSpecificOutput.updatedInput` on rewrite, `{}` on passthrough) vs. Google Antigravity camelCase payloads (`toolCall` -> `{"decision":"allow","overwrite":{"model":"..."}}`).

Configuration merges deterministically in ascending priority without touching plugin code, validates `"exclusivity"`, `"preset"`, and top-level keys (surfacing `config_warnings` in `--explain`), and inherits main-repo `.agents/*` configs automatically across linked git worktrees (`.git` pointer files):
1. Built-in software and quantitative engineering defaults (`RouterConfig.default()`), which auto-select `preset="claude-code"` on Claude Code payloads and `preset="antigravity"` on Antigravity payloads.
2. Global overrides: `$MODEL_ROUTER_CONFIG_PATH` / `$AGY_ROUTER_CONFIG_PATH` (if set), else `$PLUGIN_DATA/{alloy,model-router}.json` and `~/.gemini/config/{alloy,model-router}.json`.
3. Workspace overrides: main-repo `.agents/{alloy,model-router}.json` (when running inside a linked git worktree) followed by ancestor `.agents/{alloy,model-router}.json` walking upward from `cwd` (or `workspacePaths[0]`) to `.git`.

Ready-to-copy templates live in [`examples/`](examples/):
- [`examples/claude-code-settings.example.json`](examples/claude-code-settings.example.json): Drop-in Claude Code `.claude/settings.json` hook registration.
- [`examples/workspace-model-router.example.json`](examples/workspace-model-router.example.json): Workspace keyword, role-slot, and threshold overrides.
- [`examples/multi-provider.example.json`](examples/multi-provider.example.json): Cross-vendor `o3` / `gemini-2.5-pro` / `claude-sonnet-4-5` / `gemini-2.5-flash` preset.

### 5. Clean-Room Audit Packets, Transcript Replay & Pareto Guards (`audit_packet.py`, `replay.py`, & `guards.py`)

`v0.2.4` layers pre-build specification-audit convergence, verification, and Pareto-efficiency primitives on top of the routing cascade:

- **Clean-room Stage 4 audit isolation, pre-build spec-audit cap & `--audit-packet` (`audit_packet.py`, `alloy.py` & `guards.py`):** `[cross-audit]`/`[triad-audit]` dispatches third-family `forensic` review (`cross_audit.forensic`, falling back to `architect` via `cross_audit.dyad_fallback` on exhaustion or `exclusivity.carbon` under exclusivity). Stage 4 audit dispatches block `fork`/`resume` (`audit.clean_room_fork_denied`, override `[allow-fork]`), embedded Builder narrative rationales (`audit.clean_room_rationale_denied`, override `[allow-rationale]`), unverified red builds (`audit.unverified_red_build_denied`, override `[allow-red-audit]`), and in-place Builder/Grunt -> Auditor model switches via `swarm(action="model")` (`audit.model_switch_self_grade_denied`). Pre-build specification-only audits (`is_spec_only_audit_dispatch`) are capped at `max_spec_audit_rounds` (default `2` -> `audit.spec_audit_loop_denied`, override `[allow-spec-audit]`), scoping pre-build `[cross-audit]` spec checks strictly to non-mechanical mathematical, causal, and boundary invariants before Stage 2 `.py` implementation and Stage 4 `git diff` / `--audit-packet` review. Doc-only specification revisions, `[scout]`, and read-only research/dyad workers (`is_doc_only_revision_dispatch`) never reset `prose_audit_rounds` (`count`) or `spec_audit_rounds` (`spec_count`); only an intervening code-mutating Builder wave resets both counters. Consecutive Architect prose audits exceeding `max_prose_audit_rounds` (default `2`) overflow via `carbon.prose_audit_cap_redirect`, and `model-router --audit-packet` assembles objective changed files, AST-extracted Python symbols, bounded diffs, locked spec excerpts, and verification output with zero Builder rationale.
- **Read-only JSONL transcript replay (`replay.py`):** `model-router --replay <dir>` scans historical Antigravity and Claude Code JSONL transcripts to audit routing rules, role-slot offload, and prevented hazards with zero reads or writes against live state files.
- **Pareto-efficiency, trajectory & turn-flag guards (`guards.py` & `alloy.py`):** Heavy (`>= 250 KB`) parent transcripts cap repeated inline reads (`parent.scout_offload_required` -> disposable `[scout]` on `builder_high` via `scout.tag_high`, override `[allow-parent-reads]`) and heavy Executor local read/shell drift (`executor.parent_drift_denied`). Anti-polling guards deny standing polling monitors (`swarm.polling_monitor_denied`, override `[allow-monitor]`) and polling `schedule` timers (`executor.polling_schedule_denied`, override `[allow-schedule]`). Long-running workers hit a `50`-turn context horizon (`max_worker_turns = 50` -> `worker.context_horizon_exceeded`, override `[allow-long-worker]`), while lower-tier edit failure streaks trigger closed-loop escalation (`max_worker_test_failures = 1` -> `trajectory.escalate_to_xhigh` -> stateful `swarm(action="model")`). Remaining-horizon quota floors (`effective_builder_xhigh_floors`, defaulting to `0.02` with customizable conservative floors) pair with vendor-neutral tags (`[architect]`, `[builder]`, `[scout]`, `[cross-audit]`, `[triad-audit]`, `[grunt]`, `[forensic]`) and scoped turn flags (`[allow-inline]`, `[bypass-router]`, `[primary-exhausted]`, `[architect-builder-only]`) alongside legacy aliases.

---

## Companion Workflow Protocols (`skills/`)

The runbooks under `skills/` are **optional, composable workflow protocols layered on top of the deterministic hook router**. You can use `model-router` purely as a silent hook router, or pair it with these role-separated protocols:

```mermaid
flowchart LR
    H1["Claude Code Hook\ntool_name / updatedInput"] --> AD["Hook Adapter\nadapters.py"]
    H2["Antigravity Hook\ntoolCall / overwrite"] --> AD
    AD --> Q{"Spec Locked?"}
    Q -- "No (Research & Audit Dyad)" --> CD["Architect\nHypotheses & Falsifiable Predictions"]
    CD -- "Handoff" --> ND["Builder / 1M Empirical Partner\nFull-Repo X-Ray & OOS Ablations"]
    ND -- "Evidence" --> RT["Architect Red-Team\nLeakage & Subgroup Audit"]
    RT -- "Unresolved" --> ND
    RT -- "Verified" --> S1["1. Architect Spec\nLocked Math & File Contract"]
    Q -- "Yes (4-Stage Build Loop)" --> S1
    S1 --> S2["2. Builder + Canary\nIsolated Core Code Build"]
    S2 --> S3["3. Fast Verifier Sweep\nParallelized Tests & Guards (w/ Failover)"]
    S2 --> S4["4. Gatekeeper / Cross-Audit\nConcurrent Diff & Tail-Slice Check"]
    S3 --> S3B["3b. Grunt Deliver\nDocs Sync & Atomic Commit"]
    S4 --> S3B
    S3B --> D["Shipped Artifact / Commit"]
```

- **Research & Audit Dyad ([`skills/research-dyad/SKILL.md`](skills/research-dyad/SKILL.md)):** Pre-spec adversarial loop between a reasoning-heavy *Architect* and a long-context *1M Empirical Partner* to falsify hypotheses against full-repo call graphs and out-of-sample slices before code is written.
- **4-Stage Build & Verification Loop ([`skills/alloy-build/SKILL.md`](skills/alloy-build/SKILL.md)):** Role-separated `Spec -> Build -> Verify || Audit -> Deliver` pipeline: once the Builder freezes code and canary outputs, deterministic test/guard verification and read-only Gatekeeper diff auditing run concurrently before docs sync and atomic commit. Under multi-provider presets (`antigravity`, `multi-provider`), build and review span different model families so no model grades its own work and **blind spots are less correlated**, while the single-provider `claude-code` preset tiers `sonnet` implementation under `opus` review.

---

## Latency Benchmarks, Repository Layout & Development

### Measured Latency (`benchmarks/bench_router.py`)

Measured on **Python 3.14.3 (`Darwin arm64`)**. Microsecond/sub-millisecond figures (`0.018 ms` p50 on Claude Code `Task` -> `updatedInput`; `0.028 ms` aggregate warm p50, `1.473 ms` p95, `2.019 ms` p99 across `2,000` calls covering `7` Antigravity + Claude Code `PreToolUse`/`PostToolUse` workloads) apply to **warm in-process `model_router.decide()`** calls, whereas standalone `PreToolUse`/`PostToolUse` CLI hook invocations (`python3 ./hooks/model_stack_router.py`, `308.024 ms` p50, `382.833 ms` p95, `402.622 ms` p99 across `20` cold runs) are dominated by cold Python interpreter process startup rather than routing evaluation:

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

### Repository Layout

```text
model-router/
├── src/model_router/     # Pure-stdlib control plane (adapters, alloy, audit_packet, cli, config, guards, quota, replay, text)
├── hooks/                # Executable PreToolUse/PostToolUse shim (model_stack_router.py)
├── skills/               # Optional workflow runbooks (research-dyad, alloy-build)
├── rules/                # Plugin operating rules (AGENTS.md)
├── examples/             # Drop-in Claude Code, workspace override, and multi-provider JSON templates
├── assets/               # SVG header, emblem, favicon & 1280x640 OpenGraph preview
├── benchmarks/           # Warm decide() & cold subprocess latency harness (bench_router.py)
├── tests/                # 97 stdlib unittest / pytest tests covering routing, quota, guards, replay, audit packets & hygiene
└── docs/                 # ARCHITECTURE.md (module topology, hook adapters & state machines)
```

### Development & Verification

```bash
python3 -m compileall -q src hooks benchmarks tests
python3 -m unittest discover -s tests -v
mypy --strict src
ruff check src tests benchmarks hooks
python3 benchmarks/bench_router.py --assert-p50-ms 10.0 --assert-p99-ms 100.0
```

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the complete module topology, cross-harness hook-adapter contract, 8-stage Model Alloy precedence cascade, negation-safe scrubbing rules, and `PostToolUse` JSONL disk-flush race sequence diagram.

---

## Related Control-Plane Packages

| Package | Lifecycle Boundary | Deterministic Guarantee (`0` LLM Tokens) |
|---|---|---|
| **[`model-router`](https://github.com/lusignan/model-router)** | `PreToolUse` / `PostToolUse` | 8-stage subagent role routing, `Builder != Auditor` clean-room AST audit packets, JSONL replay & dual-window 429 failover |
| [`execution-governor`](https://github.com/lusignan/execution-governor) | `PreInvocation` / `PreToolUse` / `Stop` | Cross-repo CPU/RAM lease broker, live RSS process-group watchdog, SHA-256 preflight gate, Dual-ETA clock & shell-hang firewall |
| [`epistemic-hooks`](https://github.com/lusignan/epistemic-hooks) | `PreToolUse` / `Stop` / CI | Session numeric-provenance verification, query-first absence guards & 12-check Git-preregistered experiment auditing |
| [`ast-merge-gate`](https://github.com/lusignan/ast-merge-gate) | `PreToolUse` / Merge CLI | Comment/docstring-invariant AST symbol diffing, `<25 ms` 1-hop reverse test index & detached `git worktree` trial-merge receipts |
| [`git-ledger-rotate`](https://github.com/lusignan/git-ledger-rotate) | `PreToolUse` / `pre-commit` | `merge=union` Retained-Anchor archival rotation across unmerged branches & SHA-256 frozen-shard immutability checks |

---

## License

MIT (see [`LICENSE`](LICENSE)).
