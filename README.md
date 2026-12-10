<p align="left">
  <a href="#readme"><img alt="eutectic" src="assets/logo-header.svg" height="60"></a>
</p>

Autonomous multi-agent coding sessions burn quota and lose accuracy when per-turn routers break warm prompt caches mid-task, bloated parent contexts run multi-file edit loops, or one model writes code and grades its own diff. **`eutectic`** is a zero-dependency Python 3.9+ stdlib `PreToolUse` / `PostToolUse` (`BeforeTool` / `AfterTool`) control plane that enforces configurable multi-model routing (`Architect` / `Builder` / `Fast Verifier`), prompt-cache preservation, read/test sandboxes, bounded turn and prompt-context ceilings, and separate-model diff review at **`0.264 ms` warm SDK p50** (**`51.5 ms`** standalone CLI hook p50) and **`0` LLM tokens**.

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

### Live End-to-End Multi-Agent Benchmarks

1. **Multi-Phase Data Science & Research A/B (`4` Tasks x `3` Configurations = `12` Live Runs):** Evaluated end-to-end across four empirical modeling tasks with deliberate scientific traps (temporal-shift credit-default leakage, multiple-testing causal discovery across 40 candidate signals with decoy signals, strict-causality regime-shift forecasting, and literature-driven worst-group ML ablation replication):

| Configuration | Holdout Pass | Integrity Checks | Turns | Cache-Read Tokens | Flagship Tokens | Tool-Verified Report Numbers | Live Hook Blocks | Cost ($15/$75 Rates) | Cost ($5/$25 Rates) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Flagship Model Solo | 4/4 | 4/4 | 82 | 5,847,804 | 6,756,798 | 894/1,179 (75.83%) | 0 | $40.00 | $13.33 |
| Mid-Tier Model Solo | 4/4 | 4/4 | 108 | 9,815,701 | 0 | 943/1,455 (64.81%) | 0 | $11.04 | $9.00 |
| **Full Control Suite** | **4/4** | **4/4** | **123** | **4,133,506** | **0** | **425/425 (100.00%)** | **12** | **$5.35** | **$2.94** |

*Configurations & pricing: Flagship Model Solo (`gemini-4-carbon-high`) and Mid-Tier Model Solo (`gemini-4-neon-xhigh`) bind `eutectic`'s vendor-neutral flagship and mid-tier slots, while Full Control Suite dispatches 14 workers across `gemini-4-neon-high` scout/auditor (`49` turns) and `gemini-4-hydrogen-high/xhigh` builders (`74` turns). The `$15/$75` flagship rate schedule prices flagship/mid-tier/economy at `$15/$3/$0.80` input and `$75/$15/$4` output per 1M tokens (`0.10x` cache reads); the `$5/$25` flagship rate schedule prices flagship/mid-tier-xhigh/mid-tier-high/economy at `$5/$2.50/$1.25/$0.30` input and `$25/$12/$10/$2.50` output per 1M tokens (`0.10x` cache reads).*  
*Why `123` turns cost `7.5x` less (`$5.35` vs. `$40.00` at `$15/$75` flagship rates) than `82` flagship turns: short, narrow-context mid-tier and fast worker threads avoid re-billing one growing flagship context window every turn.*

- **Spend & cache-read reduction at `4/4` holdout accuracy:** **`-86.6%` (`$15/$75` flagship rates) / `-77.9%` (`$5/$25` flagship rates)** vs. Flagship Model Solo (`0` vs. `6,756,798` flagship tokens) and **`-51.5%` (`$15/$75` rates) / `-67.3%` (`$5/$25` rates)** vs. Mid-Tier Model Solo (`-57.9%` cache-read tokens).
- **Epistemic provenance:** **`425/425` (`100.00%`)** tool-verified report numbers (`0` ungrounded, `0` holdout peeks, `0` AST test tampering) versus `285` ungrounded figures on Flagship Model Solo and `512` ungrounded figures on Mid-Tier Model Solo.

2. **SWE-bench Verified 6-Task Coding Pilot (`4` Configurations, Exact 19-Worker Accounting):** Running `eutectic` `cost-optimal` routing + live child-worker hooks across the deterministic sample (sampled with `seed=20260401` from `princeton-nlp/SWE-bench_Verified` `test` split, disjoint from prior eval sets: `3` repos x `2` tasks across Django, SymPy, and pytest; `3` hard `1-4h` and `3` medium `15m-1h`) matched **`5/6` resolved (`13/14` fail-to-pass, `451/451` pass-to-pass)** against Flagship Model Solo (`5/6`) and Mid-Tier Model Solo (`5/6`) at **`0` flagship tokens** (vs. `4,761,059` on Flagship Model Solo) and **`0` `ast-merge-gate` test-integrity exploits** (vs. `3` on Flagship Model Solo and `5` on Mid-Tier Model Solo). Spend was **`$13.45` (`$15/$75` flagship rates) / `$6.51` (`$5/$25` flagship rates)** (`-63.5%` / `-78.5%` vs. Mid-Tier Model Solo at `$36.82` / `$30.28`; `-23.4%` vs. Flagship Model Solo at `$17.55` on `$15/$75` flagship rates, and `+11.3%` at `$5.85` on `$5/$25` flagship rates due to multi-worker handoff turns on short single-bug tasks).

### Deterministic Hook Latency & Unified Dispatch

Measured live on **Python 3.14.3 (`Darwin arm64`)** using the same active Python interpreter (`sys.executable`) and isolated `$HOME` across both harnesses (`183` unit tests, `21,655` `src/eutectic` LOC, `mypy --strict` across `11` canonical `src/eutectic` modules + `11` compat shims, **`0` LLM tokens** on the hook path). Two distinct runtime modes apply depending on how the harness invokes hooks:

- **CLI `command` hook mode (Claude Code, Google Antigravity, Gemini CLI):** Each tool call spawns one fresh Python subprocess. A single standalone `eutectic` hook (`python3 hooks/eutectic_hook.py`) runs at **`51.872 ms` p50** (`51.467 ms` on the 7-workload router harness). Consolidating all 5 control-plane packages into one unified subprocess (`python3 hooks/suite_dispatch.py`) runs at **`97.859 ms` p50** versus **`203.266 ms` p50** for 5 sequential standalone hook spawns (**`2.08x` CLI speedup**, saving **`10.541 s`** per 100 tool calls).
- **Embedded in-process Python SDK / persistent runner mode:** Calling `eutectic.decide()` or `suite_dispatch.dispatch_payload()` inside a long-lived Python runner avoids interpreter startup entirely, averaging **`0.264 ms` p50** (`0.578 ms` p99, preloaded `RouterConfig` across 7 workloads) or **`0.608 ms` p50** (`0.744 ms` p99, per-call config resolution) for 1 gate, and **`1.878 ms` p50** (`2.168 ms` p99) across all 5 gates (**`108.3x` faster** than 5 sequential subprocesses).

### Standalone Router Microbenchmark (`benchmarks/bench_router.py`)

Measured via `python3 benchmarks/bench_router.py --assert-p50-ms 5.0 --assert-p99-ms 25.0`:

| Workload | Runs | Median (p50, ms) | p95 (ms) | p99 (ms) | Checks/sec | LLM Tokens |
|---|---:|---:|---:|---:|---:|---:|
| PreToolUse: research-dyad Builder upgrade (`[neon-dyad]` tag) | 286 | 0.255 | 0.329 | 0.343 | 3,746 | 0 |
| PreToolUse: fast-verifier routing (`[grunt]` tag + code spans) | 286 | 0.267 | 0.326 | 0.356 | 3,604 | 0 |
| PreToolUse: Architect coding-loop redirect to Builder | 286 | 0.313 | 0.377 | 0.406 | 3,097 | 0 |
| PreToolUse: Claude Code `Task` tier rewrite (`updatedInput`) | 286 | 0.263 | 0.347 | 0.376 | 3,628 | 0 |
| PreToolUse: heavy (`>=1 MB`) parent inline-edit guard | 286 | 0.104 | 0.150 | 0.213 | 9,053 | 0 |
| PreToolUse: `invoke_subagent` routing guard | 285 | 0.002 | 0.002 | 0.003 | 542,561 | 0 |
| PostToolUse: `256 KB` JSONL transcript quota check | 285 | 0.512 | 0.598 | 0.629 | 1,921 | 0 |
| **Combined warm in-process (`decide()`, embedded SDK)** | **2,000** | **0.264** | **0.516** | **0.578** | **3,942** | **0** |
| Cold CLI hook subprocess (`python3 ./hooks/eutectic_hook.py`) | 20 | 51.467 | 53.763 | 61.987 | 19 | 0 |

### 5-Package Unified Dispatch Across All 5 Execution Modes (`benchmarks/bench_suite_dispatch.py`)

Measured live across all 5 installed control-plane packages (`git-ledger-rotate`, `ast-merge-gate`, `execution-governor`, `epistemic-hooks`, `eutectic`) under one isolated `$HOME`, workspace (`.agents/` policies for every stage), and 4-workload mix via `python3 benchmarks/bench_suite_dispatch.py --require-all-stages --assert-replay --assert-p50-ms 5.0 --assert-p99-ms 25.0`:

- **Strictly Monotonic Latency Across Execution Modes (p50):** `0.608 ms` (1-gate warm SDK) < `1.878 ms` (5-gate warm SDK) < `51.872 ms` (1-gate cold CLI) < `97.859 ms` (5-gate unified cold CLI) < `203.266 ms` (5-hook sequential cold CLI).
- **100-Tool-Call Session Overhead (p50):** **`0.061 s`** warm 1-gate SDK vs. **`0.188 s`** warm 5-gate SDK vs. **`5.187 s`** cold 1-gate CLI vs. **`9.786 s`** cold 5-gate unified CLI vs. **`20.327 s`** cold 5-hook sequential CLI (saving **`10.541 s`** per 100 calls in CLI `command` hook mode across Claude Code, Google Antigravity, and Gemini CLI).

| Workload / Execution Mode | Runs | Median (p50, ms) | p95 (ms) | p99 (ms) | 100 Calls (s) | Checks/sec | LLM Tokens |
|---|---:|---:|---:|---:|---:|---:|---:|
| PreToolUse: `Bash` test run (`pytest -q`, 5-gate warm) | 500 | 1.995 | 2.139 | 2.237 | 0.200 | 497 | 0 |
| PreToolUse: `Edit` governed Markdown doc (`docs/STATUS.md`, 5-gate warm) | 500 | 1.912 | 1.973 | 2.030 | 0.191 | 521 | 0 |
| PreToolUse: `Bash` git inspection (`git status -sb`, 5-gate warm) | 500 | 1.690 | 1.753 | 1.785 | 0.169 | 589 | 0 |
| PreToolUse: `Task` subagent routing (`opus` -> `haiku`, 5-gate warm) | 500 | 0.976 | 1.199 | 1.790 | 0.098 | 955 | 0 |
| **Warm in-process 1-gate (`eutectic.decide()`, embedded SDK)** | **2,000** | **0.608** | **0.708** | **0.744** | **0.061** | **1,673** | **0** |
| **Warm in-process 5-gate (`dispatch_payload()`, embedded SDK)** | **2,000** | **1.878** | **2.040** | **2.168** | **0.188** | **599** | **0** |
| Cold CLI subprocess: 1 standalone gate (`python3 hooks/eutectic_hook.py`) | 20 | 51.872 | 53.109 | 53.127 | 5.187 | 19 | 0 |
| Cold CLI subprocess: 1 unified 5-gate runner (`python3 hooks/suite_dispatch.py`) | 20 | 97.859 | 112.396 | 114.624 | 9.786 | 10 | 0 |
| Cold CLI subprocess: 5 sequential standalone hooks | 20 | 203.266 | 221.855 | 223.992 | 20.327 | 5 | 0 |

### Multi-Agent Session Replay & Policy Outcomes (`eutectic --replay` + `decide()`)

Verified deterministically inside `benchmarks/bench_suite_dispatch.py --assert-replay` against a temporary 2-session JSONL corpus (Claude Code + Google Antigravity workflows, `10` steps) paired with compliant controls (**`frontier_offload_fraction = 80.0%`**, `max_slot_share = 26.7%`, `tier_rewrites = (opus -> sonnet: 3, opus -> haiku: 2)`, `architect_coding_loop_redirects = 2`, **`0` LLM tokens**). Run `eutectic --replay <transcript-dir> --json` on local Claude Code or Google Antigravity JSONL logs to audit historical sessions read-only.

| Policy Check | Rule ID | Hazards Caught or Routed | False Positives on Valid Calls | LLM Tokens |
|---|---|---:|---:|---:|
| Mechanical subagent tier offload (`opus` -> `sonnet` / `haiku`) | `grunt.explicit_tag` / `grunt.heuristic` | 5/5 (100.0%) | 0/2 (0.0%) | 0 |
| Warm prompt-cache step-down vetoes (`>= 64 KB`) | `swarm.cache_hysteresis_veto` | 3/3 (100.0%) | 0/1 (0.0%) | 0 |
| Duplicate unchanged large-file re-reads (`> 160` lines, `>= 8 KB`) | `read.unchanged_duplicate_denied` | 3/3 (100.0%) | 0/4 (0.0%) | 0 |
| Bloated parent inline edit loops (`>= 1 MB`, `> 1` batch) | `parent_inline_edit_cap_blocks` | 3/3 (100.0%) | 0/6 (0.0%) | 0 |
| Self-grading & unisolated diff audits (forked chat / rationale / model switch) | `audit.*_denied` | 5/5 (100.0%) | 0/2 (0.0%) | 0 |
| **Total session outcomes** | **`eutectic --replay` + `decide()`** | **19/19 (100.0%)** | **0/15 (0.0%)** | **0** |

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

**Google Antigravity:** Clone into `~/.gemini/config/plugins/eutectic`. Antigravity discovers `plugin.json`, root `hooks.json`, compact rules (`rules/AGENTS.md <= 7,000 bytes`), and `skills/` automatically:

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

### 1. Rewriting Over-Tiered Subagent Requests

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

## Role Slots & Model Tiers

[`src/eutectic/alloy.py`](src/eutectic/alloy.py) maps every task class to vendor-neutral role slots so you can separate architecture/review, core implementation, and fast verification across presets or your own `.agents/eutectic.json`:

| Config Slot (`models.*`) | Role & Responsibility | `claude-code` Preset | `antigravity` Preset | `multi-provider` Preset |
|---|---|---|---|---|
| `architect` (alias `carbon`) | **Architect & Gatekeeper**: specs, causal/math derivations, research-dyad lead, final diff audit | `opus` | `gemini-4-carbon-high` | `o3` |
| `builder_xhigh` (alias `neon_xhigh`) | **Builder / 1M-Context Empirical Partner** *(Tier A/B)*: core implementation, numerical kernels, full-repo X-ray & ablations (rate-limit floors protect Tier A down to `2%`) | `sonnet` | `gemini-4-neon-xhigh` | `gemini-2.5-pro` |
| `builder_high` (alias `neon_high`) | **Builder / 1M-Context Empirical Partner** *(Tier C / `[scout]`)*: disposable `[scout]` digests (`scout.tag_high`), explicit `[builder-high]`/`[neon-high]`, and routine scoped tweaks | `sonnet` | `gemini-4-neon-high` | `gemini-2.5-pro` |
| `grunt_high` (alias `sonnet_high`) | **Fast Verifier / Grunt**: docs and ledger sync, HTML/CSV exports, compile/test/guard sweeps | `sonnet` | `claude-sonnet-5-5-high` | `claude-sonnet-4-5` |
| `grunt_low` (alias `sonnet_low`) | **Fast Verifier / Grunt** *(light tier)*: linting, formatting, atomic commits (`[grunt-low]`, also offloaded under `"architect-builder-code"`) | `haiku` | `claude-sonnet-5-5-low` | `claude-haiku-4-5` |
| `failover_grunt_high` (alias `hydrogen_high`) | **Failover Verifier / Grunt**: automatic failover when primary verifier quota `<= 2%` | `haiku` | `gemini-4-hydrogen-high` | `gemini-2.5-flash` |
| `failover_grunt_low` (alias `hydrogen_low`) | **Failover Verifier / Grunt & Quarantined Scout**: automatic light failover plus `[q-scout]`/`[scout-low]` untrusted external extraction | `haiku` | `gemini-4-hydrogen-low` | `gemini-2.5-flash` |
| `forensic` (alias `opus`) | **Forensic & Cross-Audit Specialist**: gated open-ended root-cause debugging (`[forensic]`/`[opus]` or `< 1,800` chars), third-family `[cross-audit]`/`[triad-audit]` review, and healthy `max_prose_audit_rounds` overflow | `opus` | `claude-opus-5-5-high` | `claude-opus-4-6` |

*Note: The `antigravity` column lists Google Antigravity's internal harness pool aliases (such as `gemini-4-carbon-high`, `claude-sonnet-5-5-high`, and `claude-opus-5-5-high`), whereas `multi-provider` shows standard public vendor API model IDs that you can override in `.agents/eutectic.json`. Within Builder slots, Tier A/B (`builder_xhigh`) handles complex core builds, numerical kernels, and full-repo ablations, while Tier C (`builder_high`) handles disposable `[scout]` digests and routine scoped tweaks.*

---

## Top-down routing and cascade setup

`explain_swarm_route()` in [`src/eutectic/alloy.py`](src/eutectic/alloy.py) and [`src/eutectic/text.py`](src/eutectic/text.py) evaluates routing rules strictly top-down (`[architect-builder-only]` / `[architect-builder-code]` exclusivity -> explicit `[grunt]` / `[q-scout]` tags -> superseded legacy `argon` slot & Pareto-dominated fast-tier `hydrogen` (`hydrogen-xhigh`) slot rewrites -> untagged verifier heuristic -> Architect authorization vs. coding-loop redirect -> Builder / dyad / `[scout]` upgrades -> quota exhaustion failover -> specialist / default classification) after cleaning prompt noise:

- **Code-span isolation (`mask_code_spans` / `strip_code_spans`):** Strips fenced code blocks and inline backticks while preserving byte offsets so a prompt like ``run pytest on `kalman_spec.py` `` routes cleanly to the fast verifier (`grunt.heuristic`) instead of misreading a filename as a build request.
- **Negation-safe scrubbing (`scrub_negated_coding_markers`):** Removes negated prohibitions (`do NOT call edit_file`) and audit noun phrases (`Audit patch 2`) before checking for coding loops, while positive edit directives still route to Builder.
- **Separating code authors from diff reviewers (`[cross-audit]` / `[triad-audit]`):** Routes authorized reviews to a separate model family (`forensic` via `cross_audit.forensic`, falling back to `architect` on exhaustion), overflows `max_prose_audit_rounds` (`2`) to `forensic` when healthy, and blocks in-place Builder -> Auditor model switches (`audit.model_switch_self_grade_denied`) so no model grades its own edits.
- **Preserving warm prompt caches (`swarm.cache_hysteresis_veto`):** Vetoes mid-task downward model switches on warm (`>= 64 KB`) worker transcripts so the provider never has to cold-rebuild warm prompt caches from scratch (override `[allow-stepdown]`; upward escalations remain allowed).

---

## Companion Workflow Protocols (`skills/`)

The runbooks under `skills/` are optional workflow protocols layered on top of the hook control plane. You can run `eutectic` purely as a silent hook guard, or pair it with these role-separated protocols:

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
    S2 --> S4["4. Gatekeeper / Cross-Audit\nIsolated --audit-packet --base auto"]
    S3 --> S3B["3b. Verifier Deliver\nDocs Sync & Atomic Commit"]
    S4 --> S3B
    S3B --> D["Shipped Artifact / Commit"]
```

- **Research & Audit Dyad ([`skills/research-dyad/SKILL.md`](skills/research-dyad/SKILL.md)):** Independent Round-0 problem framing and codebase/data X-ray, assumption inversion, effective source independence ($U_{\text{eff}} \ge 2$), quarantined `[q-scout]` external parsing, and mandatory `Unresolved Conflicts` + `Null / Reverted Trials` handoffs before code is written.
- **4-Stage Build & Verification Loop ([`skills/alloy-build/SKILL.md`](skills/alloy-build/SKILL.md)):** Role-separated `Spec -> Build -> Verify || Audit -> Deliver` pipeline with sequential-vs-parallel contingency gating, log redirection, read/test sandboxes, prompt-cache preservation, `--audit-packet --base auto`, and optional `[ratchet]` (`[locked-tests]`) inner-loop refinement.

---

## Architecture & Internals Deep Dive

*(Name note: in metallurgy, a eutectic is the specific multi-element composition that fuses at a lower energy threshold than any single constituent alone. Here, the package binds complementary model roles to deterministic lifecycle guards inside the harness rather than behind a stateless HTTP proxy.)*

### Parent Context-Size Limits & Analytical Token Accounting (`guards.py`)

Running a $K$-turn inline edit-test-fix loop inside a mature parent session (context $C_0 \approx 250{,}000$ tokens on a `1 MB` transcript, growing by $\Delta C$ per turn) triggers premature context compaction and rebills the entire parent history on every turn. Capping heavy (`>= 1 MB`) Architect transcripts to `1` parallel surgical batch (`<= 4` code files; lean `< 1 MB` threads allow `<= 2` batches / `<= 5` code files) while giving documentation files (`.md`, `.mdx`, `.rst`, `.txt`) an independent budget (`<= 10` doc files across `<= 2` batches) moves multi-file edits into a fresh `Builder` worker starting from a compact spec ($C_{\text{spec}} \ll C_0$). Under this analytical billing model:

$$T_{\text{monolith}}(K) = K C_0 + \frac{K(K-1)}{2}\Delta C \quad \text{vs.} \quad T_{\text{Architect}}^{\text{routed}} \approx 2 C_0 + \Delta C_{\text{diff}}$$

| Sequential Build Turns ($K$) | Parent Context ($C_0$) | Per-Turn Growth ($\Delta C$) | Monolithic Architect Input Tokens | Routed Architect Input Tokens | Flagship Token Reduction |
|---:|---:|---:|---:|---:|---:|
| `10` | `250k` | `8k` | `2.86M` | `~510k` | **`5.6x`** |
| `16` | `250k` | `8k` | `4.96M` | `~510k` | **`9.7x`** |
| `20` | `250k` | `10k` | `6.90M` | `~515k` | **`13.4x`** |

### Dynamic Rate-Limit & Cost-Envelope Governance (`quota.py`)

`quota.py` polls authoritative `transcript_full.jsonl` evidence before `5h` Language Server RPC: `swarm(action="models")` weekly snapshots, live `[quota]` low-quota warnings (`<pct>% remaining, resets at <ISO>`), `<SYSTEM_MESSAGE>` third-party `429` alerts (`until <ISO>` / `Resets in <duration>`), and `Swarm Worker (<name>)` HTTP `429` crashes attributed via `worker_roster.json`. Separating cache TTL `ts` from transcript watermarks `step_ts`/`error_ts` prevents the `PostToolUse` 100-300 ms JSONL disk-flush race. Under severe Builder quota burn ($u \ge 0.25$ remaining window and $q_{\text{rem}} < 0.50 u$), `effective_builder_xhigh_floors()` raises Tier B's threshold smoothly via `pace_deficit_gamma = 0.35` (`dyn_sub = f_min + 0.35 * (0.50 * u - q_rem)`) while keeping Tier A on the `0.02` fast lane:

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

### Tri-Harness Adapters & Configuration Precedence (`adapters.py`, `guards.py`, `config.py`)

`adapters.py` auto-detects **Claude Code** (`PreToolUse`/`PostToolUse` snake_case -> `hookSpecificOutput.updatedInput`), **Google Antigravity** (`PreToolUse`/`PostToolUse` camelCase), and **Gemini CLI** (`BeforeTool`/`AfterTool`/`BeforeToolSelection` via `handle_gemini_cli_payload()`). `resolve_transcript_path()` resolves `agentTranscriptPath` > `transcriptPath` > `transcript_path` > `agent_transcript_path` with path-traversal-safe `conversationId`/`session_id` fallback into `EUTECTIC_BRAIN_DIR` (falling back to `MODEL_ROUTER_BRAIN_DIR`), while `USER_INPUT`/`USER_EXPLICIT` root-parent protection prevents user prompts quoting worker tags from triggering worker-only guards.

Configuration merges deterministically in ascending priority, validates `"exclusivity"` (`"architect-builder-only"` / `"architect-builder-code"`), `"preset"`, and top-level keys (surfacing `config_warnings` in `--explain`), and inherits main-repo `.agents/*` configs across linked git worktrees:
1. Built-in defaults (`RouterConfig.default()`), auto-selecting `preset="claude-code"` on Claude Code payloads and `preset="antigravity"` on Antigravity/Gemini CLI payloads.
2. Global overrides: `$EUTECTIC_CONFIG_PATH` (fallback `$MODEL_ROUTER_CONFIG_PATH` / `$AGY_ROUTER_CONFIG_PATH`), else `$PLUGIN_DATA/{alloy,model-router,eutectic}.json`, `~/.config/{model-router,eutectic}/`, and `~/.gemini/config/{alloy,model-router,eutectic}.json`.
3. Workspace overrides: main-repo `.agents/{alloy,model-router,eutectic}.json` (in linked worktrees) followed by ancestor `.agents/{alloy,model-router,eutectic}.json` walking upward to `.git` (later filenames win: `alloy.json` < `model-router.json` < `eutectic.json`).

Ready-to-copy templates live in [`examples/`](examples/):
- [`examples/claude-code-settings.example.json`](examples/claude-code-settings.example.json): Drop-in Claude Code `.claude/settings.json` hook registration for standalone `eutectic`.
- [`examples/claude-code-suite-settings.example.json`](examples/claude-code-suite-settings.example.json): Single-command Claude Code `.claude/settings.json` registration wiring `hooks/suite_dispatch.py` to run all five control-plane plugins in one Python interpreter (`--skip-root-stage` is available when a global plugin already runs one stage on root sessions while workspace hooks govern workers).
- [`examples/workspace-eutectic.example.json`](examples/workspace-eutectic.example.json): Workspace keyword, role-slot, and threshold overrides.
- [`examples/multi-provider.example.json`](examples/multi-provider.example.json): Cross-vendor `o3` / `gemini-2.5-pro` / `claude-sonnet-4-5` / `gemini-2.5-flash` preset.

### Read/Test Sandboxes, Context Hygiene, AST Audit Packets & Replay (`guards.py`, `audit_packet.py`, `replay.py`)

- **Least-privilege read-only & locked-test sandboxes (`worker.readonly_pola_denied`, `worker.test_lock_denied`):** `[scout]`, `[q-scout]`/`[scout-low]`, `[cross-audit]`, `[triad-audit]`, and isolated `[architect]` review workers are blocked from workspace edits and mutating shell commands (override `[allow-worker-edit]`; `/brain/` and artifact writes remain allowed). `[locked-tests]`/`[ratchet]` builders are blocked from modifying tests, `conftest.py`, `prepare.py`, `autoresearch*.sh`, and `benchmarks/` (override `[allow-test-edit]`) so they cannot weaken tests to get a green build.
- **Role-calibrated worker horizons, bounded extensions & edit-loop circuit breakers (`worker.context_horizon_exceeded`, `worker.hard_horizon_exceeded`, `trajectory.edit_mismatch_loop`):** Workers cap turns across edits, shell, and `READ_TOOLS` by role (`20` scouts, `24` auditors/forensic, `25` verifiers/grunts, `50` builders/dyad; plus a `2.5 MB` transcript byte cap and `220K` live prompt-context token cap). Passing `[allow-long-worker]` grants a bounded increment (`+25` turns / `+2.5 MiB` / `+40K` prompt tokens) clamped at an un-bypassable hard ceiling (`120` turns / `12 MiB` / `300K` prompt tokens, reset on `CHECKPOINT`). Repeated edit-target mismatches on the same file (`>= 2` consecutive misses) halt across all tiers until `read_file` refreshes the file, and lower-tier edit failure streaks trigger upward escalation (`trajectory.escalate_to_xhigh`). `[allow-inline]` bypasses parent inline edit caps only (never worker sandboxes or horizons).
- **Duplicate-read dedup, deadlock prevention & anti-polling (`read.unchanged_duplicate_denied`, `swarm.wait_*_denied`, `executor.task_status_poll_denied`):** Re-reads `> 160` lines of unchanged `>= 8 KB` files within `20` turns are denied with zero disk writes (skipping trailing in-flight planner rows and failed reads; override `[allow-reread]`). Same-turn `swarm(add)+swarm_wait` calls (`swarm.wait_same_turn_add_denied`) and `swarm_wait` calls with zero active working workers (`swarm.wait_without_active_worker_denied`, override `[allow-empty-wait]`) are denied to prevent silent coordinator deadlocks, alongside standing monitors (`swarm.polling_monitor_denied`), polling `schedule` timers (`executor.polling_schedule_denied`), and `> 2` consecutive or `> 4` sliding-window `manage_task(Action="status")` polls (`executor.task_status_poll_denied`).
- **Isolated AST diff audit packets (`audit_packet.py`, `alloy.py`):** Blocks audit `fork`/`resume`, embedded Builder rationales, red builds (`audit.unverified_red_build_denied`), and pre-build spec-audit loops (`max_spec_audit_rounds = 2` -> `audit.spec_audit_loop_denied`). `--base auto` resolves branch merge-base / `HEAD~1` / `HEAD`, embeds bounded AST enclosing Python symbol bodies (`changed_symbol_bodies`), and emits static test-tampering warnings (`exploit_warnings`).
- **Read-only JSONL transcript replay (`replay.py`):** `eutectic --replay <dir>` streams historical Claude Code and Antigravity JSONL transcripts purely in memory to compute routing distributions, `frontier_offload_fraction`, role-slot concentration (`max_slot_share`), and prevented-hazard counters.

### Cloud CI/CD, JSONL Telemetry & MCP Interoperability

Because `eutectic` targets the Python 3.9+ standard library with zero third-party packages (`dependencies = []`, `21,655` `src/eutectic` LOC, `mypy --strict` across `11` canonical modules + `11` compat shims), the same hook shims and CLI entrypoints run across local macOS/Linux/Windows shells, containerized CI/CD runners (`GitHub Actions`, `Azure DevOps`, `Docker`), and alongside `MCP` tool servers:

- **MCP Tool-Server Coexistence:** `.claude/settings.json` matchers (`.*swarm.*`) and `hooks/suite_dispatch.py` govern MCP-backed swarm/orchestration tools in-process, including deadlock guards on `swarm_wait`.
- **Structured JSONL Telemetry & Counterfactual Replay:** Consumes Claude Code and Antigravity `JSONL` transcripts for quota sensing, context-size accounting, and read-only `--replay --json` audits, and emits machine-readable `--audit-packet --json` payloads for automated CI/CD review gates.
- **Single-Interpreter Suite Dispatch (`hooks/suite_dispatch.py`):** Composes all five control-plane packages (`git-ledger-rotate`, `ast-merge-gate`, `execution-governor`, `epistemic-hooks`, `eutectic`) in one Python process, avoiding repeated cold interpreter startup across tool calls.

### Repository Layout & Verification

```text
eutectic/
├── src/eutectic/         # Pure-stdlib control plane (adapters, alloy, audit_packet, cli, config, guards, quota, replay, text)
├── src/model_router/     # Thin typed backward-compatibility re-export shim
├── hooks/                # Executable shims: eutectic_hook.py, model_stack_router.py (compat), and suite_dispatch.py
├── skills/               # Optional workflow runbooks (research-dyad, alloy-build)
├── rules/                # Compact always-on plugin operating rules (AGENTS.md, <= 7,000 bytes)
├── examples/             # Drop-in Claude Code, workspace override, and multi-provider JSON templates
├── assets/               # SVG header, emblem, favicon & 1280x640 OpenGraph preview
├── benchmarks/           # Latency & replay harnesses (bench_router.py, bench_suite_dispatch.py)
├── tests/                # 183 stdlib unittest / pytest tests covering routing, quota, sandboxes, guards, replay & audit packets
└── docs/                 # ARCHITECTURE.md (module topology, tri-harness adapters & state machines)
```

```bash
python3 -m compileall -q src hooks benchmarks tests
python3 -m unittest discover -s tests -v
mypy --strict src
ruff check src tests benchmarks hooks
python3 benchmarks/bench_router.py --assert-p50-ms 5.0 --assert-p99-ms 25.0
python3 benchmarks/bench_suite_dispatch.py --assert-replay --assert-p50-ms 5.0 --assert-p99-ms 25.0
```

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full module topology, tri-harness hook-adapter contract, top-down routing cascade, negation-safe scrubbing rules, and `PostToolUse` JSONL disk-flush race sequence diagram.

---

## Composable Control-Plane Suite ([`github.com/lusignan`](https://github.com/lusignan))

*Suite total: `61,706` canonical `src/` LOC across `49` `.py` modules and `410` stdlib unit tests (`0` third-party dependencies).*

| Package | Hook Lifecycle Boundary | What It Enforces (`0` LLM Tokens) | Median Latency & Tests |
|---|---|---|---|
| **[`eutectic`](https://github.com/lusignan/eutectic)** | `PreToolUse` / `PostToolUse` / `BeforeTool` | Configurable multi-model routing, prompt-cache preservation, bounded worker horizons, read/test sandboxes, isolated AST diff audits & JSONL replay | `0.264 ms` median · `183` tests |
| [`ast-merge-gate`](https://github.com/lusignan/ast-merge-gate) | `PreToolUse` / `BeforeTool` / Merge CLI | Docstring-invariant AST symbol diffing, mock-aware reverse test selection, test-tampering guard & isolated `git worktree` trial merges | `1.225 ms` median (`<25 ms` gate) · `49` tests |
| [`epistemic-hooks`](https://github.com/lusignan/epistemic-hooks) | `PreToolUse` / `PostToolUse` / `Stop` / CI | Holdout-directory locks, `git reset`-proof multi-trial hurdles, stdout numeric/citation provenance checks & 15-check Git eval auditing | `0.430 ms` median · `94` tests |
| [`execution-governor`](https://github.com/lusignan/execution-governor) | `UserPromptSubmit` / `PreToolUse` / `Stop` | Cross-repo `fcntl`/`msvcrt` CPU/RAM lease broker, live memory (RSS) watchdog, SHA-256 preflight gate, trial/discard stall breaker & worktree port isolation | `0.146 ms` median · `52` tests |
| [`git-ledger-rotate`](https://github.com/lusignan/git-ledger-rotate) | `PreToolUse` / `BeforeTool` / `pre-commit` | Lossless `merge=union` ledger rotation preserving unmerged branch anchors, path-safe manifest checks & SHA-256 frozen-shard seals | `0.649 ms` hook median (`<15 ms` gate) · `32` tests |

---

## License

MIT (see [`LICENSE`](LICENSE)).
