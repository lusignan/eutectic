<p align="left">
  <a href="#readme"><img alt="eutectic" src="assets/logo-header.svg" height="60"></a>
</p>

Autonomous multi-agent coding sessions burn quota and lose accuracy when per-turn routers break warm prompt caches mid-task, bloated parent contexts run multi-file edit loops, or one model writes code and grades its own diff. **`eutectic`** (`v0.4.2`) is a zero-dependency Python 3.9+ stdlib `PreToolUse` / `PostToolUse` (`BeforeTool` / `AfterTool`) control plane with an optional C11 `AF_UNIX` socket CLI shim (`eutectic-shim`); `pip install` has zero third-party or C build dependencies and falls back cleanly to pure Python. It enforces configurable multi-model routing (`Architect` / `Builder` / `Fast Verifier`), prompt-cache preservation, read and test sandboxes, Turn-1 delta token horizons, per-pool transient `429` failover, separate-model diff review, and cumulative-intelligence verification using **`0` LLM tokens**. Median (p50) latency is **`0.292 ms`** in the warm embedded SDK, **`2.455 ms`** across all 5 stages through the optional C11 socket client and persistent daemon CLI, and **`56.125 ms`** for a cold standalone Python CLI invocation.

<p align="left">
  <a href="https://github.com/lusignan/eutectic/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/lusignan/eutectic/ci.yml?branch=main&style=flat-square&label=ci&labelColor=1E292D&color=9FBBCD" alt="CI"></a>
  <a href="#quickstart-and-custom-routing"><img src="https://img.shields.io/badge/harnesses-Claude%20Code%20%7C%20Antigravity%20%7C%20Gemini%20CLI-9FBBCD?style=flat-square&labelColor=1E292D" alt="Harnesses: Claude Code | Antigravity | Gemini CLI"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.9%2B-9FBBCD?style=flat-square&labelColor=1E292D" alt="Python 3.9+"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/dependencies-0%20(stdlib%20only)-9FBBCD?style=flat-square&labelColor=1E292D" alt="Zero Dependencies"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-9FBBCD?style=flat-square&labelColor=1E292D" alt="MIT License"></a>
</p>

Works out of the box with **Claude Code** (`Task` / `Agent` `updatedInput` role routing, parent edit caps, HTTP 429 capture), **Google Antigravity** (native plugin with `swarm` routing and dual-window quota tracking), **Gemini CLI** (`BeforeTool` / `AfterTool` / `BeforeToolSelection`), and any custom Python harness via `eutectic.decide()`.

---

## Benchmarks and runtime overhead

### Live end-to-end multi-agent benchmarks

1. **Multi-Phase Data Science & Research A/B (`4` Tasks x `3` Configurations = `12` Live Runs):** Evaluated end-to-end across four empirical modeling tasks with deliberate scientific traps (temporal-shift credit-default leakage, multiple-testing causal discovery across 40 candidate signals with decoy signals, strict-causality regime-shift forecasting, and literature-driven worst-group machine learning ablation replication):

| Configuration | Holdout Pass | Integrity Checks | Turns | Cache-Read Tokens | Flagship Tokens | Tool-Verified Report Numbers | Live Hook Blocks | Cost ($15/$75 per 1M Tokens) | Cost ($5/$25 per 1M Tokens) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Flagship Model Solo | 4/4 | 4/4 | 82 | 5,847,804 | 6,756,798 | 894/1,179 (75.83%) | 0 | $40.00 | $13.33 |
| Mid-Tier Model Solo | 4/4 | 4/4 | 108 | 9,815,701 | 0 | 943/1,455 (64.81%) | 0 | $11.04 | $9.00 |
| **Full Control Suite** | **4/4** | **4/4** | **123** | **4,133,506** | **0** | **425/425 (100.00%)** | **12** | **$5.35** | **$2.94** |

*Configurations and pricing: Flagship Model Solo (`gemini-4-carbon-high`) and Mid-Tier Model Solo (`gemini-4-neon-xhigh`) bind `eutectic`'s vendor-neutral flagship and mid-tier slots, while Full Control Suite dispatches 14 workers across `gemini-4-neon-high` scout/auditor (`49` turns) and `gemini-4-hydrogen-high/xhigh` builders (`74` turns). The `$15 / $75` per 1M tokens flagship rate schedule prices flagship, mid-tier, and economy at `$15 / $3 / $0.80` input and `$75 / $15 / $4` output per 1M tokens (`0.10x` cache reads). The `$5 / $25` per 1M tokens flagship rate schedule prices flagship, mid-tier-xhigh, mid-tier-high, and economy at `$5 / $2.50 / $1.25 / $0.30` input and `$25 / $12 / $10 / $2.50` output per 1M tokens (`0.10x` cache reads).*  
*Why `123` turns cost `7.5x` less (`$5.35` vs. `$40.00` at `$15 / $75` per 1M tokens) than `82` flagship turns: short, narrow-context mid-tier and fast worker threads avoid re-billing one growing flagship context window every turn.*

- **Spend and cache-read reduction at `4/4` holdout accuracy:** **`-86.6%` (`$15 / $75` per 1M tokens) / `-77.9%` (`$5 / $25` per 1M tokens)** vs. Flagship Model Solo (`0` vs. `6,756,798` flagship tokens) and **`-51.5%` (`$15 / $75` per 1M tokens) / `-67.3%` (`$5 / $25` per 1M tokens)** vs. Mid-Tier Model Solo (`-57.9%` cache-read tokens).
- **Epistemic provenance:** **`425/425` (`100.00%`)** tool-verified report numbers (`0` ungrounded, `0` holdout peeks, `0` AST test tampering) versus `285` ungrounded figures on Flagship Model Solo and `512` ungrounded figures on Mid-Tier Model Solo.

2. **SWE-bench Verified 6-Task Coding Pilot (`4` Configurations, Exact 19-Worker Accounting):** Running `eutectic` `cost-optimal` routing with live child-worker hooks across the deterministic sample (sampled with `seed=20260401` from `princeton-nlp/SWE-bench_Verified` `test` split, disjoint from prior evaluation sets: `3` repositories x `2` tasks across Django, SymPy, and pytest, with `3` hard `1-4h` and `3` medium `15m-1h` tasks) matched **`5/6` resolved (`13/14` fail-to-pass, `451/451` pass-to-pass)** against Flagship Model Solo (`5/6`) and Mid-Tier Model Solo (`5/6`) at **`0` flagship tokens** (vs. `4,761,059` on Flagship Model Solo) and **`0` `ast-merge-gate` test-integrity exploits** (vs. `3` on Flagship Model Solo and `5` on Mid-Tier Model Solo). Spend was **`$13.45` (`$15 / $75` per 1M tokens) / `$6.51` (`$5 / $25` per 1M tokens)** (`-63.5%` / `-78.5%` vs. Mid-Tier Model Solo at `$36.82` / `$30.28`, `-23.4%` vs. Flagship Model Solo at `$17.55` on `$15 / $75` per 1M tokens, and `+11.3%` at `$5.85` on `$5 / $25` per 1M tokens due to multi-worker handoff turns on short single-bug tasks).

---

## Quickstart and custom routing

### 1. Install (`pip` or `uv`, zero runtime dependencies)

```bash
git clone https://github.com/lusignan/eutectic.git && cd eutectic
pip install -e .   # or: uv tool install .
```

### 2. Customizing multi-model routing rules (`.agents/eutectic.json`)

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
  "light_grunt_keywords": ["format_headers", "release_notes.md"],
  "plumbing_grunt_keywords": ["scripts/export_", "crud_helpers.py"],
  "core_code_build_keywords": ["src/engine/", "solver.py"]
}
```

How those rules fire in practice (verified with `eutectic --explain --harness claude-code`):
- **Routine coding and plumbing -> medium or fast tier:** Subagent briefs matching `plumbing_grunt_keywords` (such as `scripts/export_` or `crud_helpers.py`) route via `grunt.heuristic` to `models.grunt_high` (`sonnet` under `claude-code`, `claude-sonnet-5-5-high` under `antigravity`, `claude-sonnet-4-5` under `multi-provider`), while `[builder-high]` briefs route via `carbon.coding_loop_redirect` to `models.builder_high` (`sonnet`, `gemini-4-neon-high`, or `gemini-2.5-pro`), and light mechanical/commit work routes to `models.grunt_low` (`haiku`, `claude-sonnet-5-5-low`, or `claude-haiku-4-5`), protecting frontier quota without weakening code edits.
- **Pure mechanical and commit work -> fast tier (`haiku`):** Subagents tagged `[grunt-low]` (or matching `light_grunt_keywords` such as `release_notes.md` with no imperative code-building verbs) route directly to `haiku` (`grunt.explicit_tag` / `grunt.heuristic`).
- **Core algorithms and architecture -> frontier tier (`opus`):** Briefs touching `src/engine/` or `solver.py` automatically upgrade to `models.builder_xhigh` (`default.alloy_classify`), even if a caller requested `haiku`.
- **Cross-vendor routing:** Set `"preset": "multi-provider"` (see [`examples/multi-provider.example.json`](examples/multi-provider.example.json)) to route across `o3`, `gemini-2.5-pro`, `claude-sonnet-4-5`, `claude-haiku-4-5`, `gemini-2.5-flash`, and `claude-opus-4-6`.

### 3. Verify rules, run the daemon, and inspect packets from your shell

Test routing rules or pipe raw Claude Code hook JSON directly into `stdin`:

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

Audit historical Claude Code or Google Antigravity JSONL transcripts read-only (zero writes against live router state) or generate an isolated AST diff audit packet stripped of Builder chat history:

```bash
eutectic --replay ~/.claude/projects --max-files 100
eutectic --replay ~/.gemini/antigravity/brain --preset antigravity --json

eutectic --audit-packet --base auto --spec docs/spec.md \
  --verify-cmd "python3 -m unittest discover -s tests -q"
```

Manage the persistent `AF_UNIX` socket daemon (`eutectic-shim` + `FramedSuiteDaemon`) and run cumulative-intelligence CLI commands directly:

```bash
# Start or stop the persistent 5-stage socket daemon (compiles eutectic-shim automatically)
eutectic --ensure-daemon --json
eutectic --shutdown-daemon --json

# Compile a 2-hop AST closure context packet for a repository and issue
eutectic --compile-packet /path/to/repo --issue "Fix Codec.encode_item round-trip mismatch" --json

# Resolve a blinded cross-family disagreement or {"cases": [...]} batch file in 1 probe (< 30 s)
eutectic --resolve-dyad /path/to/disagreement.json --json

# Inspect exact Fraction lifecycle cost totals and registered certified procedures
eutectic --lifecycle-ledger /path/to/repo --json
eutectic --procedures --cwd /path/to/repo --json
```

### 4. Register in Claude Code, Google Antigravity, and Gemini CLI

**Claude Code (`.claude/settings.json`):** Register `hooks/eutectic_hook.py` (or `hooks/suite_dispatch.py` to run all five control planes in one interpreter, or invoke the compiled `eutectic-shim` binary after `eutectic --ensure-daemon` for `2.484 ms` p50 round-trips). Full templates live in [`examples/`](examples/):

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

**Gemini CLI (`.gemini/settings.json`):** Wire `hooks/eutectic_hook.py` (or `hooks/suite_dispatch.py`) into `BeforeTool` and `AfterTool`. `detect_harness()` detects Gemini CLI payloads automatically:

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

## Deterministic hook overhead and session replay

### Deterministic hook latency across three transport tiers

Measured live on **Python 3.14.3 (`Darwin arm64`)** using the active interpreter (`sys.executable`) and an isolated `$HOME` across all installed stages (`227` unit tests, `27,053` canonical `src/eutectic/` LOC plus `530` LOC in `11` `src/model_router/` compatibility shim files, `mypy --strict` across `18` canonical `src/eutectic/` modules and `11` compatibility shims, **`0` LLM tokens** on the hook path). Three transport tiers match different host integration patterns:

1. **Warm embedded Python SDK (`eutectic.decide()` and `suite_dispatch.dispatch_payload()`):** In-process calls avoid subprocess startup. `eutectic.decide()` runs at **`0.292 ms` p50** (`0.501 ms` p95, `0.558 ms` p99, `3,739` ops/s across 7 router workloads in `benchmarks/bench_router.py`) and **`0.374 ms` p50** with per-call config resolution in the multi-stage harness. Running all 5 control-plane gates together through `dispatch_payload()` runs at **`1.387 ms` p50** (`1.762 ms` p95, `1.892 ms` p99, **`0.139 s` per 100 calls**, `736` ops/s, **`147.5x`** faster than 5 sequential cold CLI hooks in `benchmarks/bench_suite_dispatch.py`, and **`1.281 ms` p50**, `1.383 ms` p95, `3.427 ms` p99, `746` ops/s in `benchmarks/bench_cumulative_intelligence.py`).
2. **Compiled C11 socket client + persistent Unix socket daemon (`eutectic-shim` + `FramedSuiteDaemon` via `eutectic --ensure-daemon`):** Eliminates cold Python interpreter startup for CLI `command` hooks across **Claude Code, Google Antigravity, Gemini CLI** over a `0o700` owner-verified `AF_UNIX` socket with 4-byte length-prefixed JSON frames (up to `16 MiB` heap-buffered frames and a `10 s` timeout). Aggregate 5-stage CLI dispatch runs at **`2.455 ms` p50** (`2.915 ms` p95, **`3.055 ms` p99**, **`0.245 s` per 100 calls**, `398` ops/s), **`42.32x`** faster than cold Python 5-stage CLI (**`103.893 ms` p50** in the same benchmark workspace). Per-harness medians are **`2.484 ms`** (**Claude Code**), **`2.436 ms`** (**Google Antigravity**), and **`2.439 ms`** (**Gemini CLI**). On operational transport failures (daemon idle exit, stale socket, or timeout), `eutectic-shim` spills buffered stdin and `execvp`s a configured fallback command (`EUTECTIC_FALLBACK_CMD` or argv separator) or fails open with a stderr warning by default, while still failing closed on socket security validation errors or when `EUTECTIC_TRANSPORT_FAIL_CLOSED=1` is set.
3. **Cold standalone Python CLI (`hooks/eutectic_hook.py` and `hooks/suite_dispatch.py`):** Spawning one fresh Python subprocess per tool call runs at **`56.125 ms` p50** for standalone `eutectic_hook.py` (`57.037 ms` p95, `58.600 ms` p99, `18` ops/s in `bench_router.py`, and `56.213 ms` p50 in the multi-stage harness). Consolidating all 5 packages into one unified subprocess (`hooks/suite_dispatch.py`) runs at **`105.111 ms` p50** versus **`204.534 ms` p50** for 5 sequential standalone hooks (**`1.95x`** speedup, saving **`9.942 s`** per 100 tool calls).

| Transport Tier and Workload | Runs | Median (p50, ms) | p95 (ms) | p99 (ms) | 100 Calls (s) | Throughput or Speedup | LLM Tokens |
|---|---:|---:|---:|---:|---:|---|---:|
| Warm embedded SDK: 7-workload router (`eutectic.decide()`) | 2,000 | **0.292** | 0.501 | 0.558 | 0.029 | `3,739` ops/s | 0 |
| Warm embedded SDK: 5-gate unified (`dispatch_payload()`, daemon workspace) | 300 | **1.281** | 1.383 | 3.427 | **0.128** | `746` ops/s | 0 |
| Warm embedded SDK: 5-gate unified (`dispatch_payload()`, suite harness) | 2,000 | **1.387** | 1.762 | 1.892 | **0.139** | `736` ops/s (`147.5x` vs. 5 cold hooks) | 0 |
| **C11 socket client + daemon: 5-stage CLI aggregate (`eutectic-shim`)** | **100** | **2.455** | **2.915** | **3.055** | **0.245** | **`398` ops/s (`42.32x` vs. cold 5-stage CLI)** | **0** |
| Cold Python CLI: 1 standalone hook (`hooks/eutectic_hook.py`, router harness) | 20 | 56.125 | 57.037 | 58.600 | 5.613 | `18` ops/s | 0 |
| Cold Python CLI: 5-stage unified (`hooks/suite_dispatch.py`, daemon workspace) | 10 | 103.893 | 104.181 | 104.184 | 10.389 | Cold baseline for `eutectic-shim` | 0 |
| Cold Python CLI: 5-stage unified (`hooks/suite_dispatch.py`, suite harness) | 20 | 105.111 | 111.464 | 111.841 | 10.511 | `1.95x` vs. 5 sequential hooks (`-9.942 s` / 100 calls) | 0 |
| Cold Python CLI: 5 sequential standalone hooks | 20 | 204.534 | 232.106 | 242.092 | 20.453 | Sequential cold baseline | 0 |

*Benchmark scope: Measured on Python 3.14.3 (`Darwin arm64`, `0` LLM tokens) across `benchmarks/bench_router.py` (7 workloads, max warm p50 `0.496 ms`), `benchmarks/bench_suite_dispatch.py --require-all-stages --assert-replay` (5 installed control-plane stages: `git-ledger-rotate`, `ast-merge-gate`, `execution-governor`, `epistemic-hooks`, `eutectic`, with strictly monotonic medians `0.374 < 1.387 < 56.213 < 105.111 < 204.534 ms`), and `benchmarks/bench_cumulative_intelligence.py --assert-all` (`42.32x` speedup comparing `2.455 ms` C11 daemon CLI against `103.893 ms` cold Python CLI in the same isolated workspace, with per-harness medians `2.484 ms` Claude Code, `2.436 ms` Google Antigravity, and `2.439 ms` Gemini CLI).*

### Multi-agent session replay and policy outcomes (`eutectic --replay` + `decide()`)

Verified deterministically inside `benchmarks/bench_suite_dispatch.py --require-all-stages --assert-replay` against a temporary 2-session JSONL corpus (Claude Code and Google Antigravity workflows, `10` steps) paired with compliant controls (**`frontier_offload_fraction = 80.0%`**, `max_slot_share = 26.7%`, `tier_rewrites = (opus -> sonnet: 3, opus -> haiku: 2)`, `architect_coding_loop_redirects = 2`, **`0` LLM tokens**). Run `eutectic --replay <transcript-dir> --json` on local Claude Code or Google Antigravity JSONL logs to audit historical sessions read-only.

| Policy Check | Rule ID | Hazards Caught or Routed | False Positives on Valid Calls | LLM Tokens |
|---|---|---:|---:|---:|
| Mechanical subagent tier offload (`opus` -> `sonnet` / `haiku`) | `grunt.explicit_tag` / `grunt.heuristic` | 5/5 (100.0%) | 0/2 (0.0%) | 0 |
| Warm prompt-cache step-down vetoes (`>= 64 KB`) | `swarm.cache_hysteresis_veto` | 3/3 (100.0%) | 0/1 (0.0%) | 0 |
| Duplicate unchanged large-file re-reads (`> 160` lines, `>= 8 KB`) | `read.unchanged_duplicate_denied` | 3/3 (100.0%) | 0/4 (0.0%) | 0 |
| Bloated parent inline edit loops (`>= 1 MB`, `> 1` batch) | `parent_inline_edit_cap_blocks` | 3/3 (100.0%) | 0/6 (0.0%) | 0 |
| Self-grading and unisolated diff audits (forked chat, rationale, or model switch) | `audit.*_denied` | 5/5 (100.0%) | 0/2 (0.0%) | 0 |
| **Total session outcomes** | **`eutectic --replay` + `decide()`** | **19/19 (100.0%)** | **0/15 (0.0%)** | **0** |

---

## How hooks work on the wire (`0` LLM tokens)

Every hook invocation reads one JSON event from `stdin` and emits one deterministic JSON decision on `stdout` using pure Python standard library code.

### 1. Rewriting over-tiered subagent requests

When a root orchestrator spawns an `opus` subagent to stage files and create a git commit, `eutectic` intercepts the `PreToolUse` `Task` event and rewrites `model` to the fast tier while preserving every original `tool_input` field:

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

> **Google Antigravity output:** For a matching `swarm(action="add", ...)` hook payload under the default `antigravity` preset, `stdout` emits `{"decision": "allow", "overwrite": {"model": "claude-sonnet-5-5-low"}}`.

### 2. Blocking bloated parent edit loops with actionable recovery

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

## Role slots and model tiers

[`src/eutectic/alloy.py`](src/eutectic/alloy.py) maps every task class to vendor-neutral role slots so you can separate architecture and review, core implementation, and fast verification across presets or your own `.agents/eutectic.json`:

| Config Slot (`models.*`) | Role and Responsibility | `claude-code` Preset | `antigravity` Preset | `multi-provider` Preset |
|---|---|---|---|---|
| `architect` (alias `carbon`) | **Architect & Gatekeeper**: specs, causal and math derivations, research-dyad lead, final diff audit | `opus` | `gemini-4-carbon-high` | `o3` |
| `builder_xhigh` (alias `neon_xhigh`) | **Builder / 1M-Context Empirical Partner** *(Tier A/B)*: core implementation, numerical kernels, full-repo X-ray and ablations (rate-limit floors protect Tier A down to `2%`) | `sonnet` | `gemini-4-neon-xhigh` | `gemini-2.5-pro` |
| `builder_high` (alias `neon_high`) | **Builder / 1M-Context Empirical Partner** *(Tier C / `[scout]`)*: disposable `[scout]` digests (`scout.tag_high`), explicit `[builder-high]` / `[neon-high]`, and routine scoped tweaks | `sonnet` | `gemini-4-neon-high` | `gemini-2.5-pro` |
| `grunt_high` (alias `sonnet_high`) | **Fast Verifier / Grunt**: docs and ledger sync, HTML and CSV exports, compile, test, and guard sweeps | `sonnet` | `claude-sonnet-5-5-high` | `claude-sonnet-4-5` |
| `grunt_low` (alias `sonnet_low`) | **Fast Verifier / Grunt** *(light tier)*: linting, formatting, atomic commits (`[grunt-low]`, also offloaded under `"architect-builder-code"`) | `haiku` | `claude-sonnet-5-5-low` | `claude-haiku-4-5` |
| `failover_grunt_high` (alias `hydrogen_high`) | **Failover Verifier / Grunt**: automatic failover when primary verifier quota `<= 2%` | `haiku` | `gemini-4-hydrogen-high` | `gemini-2.5-flash` |
| `failover_grunt_low` (alias `hydrogen_low`) | **Failover Verifier / Grunt & Quarantined Scout**: automatic light failover plus `[q-scout]` / `[scout-low]` untrusted external extraction | `haiku` | `gemini-4-hydrogen-low` | `gemini-2.5-flash` |
| `forensic` (alias `opus`) | **Forensic & Cross-Audit Specialist**: gated open-ended root-cause debugging (`[forensic]` / `[opus]` or `< 1,800` chars), third-family `[cross-audit]` / `[triad-audit]` review, and healthy `max_prose_audit_rounds` overflow | `opus` | `claude-opus-5-5-high` | `claude-opus-4-6` |

*Note: The `antigravity` column lists Google Antigravity's internal harness pool aliases (such as `gemini-4-carbon-high`, `claude-sonnet-5-5-high`, and `claude-opus-5-5-high`), whereas `multi-provider` shows standard public vendor API model IDs that you can override in `.agents/eutectic.json`. Within Builder slots, Tier A/B (`builder_xhigh`) handles complex core builds, numerical kernels, and full-repo ablations, while Tier C (`builder_high`) handles disposable `[scout]` digests and routine scoped tweaks.*

---

## Top-down routing and cascade setup

`explain_swarm_route()` in [`src/eutectic/alloy.py`](src/eutectic/alloy.py) and [`src/eutectic/text.py`](src/eutectic/text.py) evaluates routing rules strictly top-down (`[architect-builder-only]` / `[architect-builder-code]` exclusivity -> explicit `[grunt]` / `[q-scout]` tags -> superseded legacy `argon` slot and Pareto-dominated fast-tier `hydrogen` (`hydrogen-xhigh`) slot rewrites -> untagged verifier heuristic -> Architect authorization vs. coding-loop redirect -> Builder, dyad, and `[scout]` upgrades -> quota exhaustion failover -> specialist and default classification) after cleaning prompt noise:

- **Code-span isolation (`mask_code_spans` / `strip_code_spans`):** Strips fenced code blocks and inline backticks while preserving byte offsets so a prompt like ``run pytest on `kalman_spec.py` `` routes cleanly to the fast verifier (`grunt.heuristic`) instead of misreading a filename as a build request.
- **Negation-safe scrubbing (`scrub_negated_coding_markers`):** Removes negated prohibitions (`do NOT call edit_file`) and audit noun phrases (`Audit patch 2`) before checking for coding loops, while positive edit directives still route to Builder.
- **Separating code authors from diff reviewers (`[cross-audit]` / `[triad-audit]`):** Routes authorized reviews to a separate model family (`forensic` via `cross_audit.forensic`, falling back to `architect` on exhaustion), overflows `max_prose_audit_rounds` (`2`) to `forensic` when healthy, and blocks in-place Builder -> Auditor model switches (`audit.model_switch_self_grade_denied`) so no model grades its own edits. When a genuine human turn carries a plain-English audit family override (`"use neon"`, `"use hydrogen"`, `"use gemini"`, `"use carbon"`, `"instead of opus/claude"`, or `"skip opus/claude"`, parsed outside code spans and negated clauses by `extract_audit_family_override()`), isolated `[cross-audit]` / `[triad-audit]` dispatches route directly via `cross_audit.human_family_override` without requiring internal bracket flags.
- **Zero-approval-friction turn windows and operating policy (`guards.py`, `rules/AGENTS.md`, `skills/alloy-build/SKILL.md`):** `infer_active_human_turn_input()` joins all genuine human messages since the last assistant `Stop` boundary across Claude Code, Google Antigravity, and Gemini CLI transcripts (never bleeding prior turns across a `Stop` boundary). Operating rules in [`rules/AGENTS.md`](rules/AGENTS.md) and [`skills/alloy-build/SKILL.md`](skills/alloy-build/SKILL.md) prohibit asking human users to type internal bracket flags (`[allow-parent-reads]`, `[allow-inline]`, `[allow-large-diff]`, `[allow-long-worker]`, `[primary-exhausted]`, `[opus-exhausted]`). Heavy parents offload reads automatically via `[scout]`, coordinators place worker-scoped flags directly in worker briefs when needed, and per-pool `429` cooldowns cascade automatically.
- **Preserving warm prompt caches (`swarm.cache_hysteresis_veto`):** Vetoes mid-task downward model switches on warm (`>= 64 KB`) worker transcripts so the provider never has to cold-rebuild warm prompt caches from scratch (override `[allow-stepdown]`, while upward escalations remain allowed).

---

## Optional extensions: AST context compiler, cross-wave memory, and 1-probe dispute resolution (v0.4.2)

`eutectic` runs standalone as a multi-model router and hook guard without enabling these optional modules. Beyond per-call routing and safety hooks, `v0.4.2` adds authenticated cross-wave curriculum storage, exact rational lifecycle accounting, 2-hop AST context compilation, blinded 1-probe disagreement and consensus-vs-null settlement, certified domain procedures with counterfactual causal auditing, and sub-millisecond elastic topology gating. Measured deterministically via `benchmarks/bench_cumulative_intelligence.py --assert-all` (`0` LLM tokens, **Python 3.14.3** on `Darwin arm64`):

| Mechanism | Evaluation Corpus | Baseline or Control | Verified Outcome | Efficiency or Safety Bound |
|---|---|---|---|---|
| Cross-wave curriculum memory and lifecycle accounting (`CurriculumStore`, `LifecycleLedger`) | 36 disjoint fresh tasks across Waves 0, 1, and 2 | Wave 0 cold heuristic: `5/12 (41.7%)` | Waves 1 and 2: **`12/12 (100.0%, +58.3 percentage points)`** | **`-89.00%`** marginal cost (`-83.19%` net with acquisition), `2 / 3 / 4`-task break-even |
| 2-hop AST context compiler and obligation memory (`ContextCompiler`, `StructuralObligationMemory`) | 20 multi-file dependency tasks (`1,500`-character source budget) | Okapi BM25 lexical search: `5/20 (25.0%)` full-hit (`62.5%` site recall) | **`20/20 (100.0%)`** full-hit (**`100.0%`** call-site recall) | **`5.79x`** token compression (`350.0` vs. `2,025.0` average tokens, `82.7%` pruned), focus `<= 240` tokens (`126` peak) |
| Blinded 1-probe disagreement and consensus settlement (`DisagreementResolver`) | 10 cross-family disputes across 4 contrast modes | Multi-turn prose debate | **`10/10 (100.0%)`** settled in 1 probe | `24.67 ms` benchmark wall time, `12.0 s` peak probe budget (`< 30 s` ceiling), `10/10` premature reveals blocked |
| Certified procedures and counterfactual audit (`ProcedureLibrary`, `causal_audit()`) | 13 domain tasks + 3 corrupt solvers + 5 spurious fixes | Unchecked solver reuse and coincidental fixes | **`13/13 (100.0%)`** verified, **`5/5 (100.0%)`** spurious fixes rejected | `3/3` corrupt solvers rejected and auto-retired, `0` non-causal admissions |
| Elastic topology gating (`evaluate_elastic_topology()`) | 10 edits (5 local single-file, 5 coupled cross-module) | Unconditional multi-worker branching | **`10/10 (100.0%)`** local vs. coupled routing accuracy | **`0.0332 ms` p50** (`0.1250 ms` p99), **`50.0%`** worker spawns avoided, **`25.91%`** session cost cut |

*Scope and pricing: This table reports deterministic corpus and mechanism benchmarks (`benchmarks/bench_cumulative_intelligence.py`, `0` LLM tokens) that verify storage seals, AST recall, settlement invariants, and exact `fractions.Fraction` token-profile economics, distinct from the live multi-agent API runs in the first section. All cost calculations apply both **`$15 / $75` per 1M tokens** (`$15` input, `$75` output) and **`$5 / $25` per 1M tokens** (`$5` input, `$25` output) schedules with `1.25x` cache-write and `0.10x` cache-read weighting.*

- **Cross-wave curriculum memory and exact amortization (`store.py`, `economics.py`):** `CurriculumStore` seals each proposal wave with a chained HMAC-SHA256 envelope (`seal_wave()` -> `ingest_verified_wave()`, rejecting replays and disk tampering). Across 36 disjoint fresh tasks, accuracy rises from Wave 0 `5/12 (41.7%)` to `12/12 (100.0%, +58.3 percentage points)` in Waves 1 and 2. Exact `Fraction`-based accounting in `LifecycleLedger` (`UNITS_PER_USD = 2,000,000,000`) measures **`-89.00%`** marginal per-task cost reduction and **`-83.19%`** net cost reduction including acquisition overhead (`$0.6885 -> $0.0757` per task plus `$0.9600` acquisition at `$15 / $75` per 1M tokens, or `$0.2295 -> $0.0253` per task plus `$0.3200` acquisition at `$5 / $25` per 1M tokens), breaking even in **`2 / 3 / 4` tasks** under `0% / 25% / 50%` net-saving hurdles. `should_demote_artifact()` automatically retires and short-circuits low-precision and negative ROI artifacts while retaining healthy ones.
- **2-hop AST context compilation and deduplicated focus memory (`compiler.py`):** `ContextCompiler` traces 2-hop call graphs, MRO inheritance edges, shared attributes, and conjugate verb pairs (`encode`/`decode`, `load`/`dump`, `acquire`/`release`) to pack bounded source and test packets. Across 20 multi-file software-engineering tasks, it hits **`20/20 (100.0%)`** full-hit recall (`100.0%` call-site recall) versus Okapi BM25 lexical search at `5/20 (25.0%)` full-hit (`62.5%` call-site recall), compressing prompts by **`5.79x`** (`350.0` vs. `2,025.0` average tokens, `82.7%` pruned). `StructuralObligationMemory.project_focus()` enforces a hard `<= 240`-token budget (`126` peak tokens observed) with `100.0%` repeat-turn SHA-256 deduplication across all 4 structural signatures.
- **Blinded 1-probe `< 30 s` disagreement and consensus settlement (`dyad.py`):** `DisagreementResolver` replaces multi-round prose debate between `claude` and `gemini` with blinded SHA-256 commit/reveal (`seal()`), selects the cheapest opposite-sign probe under `30 s`, and settles `10/10 (100.0%)` test disputes in one probe across `difference`, `balance`, `concentration`, and `paired_median` contrast modes (`24.67 ms` benchmark wall time, `12.0 s` max probe budget, `10/10` premature reveals and duplicate settlements blocked). In `v0.4.1`, `register_null_baseline()` and `allow_consensus=True` also let blinded cross-family proposals that agree on direction settle empirically against an opposing `null_baseline` in one probe, and `eutectic --resolve-dyad` accepts both single-case payloads and multi-case `{"cases": [...]}` batch settlement files.
- **Certified domain procedures and counterfactual causal auditing (`certificates.py`, `_cert_solvers.py`):** `ProcedureLibrary` pairs deterministic solvers with independent verifiers across `modular_roots` (`5/5`), `affine_floor` (`4/4`), and `poly_basis` (`4/4`) for **`13/13 (100.0%)`** verified execution, clean abstention on unknown domains, and `3/3` corrupt-solver rejections with automatic retirement. Counterfactual `causal_audit()` rejects **`5/5 (100.0%)`** spurious fixes while admitting `4/4` true causal dependencies (`0` non-causal admissions).
- **Elastic topology gating (`alloy.py`):** `evaluate_elastic_topology()` scores AST file fan-out, cross-file references, shared-state siblings, and recent failure dispersion at **`0.0332 ms` p50** (`0.1250 ms` p99 across `1,000` runs). It routes `5/5` local edits to a single-worker fast path and `5/5` coupled edits to a probe branch (`10/10 = 100.0%`), avoiding **`50.0%`** of unnecessary worker spawns and cutting total session cost by **`25.91%`** (`$1.3144` saved at `$15 / $75` per 1M tokens, `$0.4381` at `$5 / $25` per 1M tokens).

---

## Companion workflow protocols (`skills/`)

The runbooks under `skills/` are optional workflow protocols layered on top of the hook control plane. You can run `eutectic` purely as a silent hook guard, or pair it with these role-separated protocols:

```mermaid
flowchart LR
    H1["Claude Code Hook\nPreToolUse / PostToolUse"] --> AD["Tri-Harness Adapter\nadapters.py"]
    H2["Google Antigravity Hook\ntoolCall / overwrite"] --> AD
    H3["Gemini CLI Hook\nBeforeTool / AfterTool"] --> AD
    AD --> Q{"Spec Locked?"}
    Q -- "No (Research & Audit Dyad)" --> CD["Blinded Round-0\nArchitect Prior || 1M X-Ray"]
    CD -- "Cross-Exam (U_eff >= 2)" --> RT["Architect Red-Team\nLeakage & Subgroup Audit"]
    RT -- "Unresolved" --> CD
    RT -- "Verified" --> S1["1. Architect Spec\nLocked Math, Conflicts & Null Trials"]
    Q -- "Yes (4-Stage Build Loop)" --> S1
    S1 --> S2["2. Builder + Canary\nIsolated Build (Optional [locked-tests])"]
    S2 --> S3["3. Fast Verifier Sweep\nParallelized Tests & Guards (with Failover)"]
    S2 --> S4["4. Gatekeeper / Cross-Audit\nIsolated --audit-packet --base auto"]
    S3 --> S3B["3b. Verifier Deliver\nDocs Sync & Atomic Commit"]
    S4 --> S3B
    S3B --> D["Shipped Artifact / Commit"]
```

- **Research & Audit Dyad ([`skills/research-dyad/SKILL.md`](skills/research-dyad/SKILL.md)):** Independent Round-0 problem framing and codebase or data X-ray, assumption inversion, effective source independence ($U_{\text{eff}} \ge 2$), quarantined `[q-scout]` external parsing, and mandatory `Unresolved Conflicts` + `Null / Reverted Trials` handoffs before code is written.
- **4-Stage Build & Verification Loop ([`skills/alloy-build/SKILL.md`](skills/alloy-build/SKILL.md)):** Role-separated `Spec -> Build -> Verify || Audit -> Deliver` pipeline with sequential-vs-parallel contingency gating, log redirection, read and test sandboxes, prompt-cache preservation, `--audit-packet --base auto`, and optional `[locked-tests]` inner-loop refinement.

---

## Architecture and internals deep dive

*(Name note: in metallurgy, a eutectic is the specific multi-element composition that fuses at a lower energy threshold than any single constituent alone. Here, the package binds complementary model roles to deterministic lifecycle guards inside the harness rather than behind a stateless HTTP proxy.)*

### Parent context-size limits and analytical token accounting (`guards.py`)

Running a $K$-turn inline edit-test-fix loop inside a mature parent session (context $C_0 \approx 250{,}000$ tokens on a `1 MB` transcript, growing by $\Delta C$ per turn) triggers premature context compaction and rebills the entire parent history on every turn. Capping heavy (`>= 1 MB`) Architect transcripts to `1` parallel surgical batch (`<= 4` code files, while lean `< 1 MB` threads allow `<= 2` batches and `<= 5` code files) while giving documentation files (`.md`, `.mdx`, `.rst`, `.txt`) an independent budget (`<= 10` doc files across `<= 2` batches) moves multi-file edits into a fresh `Builder` worker starting from a compact spec ($C_{\text{spec}} \ll C_0$). Under this analytical billing model:

$$T_{\text{monolith}}(K) = K C_0 + \frac{K(K-1)}{2}\Delta C \quad \text{vs.} \quad T_{\text{Architect}}^{\text{routed}} \approx 2 C_0 + \Delta C_{\text{diff}}$$

| Sequential Build Turns ($K$) | Parent Context ($C_0$) | Per-Turn Growth ($\Delta C$) | Monolithic Architect Input Tokens | Routed Architect Input Tokens | Flagship Token Reduction |
|---:|---:|---:|---:|---:|---:|
| `10` | `250k` | `8k` | `2.86M` | `~510k` | **`5.6x`** |
| `16` | `250k` | `8k` | `4.96M` | `~510k` | **`9.7x`** |
| `20` | `250k` | `10k` | `6.90M` | `~515k` | **`13.4x`** |

### Dynamic rate-limit and cost-envelope governance (`quota.py`)

`quota.py` polls authoritative `transcript_full.jsonl` evidence before `5h` Language Server RPC: `swarm(action="models")` weekly snapshots, live `[quota]` low-quota warnings (`<pct>% remaining, resets at <ISO>`), `<SYSTEM_MESSAGE>` third-party `429` alerts (`until <ISO>` / `Resets in <duration>`), and `Swarm Worker (<name>)` HTTP `429` crashes attributed via `worker_roster.json`. Separating cache TTL `ts` from transcript watermarks `step_ts`/`error_ts` prevents the `PostToolUse` 100-300 ms JSONL disk-flush race. In `v0.4.1`, per-pool transient `429` cooldowns (`transient_429_cooldown_seconds = 900.0`, `TRANSIENT_429_POOLS`: `claude-opus`, `claude-sonnet`, `claude-haiku`, `gpt`, `gemini`) isolate each model pool without falsely tripping sibling pools, survive `100%` `swarm(models)` snapshots until the `900s` window expires, and drive an automatic **`Opus -> Sonnet -> Architect`** (`forensic -> grunt_high -> architect`) failover cascade on `[cross-audit]`, `[triad-audit]`, `[forensic]`, and stored Auditor switches without manual flags. Under severe Builder quota burn ($u \ge 0.25$ remaining window and $q_{\text{rem}} < 0.50 u$), `effective_builder_xhigh_floors()` raises Tier B's threshold via `pace_deficit_gamma = 0.35` (`dyn_sub = f_min + 0.35 * (0.50 * u - q_rem)`) while keeping Tier A on the `0.02` fast lane:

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

### Tri-harness adapters and configuration precedence (`adapters.py`, `guards.py`, `config.py`)

`adapters.py` auto-detects **Claude Code** (`PreToolUse`/`PostToolUse` snake_case -> `hookSpecificOutput.updatedInput`), **Google Antigravity** (`PreToolUse`/`PostToolUse` camelCase), and **Gemini CLI** (`BeforeTool`/`AfterTool`/`BeforeToolSelection` via `handle_gemini_cli_payload()`). `resolve_transcript_path()` resolves `agentTranscriptPath` > `transcriptPath` > `transcript_path` > `agent_transcript_path` with path-traversal-safe `conversationId`/`session_id` fallback into `EUTECTIC_BRAIN_DIR` (falling back to `MODEL_ROUTER_BRAIN_DIR`). In `v0.4.1`, `_inspect_transcript_role()` preserves root-coordinator classification across `USER_INPUT`/`USER_EXPLICIT` turns, `CHECKPOINT` compactions, and `enter_plan_mode` plan-review rows so root coordinators quoting worker tags never trigger worker-only guards, while `/btw` `<side_question>` threads are exempt from parent read-offload caps.

Configuration merges deterministically in ascending priority, validates `"exclusivity"` (`"architect-builder-only"` / `"architect-builder-code"`), `"preset"`, and top-level keys (surfacing `config_warnings` in `--explain`), and inherits main-repo `.agents/*` configs across linked git worktrees:
1. Built-in defaults (`RouterConfig.default()`), auto-selecting `preset="claude-code"` on Claude Code payloads and `preset="antigravity"` on Google Antigravity and Gemini CLI payloads.
2. Global overrides: `$EUTECTIC_CONFIG_PATH` (fallback `$MODEL_ROUTER_CONFIG_PATH` / `$AGY_ROUTER_CONFIG_PATH`), else `$PLUGIN_DATA/{alloy,model-router,eutectic}.json`, `~/.config/{model-router,eutectic}/`, and `~/.gemini/config/{alloy,model-router,eutectic}.json`.
3. Workspace overrides: main-repo `.agents/{alloy,model-router,eutectic}.json` (in linked worktrees) followed by ancestor `.agents/{alloy,model-router,eutectic}.json` walking upward to `.git` (later filenames win: `alloy.json` < `model-router.json` < `eutectic.json`).

Ready-to-copy templates live in [`examples/`](examples/):
- [`examples/claude-code-settings.example.json`](examples/claude-code-settings.example.json): Drop-in Claude Code `.claude/settings.json` hook registration for standalone `eutectic`.
- [`examples/claude-code-suite-settings.example.json`](examples/claude-code-suite-settings.example.json): Single-command Claude Code `.claude/settings.json` registration wiring `hooks/suite_dispatch.py` to run all five control-plane plugins in one Python interpreter (`--skip-root-stage` is available when a global plugin already runs one stage on root sessions while workspace hooks govern workers).
- [`examples/workspace-eutectic.example.json`](examples/workspace-eutectic.example.json): Workspace keyword, role-slot, and threshold overrides.
- [`examples/multi-provider.example.json`](examples/multi-provider.example.json): Cross-vendor `o3` / `gemini-2.5-pro` / `claude-sonnet-4-5` / `gemini-2.5-flash` preset.

### Sandboxes, context hygiene, AST audit packets, and replay (`guards.py`, `audit_packet.py`, `replay.py`)

- **Least-privilege read-only and locked-test sandboxes (`worker.readonly_pola_denied`, `worker.test_lock_denied`):** `[scout]`, `[q-scout]` / `[scout-low]`, `[cross-audit]`, `[triad-audit]`, and isolated `[architect]` review workers are blocked from workspace edits and mutating shell commands (override `[allow-worker-edit]`, while `/brain/` and artifact writes remain allowed). `[locked-tests]` builders are blocked from modifying tests, `conftest.py`, `prepare.py`, `autoresearch*.sh`, and `benchmarks/` (override `[allow-test-edit]`) so they cannot weaken tests to get a green build.
- **Role-calibrated worker horizons, Turn-1 delta token ceilings, churn crediting, and edit-loop circuit breakers (`worker.context_horizon_exceeded`, `worker.hard_horizon_exceeded`, `trajectory.edit_mismatch_loop`):** Workers cap turns across edits, shell, and `READ_TOOLS` by role (`20` scouts, `24` auditors and forensic, `25` verifiers and grunts, `50` builders and dyad, plus a `2.5 MB` transcript byte cap). Prompt-context horizons track Turn-1 delta growth (**`+180K` soft delta** / **`+300K` hard delta** / delta-aware absolute hard ceiling `max(400K, turn1 + 300K)`, reset on `CHECKPOINT`) alongside monotonic, source-deduplicated `[allow-long-worker]` grants (`+25` turns, `+2.5 MiB`, `+40K` delta tokens, clamped at `120` turns and `12 MiB`) that persist across background task wakeups, `read_board` updates, follow-up nudges, and `CHECKPOINT` compactions, and emit concise (`<= 1,500`-character) repo-free handoff prompts when running outside a Git checkout. Worker diff and churn budgets exempt documentation and scratch paths (`DOC_EXTENSIONS`, `/brain/`, `scratch/`, while still protecting `.agents/state/`), retain monotonic `[allow-large-diff]` / `[allow-long-worker]` authorization across turns, and credit `>= 100 KB` Python monolith extractions (shrink-first net-LOC reductions and create-first verbatim-overlap lines moved into newly created `.py` submodules). Repeated edit-target mismatches on the same file (`>= 2` consecutive misses) halt across all tiers until `read_file` refreshes the file, and lower-tier edit failure streaks trigger upward escalation (`trajectory.escalate_to_xhigh`). `[allow-inline]` bypasses parent inline edit caps only (never worker sandboxes or horizons).
- **Duplicate-read dedup, deadlock prevention, and anti-polling (`read.unchanged_duplicate_denied`, `swarm.wait_*_denied`, `executor.task_status_poll_denied`):** Re-reads `> 160` lines of unchanged `>= 8 KB` files within `20` turns are denied with zero disk writes (skipping trailing in-flight planner rows and failed reads, override `[allow-reread]`). Same-turn `swarm(add)+swarm_wait` calls (`swarm.wait_same_turn_add_denied`) and `swarm_wait` calls with zero live working or pending-assignment workers (`swarm.wait_without_active_worker_denied`, recognizing non-killed `waiting` workers whose `last_post_seq < latest_assigned_seq`, override `[allow-empty-wait]`) are denied to prevent silent coordinator deadlocks, alongside standing monitors (`swarm.polling_monitor_denied`), polling `schedule` timers (`executor.polling_schedule_denied`), and `> 2` consecutive or `> 4` sliding-window `manage_task(Action="status")` polls (`executor.task_status_poll_denied`).
- **Isolated AST diff audit packets (`audit_packet.py`, `alloy.py`):** Blocks audit `fork` and `resume`, embedded Builder rationales, red builds (`audit.unverified_red_build_denied`), and pre-build spec-audit loops (`max_spec_audit_rounds = 2` -> `audit.spec_audit_loop_denied`). `--base auto` resolves branch merge-base, `HEAD~1`, or `HEAD`, embeds bounded AST enclosing Python symbol bodies (`changed_symbol_bodies`), and emits static test-tampering warnings (`exploit_warnings`).
- **Read-only JSONL transcript replay (`replay.py`):** `eutectic --replay <dir>` streams historical Claude Code and Google Antigravity JSONL transcripts purely in memory to compute routing distributions, `frontier_offload_fraction`, role-slot concentration (`max_slot_share`), and prevented-hazard counters.

### Authenticated store, compiler, verification, and daemon modules (`store.py`, `economics.py`, `compiler.py`, `dyad.py`, `certificates.py`, `daemon.py`)

- **Authenticated curriculum persistence and rational economics (`store.py`, `economics.py`):** `CurriculumStore` serializes workspace-scoped state under `fcntl.flock` with `O_NOFOLLOW` symlink checks, atomic sibling replacement, and `{version, data, hmac}` HMAC-SHA256 verification. `LifecycleLedger` bills physical `acquisition`, `serving`, `verification`, `retry`, and `failed_trial` attempts via `fractions.Fraction` at `2,000,000,000` units per USD, computes exact break-even horizons (`break_even_uses()`), and retires unproductive artifacts (`should_demote_artifact()`).
- **2-hop AST context compilation and obligation memory (`compiler.py`):** `ContextCompiler` extracts AST `CodeBlock` spans, expands 2-hop structural closure across call graphs, MRO classes, shared attributes, and conjugate verb pairs, and tunes weights via `fit_leave_one_out()`. `StructuralObligationMemory` powers both `project_focus()` (`<= 240`-token deduplicated focus blocks) and `audit_packet.detect_structural_obligations()`.
- **Blinded disagreement and consensus resolution plus certified solvers (`dyad.py`, `certificates.py`, `_cert_solvers.py`):** `DisagreementResolver` enforces blinded SHA-256 commitments before selecting the cheapest `< 30 s` separating probe across `difference`, `balance`, `concentration`, and `paired_median`, supports blinded consensus against a registered `null_baseline`, and handles `{"cases": [...]}` batch settlement via `--resolve-dyad`. `ProcedureLibrary` registers verified domain solvers (`modular_roots`, `affine_floor`, `poly_basis`) alongside counterfactual `causal_audit()`.
- **Zero-lockout `AF_UNIX` daemon and native C11 shim (`daemon.py`, `eutectic_shim.c`):** `FramedSuiteDaemon` binds a `0o600` socket inside a `0o700` owner-verified directory speaking 4-byte big-endian length-prefixed JSON frames (`MAX_FRAME_BYTES = 16 MiB`, `request_timeout_s = 10.0`) backed by `suite_dispatch.build_warm_dispatcher()`, with `st_ino`-verified socket unlink on idle timeout, `SIGTERM`/`SIGINT`, and `atexit`. `compile_shim()` builds `eutectic_shim.c` (`cc -std=c11 -O3 -Wall -Wextra`) with a `.sha256` sidecar for automatic recompilation on source updates; the client dynamically grows its request buffer up to `16 MiB`, validates socket ownership/type (failing closed on security violations or `EUTECTIC_TRANSPORT_FAIL_CLOSED=1`), retries transient `ECONNREFUSED` once after `50 ms`, and on operational errors spills buffered stdin to an unlinked `mkstemp` file and `execvp`s a configured fallback command or fails open with a stderr warning.

### Cloud CI/CD, JSONL telemetry, and MCP interoperability

Because `eutectic` targets the Python 3.9+ standard library with zero third-party packages (`dependencies = []`, `27,053` canonical `src/eutectic/` LOC plus `530` LOC in `11` `src/model_router/` compatibility shim files, `mypy --strict` across `18` canonical modules + `11` compatibility shims), the same hook shims and CLI entrypoints run across local macOS, Linux, and Windows shells, containerized CI/CD runners (`GitHub Actions`, `Azure DevOps`, `Docker`), and alongside `MCP` tool servers:

- **MCP tool-server coexistence:** `.claude/settings.json` matchers (`.*swarm.*`) and `hooks/suite_dispatch.py` govern MCP-backed swarm and orchestration tools in-process, including deadlock guards on `swarm_wait`.
- **Structured JSONL telemetry and counterfactual replay:** Consumes Claude Code and Google Antigravity `JSONL` transcripts for quota sensing, context-size accounting, and read-only `--replay --json` audits, and emits machine-readable `--audit-packet --json` payloads for automated CI/CD review gates.
- **Single-interpreter and daemon suite dispatch (`hooks/suite_dispatch.py`, `eutectic.daemon`):** Composes all five control-plane packages (`git-ledger-rotate`, `ast-merge-gate`, `execution-governor`, `epistemic-hooks`, `eutectic`) in one Python process or persistent socket daemon, avoiding repeated cold interpreter startup across tool calls.

### Repository layout and verification

```text
eutectic/
├── src/eutectic/         # 18 canonical stdlib modules (27,053 LOC) + eutectic_shim.c:
│                         # __init__, __main__, _cert_solvers, adapters, alloy, audit_packet, certificates, cli,
│                         # compiler, config, daemon, dyad, economics, guards, quota, replay, store, text
├── src/model_router/     # Thin typed backward-compatibility re-export shim (11 files, 530 LOC)
├── hooks/                # Executable shims: eutectic_hook.py, model_stack_router.py (compat), and suite_dispatch.py
├── skills/               # Optional workflow runbooks (research-dyad, alloy-build)
├── rules/                # Compact always-on plugin operating rules (AGENTS.md, <= 7,000 bytes)
├── examples/             # Drop-in Claude Code, workspace override, and multi-provider JSON templates
├── assets/               # SVG header, emblem, favicon, and 1280x640 OpenGraph preview
├── benchmarks/           # Deterministic harnesses (bench_router.py, bench_suite_dispatch.py, bench_cumulative_intelligence.py)
├── tests/                # stdlib unittest / pytest suite covering routing, quota, sandboxes, guards, replay, audit & v0.4.2 modules
└── docs/                 # ARCHITECTURE.md (module topology, tri-harness adapters, state machines & v0.4.2 specs)
```

```bash
python3 -m compileall -q src hooks benchmarks tests
python3 -m unittest discover -s tests -v
mypy --strict src hooks benchmarks
ruff check src tests benchmarks hooks
python3 benchmarks/bench_router.py --assert-p50-ms 5.0 --assert-p99-ms 25.0
python3 benchmarks/bench_suite_dispatch.py --require-all-stages --assert-replay --assert-p50-ms 5.0 --assert-p99-ms 25.0
python3 benchmarks/bench_cumulative_intelligence.py --assert-all
```

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full module topology, tri-harness hook-adapter contract, top-down routing cascade, negation-safe scrubbing rules, `PostToolUse` JSONL disk-flush race sequence diagram, and `v0.4.2` control-plane and cumulative-intelligence specifications.

---

## Composable control-plane suite ([`github.com/lusignan`](https://github.com/lusignan))

*Suite total: `78,326` canonical `src/` LOC (`+530` LOC in `11` `src/model_router/` shim files) across `61` `.py` modules and `511` stdlib unit tests (`0` third-party dependencies).*

| Package | Hook Lifecycle Boundary | What It Enforces (`0` LLM Tokens) | Canonical Size (LOC / Modules) | Median Latency and Tests |
|---|---|---|---|---|
| **[`eutectic`](https://github.com/lusignan/eutectic)** (`v0.4.2`) | `PreToolUse` / `PostToolUse` / `BeforeTool` | Multi-model routing, prompt-cache preservation, monotonic Turn-1 delta horizons, per-pool `900s` `429` failover, multi-message turn windows, plain-English audit family overrides, read/test sandboxes, AST diff audits, JSONL replay, `16 MiB` C11 daemon transport with fallback, and cumulative-intelligence verification | `27,053` / `18` | `0.292 ms` warm router / `2.455 ms` 5-stage C-shim daemon CLI · `227` tests |
| [`ast-merge-gate`](https://github.com/lusignan/ast-merge-gate) (`v0.2.1`) | `PreToolUse` / `BeforeTool` / Merge CLI | Docstring-invariant AST symbol diffing, mock-aware reverse test selection, test-tampering guard, and isolated `git worktree` trial merges | `10,347` / `9` | `2.227 ms` warm 3-module p50 · `57` tests |
| [`epistemic-hooks`](https://github.com/lusignan/epistemic-hooks) (`v0.3.2`) | `PreToolUse` / `PostToolUse` / `Stop` / CI | Holdout-directory locks, `git reset`-proof multi-trial hurdles with executed-entrypoint recording and delta `brief_hashes` compaction, scoped value lineage, preregistered scientific loop, primary-source harvester, and 15-check Git eval auditing | `20,871` / `15` | `0.627 ms` warm p50 · `122` tests |
| [`execution-governor`](https://github.com/lusignan/execution-governor) (`v0.2.3`) | `UserPromptSubmit` / `PreToolUse` / `Stop` | Cross-repo `fcntl`/`msvcrt` CPU and RAM lease broker, live RSS watchdog, SHA-256 preflight gate, AST outcome-sweep and cross-worker unedited probe breakers, trial/discard stall breaker with plain-English and inherited clearance, and worktree port isolation | `12,360` / `9` | `0.404 ms` warm p50 · `72` tests |
| [`git-ledger-rotate`](https://github.com/lusignan/git-ledger-rotate) (`v0.2.1`) | `PreToolUse` / `BeforeTool` / `pre-commit` | Lossless `merge=union` ledger rotation preserving unmerged branch anchors, path-safe manifest checks, and SHA-256 frozen-shard seals | `7,695` / `10` | `2.766 ms` verify p50 · `33` tests |

---

## License

MIT (see [`LICENSE`](LICENSE)).
