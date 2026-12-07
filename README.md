<p align="left">
  <a href="#readme"><img alt="eutectic" src="assets/logo-header.svg" height="60"></a>
</p>

Autonomous multi-agent coding sessions burn quota and lose accuracy when per-turn routers break warm prompt caches mid-task, bloated parent contexts run multi-file edit loops, or one model writes code and grades its own diff. **`eutectic`** is a zero-dependency Python 3.9+ stdlib `PreToolUse` / `PostToolUse` (`BeforeTool` / `AfterTool`) control plane that enforces configurable multi-model routing (`Architect` / `Builder` / `Fast Verifier`), prompt-cache preservation, read/test sandboxes, context-size limits, and separate-model diff review at **`0.476 ms` warm p50** and **`0` LLM tokens**.

<p align="left">
  <a href="https://github.com/lusignan/eutectic/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/lusignan/eutectic/ci.yml?branch=main&style=flat-square&label=ci&labelColor=1E292D&color=9FBBCD" alt="CI"></a>
  <a href="#quickstart--custom-routing"><img src="https://img.shields.io/badge/harnesses-Claude%20Code%20%7C%20Antigravity%20%7C%20Gemini%20CLI-9FBBCD?style=flat-square&labelColor=1E292D" alt="Harnesses: Claude Code | Antigravity | Gemini CLI"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.9%2B-9FBBCD?style=flat-square&labelColor=1E292D" alt="Python 3.9+"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/dependencies-0%20(stdlib%20only)-9FBBCD?style=flat-square&labelColor=1E292D" alt="Zero Dependencies"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-9FBBCD?style=flat-square&labelColor=1E292D" alt="MIT License"></a>
</p>

Works out of the box with **Claude Code** (`Task` / `Agent` `updatedInput` role routing, parent edit caps, HTTP 429 capture), **Google Antigravity** (native plugin with `swarm` routing and dual-window quota tracking), **Gemini CLI** (`BeforeTool` / `AfterTool` / `BeforeToolSelection`), and any custom Python harness via `eutectic.decide()`.

---

## Benchmarks & Runtime Overhead

Measured live on **Python 3.14.3 (`Darwin arm64`)** via `python3 benchmarks/bench_router.py --assert-p50-ms 5.0 --assert-p99-ms 25.0` (`140` unit tests / `498` subtests, `13,008` `src/` LOC, `mypy --strict` across `22` modules, **`0` LLM tokens** on the hook path):

- **691x Faster Single-Interpreter Dispatch:** Warm in-process `eutectic.decide()` (and `hooks/suite_dispatch.py`) averages **`0.476 ms` p50** (`1.203 ms` p95, **`1.406 ms` p99** across `2,000` calls), versus **`328.933 ms` p50** (`350.785 ms` p99 across `20` cold runs) for standalone subprocess hooks.
- **Zero-Token Routing & Replay Telemetry:** Routing, cache-preservation checks, sandbox enforcement, and audit slicing run deterministically in Python stdlib with zero network calls. Run `eutectic --replay <transcript-dir> --json` on your own Claude Code or Antigravity JSONL logs to measure your actual `frontier_offload_fraction`, `max_slot_share`, and prevented hazard counts (duplicate reads, cache-breaking step-downs, polling loops, edit mismatch loops).

| Workload | Iterations | p50 (ms) | p95 (ms) | p99 (ms) | Throughput (ops/s) | LLM Tokens |
|---|---:|---:|---:|---:|---:|---:|
| PreToolUse: Claude Code `Task` -> `updatedInput` | 286 | 0.483 | 0.697 | 0.923 | 1,900 | 0 |
| PreToolUse: Antigravity dyad upgrade (`[neon-dyad]`) | 286 | 0.436 | 0.659 | 0.795 | 2,056 | 0 |
| PreToolUse: Antigravity grunt (`[grunt]` + code spans) | 286 | 0.490 | 0.689 | 0.783 | 1,935 | 0 |
| PreToolUse: Architect coding-loop redirect | 286 | 0.553 | 0.787 | 0.962 | 1,691 | 0 |
| PreToolUse: inline heavy (`>=1 MB`) edit guard | 286 | 0.335 | 0.444 | 0.658 | 2,790 | 0 |
| PreToolUse: `invoke_subagent` guard | 285 | 0.004 | 0.004 | 0.005 | 264,780 | 0 |
| PostToolUse: `256 KB` JSONL transcript quota poll | 285 | 1.162 | 1.435 | 2.404 | 814 | 0 |
| **Aggregate warm in-process (`decide()`)** | **2,000** | **0.476** | **1.203** | **1.406** | **1,886** | **0** |
| Cold hook subprocess (`python3 ./hooks/eutectic_hook.py`) | 20 | 328.933 | 340.808 | 350.785 | 3 | 0 |

---

## Quickstart & Custom Routing

### 1. Install (`pip` or `uv`, zero runtime dependencies)

```bash
git clone https://github.com/lusignan/eutectic.git && cd eutectic
pip install -e .   # or: uv tool install .
```

### 2. Customizing Multi-Model Routing Rules (`.agents/eutectic.json`)

You do not need to edit Python code to map task types to your preferred fast, medium, or frontier models. Drop an `.agents/eutectic.json` file at your repository root (linked git worktrees inherit it automatically) to override any role slot under `models` and map repository paths or keywords to tiers:

```json
{
  "preset": "claude-code",
  "models": {
    "architect": "opus",
    "builder_xhigh": "opus",
    "builder_high": "sonnet",
    "grunt_high": "sonnet",
    "grunt_low": "haiku",
    "failover_grunt_high": "haiku",
    "failover_grunt_low": "haiku",
    "forensic": "opus"
  },
  "light_grunt_keywords": ["changelog", "release_notes.md"],
  "plumbing_grunt_keywords": ["scripts/export_", "crud_helpers.py"],
  "core_code_build_keywords": ["src/engine/", "solver.py"]
}
```

How those rules fire in practice (verified with `eutectic --explain --harness claude-code`):
- **Routine coding & plumbing -> medium tier (`sonnet`):** Any subagent brief mentioning `scripts/export_` or `crud_helpers.py` (or tagged `[builder-high]`) is rewritten from `opus` to `sonnet` (`grunt.heuristic` / `carbon.coding_loop_redirect`), protecting frontier quota without weakening code edits.
- **Pure mechanical & commit work -> fast tier (`haiku`):** Subagents tagged `[grunt-low]` (or matching `light_grunt_keywords` with no imperative code-building verbs) route directly to `haiku` (`grunt.explicit_tag` / `grunt.heuristic`).
- **Core algorithms & architecture -> frontier tier (`opus`):** Briefs touching `src/engine/` or `solver.py` automatically upgrade to `models.builder_xhigh` (`default.alloy_classify`), even if a caller requested `haiku`.
- **Cross-vendor routing:** Set `"preset": "multi-provider"` (see [`examples/multi-provider.example.json`](examples/multi-provider.example.json)) to route across `o3`, `gemini-2.5-pro`, `claude-sonnet-4-5`, `claude-haiku-4-5`, `gemini-2.5-flash`, and `claude-opus-4-6`.

### 3. Verify Rules in One Line from Your Shell (No Harness Required)

Test your own config or pipe raw Claude Code hook JSON directly into `stdin`:

```bash
# Dry-run any task brief against your repo's .agents/eutectic.json
eutectic --explain --pretty \
  --harness claude-code \
  --cwd /path/to/repo \
  --name "crud-worker" \
  --model "opus" \
  --brief "Update scripts/export_csv.py and crud_helpers.py"

# Pipe raw Claude Code PreToolUse JSON (auto-selects claude-code preset, rewrites opus -> haiku)
printf '{"hook_event_name":"PreToolUse","tool_name":"Task","tool_input":{"description":"commit-crew","prompt":"Stage tracked changes and git commit.","model":"opus"}}\n' \
  | PYTHONPATH=src python3 -m eutectic
```

Audit historical Claude Code or Antigravity JSONL transcripts read-only (zero writes against live router state) or generate an isolated AST diff audit packet stripped of Builder chat history:

```bash
eutectic --replay ~/.claude/projects --max-files 100
eutectic --replay ~/.gemini/antigravity/brain --preset antigravity --json

eutectic --audit-packet --base auto --spec docs/spec.md \
  --verify-cmd "python3 -m unittest discover -s tests -q"
```

### 4. Register in Claude Code, Google Antigravity & Gemini CLI

**Claude Code (`.claude/settings.json`):** Register `hooks/eutectic_hook.py` (or `hooks/suite_dispatch.py` to run all five control planes in one interpreter; full templates in [`examples/`](examples/)):

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Task|Agent|Edit|MultiEdit|Write|NotebookEdit|Read|Grep|Glob|Bash|.*swarm.*",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/eutectic/hooks/eutectic_hook.py",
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
            "command": "python3 /path/to/eutectic/hooks/eutectic_hook.py",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

**Google Antigravity:** Clone into `~/.gemini/config/plugins/eutectic`. Antigravity discovers `plugin.json`, root `hooks.json`, compact rules (`rules/AGENTS.md <= 6,500 bytes`), and `skills/` automatically:

```bash
git clone https://github.com/lusignan/eutectic.git \
  ~/.gemini/config/plugins/eutectic
```

**Gemini CLI (`.gemini/settings.json`):** Wire `hooks/eutectic_hook.py` (or `hooks/suite_dispatch.py`) into `BeforeTool` and `AfterTool`; `detect_harness()` detects Gemini CLI payloads automatically:

```json
{
  "hooks": {
    "BeforeTool": [
      {
        "matcher": ".*",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/eutectic/hooks/eutectic_hook.py",
            "timeout": 10
          }
        ]
      }
    ],
    "AfterTool": [
      {
        "matcher": ".*",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/eutectic/hooks/eutectic_hook.py",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

> **Backward Compatibility:** Existing integrations using `model_router` Python imports, `python3 -m model_router`, `hooks/model_stack_router.py`, `.agents/model-router.json` (or `.agents/alloy.json`), `MODEL_ROUTER_*` / `AGY_ROUTER_*` environment variables, and `[bypass-router]` remain supported as compatibility aliases.

---

## How Hooks Work on the Wire (`0` LLM Tokens)

Every hook invocation reads one JSON event from `stdin` and emits one deterministic JSON decision on `stdout` using pure Python stdlib.

### 1. Rewriting Oversized Subagent Requests

When a root orchestrator spawns an `opus` subagent just to stage files and create a git commit, `eutectic` intercepts the `PreToolUse` `Task` event and rewrites `model` to the fast tier while preserving every original `tool_input` field:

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
    "permissionDecisionReason": "Eutectic [grunt.heuristic]: Untagged plumbing/mechanical worker routed to haiku (primary grunt tier).",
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

### 2. Blocking Bloated Parent Edit Loops with Actionable Recovery

Once a heavy (`>= 1 MB`) Architect parent transcript exhausts its single surgical batch (`<= 4` files), the next inline `Edit` is denied with a structured JSON `permissionDecisionReason` telling the model how to recover (write the spec, delegate code edits to a clean `Builder` subagent, and route commits to `Fast Verifier`):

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
    "permissionDecisionReason": "Eutectic (Alloy policy): inline Architect edit limit (heavy >=1 MB thread (1100 KB; 1 parallel surgical batch / 4 files max)) reached. Architect owns specs, briefs, research, and adversarial review, never multi-turn edit-test loops. Write the exact spec, dispatch code building to Builder (\"sonnet\"), and route light mechanical or commit work to Grunt (\"[grunt-low]\", \"haiku\")."
  }
}
```

---


---
## Asymmetric Multi-Model Role Architecture

[`src/eutectic/alloy.py`](src/eutectic/alloy.py) enforces three structural invariants across presets so complementary model strengths offset single-model failure modes:

- **Uncorrelated cross-family review (`Builder != Auditor`):** Multi-provider presets (`antigravity`, `multi-provider`) separate architecture/audit, core implementation, and fast verification across distinct model families so no model grades its own work; the single-provider `claude-code` preset tiers `opus`, `sonnet`, and `haiku`.
- **Abstract role slots with dynamic rate-limit and cost-envelope governance:** Rules target vendor-neutral slots (`architect`, `builder_xhigh`, `builder_high`, `grunt_*`, `failover_grunt_*`, `forensic`) modulated by dual-window `resetTime` floors and pace-deficit convexity.
- **Progressive context disclosure & capability-based least-privilege sandboxing:** Compact always-on rules (`rules/AGENTS.md <= 6,500 bytes`), parent context-horizon caps, duplicate-read deduplication, and role-calibrated worker horizons keep contexts clean while sandboxing scouts, auditors, and test-locked builders against unauthorized mutations.

*(Name note: in metallurgy, a eutectic is the specific multi-element composition that fuses at a lower energy threshold than any single constituent alone. Here, the mechanism binds asymmetric model roles to lifecycle guardrails inside the harness rather than behind a stateless HTTP proxy.)*

| Role Slot (`models.*`) | Systems Role | `claude-code` *(Claude Code default)* | `antigravity` *(Antigravity default)* | `multi-provider` |
|---|---|---|---|---|
| `architect` (`carbon`) | **Architect & Gatekeeper**: specs, causal/math derivations, dyad lead, final diff audit | `opus` | `gemini-4-carbon-high` | `o3` |
| `builder_xhigh` (`neon_xhigh`) | **Builder / 1M Empirical Partner** *(Tier A/B)*: core implementation, numerical kernels, full-repo X-ray & ablations (dynamic rate-limit floors protect Tier A down to `2%`) | `sonnet` | `gemini-4-neon-xhigh` | `gemini-2.5-pro` |
| `builder_high` (`neon_high`) | **Builder / 1M Empirical Partner** *(Tier C / `[scout]`)*: disposable `[scout]` structural digests (`scout.tag_high`), full-exclusivity plumbing, explicit `[builder-high]`/`[neon-high]`, and small untagged tweaks | `sonnet` | `gemini-4-neon-high` | `gemini-2.5-pro` |
| `grunt_high` (`sonnet_high`) | **Fast Verifier / Grunt**: docs/ledger sync, HTML/CSV exports, `compileall`/test/guard sweeps | `sonnet` | `claude-sonnet-5-5-high` | `claude-sonnet-4-5` |
| `grunt_low` (`sonnet_low`) | **Fast Verifier / Grunt** *(light tier)*: linting, formatting, atomic commits (`[grunt-low]`, also offloaded under `"architect-builder-code"`) | `haiku` | `claude-sonnet-5-5-low` | `claude-haiku-4-5` |
| `failover_grunt_high` (`hydrogen_high`) | **Failover Verifier / Grunt**: automatic failover when primary verifier quota `<= 2%` | `haiku` | `gemini-4-hydrogen-high` | `gemini-2.5-flash` |
| `failover_grunt_low` (`hydrogen_low`) | **Failover Verifier / Grunt & Quarantined Scout**: automatic light failover plus `[q-scout]`/`[scout-low]` untrusted external extraction | `haiku` | `gemini-4-hydrogen-low` | `gemini-2.5-flash` |
| `forensic` (`opus`) | **Forensic & Cross-Audit Specialist**: gated unspec'd root-cause debugging (`[forensic]`/`[opus]` or `< 1,800` chars), third-family `[cross-audit]`/`[triad-audit]` review, and healthy `max_prose_audit_rounds` overflow | `opus` | `claude-opus-5-5-high` | `claude-opus-4-6` |

*Note: `antigravity` lists native Google Antigravity pool IDs, while `multi-provider` illustrates direct vendor API model slugs that you can customize in `.agents/eutectic.json`.*

---

## Control-Plane Deep Dive

Each control-plane component addresses a concrete failure mode observed in long-running multi-agent coding sessions.

### 1. 8-Stage Deterministic Precedence Cascade (`alloy.py` & `text.py`)

`explain_swarm_route()` evaluates an 8-stage top-down cascade (`[architect-builder-only]` / `[architect-builder-code]` exclusivity -> explicit `[grunt]` / `[q-scout]` header -> superseded `argon` & Pareto-dominated `hydrogen-xhigh` rewrites -> untagged verifier heuristic -> Architect authorization vs. coding-loop redirect -> Builder / dyad / `[scout]` upgrades -> quota exhaustion failover -> explicit specialist / default classification) on pre-cleaned text:

- **Code-span isolation (`mask_code_spans` / `strip_code_spans`):** Backticked and fenced spans are blanked while preserving byte offsets so ``run pytest on `kalman_spec.py` `` routes cleanly via `grunt.heuristic` at `0` LLM tokens.
- **Negation-safe scrubbing (`scrub_negated_coding_markers`):** Negated prohibitions (`do NOT call edit_file`) and audit noun phrases (`Audit patch 2`) are scrubbed before coding-loop detection while positive edit directives still redirect to Builder.
- **Bidirectional `Builder != Auditor` anti-self-grading (`[cross-audit]` / `[triad-audit]`):** Routes authorized reviews to third-family `forensic` (`cross_audit.forensic`) when healthy, falls back to `architect` on exhaustion (`cross_audit.dyad_fallback`) or exclusivity, fails exhausted third-party auditors over to `architect`, overflows `max_prose_audit_rounds` (`2`) to `forensic` when healthy, and blocks in-place Builder/Verifier -> Auditor switches (`audit.model_switch_self_grade_denied`).
- **Prompt prefix-cache preservation (`swarm.cache_hysteresis_veto`) & Pareto rewrites (`hydrogen.xhigh_pareto_rewrite`):** Downward `swarm(action="model")` step-downs on warm (`>= 64 KB`) transcripts are vetoed so hosts never cold-rebuild KV/prefix caches mid-task (override `[allow-stepdown]`; upward escalations remain allowed), and Pareto-dominated `gemini-4-hydrogen-xhigh` dispatches rewrite automatically to the right role tier.

### 2. Parent Context-Horizon Caps & Token Accounting (`guards.py`)

Running a $K$-turn inline edit-test-fix loop inside a mature parent session (context $C_0 \approx 250{,}000$ tokens on a `1 MB` transcript, growing by $\Delta C$ per turn) triggers premature context compaction that degrades architectural reasoning and rebills the entire parent history on every turn. Capping heavy (`>= 1 MB`) Architect transcripts to `1` parallel surgical batch (`<= 4` code files; lean `< 1 MB` threads allow `<= 2` batches / `<= 5` code files) while giving documentation and governance files (`.md`, `.mdx`, `.rst`, `.txt`) an independent budget (`<= 10` doc files across `<= 2` batches) forces multi-file code implementation into an isolated `Builder` worker starting from a compact spec ($C_{\text{spec}} \ll C_0$):

$$T_{\text{monolith}}(K) = K C_0 + \frac{K(K-1)}{2}\Delta C \quad \text{vs.} \quad T_{\text{Architect}}^{\text{routed}} \approx 2 C_0 + \Delta C_{\text{diff}}$$

| Sequential Build Turns ($K$) | Parent Context ($C_0$) | Per-Turn Growth ($\Delta C$) | Monolithic Architect Input Tokens | Routed Architect Input Tokens | Frontier Pool Reduction |
|---:|---:|---:|---:|---:|---:|
| `10` | `250k` | `8k` | `2.86M` | `~510k` | **`5.6x`** |
| `16` | `250k` | `8k` | `4.96M` | `~510k` | **`9.7x`** |
| `20` | `250k` | `10k` | `6.90M` | `~515k` | **`13.4x`** |

### 3. Dynamic Rate-Limit & Cost-Envelope Governance (`quota.py`)

`quota.py` polls authoritative `transcript_full.jsonl` evidence before `5h` Language Server RPC: `swarm(action="models")` weekly snapshots, live `[quota]` low-quota warnings (`<pct>% remaining, resets at <ISO>`), `<SYSTEM_MESSAGE>` third-party `429` alerts (`until <ISO>` / `Resets in <duration>`), and `Swarm Worker (<name>)` HTTP `429` crashes attributed via `worker_roster.json`. Separating cache TTL `ts` from transcript watermarks `step_ts`/`error_ts` defeats the `PostToolUse` 100-300 ms JSONL disk-flush race. Under severe Builder quota burn ($u \ge 0.25$ remaining window and $q_{\text{rem}} < 0.50 u$), `effective_builder_xhigh_floors()` raises Tier B's threshold smoothly via `pace_deficit_gamma = 0.35` (`dyn_sub = f_min + 0.35 * (0.50 * u - q_rem)`) while keeping Tier A on the `0.02` fast lane:

```mermaid
stateDiagram-v2
    [*] --> Normal: "Primary Grunt > 2%, Builder healthy"
    Normal --> PrimaryExhausted: "swarm(models) <= 2% OR [quota]/Worker/PostToolUse 429"
    Normal --> PaceDeficit: "u >= 0.25 AND q_rem < 0.50*u (Tier B steps down; Tier A stays 2%)"
    Normal --> BuilderExhausted: "Builder < 2% (Primary Grunt > 2%)"
    PrimaryExhausted --> PrimaryExhausted: "5h RPC healthy while now < claude_reset_ts\n(preserve exhausted=true, refresh builder_rem)"
    PrimaryExhausted --> Normal: "now >= claude_reset_ts OR newer step_ts > 2% (without active error_ts)"
    PaceDeficit --> Normal: "q_rem >= 0.50*u OR u < 0.25"
    PaceDeficit --> BuilderExhausted: "Builder < f_min"
    BuilderExhausted --> Normal: "Builder >= 2%"
    Normal --> ExclusivityMode: "[architect-builder-only] / [architect-builder-code] / config exclusivity"
    PrimaryExhausted --> ExclusivityMode: "[architect-builder-only] / [architect-builder-code] / config exclusivity"
    BuilderExhausted --> ExclusivityMode: "[architect-builder-only] / [architect-builder-code] / config exclusivity"
```

### 4. Tri-Harness Hook Adapters, `resolve_transcript_path()` & Layered Config (`adapters.py`, `guards.py`, `config.py`)

`adapters.py` auto-detects **Google Antigravity** (`PreToolUse`/`PostToolUse` camelCase), **Claude Code** (`PreToolUse`/`PostToolUse` snake_case -> `hookSpecificOutput.updatedInput`), and **Gemini CLI** (`BeforeTool`/`AfterTool`/`BeforeToolSelection` via `handle_gemini_cli_payload()`). `resolve_transcript_path()` resolves `agentTranscriptPath` > `transcriptPath` > `transcript_path` > `agent_transcript_path` with path-traversal-safe `conversationId`/`session_id` fallback into `EUTECTIC_BRAIN_DIR` (falling back to `MODEL_ROUTER_BRAIN_DIR`), while `USER_INPUT`/`USER_EXPLICIT` root-parent protection prevents user prompts quoting worker tags from triggering worker-only guards.

Configuration merges deterministically in ascending priority, validates `"exclusivity"` (`"architect-builder-only"` / `"architect-builder-code"`), `"preset"`, and top-level keys (surfacing `config_warnings` in `--explain`), and inherits main-repo `.agents/*` configs across linked git worktrees:
1. Built-in defaults (`RouterConfig.default()`), auto-selecting `preset="claude-code"` on Claude Code payloads and `preset="antigravity"` on Antigravity/Gemini CLI payloads.
2. Global overrides: `$EUTECTIC_CONFIG_PATH` (fallback `$MODEL_ROUTER_CONFIG_PATH` / `$AGY_ROUTER_CONFIG_PATH`), else `$PLUGIN_DATA/{alloy,model-router,eutectic}.json`, `~/.config/{model-router,eutectic}/`, and `~/.gemini/config/{alloy,model-router,eutectic}.json`.
3. Workspace overrides: main-repo `.agents/{alloy,model-router,eutectic}.json` (in linked worktrees) followed by ancestor `.agents/{alloy,model-router,eutectic}.json` walking upward to `.git` (later filenames take precedence: `alloy.json` < `model-router.json` < `eutectic.json`).

Ready-to-copy templates live in [`examples/`](examples/):
- [`examples/claude-code-settings.example.json`](examples/claude-code-settings.example.json): Drop-in Claude Code `.claude/settings.json` hook registration for standalone `eutectic`.
- [`examples/claude-code-suite-settings.example.json`](examples/claude-code-suite-settings.example.json): Single-command Claude Code `.claude/settings.json` registration wiring `hooks/suite_dispatch.py` to run all installed control-plane plugins (`git-ledger-rotate`, `ast-merge-gate`, `execution-governor`, `epistemic-hooks`, `eutectic`) in-process in one Python interpreter.
- [`examples/workspace-eutectic.example.json`](examples/workspace-eutectic.example.json): Workspace keyword, role-slot, and threshold overrides.
- [`examples/multi-provider.example.json`](examples/multi-provider.example.json): Cross-vendor `o3` / `gemini-2.5-pro` / `claude-sonnet-4-5` / `gemini-2.5-flash` preset.

### 5. Capability-Based Least-Privilege Sandboxing, Context Hygiene, AST Audit Packets & Replay (`guards.py`, `audit_packet.py`, `replay.py`)

- **Capability-based least-privilege sandboxing & immutable test-suite isolation (`worker.readonly_pola_denied`, `worker.test_lock_denied`):** `[scout]`, `[q-scout]`/`[scout-low]`, `[cross-audit]`, `[triad-audit]`, and clean-room `[architect]` audits are blocked from workspace edits and mutating shell commands (override `[allow-worker-edit]`; `/brain/` and artifact writes remain allowed). `[locked-tests]`/`[ratchet]` builders are blocked from modifying tests, `conftest.py`, `prepare.py`, `autoresearch*.sh`, and `benchmarks/` (override `[allow-test-edit]`).
- **Role-calibrated worker horizons & `[allow-inline]` isolation (`worker.context_horizon_exceeded`):** Workers cap turns across edits, shell, and `READ_TOOLS` by role: `20` (scouts), `24` (auditors/forensic), `25` (verifiers/grunts), and `50` (builders/dyad; override `[allow-long-worker]`). `[allow-inline]`/`[allow-gemini]` bypasses parent inline edit caps only (whereas `[bypass-eutectic]` / `[bypass-router]` bypasses the full control plane for the turn) and never weakens worker horizons, read-only POLA sandboxes, test locks, or trajectory failure-streak escalation (`trajectory.escalate_to_xhigh`).
- **Zero-write duplicate-read dedup & anti-polling (`read.unchanged_duplicate_denied`, `executor.task_status_poll_denied`):** Re-reads `> 160` lines of unchanged `>= 8 KB` files within `20` turns are denied with zero disk writes (override `[allow-reread]`), while heavy Architect parents retain bounded `<= 120`-line status/log read exemptions. Standing monitors (`swarm.polling_monitor_denied`), polling `schedule` timers (`executor.polling_schedule_denied`), and `> 2` consecutive `manage_task(Action="status")` polls on the same `TaskId` (`executor.task_status_poll_denied`) are denied.
- **Clean-room Stage 4 `--audit-packet --base auto` & pre-build spec-audit convergence (`audit_packet.py`, `alloy.py`):** Blocks audit `fork`/`resume`, embedded Builder rationales, red builds (`audit.unverified_red_build_denied`), and pre-build spec-audit loops (`max_spec_audit_rounds = 2` -> `audit.spec_audit_loop_denied`, never reset by `is_doc_only_revision_dispatch`). `--base auto` resolves branch merge-base / `HEAD~1` / `HEAD`, embeds bounded AST enclosing symbol bodies (`changed_symbol_bodies`), and emits static anti-Goodhart exploit warnings (`exploit_warnings`).
- **Read-only structured JSONL transcript replay (`replay.py`):** `eutectic --replay <dir>` streams historical Antigravity and Claude Code JSONL transcripts purely in memory to compute routing distributions, role-slot concentration (`ReplaySummary.max_slot_share`), and prevented-hazard counters.

---

## Companion Workflow Protocols (`skills/`)

The runbooks under `skills/` are optional, composable workflow protocols layered on top of the deterministic hook control plane. You can use `eutectic` purely as a silent hook boundary, or pair it with these role-separated protocols:

```mermaid
flowchart LR
    H1["Claude Code / Gemini CLI Hook"] --> AD["Tri-Harness Adapter\nadapters.py"]
    H2["Antigravity Hook\ntoolCall / overwrite"] --> AD
    AD --> Q{"Spec Locked?"}
    Q -- "No (Research & Audit Dyad)" --> CD["Blinded Round-0\nArchitect Prior || 1M X-Ray"]
    CD -- "Cross-Exam (U_eff >= 2)" --> RT["Architect Red-Team\nLeakage & Subgroup Audit"]
    RT -- "Unresolved" --> CD
    RT -- "Verified" --> S1["1. Architect Spec\nLocked Math, Conflicts & Null Trials"]
    Q -- "Yes (4-Stage Build Loop)" --> S1
    S1 --> S2["2. Builder + Canary\nIsolated Build (Optional [ratchet])"]
    S2 --> S3["3. Fast Verifier Sweep\nParallelized Tests & Guards (w/ Failover)"]
    S2 --> S4["4. Gatekeeper / Cross-Audit\nClean-Room --audit-packet --base auto"]
    S3 --> S3B["3b. Verifier Deliver\nDocs Sync & Atomic Commit"]
    S4 --> S3B
    S3B --> D["Shipped Artifact / Commit"]
```

- **Research & Audit Dyad ([`skills/research-dyad/SKILL.md`](skills/research-dyad/SKILL.md)):** Blinded Round-0 independent framing and empirical X-ray, assumption inversion, effective source independence ($U_{\text{eff}} \ge 2$), quarantined `[q-scout]` external parsing, and mandatory `Unresolved Conflicts` + `Null / Reverted Trials` handoffs before code is written.
- **4-Stage Build & Verification Loop ([`skills/alloy-build/SKILL.md`](skills/alloy-build/SKILL.md)):** Role-separated `Spec -> Build -> Verify || Audit -> Deliver` pipeline with sequential-vs-parallel contingency gating, log redirection discipline, capability-based POLA locks, prefix-cache hysteresis, `--audit-packet --base auto`, and optional `[ratchet]` (`[locked-tests]`) inner-loop refinement.

---

## Cloud CI/CD, JSONL Telemetry & MCP Interoperability

Because `eutectic` targets the Python 3.9+ standard library with zero third-party packages (`dependencies = []`, `mypy --strict` across `22` source modules), the exact same hook binaries and CLI entrypoints run across local macOS/Linux/Windows shells, containerized CI/CD runners (`GitHub Actions`, `Azure DevOps`, `Docker`), and alongside `MCP` tool servers:

- **MCP Tool-Server Coexistence:** `.claude/settings.json` matchers (`.*swarm.*`) and `hooks/suite_dispatch.py` govern MCP-backed swarm/orchestration tools in-process while allowing pass-through on benign read/wait operations (`swarm_wait`).
- **Structured JSONL Telemetry & Counterfactual Replay:** Consumes Antigravity and Claude Code `JSONL` session transcripts (`transcript.jsonl` / `transcript_full.jsonl`) for quota sensing, context-horizon accounting, and read-only counterfactual `--replay --json` audits, and emits machine-readable `--audit-packet --json` payloads for automated CI/CD review gates.
- **Single-Interpreter Suite Dispatch (`hooks/suite_dispatch.py`):** Composes all five control-plane packages (`git-ledger-rotate`, `ast-merge-gate`, `execution-governor`, `epistemic-hooks`, `eutectic`) in one Python process, avoiding repeated cold interpreter startup across tool calls.

---

## Latency Benchmarks & Empirical Verification

Measured live on **Python 3.14.3 (`Darwin arm64`)** via `python3 benchmarks/bench_router.py --assert-p50-ms 5.0 --assert-p99-ms 25.0`. Warm in-process `eutectic.decide()` evaluates across `7` Antigravity and Claude Code `PreToolUse`/`PostToolUse` workloads in **`0.476 ms` aggregate p50** (`1.203 ms` p95, `1.406 ms` p99 across `2,000` calls; `140` unit tests / `498` subtests, `13,008` `src/` LOC, `mypy --strict` pass), compared against **`328.933 ms` p50** (`350.785 ms` p99 across `20` cold runs) for standalone subprocess invocation (`691x` warm speedup):

| Workload | Iterations | p50 (ms) | p95 (ms) | p99 (ms) | Throughput (ops/s) | LLM Tokens |
|---|---:|---:|---:|---:|---:|---:|
| PreToolUse: Antigravity dyad upgrade (`[neon-dyad]`) | 286 | 0.436 | 0.659 | 0.795 | 2,056 | 0 |
| PreToolUse: Antigravity grunt (`[grunt]` + code spans) | 286 | 0.490 | 0.689 | 0.783 | 1,935 | 0 |
| PreToolUse: Architect coding-loop redirect | 286 | 0.553 | 0.787 | 0.962 | 1,691 | 0 |
| PreToolUse: Claude Code `Task` -> `updatedInput` | 286 | 0.483 | 0.697 | 0.923 | 1,900 | 0 |
| PreToolUse: inline heavy (`>=1 MB`) edit guard | 286 | 0.335 | 0.444 | 0.658 | 2,790 | 0 |
| PreToolUse: `invoke_subagent` guard | 285 | 0.004 | 0.004 | 0.005 | 264,780 | 0 |
| PostToolUse: `256 KB` JSONL transcript quota poll | 285 | 1.162 | 1.435 | 2.404 | 814 | 0 |
| **Aggregate warm in-process (`decide()`)** | **2,000** | **0.476** | **1.203** | **1.406** | **1,886** | **0** |
| Cold hook subprocess (`python3 ./hooks/eutectic_hook.py`) | 20 | 328.933 | 340.808 | 350.785 | 3 | 0 |

### Repository Layout

```text
eutectic/
├── src/eutectic/         # Pure-stdlib control plane (adapters, alloy, audit_packet, cli, config, guards, quota, replay, text)
├── src/model_router/     # Thin typed backward-compatibility re-export shim
├── hooks/                # Executable shims: eutectic_hook.py, model_stack_router.py (compat), and suite_dispatch.py
├── skills/               # Optional workflow runbooks (research-dyad, alloy-build)
├── rules/                # Compact always-on plugin operating rules (AGENTS.md, <= 6,500 bytes)
├── examples/             # Drop-in Claude Code, workspace override, and multi-provider JSON templates
├── assets/               # SVG header, emblem, favicon & 1280x640 OpenGraph preview
├── benchmarks/           # Warm decide() & cold subprocess latency harness (bench_router.py)
├── tests/                # 140 stdlib unittest / pytest tests (498 subtests) covering routing, quota, POLA, guards, replay & audit packets
└── docs/                 # ARCHITECTURE.md (module topology, tri-harness adapters & state machines)
```

### Development & Verification

```bash
python3 -m compileall -q src hooks benchmarks tests
python3 -m unittest discover -s tests -v
mypy --strict src
ruff check src tests benchmarks hooks
python3 benchmarks/bench_router.py --assert-p50-ms 5.0 --assert-p99-ms 25.0
```

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the complete module topology, tri-harness hook-adapter contract, 8-stage routing precedence cascade, negation-safe scrubbing rules, and `PostToolUse` JSONL disk-flush race sequence diagram.

---

## Composable Control-Plane Suite ([`github.com/lusignan`](https://github.com/lusignan))

| Package | Lifecycle Boundary | Deterministic Guarantee (`0` LLM Tokens) | Latency & Suite |
|---|---|---|---|
| **[`eutectic`](https://github.com/lusignan/eutectic)** | `PreToolUse` / `PostToolUse` / `BeforeTool` | Asymmetric multi-model role routing, prefix-cache hysteresis, POLA sandboxes, `Builder != Auditor` AST audit packets & JSONL replay | `0.476 ms` p50 · `140` tests |
| [`ast-merge-gate`](https://github.com/lusignan/ast-merge-gate) | `PreToolUse` / `BeforeTool` / Merge CLI | Docstring-invariant AST symbol-graph diffing, mock-aware 1-hop test selection, anti-Goodhart test-integrity gate & detached `git worktree` trial merges | `<25 ms` gate (`4.05 ms` p50) · `36` tests |
| [`epistemic-hooks`](https://github.com/lusignan/epistemic-hooks) | `PreToolUse` / `PostToolUse` / `Stop` / CI | Holdout-vault locks, monotonic trial ledger + anti-noise deflated `z`-hurdles, session numeric/citation provenance & 15-check Git ancestry auditing | `0.228 ms` p50 · `74` tests |
| [`execution-governor`](https://github.com/lusignan/execution-governor) | `PreInvocation` / `PreToolUse` / `Stop` | Cross-repo `fcntl`/`msvcrt` CPU/RAM lease broker, live RSS watchdog, SHA-256 preflight gate, ratchet stall breaker & worktree port isolation | `0.240 ms` p50 · `42` tests |
| [`git-ledger-rotate`](https://github.com/lusignan/git-ledger-rotate) | `PreToolUse` / `BeforeTool` / `pre-commit` | `merge=union` Retained-Anchor archival rotation across unmerged branches, path-contained manifest checks & SHA-256 frozen-shard seals | `<15 ms` gate (`3.04 ms` hook p50) · `25` tests |

---

## License

MIT (see [`LICENSE`](LICENSE)).
