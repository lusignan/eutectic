"""Tests for strictly read-only historical transcript replay (replay.py) and CLI --replay."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from tests.helpers import (
    HOOK_PATH,
    LEGACY_HOOK_PATH,
    RouterTestBase,
    iso_utc,
    make_swarm_models_line,
    make_system_quota_error_line,
)

# isort: split
from eutectic import (
    ReplaySummary,
    RouterConfig,
    discover_transcripts,
    format_replay_report,
    main,
    replay_transcripts,
)


class TestReplayAndCli(RouterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.models = RouterConfig.default().models
        self.t0 = 1795340000.0

    def test_discover_transcripts_dedup_mtime_max_files_and_edge_cases(self) -> None:
        root = self.tmp_dir / "transcripts"
        conv_pair = root / "conv_pair" / ".system_generated" / "logs"
        conv_only = root / "conv_only" / ".system_generated" / "logs"
        cc_dir = root / "claude_proj"
        skip_git = root / ".git"
        skip_pycache = root / "__pycache__"
        skip_node = root / "node_modules"
        for d in (conv_pair, conv_only, cc_dir, skip_git, skip_pycache, skip_node):
            d.mkdir(parents=True, exist_ok=True)

        f_pair_compact = conv_pair / "transcript.jsonl"
        f_pair_full = conv_pair / "transcript_full.jsonl"
        f_only_compact = conv_only / "transcript.jsonl"
        f_cc = cc_dir / "session_a.jsonl"
        f_txt = cc_dir / "notes.txt"
        f_git = skip_git / "ignored.jsonl"
        f_pycache = skip_pycache / "ignored.jsonl"
        f_node = skip_node / "ignored.jsonl"

        for f in (f_pair_compact, f_pair_full, f_only_compact, f_cc, f_txt, f_git, f_pycache, f_node):
            f.write_text("{}\n", encoding="utf-8")

        # Set deterministic nanosecond mtimes: f_cc newest > f_pair_full > f_only_compact oldest.
        os.utime(f_only_compact, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        os.utime(f_pair_full, ns=(1_700_000_100_000_000_000, 1_700_000_100_000_000_000))
        os.utime(f_pair_compact, ns=(1_700_000_200_000_000_000, 1_700_000_200_000_000_000))
        os.utime(f_cc, ns=(1_700_000_300_000_000_000, 1_700_000_300_000_000_000))

        discovered = discover_transcripts(root)
        self.assertEqual(discovered, [f_cc, f_pair_full, f_only_compact])
        self.assertNotIn(f_pair_compact, discovered)

        self.assertEqual(discover_transcripts(root, max_files=2), [f_cc, f_pair_full])
        self.assertEqual(discover_transcripts(root, max_files=0), [])
        self.assertEqual(discover_transcripts(f_cc), [f_cc])
        self.assertEqual(discover_transcripts(f_txt), [])

        empty_dir = self.tmp_dir / "empty_dir"
        empty_dir.mkdir()
        self.assertEqual(discover_transcripts(empty_dir), [])
        self.assertEqual(discover_transcripts(self.tmp_dir / "does_not_exist"), [])

    def test_antigravity_replay_dispatches_hazards_model_switches_and_inline_quota_failover(self) -> None:
        t = self.t0
        rows: list[str] = [
            json.dumps(
                {
                    "step_index": 1,
                    "type": "USER_INPUT",
                    "created_at": iso_utc(t),
                    "content": "Build and audit the state-space module.",
                }
            ),
            # 1. Healthy swarm(models) snapshot
            make_swarm_models_line(t + 1, claude_pct="60%", gemini_pct="90%", gpt_pct="70%"),
            # 2. Normal Architect audit #1 + #2 + #3 (hits max_prose_audit_rounds=2 -> overflow!)
            #    plus Builder coding-loop redirect + clean-room fork deny + unmanaged subagent/workflow denies
            json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(t + 5),
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "arch-audit-1",
                                "model": self.models.architect,
                                "brief": "[architect] Audit the mathematical derivation and invariants.",
                            },
                        },
                        {
                            "name": "swarm",
                            "args": json.dumps(
                                {
                                    "action": "add",
                                    "name": "arch-audit-2",
                                    "model": self.models.architect,
                                    "brief": "[architect] Review statistical censoring assumptions.",
                                }
                            ),
                        },
                        {
                            "function": {
                                "name": "swarm",
                                "arguments": json.dumps(
                                    {
                                        "action": "add",
                                        "name": "arch-audit-3",
                                        "model": self.models.architect,
                                        "brief": "[architect] Third consecutive prose review.",
                                    }
                                ),
                            }
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "neon-build",
                                "model": self.models.architect,
                                "brief": "Apply patch 1 and call edit_file on src/kalman.py.",
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "dirty-auditor",
                                "model": self.models.architect,
                                "fork": "neon-build",
                                "brief": "[architect] Audit git diff from neon-build.",
                            },
                        },
                        {
                            "name": "invoke_subagent",
                            "args": {"TypeName": "research"},
                        },
                        {
                            "name": "invoke_subagent",
                            "args": {"TypeName": "browser"},
                        },
                        {
                            "name": "run_workflow",
                            "args": {"Script": "res = parallel([agent('inspect') for _ in range(2)])"},
                        },
                        {
                            "name": "run_workflow",
                            "args": {"Script": "res = call_tool('read_file', Path='README.md')"},
                        },
                    ],
                }
            ),
            # 3. Model switches: escalate neon-build to builder_xhigh + self-grade switch to architect (denied)
            json.dumps(
                {
                    "step_index": 3,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(t + 10),
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "model",
                                "name": "neon-build",
                                "model": self.models.builder_xhigh,
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "model",
                                "name": "neon-build",
                                "model": self.models.architect,
                            },
                        },
                    ],
                }
            ),
            # 4. Inline swarm(models) shows Claude 0% + GPT 0%, Gemini 93% -> failover_grunt_high
            make_swarm_models_line(
                t + 20,
                claude_pct="0%",
                gemini_pct="93%",
                claude_reset_ts=t + 120,
                gpt_pct="0%",
                gpt_reset_ts=t + 120,
            ),
            json.dumps(
                {
                    "step_index": 5,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(t + 25),
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "verify-sweep",
                                "model": self.models.grunt_high,
                                "brief": "[grunt] Run pytest and mypy checks.",
                            },
                        },
                    ],
                }
            ),
            # 5. After claude_reset_ts (t + 120), quota recovers -> primary grunt_low
            json.dumps(
                {
                    "step_index": 6,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(t + 150),
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "commit-sync",
                                "model": self.models.grunt_low,
                                "brief": "[grunt-low] Stage and commit updates.",
                            },
                        },
                    ],
                }
            ),
            # 6. SYSTEM_MESSAGE 429 alert triggers failover again -> failover_grunt_low
            make_system_quota_error_line(
                t + 160,
                "Third-party quota reached (429). Resets in 2h.",
            ),
            json.dumps(
                {
                    "step_index": 7,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(t + 170),
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "lint-pass",
                                "model": self.models.grunt_low,
                                "brief": "[grunt-low] Run ruff lint cleanup.",
                            },
                        },
                    ],
                }
            ),
        ]

        tr_file = self.tmp_dir / "agy_full.jsonl"
        tr_file.write_text("\n".join(rows) + "\n", encoding="utf-8")

        summary = replay_transcripts(tr_file)
        self.assertIsInstance(summary, ReplaySummary)
        self.assertEqual(summary.files_scanned, 1)
        self.assertEqual(summary.total_steps, len(rows))
        self.assertEqual(summary.swarm_dispatches, 8)
        self.assertEqual(summary.model_switches, 2)
        self.assertEqual(summary.prevented_hazards["architect_coding_loop_redirects"], 1)
        self.assertEqual(summary.prevented_hazards["prose_audit_cap_overflows"], 1)
        self.assertEqual(summary.prevented_hazards["clean_room_audit_blocks"], 2)
        self.assertEqual(summary.prevented_hazards["unmanaged_subagent_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["unmanaged_workflow_blocks"], 1)
        self.assertEqual(summary.rule_counts["carbon.coding_loop_redirect"], 1)
        self.assertEqual(summary.rule_counts["carbon.prose_audit_cap_redirect"], 1)
        self.assertEqual(summary.rule_counts["audit.clean_room_fork_denied"], 1)
        self.assertEqual(summary.rule_counts["audit.model_switch_self_grade_denied"], 1)
        self.assertEqual(summary.rule_counts["swarm.model_escalation"], 1)
        self.assertEqual(summary.role_slot_counts["architect"], 2)
        self.assertEqual(summary.role_slot_counts["forensic"], 1)
        self.assertEqual(summary.role_slot_counts["builder_xhigh"], 2)
        self.assertEqual(summary.role_slot_counts["grunt_low"], 1)
        self.assertEqual(summary.role_slot_counts["failover_grunt_high"], 1)
        self.assertEqual(summary.role_slot_counts["failover_grunt_low"], 1)
        self.assertAlmostEqual(summary.frontier_offload_fraction, 5 / 8)
        # Rule counts must be sorted descending by count, then ascending rule_id.
        rule_items = list(summary.rule_counts.items())
        self.assertEqual(rule_items, sorted(rule_items, key=lambda kv: (-kv[1], kv[0])))

    def test_antigravity_heavy_edit_cap_separate_doc_budget_and_worker_trajectory(self) -> None:
        t = self.t0
        # 1. Heavy (>= 1 MB) parent transcript: 4 code edits allowed in batch 1, 2nd batch code denied,
        #    while separate doc budget allows 10 doc edits across 2 batches and denies the 11th.
        pad_line = json.dumps({"step_index": 0, "type": "GENERIC", "content": "x" * 1_050_000})
        parent_rows = [
            pad_line,
            json.dumps(
                {
                    "step_index": 1,
                    "type": "USER_INPUT",
                    "created_at": iso_utc(t),
                    "content": "Surgical patch and doc sync.",
                }
            ),
            json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(t + 1),
                    "tool_calls": [
                        {"name": "edit_file", "args": {"Path": f"/repo/src/f_{i}.py"}} for i in range(4)
                    ]
                    + [{"name": "edit_file", "args": {"Path": f"/repo/docs/d_{i}.md"}} for i in range(6)],
                }
            ),
            json.dumps(
                {
                    "step_index": 3,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(t + 2),
                    "tool_calls": [
                        # 2nd batch code edit -> denied (heavy thread allows 1 code batch)
                        {"name": "edit_file", "args": {"Path": "/repo/src/extra.py"}},
                        # 2nd batch doc edits: 4 more allowed (total 10), 11th denied
                        *[
                            {"name": "edit_file", "args": {"Path": f"/repo/docs/d2_{i}.txt"}}
                            for i in range(5)
                        ],
                    ],
                }
            ),
        ]
        # 2. Lower-tier worker transcript with 3 consecutive verification failures -> trajectory escalation
        worker_rows: list[str] = [
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "model": "gemini-4-neon-high",
                    "content": "<swarm_worker> @w-high [builder-high] Fix parser edge cases.",
                }
            )
        ]
        for idx in range(3):
            worker_rows.append(
                json.dumps(
                    {
                        "step_index": idx * 2 + 1,
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-neon-high",
                        "tool_calls": [
                            {
                                "id": f"cmd-{idx}",
                                "name": "run_command",
                                "args": {"CommandLine": "pytest -q tests/test_parser.py"},
                            }
                        ],
                    }
                )
            )
            worker_rows.append(
                json.dumps(
                    {
                        "step_index": idx * 2 + 2,
                        "type": "TOOL_RESULT",
                        "tool_call_id": f"cmd-{idx}",
                        "content": "Command exited with code 1\n=== 1 failed ===",
                    }
                )
            )
        # Edit after 3 failures -> blocked by trajectory.escalate_to_xhigh
        worker_rows.append(
            json.dumps(
                {
                    "step_index": 7,
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-neon-high",
                    "tool_calls": [
                        {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
                    ],
                }
            )
        )
        # Passing test resets streak -> subsequent edit allowed
        worker_rows.append(
            json.dumps(
                {
                    "step_index": 8,
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-neon-high",
                    "tool_calls": [
                        {
                            "id": "cmd-pass",
                            "name": "run_command",
                            "args": {"CommandLine": "pytest -q tests/test_parser.py"},
                        }
                    ],
                }
            )
        )
        worker_rows.append(
            json.dumps(
                {
                    "step_index": 9,
                    "type": "TOOL_RESULT",
                    "tool_call_id": "cmd-pass",
                    "content": "Command exited with code 0\n5 passed",
                }
            )
        )
        worker_rows.append(
            json.dumps(
                {
                    "step_index": 10,
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-neon-high",
                    "tool_calls": [
                        {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
                    ],
                }
            )
        )

        replay_dir = self.tmp_dir / "agy_guards"
        replay_dir.mkdir()
        (replay_dir / "parent.jsonl").write_text("\n".join(parent_rows) + "\n", encoding="utf-8")
        (replay_dir / "worker.jsonl").write_text("\n".join(worker_rows) + "\n", encoding="utf-8")

        summary = replay_transcripts(replay_dir)
        self.assertEqual(summary.files_scanned, 2)
        self.assertEqual(summary.prevented_hazards["parent_inline_edit_cap_blocks"], 2)
        self.assertEqual(summary.prevented_hazards["worker_failure_streak_escalations"], 1)
        self.assertEqual(summary.rule_counts.get("trajectory.escalate_to_xhigh"), 1)

    def test_claude_code_replay_tasks_edits_haiku_streak_and_user_prompt_preservation(self) -> None:
        t = self.t0
        # 1. Parent Claude Code session (opus): Task rewrites + Edit cap + tool_result user preservation
        parent_cc = [
            json.dumps(
                {
                    "type": "user",
                    "timestamp": iso_utc(t),
                    "message": {"role": "user", "content": "Implement module and commit."},
                }
            ),
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": iso_utc(t + 1),
                    "message": {
                        "role": "assistant",
                        "model": "opus",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "tu_task_1",
                                "name": "Task",
                                "input": {
                                    "description": "commit-crew",
                                    "prompt": "Stage tracked changes and create an atomic git commit.",
                                    "model": "opus",
                                },
                            },
                            {
                                "type": "tool_use",
                                "id": "tu_task_2",
                                "name": "Agent",
                                "input": {
                                    "description": "browser-check",
                                    "subagent_type": "browser",
                                    "prompt": "Inspect page.",
                                    "model": "opus",
                                },
                            },
                            *[
                                {
                                    "type": "tool_use",
                                    "id": f"tu_ed_{i}",
                                    "name": "Edit",
                                    "input": {"file_path": f"/repo/src/c_{i}.py"},
                                }
                                for i in range(4)
                            ],
                        ],
                    },
                }
            ),
            # tool_result user row must NOT reset edit counters or overwrite last_user_input!
            json.dumps(
                {
                    "type": "user",
                    "timestamp": iso_utc(t + 2),
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "tu_task_1",
                                "content": "Committed.",
                            },
                            {
                                "type": "text",
                                "text": "[bypass-router] synthetic reminder text inside tool_result row",
                            },
                        ],
                    },
                }
            ),
            # 2nd assistant turn: 5th code edit allowed, 6th denied (lean cap = 5 files / 2 batches)
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": iso_utc(t + 3),
                    "message": {
                        "role": "assistant",
                        "model": "opus",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "tu_ed_4",
                                "name": "Write",
                                "input": {"file_path": "/repo/src/c_4.py"},
                            },
                            {
                                "type": "tool_use",
                                "id": "tu_ed_5",
                                "name": "Edit",
                                "input": {"file_path": "/repo/src/c_5.py"},
                            },
                        ],
                    },
                }
            ),
        ]

        # 2. Claude Code sidechain haiku worker with 3 failed pytest runs -> Edit triggers trajectory escalation
        worker_cc: list[str] = [
            json.dumps(
                {
                    "type": "user",
                    "isSidechain": True,
                    "timestamp": iso_utc(t),
                    "message": {"role": "user", "content": "@grunt-fix [grunt]\nFix failing tests."},
                }
            )
        ]
        for idx in range(1, 4):
            worker_cc.append(
                json.dumps(
                    {
                        "type": "assistant",
                        "isSidechain": True,
                        "timestamp": iso_utc(t + idx * 2),
                        "message": {
                            "role": "assistant",
                            "model": "haiku",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": f"toolu_cc_{idx}",
                                    "name": "Bash",
                                    "input": {"command": "pytest -q"},
                                }
                            ],
                        },
                    }
                )
            )
            worker_cc.append(
                json.dumps(
                    {
                        "type": "user",
                        "isSidechain": True,
                        "timestamp": iso_utc(t + idx * 2 + 1),
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": f"toolu_cc_{idx}",
                                    "content": "=== 1 failed ===",
                                    "is_error": True,
                                },
                                {
                                    "type": "text",
                                    "text": "<system-reminder>Notify @coordinator</system-reminder>",
                                },
                            ],
                        },
                    }
                )
            )
        worker_cc.append(
            json.dumps(
                {
                    "type": "assistant",
                    "isSidechain": True,
                    "timestamp": iso_utc(t + 10),
                    "message": {
                        "role": "assistant",
                        "model": "haiku",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "toolu_cc_edit",
                                "name": "Edit",
                                "input": {"file_path": "/repo/src/parser.py"},
                            }
                        ],
                    },
                }
            )
        )

        cc_dir = self.tmp_dir / "cc_replay"
        sub_dir = cc_dir / "subagents"
        sub_dir.mkdir(parents=True)
        (cc_dir / "parent_session.jsonl").write_text("\n".join(parent_cc) + "\n", encoding="utf-8")
        (sub_dir / "worker_haiku.jsonl").write_text("\n".join(worker_cc) + "\n", encoding="utf-8")

        summary = replay_transcripts(cc_dir)
        self.assertEqual(summary.files_scanned, 2)
        self.assertEqual(summary.swarm_dispatches, 1)  # specialist 'browser' skipped
        self.assertEqual(summary.rewritten_dispatches, 1)  # opus -> haiku
        self.assertEqual(summary.role_slot_counts["grunt_low"], 1)
        self.assertEqual(summary.prevented_hazards["parent_inline_edit_cap_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["worker_failure_streak_escalations"], 1)

    def test_cli_replay_json_pretty_missing_path_help_and_hook_shim_exports(self) -> None:
        tr_file = self.tmp_dir / "cli_sample.jsonl"
        tr_file.write_text(
            json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(self.t0),
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "commit-sync",
                                "model": self.models.architect,
                                "brief": "Stage tracked changes and create an atomic git commit.",
                            },
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )

        # --replay --json
        buf_json = io.StringIO()
        with redirect_stdout(buf_json):
            rc_json = main(["--replay", str(tr_file), "--json"])
        self.assertEqual(rc_json, 0)
        parsed = json.loads(buf_json.getvalue())
        self.assertEqual(parsed["files_scanned"], 1)
        self.assertEqual(parsed["swarm_dispatches"], 1)
        self.assertEqual(parsed["rewritten_dispatches"], 1)
        self.assertEqual(parsed["role_slot_counts"]["grunt_low"], 1)

        # --replay default pretty ASCII report
        buf_pretty = io.StringIO()
        with redirect_stdout(buf_pretty):
            rc_pretty = main(["--replay", str(tr_file)])
        self.assertEqual(rc_pretty, 0)
        report = buf_pretty.getvalue()
        self.assertTrue(report.startswith("Eutectic Historical Replay Report"))
        self.assertNotIn("\u2014", report)
        self.assertIn("grunt.heuristic", report)

        # Empty directory -> exit 0 with 0 scanned files
        empty_dir = self.tmp_dir / "empty_cli"
        empty_dir.mkdir()
        buf_empty = io.StringIO()
        with redirect_stdout(buf_empty):
            rc_empty = main(["--replay", str(empty_dir), "--json"])
        self.assertEqual(rc_empty, 0)
        self.assertEqual(json.loads(buf_empty.getvalue())["files_scanned"], 0)

        # Nonexistent path -> exit 2
        buf_err = io.StringIO()
        with redirect_stderr(buf_err):
            rc_missing = main(["--replay", str(self.tmp_dir / "no_such_dir")])
        self.assertEqual(rc_missing, 2)
        self.assertIn("does not exist", buf_err.getvalue())

        # --help lists --replay, --max-files, --json
        buf_help = io.StringIO()
        with redirect_stdout(buf_help), self.assertRaises(SystemExit) as exc_ctx:
            main(["--help"])
        self.assertEqual(exc_ctx.exception.code, 0)
        help_txt = buf_help.getvalue()
        self.assertIn("--replay", help_txt)
        self.assertIn("--max-files", help_txt)
        self.assertIn("--json", help_txt)

        # Verify both hooks/eutectic_hook.py and hooks/model_stack_router.py re-export replay symbols in __all__
        for label, hook_file in (
            ("_test_eutectic_hook", HOOK_PATH),
            ("_test_legacy_hook_shim", LEGACY_HOOK_PATH),
        ):
            with self.subTest(hook=hook_file.name):
                spec = importlib.util.spec_from_file_location(label, hook_file)
                self.assertIsNotNone(spec)
                assert spec is not None and spec.loader is not None
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                for sym in (
                    "ReplaySummary",
                    "discover_transcripts",
                    "format_replay_report",
                    "replay_transcripts",
                ):
                    self.assertIn(sym, mod.__all__)
                    self.assertTrue(hasattr(mod, sym))

        # Direct format_replay_report formatting check on empty summary
        empty_summary = replay_transcripts(empty_dir)
        empty_report = format_replay_report(empty_summary)
        self.assertTrue(empty_report.startswith("Eutectic Historical Replay Report"))
        self.assertIn("(none)", empty_report)
        self.assertNotIn("\u2014", empty_report)

    def test_replay_strict_read_only_never_reads_creates_or_modifies_state_files(self) -> None:
        tr_file = self.tmp_dir / "ro_sample.jsonl"
        tr_file.write_text(
            "\n".join([
                json.dumps(
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "created_at": iso_utc(self.t0),
                        "tool_calls": [
                            {
                                "name": "swarm",
                                "args": {
                                    "action": "add",
                                    "name": "grunt-verify",
                                    "model": self.models.grunt_high,
                                    "brief": "[grunt] Run unittest suite.",
                                },
                            },
                            {
                                "name": "swarm",
                                "args": {
                                    "action": "add",
                                    "name": "builder-core",
                                    "model": self.models.builder_xhigh,
                                    "brief": "[builder-xhigh] Implement Kalman smoother kernel.",
                                },
                            },
                            {
                                "name": "swarm",
                                "args": {
                                    "action": "add",
                                    "name": "arch-spec",
                                    "model": self.models.architect,
                                    "brief": "[architect] Audit mathematical invariants.",
                                },
                            },
                            {
                                "name": "swarm",
                                "args": {
                                    "action": "add",
                                    "name": "gpt-worker",
                                    "model": "gpt-5",
                                    "brief": "Summarize design notes.",
                                },
                            },
                        ],
                    }
                )
            ])
            + "\n",
            encoding="utf-8",
        )

        state_files = (
            self.cache_path,
            self.edit_state_path,
            self.prose_rounds_path,
            self.roster_state_path,
        )

        # Phase A: None of the 4 state files exist; replay must not create any of them.
        for sf in state_files:
            self.assertFalse(sf.exists())

        with (
            mock.patch("eutectic.quota.read_quota_cache", side_effect=AssertionError("disk read")),
            mock.patch("eutectic.quota.atomic_write_json", side_effect=AssertionError("disk write")),
            mock.patch("eutectic.alloy._load_prose_rounds_state", side_effect=AssertionError("disk read")),
            mock.patch("eutectic.alloy._load_worker_roster_state", side_effect=AssertionError("disk read")),
        ):
            summary_clean = replay_transcripts(tr_file)

        for sf in state_files:
            self.assertFalse(sf.exists())
        self.assertEqual(summary_clean.role_slot_counts["grunt_high"], 1)
        self.assertEqual(summary_clean.role_slot_counts["builder_xhigh"], 1)
        self.assertEqual(summary_clean.role_slot_counts["architect"], 1)
        self.assertEqual(summary_clean.role_slot_counts["other"], 1)

        # Phase B: Pre-populate all 4 state files AND env vars with poisoned quota/cap values.
        poisoned_payloads: dict[Path, str] = {
            self.cache_path: json.dumps(
                {
                    "ts": self.t0 + 10.0,
                    "exhausted": True,
                    "claude_rem": 0.0,
                    "claude_reset_ts": self.t0 + 86400.0,
                    "gpt_rem": 0.0,
                    "gpt_reset_ts": self.t0 + 86400.0,
                    "gemini_rem": 0.01,
                    "source": "transcript",
                }
            ),
            self.edit_state_path: json.dumps({"poisoned": {"count": 99, "ts": self.t0}}),
            self.prose_rounds_path: json.dumps({str(tr_file): {"count": 99, "ts": self.t0}}),
            self.roster_state_path: json.dumps(
                {f"{tr_file}:arch-spec": {"role_class": "tier_a", "ts": self.t0}}
            ),
        }
        before_snapshots: dict[Path, tuple[str, int]] = {}
        for sf, content in poisoned_payloads.items():
            sf.write_text(content, encoding="utf-8")
            before_snapshots[sf] = (content, sf.stat().st_mtime_ns)

        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "0.0",
                "EUTECTIC_GEMINI_QUOTA": "0.01",
                "EUTECTIC_GPT_QUOTA": "0.0",
                "MODEL_ROUTER_CLAUDE_QUOTA": "0.0",
                "MODEL_ROUTER_GEMINI_QUOTA": "0.01",
                "MODEL_ROUTER_GPT_QUOTA": "0.0",
                "AGY_ROUTER_CLAUDE_QUOTA": "0.0",
                "AGY_ROUTER_GEMINI_QUOTA": "0.01",
                "AGY_ROUTER_GPT_QUOTA": "0.0",
            },
        ):
            summary_poisoned = replay_transcripts(tr_file)

        # Replay results must be 100% immune to poisoned disk state and quota env vars.
        self.assertEqual(summary_poisoned.to_dict(), summary_clean.to_dict())
        for sf, (orig_content, orig_mtime_ns) in before_snapshots.items():
            self.assertEqual(sf.read_text(encoding="utf-8"), orig_content)
            self.assertEqual(sf.stat().st_mtime_ns, orig_mtime_ns)


if __name__ == "__main__":
    unittest.main()
