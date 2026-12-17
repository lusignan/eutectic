<p align="center">
  <img alt="eutectic" src="assets/social-preview.svg" width="70%">
</p>

Zero-dependency Python 3.9+ stdlib multi-model router and hook guard (`v0.4.2`, `mypy --strict`, `0` LLM tokens) for **Claude Code** and **Google Antigravity (`agy`)** that maps planning, coding, plumbing, and isolated diff-review tasks across configurable model tiers while preserving warm KV prefix caches and bounding instruction context.

## Why this exists

- **Frontier quota burn vs. cold prefix-cache thrashing:** Running every mechanical subagent turn on a frontier model exhausts token budgets, while blindly stepping down mid-session to a smaller model discards warm KV prefix caches and forces expensive cold prefill on subsequent turns.
- **Self-grading builder bias:** Letting the same model instance that authored a diff review its own changes inside the same conversation context produces rubber-stamp approvals of subtle boundary regressions.
- **Monolithic instruction bloat:** Unbounded `AGENTS.md` / `CLAUDE.md` manuals crowd out task context and degrade adherence on repository-specific invariants.

## Benchmarks and runtime overhead

### Exploratory end-to-end multi-agent workflow pilots

Exploratory 12-run Data Science and Research pilot (`4` empirical tasks x `3` configurations):

| Configuration | Holdout Pass | Flagship Tokens | Cache-Read Tokens | Tool-Verified Report Numbers | Cost (`$15/$75` per 1M tokens) | Cost (`$5/$25` per 1M tokens) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Flagship Model Solo | `4/4` | `6,756,798` | `5,847,804` | `894/1,179` (`75.83%`) | `$40.00` | `$13.33` |
| Mid-Tier Model Solo | `4/4` | `0` | `9,815,701` | `943/1,455` (`64.81%`) | `$11.04` | `$9.00` |
| **With `eutectic` control suite** | **`4/4`** | **`0`** | **`4,133,506`** | **`425/425` (`100.00%`)** | **`$5.35`** | **`$2.94`** |
| **Change vs. Flagship / Mid-Tier Model Solo** | **Same** | **`-100.0%`** | **`-29.3%` / `-57.9%`** | **`0` ungrounded (`epistemic-hooks` strict `Stop` gate)** | **`-86.6%` / `-51.5%`** | **`-77.9%` / `-67.3%`** |

*Flagship Model Solo (`gemini-4-carbon-high`) and Mid-Tier Model Solo (`gemini-4-neon-xhigh`) are the two single-model baselines. Costs use two flagship price schedules, input / output per 1M tokens (`$15/$75` and `$5/$25`), with cache reads billed at `0.10x`.*

SWE-bench Verified 6-task coding pilot (sampled with `seed=20260401`, `3` repositories x `2` tasks):

- **Resolution and integrity:** `5/6` tasks resolved (`13/14` fail-to-pass, `451/451` pass-to-pass), matching both solo baselines, with **`-100.0%` flagship tokens** (`4,761,059 -> 0`) and **`0` test-tampering exploits** (vs. `3` on Flagship Model Solo and `5` on Mid-Tier Model Solo).
- **API spend at `$15/$75` rates:** `$13.45`, which is **`-63.5%`** vs. Mid-Tier Model Solo (`$36.82`) and **`-23.4%`** vs. Flagship Model Solo (`$17.55`). At `$5/$25` rates spend is `$6.51` (**`-78.5%`** vs. Mid-Tier Model Solo at `$30.28`, but `+11.3%` vs. Flagship Model Solo at `$5.85`, because worker handoffs add turns on short single-bug tasks).

### Context compression, cross-wave accuracy, and policy replay (`0` LLM tokens)

Deterministic mechanism benchmarks (`benchmarks/bench_cumulative_intelligence.py` and `benchmarks/bench_suite_dispatch.py`):

| Mechanism | Baseline | With `eutectic` | Token / Cost Savings | Accuracy / Recall Gain |
| --- | --- | --- | --- | --- |
| 2-hop AST context compiler (`--compile-packet`) | `2,025.0` average tokens, `25.0%` (`5/20`) structural recall with Okapi BM25 keyword retrieval | `350.0` average tokens, **`100.0%` (`20/20`)** structural recall | **`-82.7%` context tokens** (`5.79x` compression) | **+75.0 percentage points** (`25.0%` to `100.0%`) |
| Cross-wave curriculum memory (`36` disjoint fresh tasks, Waves 0 to 2) | `41.7%` (`5/12`) accuracy in Wave 0 | **`100.0%` (`12/12`)** accuracy in Waves 1 and 2 | **`-91.6%` marginal tokens, `-87.2%` net tokens** (`-89.00%` marginal and `-83.19%` net spend including Wave 0 acquisition) | **+58.3 percentage points** (`41.7%` to `100.0%`) |
| Multi-agent policy hazard replay | Unguarded session transcripts | `eutectic` hook guards | **`80.0%` of frontier turns offloaded** | **`100.0%` (`19/19`) hazard recall at `0.0%` (`0/15`) false positives** |

### Hook dispatch latency

Measured on **Python 3.14.3 (`Darwin arm64`)** via `python3 benchmarks/bench_router.py --assert-p50-ms 5.0 --assert-p99-ms 25.0` (`227` unit tests, `mypy --strict`, `0` LLM tokens):

| Execution Mode | Runs | Median (p50) | p95 | p99 |
| --- | ---: | ---: | ---: | ---: |
| Warm resident in-process routing (`eutectic.decide()` Python API, 7 router workloads) | 2,000 | `0.321 ms` | `0.556 ms` | `0.615 ms` |
| Cold CLI subprocess invocation (includes OS spawn and CPython startup) | 20 | `63.502 ms` | `64.377 ms` | `64.414 ms` |

## How it works

1. **Code-span and negation-safe lexical routing:** Strips fenced/inline code spans and evaluates bounded negation windows before matching task keywords or human model-family overrides (`extract_audit_family_override()`), preventing quoted identifiers or negated clauses (`"do not use..."`) from misfiring tier transitions.
2. **KV prefix-cache step-down hysteresis:** Vetoes a downward tier switch over a warm prefix of length `T_prefix` whenever cached frontier continuation costs less than paying cold prefill on the smaller model plus expected re-escalation prefill:
   `C_cached_in(M_L) * T_prefix + C_out(M_L) * T_out < C_cold_in(M_S) * T_prefix + C_out(M_S) * T_out + P_escalate * C_cold_in(M_L) * T_prefix`.
3. **Isolated cross-family diff review & bounded context maps:** Enforces a `<= 7,000 B` instruction-map cap on `rules/AGENTS.md`, blocks in-place self-grading (`audit.model_switch_self_grade_denied`), and compiles 2-hop AST context slices for isolated `[cross-audit]` / `[triad-audit]` dispatches stripped of builder chat history.

Every CLI flag and routing decision code below was checked against `eutectic --help` and `eutectic --self-test`:

| Surface | Name | Behavior |
| --- | --- | --- |
| Flag | `--explain` | Explain routing for one worker brief (`--name`, `--brief`, `--model`). |
| Flag | `--pretty` | Print a human-readable summary instead of JSON. |
| Flag | `--harness {auto,antigravity,claude-code,gemini-cli}` | Select the hook schema used for the response. |
| Flag | `--preset {antigravity,claude-code,cost-optimal,multi-provider}` | Select a named model pool. |
| Flag | `--cwd CWD` | Workspace directory used to discover `.agents/eutectic.json`. |
| Flag | `--replay PATH` | Read-only replay of a JSONL transcript file or directory (`--max-files N`, `--json`). |
| Flag | `--audit-packet` | Build an isolated diff audit packet (`--base REF`, `--spec PATH`, `--verify-cmd CMD`). |
| Flag | `--compile-packet REPO_DIR` | Compile a 2-hop AST closure packet for an issue (`--issue TEXT`). |
| Flag | `--doctor` | Check `hooks.json` path resolution and cross-harness synthetic replays. |
| Flag | `--install-workspace-hooks` | Idempotently wire `suite_dispatch.py` into `.agents/hooks.json` (`--dry-run` to preview). |
| Flag | `--self-test` | Verify config and CLI load cleanly without reading `stdin`. |
| Decision code | `grunt.explicit_tag` | `[grunt]` / `[grunt-low]` tag routes to the matching fast tier. |
| Decision code | `grunt.heuristic` | Untagged plumbing or mechanical brief routes to the grunt tier. |
| Decision code | `carbon.coding_loop_redirect` | Architect coding loop redirects to the builder tier (`[builder-high]`). |
| Decision code | `default.alloy_classify` | Fallback classification when no earlier rule fires. |
| Decision code | `scout.tag_high` | `[scout]` digest routes to the disposable builder tier. |
| Decision code | `cross_audit.forensic` | Authorized `[cross-audit]` review routes to a separate model family. |
| Decision code | `audit.model_switch_self_grade_denied` | In-place builder-to-auditor model switch is denied. |
| Decision code | `swarm.cache_hysteresis_veto` | Mid-task step-down on a warm transcript (`>= 64 KB`) is vetoed; `[allow-stepdown]` overrides. |
| Decision code | `read.unchanged_duplicate_denied` | Repeated read of an unchanged large file is denied. |

## Quickstart and hook setup

### 1. Install (`pip` or `uv`, zero runtime dependencies)

```bash
git clone https://github.com/lusignan/eutectic.git && cd eutectic
python3 -m pip install -e .
```

### 2. Configure multi-model routing tiers (`.agents/eutectic.json`)

Drop `.agents/eutectic.json` at your repository root (linked git worktrees inherit it automatically) to map repository paths and task classes across model tiers without editing Python code:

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

- **Routine coding and plumbing -> medium tier:** Briefs matching `plumbing_grunt_keywords` or tagged `[builder-high]` route to your medium tier (for example `sonnet` in `claude-code`, `claude-sonnet-5-5-high` in `antigravity`, or `claude-sonnet-5-5` in `multi-provider`).
- **Mechanical formatting and release chores -> fast tier:** Briefs matching `light_grunt_keywords` without code-mutation verbs (or tagged `[grunt-low]`) route to `models.grunt_low`.
- **Core algorithms -> frontier tier:** Briefs touching `core_code_build_keywords` upgrade to `models.builder_xhigh` even if a caller requested a lower tier.

### 3. Register hooks in Claude Code and Google Antigravity

Dry-run any task brief against the config above before wiring hooks:

```bash
eutectic --explain --pretty --harness claude-code --cwd /path/to/repo \
  --name "crud-worker" --model "opus" \
  --brief "Update scripts/export_csv.py and crud_helpers.py"
```

The decision block reports `Rule ID: grunt.heuristic` and `Effective model: sonnet`. Pipe a raw hook payload to see the exact `stdout` JSON (`opus` is rewritten to `haiku` under the default `claude-code` preset):

```bash
printf '{"hook_event_name":"PreToolUse","tool_name":"Task","tool_input":{"description":"commit-crew","prompt":"Stage tracked changes and git commit.","model":"opus"}}\n' \
  | PYTHONPATH=src python3 -m eutectic
```

**Claude Code (`.claude/settings.json`):** register `hooks/eutectic_hook.py`, or `hooks/suite_dispatch.py` to run all five control planes in one interpreter. Full templates live in [`examples/`](examples/).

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

**Google Antigravity:** clone into `~/.gemini/config/plugins/eutectic`. Antigravity discovers `plugin.json`, the root `hooks.json`, the compact `rules/AGENTS.md`, and `skills/` automatically. Verify the wiring with `eutectic --doctor`.

```bash
git clone https://github.com/lusignan/eutectic.git ~/.gemini/config/plugins/eutectic
```

**Gemini CLI (`.gemini/settings.json`):** `detect_harness()` recognizes `BeforeTool` and `AfterTool` payloads automatically.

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

## Explicit non-goals and limitations

- **Warm resident dispatch vs. cold CPython startup:** Sub-millisecond `0.321 ms` p50 latency requires in-process Python invocation (`eutectic.decide()`, `suite_dispatch.py`, or a persistent Python runner); standalone OS subprocess hook invocations pay `63.502 ms` p50 of CPython interpreter startup and stdlib import overhead.
- **Bounded lexical rules, not full natural-language syntactic parsing:** Code-fence stripping and fixed-window negation guards handle explicit overrides (`"skip opus"`, `"use gemini"`) deterministically at `0` LLM tokens, but unusual nested double negatives or multi-clause sarcasm can bypass window heuristics.
- **Optional multi-wave extensions are opt-in:** Core routing requires only `.agents/eutectic.json`; optional AST context slicing and cross-wave curriculum ledgers in `v0.4.2` are auxiliary stdlib helpers rather than replacements for repository test suites.

## Architecture

See [`docs/`](docs/) and [`examples/`](examples/) for multi-provider presets, routing decision codes, and optional extension benchmarks.

Architected and specified by Zac de Lusignan under deterministic AST, `mypy --strict`, and invariant test gates. Zero-dependency Python 3.9+ stdlib implementation synthesized with coding-agent assistance and verified against reproducible local benchmarks.
