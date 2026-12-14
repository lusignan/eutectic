"""Tests for PreToolUse guards, CLI (--explain / --refresh-quota), hook subprocess, schemas, and hygiene."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests.helpers import HOOK_PATH, REPO_ROOT, RouterTestBase, iso_utc, swarm_payload

# isort: split
from eutectic import (
    DOC_EXTENSIONS,
    FramedSuiteDaemon,
    RouterConfig,
    __version__,
    check_worker_context_horizon,
    check_worker_readonly_pola,
    compile_shim,
    decide,
    load_config,
    main,
    prose_audit_state_path,
    quota_cache_path,
    turn_edits_state_path,
    worker_roster_state_path,
)
from eutectic import daemon as daemon_mod
from eutectic.guards import is_swarm_or_kernel_transcript


class TestGuardsAndCli(RouterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.models = RouterConfig.default().models

    def test_swarm_wait_and_non_control_tools_never_rewritten(self) -> None:
        wait_res = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "gemini-4-carbon-high",
                "toolCall": {"name": "swarm_wait", "args": {"since": 3}},
            }
        )
        self.assertEqual(wait_res, {"decision": "allow"})

        cc_wait_res = decide(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "mcp__swarm__swarm_wait",
                "tool_input": {"since": 3},
            }
        )
        self.assertEqual(cc_wait_res, {})

    def test_invoke_subagent_guard_blocks_unmanaged_and_allows_specialists_and_claude_parent(self) -> None:
        deny_sub = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "lastUserInput": "",
                "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research"}},
            }
        )
        self.assertEqual(deny_sub["decision"], "deny")

        allow_browser = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "lastUserInput": "",
                "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "browser"}},
            }
        )
        self.assertEqual(allow_browser, {"decision": "allow"})

        allow_claude_parent = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "claude-sonnet-5-5-high",
                "lastUserInput": "",
                "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research"}},
            }
        )
        self.assertEqual(allow_claude_parent, {"decision": "allow"})

    def test_run_workflow_guard_blocks_agent_calls_unless_allow_gemini(self) -> None:
        blocked = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "toolCall": {
                    "name": "run_workflow",
                    "args": {"Script": "res = parallel([agent('check file') for _ in range(3)])"},
                },
            }
        )
        self.assertEqual(blocked["decision"], "deny")

        allowed_tool_only = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "toolCall": {
                    "name": "run_workflow",
                    "args": {"Script": "res = call_tool('read_file', Path='/tmp/a.txt')"},
                },
            }
        )
        self.assertEqual(allowed_tool_only, {"decision": "allow"})

        for flag in ("[allow-gemini]", "[allow-inline]", "[bypass-eutectic]", "[bypass-router]"):
            with self.subTest(flag=flag):
                allowed_escape = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "toolCall": {
                            "name": "run_workflow",
                            "args": {"Script": f"# {flag}\nres = agent('ok')"},
                        },
                    }
                )
                self.assertEqual(allowed_escape, {"decision": "allow"})

    def test_inline_edit_guard_lean_and_heavy_caps_plus_exemptions(self) -> None:
        self.transcript_path.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": iso_utc(1795340000.0)})
            + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "created_at": iso_utc(1795340001.0)})
            + "\n",
            encoding="utf-8",
        )
        for i in range(5):
            res = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-lean",
                    "lastUserInput": "Small edit",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "edit_file", "args": {"Path": f"/repo/file_{i}.py"}},
                }
            )
            self.assertEqual(res, {"decision": "allow"})

        sixth = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "conversationId": "conv-lean",
                "lastUserInput": "Small edit",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/file_5.py"}},
            }
        )
        self.assertEqual(sixth["decision"], "deny")
        self.assertIn('Grunt ("[grunt]", "claude-sonnet-5-5-high")', sixth["reason"])
        self.assertNotIn("\u2014", sixth["reason"])

        # Denied PreToolUse attempts must not inflate persisted count or trigger redundant disk writes.
        lean_state = json.loads(self.edit_state_path.read_text(encoding="utf-8"))
        self.assertEqual(max(v["count"] for v in lean_state.values()), 5)
        with mock.patch("eutectic.guards.atomic_write_json") as mock_write:
            seventh = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-lean",
                    "lastUserInput": "Small edit",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "edit_file", "args": {"Path": "/repo/file_6.py"}},
                }
            )
            self.assertEqual(seventh["decision"], "deny")
            mock_write.assert_not_called()

        artifact_res = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "conversationId": "conv-lean",
                "lastUserInput": "Small edit",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {
                    "name": "write_file",
                    "args": {"Path": "/repo/plan.md", "ArtifactMetadata": {"UserFacing": True}},
                },
            }
        )
        self.assertEqual(artifact_res, {"decision": "allow"})

        self.transcript_full_path.write_text("x" * 1_050_000, encoding="utf-8")
        for i in range(4):
            res = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-heavy",
                    "lastUserInput": "Surgical batch",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "edit_file", "args": {"Path": f"/repo/h_{i}.py"}},
                }
            )
            self.assertEqual(res, {"decision": "allow"})

        with self.transcript_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "created_at": iso_utc(1795340005.0)}) + "\n")
        second_batch = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "conversationId": "conv-heavy",
                "lastUserInput": "Surgical batch",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/h_next.py"}},
            }
        )
        self.assertEqual(second_batch["decision"], "deny")

    def test_separate_doc_edit_budget_independent_of_code_budget_and_inline_flags(self) -> None:
        self.assertEqual(DOC_EXTENSIONS, frozenset({".md", ".mdx", ".rst", ".txt"}))
        self.transcript_path.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": iso_utc(1795340000.0)})
            + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "created_at": iso_utc(1795340001.0)})
            + "\n",
            encoding="utf-8",
        )
        self.transcript_full_path.write_text("x" * 1_050_000, encoding="utf-8")

        # Exhaust heavy code budget (4 .py files in 1 batch); 5th code file is denied.
        for i in range(4):
            self.assertEqual(
                decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": "conv-mixed",
                        "lastUserInput": "Update kernel and docs",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "edit_file", "args": {"Path": f"/repo/src/m_{i}.py"}},
                    }
                ),
                {"decision": "allow"},
            )
        fifth_code = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "conversationId": "conv-mixed",
                "lastUserInput": "Update kernel and docs",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/m_4.py"}},
            }
        )
        self.assertEqual(fifth_code["decision"], "deny")

        # Separate doc/governance budget still allows 10 doc edits across 2 planner batches.
        doc_targets_b1 = [
            "/repo/README.md",
            "/repo/docs/GUIDE.MDX",
            "/repo/docs/api.rst",
            "/repo/NOTES.txt",
            "/repo/CHANGELOG.md",
            "/repo/STATUS.md",
        ]
        for path in doc_targets_b1:
            self.assertEqual(
                decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": "conv-mixed",
                        "lastUserInput": "Update kernel and docs",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "edit_file", "args": {"Path": path}},
                    }
                ),
                {"decision": "allow"},
            )

        # Second planner batch: 4 more doc edits (total 10) still allowed; 11th denied without mutating state.
        with self.transcript_path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "created_at": iso_utc(1795340005.0)})
                + "\n"
            )
        for i in range(4):
            self.assertEqual(
                decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": "conv-mixed",
                        "lastUserInput": "Update kernel and docs",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "edit_file", "args": {"Path": f"/repo/docs/d_{i}.md"}},
                    }
                ),
                {"decision": "allow"},
            )

        with mock.patch("eutectic.guards.atomic_write_json") as mock_write:
            eleventh_doc = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-mixed",
                    "lastUserInput": "Update kernel and docs",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "edit_file", "args": {"Path": "/repo/docs/extra.md"}},
                }
            )
            self.assertEqual(eleventh_doc["decision"], "deny")
            self.assertIn("documentation/governance edit budget", eleventh_doc["reason"])
            self.assertNotIn("\u2014", eleventh_doc["reason"])
            mock_write.assert_not_called()

        state = json.loads(self.edit_state_path.read_text(encoding="utf-8"))
        entry = next(iter(state.values()))
        self.assertEqual(entry["count"], 4)
        self.assertEqual(entry["doc_count"], 10)
        self.assertEqual(len(entry["doc_batches"]), 2)

        # Third planner batch for doc edits is denied even when doc_count < 10.
        for batch_step in (4, 5, 6):
            with self.transcript_path.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "step_index": batch_step,
                            "type": "PLANNER_RESPONSE",
                            "created_at": iso_utc(1795340005.0 + batch_step),
                        }
                    )
                    + "\n"
                )
            res = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-doc-batches",
                    "lastUserInput": "Docs pass",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "edit_file", "args": {"Path": f"/repo/docs/b_{batch_step}.md"}},
                }
            )
            if batch_step in (4, 5):
                self.assertEqual(res, {"decision": "allow"})
            else:
                self.assertEqual(res["decision"], "deny")

        # Claude Code Edit under CLAUDE_MODEL=opus also honors separate doc budget and [allow-inline].
        with mock.patch.dict(os.environ, {"CLAUDE_MODEL": "opus"}):
            for i in range(4):
                self.assertEqual(
                    decide(
                        {
                            "hook_event_name": "PreToolUse",
                            "session_id": "cc-doc-opus",
                            "transcript_path": str(self.transcript_path),
                            "tool_name": "Edit",
                            "tool_input": {"file_path": f"/repo/src/c_{i}.py"},
                        }
                    ),
                    {},
                )
            fifth_cc_code = decide(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "cc-doc-opus",
                    "transcript_path": str(self.transcript_path),
                    "tool_name": "Write",
                    "tool_input": {"file_path": "/repo/src/c_4.py"},
                }
            )
            self.assertEqual(fifth_cc_code["hookSpecificOutput"]["permissionDecision"], "deny")

            # Doc edits still succeed (10 allowed, 11th denied).
            for i in range(10):
                self.assertEqual(
                    decide(
                        {
                            "hook_event_name": "PreToolUse",
                            "session_id": "cc-doc-opus",
                            "transcript_path": str(self.transcript_path),
                            "tool_name": "Edit",
                            "tool_input": {"file_path": f"/repo/docs/cc_{i}.md"},
                        }
                    ),
                    {},
                )
            eleventh_cc_doc = decide(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "cc-doc-opus",
                    "transcript_path": str(self.transcript_path),
                    "tool_name": "Edit",
                    "tool_input": {"file_path": "/repo/docs/cc_10.md"},
                }
            )
            self.assertEqual(eleventh_cc_doc["hookSpecificOutput"]["permissionDecision"], "deny")

            # [allow-inline] / [allow-gemini] bypasses inline Edit cap on Claude Code & Antigravity.
            for flag in ("[allow-inline]", "[allow-gemini]", "[inline-gemini]"):
                self.assertEqual(
                    decide(
                        {
                            "hook_event_name": "PreToolUse",
                            "session_id": "cc-doc-opus",
                            "last_user_input": f"{flag} finish edit",
                            "transcript_path": str(self.transcript_path),
                            "tool_name": "Write",
                            "tool_input": {"file_path": "/repo/src/c_5.py"},
                        }
                    ),
                    {},
                )
                self.assertEqual(
                    decide(
                        {
                            "hookEventName": "PreToolUse",
                            "modelName": "orchestrator (carbon)",
                            "conversationId": "conv-mixed",
                            "lastUserInput": f"{flag} finish edit",
                            "transcriptPath": str(self.transcript_path),
                            "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/m_99.py"}},
                        }
                    ),
                    {"decision": "allow"},
                )

    def test_swarm_worker_transcript_exempt_from_inline_edit_cap(self) -> None:
        self.transcript_path.write_text(
            json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "<swarm_worker> [neon-kernel]"}) + "\n",
            encoding="utf-8",
        )
        self.transcript_full_path.write_text("x" * 1_100_000, encoding="utf-8")
        for i in range(8):
            res = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "gemini-4-neon-xhigh",
                    "conversationId": "worker-1",
                    "lastUserInput": "",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "edit_file", "args": {"Path": f"/repo/mod_{i}.py"}},
                }
            )
            self.assertEqual(res, {"decision": "allow"})

        # Generic role markers (including [builder-high]/[neon-high] and [cross-audit]/[triad-audit])
        # exempt workers via marker fallback when step_index != 0.
        for marker in (
            "[builder]",
            "[builder-xhigh]",
            "[builder-high]",
            "[neon-high]",
            "[architect]",
            "[cross-audit]",
            "[triad-audit]",
            "[forensic]",
        ):
            with self.subTest(marker=marker):
                self.transcript_path.write_text(
                    json.dumps(
                        {"step_index": 1, "type": "SYSTEM_MESSAGE", "content": f"@worker {marker}\nTask"}
                    )
                    + "\n",
                    encoding="utf-8",
                )
                is_readonly_marker = marker in ("[cross-audit]", "[triad-audit]")
                if is_readonly_marker:
                    blocked = decide(
                        {
                            "hookEventName": "PreToolUse",
                            "modelName": "gemini-4-neon-xhigh",
                            "conversationId": f"worker-{marker}",
                            "lastUserInput": "",
                            "transcriptPath": str(self.transcript_path),
                            "toolCall": {"name": "edit_file", "args": {"Path": "/repo/g_0.py"}},
                        }
                    )
                    self.assertEqual(blocked["decision"], "deny")
                    self.assertIn("[worker.readonly_pola_denied]", blocked["reason"])
                for i in range(6):
                    res = decide(
                        {
                            "hookEventName": "PreToolUse",
                            "modelName": "gemini-4-neon-xhigh",
                            "conversationId": f"worker-{marker}",
                            "lastUserInput": "[allow-worker-edit]" if is_readonly_marker else "",
                            "transcriptPath": str(self.transcript_path),
                            "toolCall": {"name": "edit_file", "args": {"Path": f"/repo/g_{i}.py"}},
                        }
                    )
                    self.assertEqual(res, {"decision": "allow"})

    def test_cross_platform_state_paths_respect_plugin_data_and_env_overrides(self) -> None:
        self.assertEqual(__version__, "0.4.2")
        plugin_dir = self.tmp_dir / "plugin_data"
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_QUOTA_CACHE_PATH": "",
                "EUTECTIC_EDIT_STATE_PATH": "",
                "EUTECTIC_PROSE_STATE_PATH": "",
                "EUTECTIC_ROSTER_STATE_PATH": "",
                "MODEL_ROUTER_QUOTA_CACHE_PATH": "",
                "MODEL_ROUTER_EDIT_STATE_PATH": "",
                "MODEL_ROUTER_PROSE_STATE_PATH": "",
                "MODEL_ROUTER_ROSTER_STATE_PATH": "",
                "AGY_ROUTER_QUOTA_CACHE_PATH": "",
                "AGY_ROUTER_EDIT_STATE_PATH": "",
                "AGY_ROUTER_PROSE_STATE_PATH": "",
                "AGY_ROUTER_ROSTER_STATE_PATH": "",
                "PLUGIN_DATA": str(plugin_dir),
            },
        ):
            self.assertEqual(quota_cache_path(), plugin_dir / "quota_cache.json")
            self.assertEqual(turn_edits_state_path(), plugin_dir / "turn_edits.json")
            self.assertEqual(prose_audit_state_path(), plugin_dir / "prose_audit_rounds.json")
            self.assertEqual(worker_roster_state_path(), plugin_dir / "worker_roster.json")

    def test_worker_edit_trajectory_failure_streak_guard_and_resets(self) -> None:
        from dataclasses import replace as dc_replace

        self.assertEqual(RouterConfig.default().thresholds.max_worker_test_failures, 1)
        cfg3 = dc_replace(
            RouterConfig.default(),
            thresholds=dc_replace(RouterConfig.default().thresholds, max_worker_test_failures=3),
        )

        # 1. Antigravity lower-tier workers (gemini-4-neon-high & claude-sonnet-5-5-high)
        # denied after 1 failure under default threshold, or after 3 failures under custom max_worker_test_failures=3.
        def _agy_fail_pair(step_base: int, cmd: str, output: str) -> list[str]:
            return [
                json.dumps(
                    {
                        "step_index": step_base,
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {
                                "id": f"call-{step_base}",
                                "name": "run_command",
                                "args": {"CommandLine": cmd},
                            }
                        ],
                    }
                ),
                json.dumps(
                    {
                        "step_index": step_base + 1,
                        "type": "TOOL_RESULT",
                        "tool_call_id": f"call-{step_base}",
                        "content": output,
                    }
                ),
            ]

        header = json.dumps(
            {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "<swarm_worker> @worker [builder-high]"}
        )
        one_fail = [
            header,
            *_agy_fail_pair(1, "pytest -q tests/test_parser.py", "Command exited with code 1\n=== 2 failed ==="),
        ]
        self.transcript_path.write_text(header + "\n", encoding="utf-8")
        self.transcript_full_path.write_text("\n".join(one_fail) + "\n", encoding="utf-8")

        # Default max_worker_test_failures=1 denies immediately on the 1st failure.
        res_first_fail = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "gemini-4-neon-high",
                "conversationId": "w-traj-default",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
            }
        )
        self.assertEqual(res_first_fail["decision"], "deny")
        self.assertTrue(set(res_first_fail.keys()).issubset({"decision", "reason", "overwrite"}))
        self.assertIn("[trajectory.escalate_to_xhigh]", res_first_fail["reason"])

        two_fails = [
            *one_fail,
            *_agy_fail_pair(3, "mypy --strict src", "Exit code: 1\nsrc/parser.py:12: error"),
        ]
        self.transcript_full_path.write_text("\n".join(two_fails) + "\n", encoding="utf-8")

        # 2 consecutive failures -> still allowed under custom max_worker_test_failures=3.
        for worker_model in ("gemini-4-neon-high", "claude-sonnet-5-5-high"):
            res_ok = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": worker_model,
                    "conversationId": "w-traj",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
                },
                cfg=cfg3,
            )
            self.assertEqual(res_ok, {"decision": "allow"})

        # 3rd consecutive failure -> denied on lower-tier workers, allowed on builder_xhigh / architect.
        three_fails = [
            *two_fails,
            *_agy_fail_pair(5, "python3 -m unittest discover -s tests", "FAILED (failures=1)"),
        ]
        self.transcript_full_path.write_text("\n".join(three_fails) + "\n", encoding="utf-8")

        for worker_model in ("gemini-4-neon-high", "claude-sonnet-5-5-high"):
            with self.subTest(blocked_model=worker_model):
                res_deny = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": worker_model,
                        "conversationId": "w-traj",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
                    },
                    cfg=cfg3,
                )
                self.assertEqual(res_deny["decision"], "deny")
                self.assertTrue(set(res_deny.keys()).issubset({"decision", "reason", "overwrite"}))
                self.assertIn("[trajectory.escalate_to_xhigh]", res_deny["reason"])
                self.assertIn("3 consecutive", res_deny["reason"])
                self.assertIn(self.models.neon_xhigh, res_deny["reason"])

        # Top-tier worker models (builder_xhigh, architect, forensic) are NEVER blocked by trajectory guard.
        for exempt_model in (self.models.neon_xhigh, self.models.carbon, self.models.opus):
            with self.subTest(exempt_model=exempt_model):
                res_exempt = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": exempt_model,
                        "conversationId": "w-traj-exempt",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
                    }
                )
                self.assertEqual(res_exempt, {"decision": "allow"})

        # Config threshold max_worker_test_failures=0 disables trajectory edit gating.
        cfg_file = self.tmp_dir / "disable_traj.json"
        cfg_file.write_text(json.dumps({"thresholds": {"max_worker_test_failures": 0}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(cfg_file)}):
            cfg_off = load_config()
        self.assertEqual(cfg_off.thresholds.max_worker_test_failures, 0)
        res_off = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "gemini-4-neon-high",
                "conversationId": "w-traj-off",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
            },
            cfg=cfg_off,
        )
        self.assertEqual(res_off, {"decision": "allow"})

        # Resets immediately on: (a) post_message, (b) passing test run, (c) new @mention wakeup.
        reset_events = (
            (
                "post_message",
                [
                    json.dumps(
                        {
                            "step_index": 7,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {"name": "post_message", "args": {"text": "@coordinator blocked on parser"}}
                            ],
                        }
                    )
                ],
            ),
            (
                "passing_test",
                _agy_fail_pair(7, "pytest -q tests/test_parser.py", "Command exited with code 0\n5 passed"),
            ),
            (
                "board_mention",
                [
                    json.dumps(
                        {
                            "step_index": 7,
                            "type": "SYSTEM_MESSAGE",
                            "content": "@worker try checking the edge case in parser.py",
                        }
                    )
                ],
            ),
        )
        for label, extra_lines in reset_events:
            with self.subTest(reset_via=label):
                self.transcript_full_path.write_text(
                    "\n".join([*three_fails, *extra_lines]) + "\n",
                    encoding="utf-8",
                )
                res_reset = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "gemini-4-neon-high",
                        "conversationId": "w-traj-reset",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
                    }
                )
                self.assertEqual(res_reset, {"decision": "allow"})

        # 2. Claude Code lower-tier worker (haiku) vs builder_xhigh (sonnet) in claude-code preset.
        cc_transcript = self.tmp_dir / "cc_worker.jsonl"
        cc_rows = [
            json.dumps(
                {
                    "type": "user",
                    "isSidechain": True,
                    "message": {"role": "user", "content": "@grunt-fix [grunt]\nFix failing tests."},
                }
            ),
        ]
        for idx in range(1, 4):
            cc_rows.append(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": f"toolu_{idx}",
                                    "name": "Bash",
                                    "input": {"command": "pytest -q"},
                                }
                            ],
                        },
                    }
                )
            )
            cc_rows.append(
                json.dumps(
                    {
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": f"toolu_{idx}",
                                    "content": "=== 1 failed in 0.2s ===",
                                    "is_error": True,
                                }
                            ],
                        },
                    }
                )
            )
        cc_transcript.write_text("\n".join(cc_rows) + "\n", encoding="utf-8")

        cc_cfg = RouterConfig.default("claude-code")
        cc_haiku_deny = decide(
            {
                "hook_event_name": "PreToolUse",
                "model": "haiku",
                "session_id": "cc-w1",
                "transcript_path": str(cc_transcript),
                "tool_name": "Edit",
                "tool_input": {"file_path": "/repo/src/parser.py"},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(cc_haiku_deny["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn(
            "trajectory.escalate_to_xhigh",
            cc_haiku_deny["hookSpecificOutput"]["permissionDecisionReason"],
        )

        # Claude Code sonnet is builder_xhigh in claude-code preset -> never blocked.
        cc_sonnet_ok = decide(
            {
                "hook_event_name": "PreToolUse",
                "model": "sonnet",
                "session_id": "cc-w1",
                "transcript_path": str(cc_transcript),
                "tool_name": "Edit",
                "tool_input": {"file_path": "/repo/src/parser.py"},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(cc_sonnet_ok, {})

        # New Claude Code user @mention resets haiku streak to allow.
        cc_rows.append(
            json.dumps(
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "@grunt-fix inspect the fixture path"}],
                    },
                }
            )
        )
        cc_transcript.write_text("\n".join(cc_rows) + "\n", encoding="utf-8")
        cc_haiku_after = decide(
            {
                "hook_event_name": "PreToolUse",
                "model": "haiku",
                "session_id": "cc-w1",
                "transcript_path": str(cc_transcript),
                "tool_name": "Edit",
                "tool_input": {"file_path": "/repo/src/parser.py"},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(cc_haiku_after, {})

        # 3. Antigravity batched multi-tool PLANNER_RESPONSE positional GENERIC pairing:
        # [read_file, run_command("pytest") (fail)] x3 must trigger deny without read_file wiping streak,
        # and [mypy (pass), pytest (fail)] must preserve the second failure.
        batch_rows = [header]
        for turn in range(3):
            batch_rows.append(
                json.dumps(
                    {
                        "step_index": turn * 4 + 1,
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [
                            {"name": "update_focus", "args": {"focus": "Running tests"}},
                            {"name": "read_file", "args": {"Path": "/repo/src/parser.py"}},
                            {"name": "run_command", "args": {"CommandLine": "ls -la"}},
                            {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
                        ],
                    }
                )
            )
            batch_rows.append(json.dumps({"step_index": turn * 4 + 2, "type": "GENERIC", "content": "OK"}))
            batch_rows.append(
                json.dumps({"step_index": turn * 4 + 3, "type": "GENERIC", "content": "def parse(): pass"})
            )
            batch_rows.append(
                json.dumps({"step_index": turn * 4 + 4, "type": "GENERIC", "content": "Command exited with code 0"})
            )
            batch_rows.append(
                json.dumps(
                    {
                        "step_index": turn * 4 + 5,
                        "type": "GENERIC",
                        "content": "Command exited with code 1\n=== 1 failed ===",
                    }
                )
            )
        self.transcript_full_path.write_text("\n".join(batch_rows) + "\n", encoding="utf-8")
        res_batch_deny = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "gemini-4-neon-high",
                "conversationId": "w-traj-batch",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
            }
        )
        self.assertEqual(res_batch_deny["decision"], "deny")
        self.assertTrue(set(res_batch_deny.keys()).issubset({"decision", "reason", "overwrite"}))
        self.assertIn("[trajectory.escalate_to_xhigh]", res_batch_deny["reason"])

        # Batched [mypy (pass), pytest (fail)] resets on mypy pass then counts pytest fail (=1);
        # two additional failed pytest turns push consecutive_failures to 3 -> deny.
        dual_verify_rows = [
            header,
            # Truncated turn with unconsumed call must not bleed into next PLANNER_RESPONSE.
            json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest -q"}}],
                }
            ),
            json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": "mypy --strict src"}},
                        {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
                    ],
                }
            ),
            json.dumps({"step_index": 3, "type": "GENERIC", "content": "Success: no issues found"}),
            json.dumps({"step_index": 4, "type": "GENERIC", "content": "Command exited with code 1"}),
            json.dumps(
                {
                    "step_index": 5,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
                        {"name": "run_command", "args": {"CommandLine": "ruff check src"}},
                    ],
                }
            ),
            json.dumps({"step_index": 6, "type": "GENERIC", "content": "Command exited with code 1"}),
            json.dumps({"step_index": 7, "type": "GENERIC", "content": "Exit code: 1\nE402"}),
        ]
        self.transcript_full_path.write_text("\n".join(dual_verify_rows) + "\n", encoding="utf-8")
        res_dual_deny = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "gemini-4-neon-high",
                "conversationId": "w-traj-dual",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
            }
        )
        self.assertEqual(res_dual_deny["decision"], "deny")
        self.assertTrue(set(res_dual_deny.keys()).issubset({"decision", "reason", "overwrite"}))
        self.assertIn("[trajectory.escalate_to_xhigh]", res_dual_deny["reason"])

        # 4. Claude Code user turn carrying tool_result + <system-reminder> text with "@" must NOT reset streak.
        cc_sys_rem_rows = [
            json.dumps(
                {
                    "type": "user",
                    "isSidechain": True,
                    "message": {"role": "user", "content": "@grunt-fix [grunt]\nFix failing tests."},
                }
            ),
        ]
        for idx in range(1, 4):
            cc_sys_rem_rows.append(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": f"toolu_sr_{idx}",
                                    "name": "Bash",
                                    "input": {"command": "pytest -q"},
                                }
                            ],
                        },
                    }
                )
            )
            cc_sys_rem_rows.append(
                json.dumps(
                    {
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": f"toolu_sr_{idx}",
                                    "content": "=== 1 failed in 0.2s ===",
                                    "is_error": True,
                                },
                                {
                                    "type": "text",
                                    "text": "<system-reminder>Notify @coordinator when done</system-reminder>",
                                },
                            ],
                        },
                    }
                )
            )
        cc_transcript.write_text("\n".join(cc_sys_rem_rows) + "\n", encoding="utf-8")
        cc_sr_deny = decide(
            {
                "hook_event_name": "PreToolUse",
                "model": "haiku",
                "session_id": "cc-w-sr",
                "transcript_path": str(cc_transcript),
                "tool_name": "Edit",
                "tool_input": {"file_path": "/repo/src/parser.py"},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(cc_sr_deny["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn(
            "trajectory.escalate_to_xhigh",
            cc_sr_deny["hookSpecificOutput"]["permissionDecisionReason"],
        )

    def test_cli_explain_json_and_pretty_output(self) -> None:
        buf_json = io.StringIO()
        with redirect_stdout(buf_json):
            rc = main(
                [
                    "--explain",
                    "--name",
                    "neon-xray",
                    "--model",
                    "gemini-4-neon-high",
                    "--brief",
                    "@neon-xray [neon-dyad] Run full-repo Parquet ablation across state-space filters.",
                    "--claude-quota",
                    "0.55",
                    "--gemini-quota",
                    "0.93",
                ]
            )
        self.assertEqual(rc, 0)
        parsed = json.loads(buf_json.getvalue())
        self.assertEqual(parsed["rule_id"], "neon.dyad_or_kernel_upgrade")
        self.assertEqual(parsed["overwrite_model"], self.models.neon_xhigh)
        self.assertEqual(
            parsed["hook_response"],
            {"decision": "allow", "overwrite": {"model": self.models.neon_xhigh}},
        )

        buf_pretty = io.StringIO()
        with redirect_stdout(buf_pretty):
            rc_pretty = main(
                [
                    "--explain",
                    "--pretty",
                    "--name",
                    "neon-xray",
                    "--model",
                    "gemini-4-neon-high",
                    "--brief",
                    "@neon-xray [neon-dyad] Run full-repo Parquet ablation across state-space filters.",
                ]
            )
        self.assertEqual(rc_pretty, 0)
        pretty_txt = buf_pretty.getvalue()
        self.assertIn("neon.dyad_or_kernel_upgrade", pretty_txt)
        self.assertIn("gemini-4-neon-xhigh", pretty_txt)

    def test_cli_refresh_quota_and_malformed_stdin_fail_open(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--refresh-quota"])
        self.assertEqual(rc, 0)
        snap = json.loads(buf.getvalue())
        self.assertIn("exhausted", snap)
        self.assertIn("cache", snap)

        for raw_in, expected in (
            ("{broken", {"decision": "allow"}),
            ('{"hookEventName":"PostToolUse",broken', {}),
            ('{"hook_event_name":"PreToolUse","tool_name":"Task",broken', {}),
        ):
            buf_err = io.StringIO()
            with mock.patch.object(sys, "stdin", io.StringIO(raw_in)), redirect_stdout(buf_err):
                rc_err = main([])
            self.assertEqual(rc_err, 0)
            self.assertEqual(json.loads(buf_err.getvalue()), expected)

    def test_clean_env_usr_bin_python3_hook_subprocess(self) -> None:
        py_bin = "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else sys.executable
        payload = swarm_payload(
            "grunt-alloy-sync",
            "@grunt-alloy-sync [grunt]\nSync `DECISIONS.md` mentioning `[neon]` and `[carbon]`.",
            model=self.models.sonnet_high,
            last_input="Review `[carbon]` docs.",
        )
        clean_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "EUTECTIC_QUOTA_CACHE_PATH": str(self.cache_path),
            "EUTECTIC_EDIT_STATE_PATH": str(self.edit_state_path),
            "EUTECTIC_PROSE_STATE_PATH": str(self.prose_rounds_path),
            "EUTECTIC_ROSTER_STATE_PATH": str(self.roster_state_path),
            "EUTECTIC_BRAIN_DIR": str(self.brain_dir),
            "EUTECTIC_CLAUDE_QUOTA": "0.55",
            "EUTECTIC_GEMINI_QUOTA": "0.93",
            "EUTECTIC_DISABLE_GLOBAL_CONFIG": "1",
        }
        for win_key in ("SYSTEMROOT", "SystemRoot", "COMSPEC", "WINDIR", "TEMP", "TMP"):
            if win_key in os.environ:
                clean_env[win_key] = os.environ[win_key]
        proc = subprocess.run(
            [py_bin, str(HOOK_PATH)],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=clean_env,
            check=True,
        )
        self.assertEqual(json.loads(proc.stdout.strip()), {"decision": "allow"})

    def test_plugin_hooks_and_example_json_schemas(self) -> None:
        allowed_plugin_keys = {
            "name",
            "displayName",
            "version",
            "description",
            "author",
            "repository",
            "homepage",
            "logo",
            "suggestedPrompts",
            "disabled",
        }
        plugin_manifest = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertTrue(set(plugin_manifest.keys()).issubset(allowed_plugin_keys))
        self.assertEqual(plugin_manifest["name"], "eutectic")
        self.assertEqual(plugin_manifest["author"]["name"], "Zac de Lusignan")
        self.assertEqual(len(plugin_manifest["suggestedPrompts"]), 3)
        self.assertTrue((REPO_ROOT / plugin_manifest["logo"]).is_file())

        hooks_cfg = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(list(hooks_cfg.keys()), ["eutectic"])
        hook_spec = hooks_cfg["eutectic"]
        self.assertIn("PreToolUse", hook_spec)
        self.assertIn("PostToolUse", hook_spec)
        for ev in ("PreToolUse", "PostToolUse"):
            entry = hook_spec[ev][0]
            self.assertIn("matcher", entry)
            cmd_str = entry["hooks"][0]["command"]
            self.assertNotIn("python3 ./hooks/", cmd_str)
            self.assertIn("PLUGIN_ROOT", cmd_str)
            self.assertIn("eutectic_hook.py", cmd_str)
            self.assertEqual(entry["hooks"][0]["timeout"], 10)

        ws_example = REPO_ROOT / "examples" / "workspace-eutectic.example.json"
        with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(ws_example)}):
            loaded_ws = load_config()
        self.assertIn("pricing_engine.py", loaded_ws.core_code_build_keywords)
        self.assertIn(str(ws_example), loaded_ws.sources)
        self.assertEqual(loaded_ws.config_warnings, ())
        self.assertEqual(loaded_ws.thresholds.max_inline_doc_edits, 10)
        self.assertEqual(loaded_ws.thresholds.max_inline_doc_batches, 2)
        self.assertEqual(loaded_ws.thresholds.max_spec_audit_rounds, 2)
        self.assertEqual(loaded_ws.thresholds.max_worker_test_failures, 1)
        self.assertEqual(loaded_ws.thresholds.max_worker_turns, 50)
        self.assertEqual(loaded_ws.thresholds.scout_offload_transcript_bytes, 250_000)
        self.assertAlmostEqual(loaded_ws.thresholds.gemini_neon_xhigh_floor, 0.02)

        mp_example = REPO_ROOT / "examples" / "multi-provider.example.json"
        with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(mp_example)}):
            loaded_mp = load_config()
        self.assertEqual(loaded_mp.preset, "multi-provider")
        self.assertEqual(loaded_mp.models.architect, "o3")
        self.assertEqual(loaded_mp.models.builder_xhigh, "gemini-2.5-pro")
        self.assertEqual(loaded_mp.config_warnings, ())

        cc_example = json.loads(
            (REPO_ROOT / "examples" / "claude-code-settings.example.json").read_text(encoding="utf-8")
        )
        self.assertIn("hooks", cc_example)
        self.assertIn("PreToolUse", cc_example["hooks"])
        self.assertIn("PostToolUse", cc_example["hooks"])

    def test_repo_hygiene_paths_and_svg_safety(self) -> None:
        patterns: list[str] = [
            r"/(?:Users|home)/[A-Za-z0-9._-]+/",
            r"[A-Za-z]:\\Users\\[A-Za-z0-9._-]+\\",
        ]
        extra_env = (
            os.environ.get("EUTECTIC_HYGIENE_PATTERNS_FILE", "").strip()
            or os.environ.get("MODEL_ROUTER_HYGIENE_PATTERNS_FILE", "").strip()
        )
        extra_files: list[Path] = (
            [Path(extra_env).expanduser()]
            if extra_env
            else [
                Path.home() / ".config" / "eutectic" / "private-hygiene-patterns.txt",
                Path.home() / ".config" / "model-router" / "private-hygiene-patterns.txt",
            ]
        )
        for extra_file in extra_files:
            if extra_file.is_file():
                patterns.extend(
                    line.strip()
                    for line in extra_file.read_text(encoding="utf-8").splitlines()
                    if line.strip() and not line.strip().startswith("#")
                )
        checker = re.compile("|".join(patterns), re.IGNORECASE)
        hits: list[str] = []
        for path in REPO_ROOT.rglob("*"):
            if (
                ".git" in path.parts
                or "__pycache__" in path.parts
                or any(part.endswith(".egg-info") for part in path.parts)
                or not path.is_file()
            ):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            rel = path.relative_to(REPO_ROOT)
            m = checker.search(text)
            if m is not None:
                hits.append(f"{rel}: matched '{m.group(0)}'")
        self.assertEqual(hits, [], f"Repository hygiene check failed: {hits}")

        # Enforce zero U+2014/U+2013 dashes across README.md, docs/, rules/, skills/, src/, tests/, hooks/, benchmarks/, and examples/.
        dash_targets: list[Path] = []
        readme_path = REPO_ROOT / "README.md"
        if readme_path.is_file():
            dash_targets.append(readme_path)
        for subdir in ("docs", "rules", "skills", "src", "tests", "hooks", "benchmarks", "examples"):
            sub_root = REPO_ROOT / subdir
            if not sub_root.is_dir():
                continue
            for p in sorted(sub_root.rglob("*")):
                if (
                    "__pycache__" in p.parts
                    or any(part.endswith(".egg-info") for part in p.parts)
                    or not p.is_file()
                ):
                    continue
                dash_targets.append(p)
        dash_hits: list[str] = []
        for p in dash_targets:
            try:
                content = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if "\u2014" in content or "\u2013" in content:
                dash_hits.append(str(p.relative_to(REPO_ROOT)))
        self.assertEqual(dash_hits, [], f"Found forbidden U+2014/U+2013 dash characters in: {dash_hits}")

        # Enforce zero <text> elements in SVG assets (GitHub Camo web-font safety).
        for svg_path in sorted((REPO_ROOT / "assets").glob("*.svg")):
            svg_txt = svg_path.read_text(encoding="utf-8")
            self.assertNotIn("<text", svg_txt.lower(), f"SVG contains <text> element: {svg_path.name}")

    def test_root_coordinator_protection_and_repo_free_handoff_text(self) -> None:
        """Root coordinator stays immune across CHECKPOINT/plan/SYSTEM_MESSAGE; forked workers & repo-free handoffs work."""
        # 1. Root coordinator transcript with CHECKPOINT, enter_plan_mode, and <SYSTEM_MESSAGE> rows.
        coord_dir = self.tmp_dir / "root_coord"
        coord_dir.mkdir(parents=True)
        coord_tr = coord_dir / "transcript.jsonl"
        coord_full = coord_dir / "transcript_full.jsonl"
        coord_rows = [
            json.dumps({"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Coordinate release."}),
            json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "swarm", "args": {"action": "title", "title": "Release Swarm"}}],
                }
            ),
            json.dumps({"step_index": 2, "type": "CHECKPOINT", "content": "Context compacted"}),
            json.dumps(
                {
                    "step_index": 3,
                    "type": "SYSTEM_MESSAGE",
                    "content": "<SYSTEM_MESSAGE>\nenter_plan_mode active; [swarm] new board message #12\n</SYSTEM_MESSAGE>",
                }
            ),
            *[
                json.dumps({"step_index": 4 + i, "type": "PLANNER_RESPONSE", "content": f"coord step {i}"})
                for i in range(60)
            ],
        ]
        coord_full.write_text("\n".join(coord_rows) + "\n", encoding="utf-8")
        self.assertFalse(is_swarm_or_kernel_transcript(str(coord_tr)))
        self.assertIsNone(
            check_worker_context_horizon(
                {"Path": "/repo/src/app.py"}, "", str(coord_tr), tool_name="edit_file"
            )
        )

        # Compacted root coordinator starting with CHECKPOINT + <SYSTEM_MESSAGE> + swarm(action="title") stays protected.
        compact_dir = self.tmp_dir / "compact_coord"
        compact_dir.mkdir(parents=True)
        compact_tr = compact_dir / "transcript.jsonl"
        (compact_dir / "transcript_full.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"step_index": 0, "type": "CHECKPOINT", "content": "compacted"}),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "SYSTEM_MESSAGE",
                            "content": "<SYSTEM_MESSAGE>\nenter_plan_mode active\n</SYSTEM_MESSAGE>",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 2,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [{"name": "swarm", "args": {"action": "title", "title": "Main"}}],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertFalse(is_swarm_or_kernel_transcript(str(compact_tr)))

        # 2. Forked worker branching from coordinator history IS still detected and guarded.
        fork_dir = self.tmp_dir / "forked_scout"
        fork_dir.mkdir(parents=True)
        fork_tr = fork_dir / "transcript.jsonl"
        fork_full = fork_dir / "transcript_full.jsonl"
        fork_full.write_text(
            "\n".join(
                [
                    json.dumps({"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Audit repo."}),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [{"name": "swarm", "args": {"action": "add", "name": "s1", "brief": "@s1 [scout]"}}],
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 2,
                            "type": "SYSTEM_MESSAGE",
                            "content": "You have just started. Your assignment (recorded on the board as #7 for @s1):\n\n@s1 [scout]\nInspect only.",
                        }
                    ),
                    json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "content": "Scanning."}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertTrue(is_swarm_or_kernel_transcript(str(fork_tr)))
        pola_deny = check_worker_readonly_pola(
            {"Path": "/repo/src/app.py"}, "", str(fork_tr), tool_name="edit_file"
        )
        self.assertIsNotNone(pola_deny)
        assert pola_deny is not None
        self.assertIn("[worker.readonly_pola_denied]", pola_deny["reason"])

        # 3. Repo-free handoff text omits git add/commit prompts when cwd has no .git directory.
        non_git_cwd = self.tmp_dir / "workspace_without_git"
        non_git_cwd.mkdir(parents=True)
        git_cwd = self.tmp_dir / "workspace_with_git"
        (git_cwd / ".git").mkdir(parents=True)

        worker_dir = self.tmp_dir / "horizon_worker"
        worker_dir.mkdir(parents=True)
        worker_tr = worker_dir / "transcript.jsonl"
        worker_full = worker_dir / "transcript_full.jsonl"
        worker_full.write_text(
            "\n".join(
                [
                    json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@w [builder-xhigh]\nRun task."}),
                    *[
                        json.dumps({"step_index": i + 1, "type": "PLANNER_RESPONSE", "content": f"turn {i}"})
                        for i in range(50)
                    ],
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        # Direct guard + end-to-end decide() in non-git cwd: zero git add/commit instructions.
        deny_no_git_cmd = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_xhigh,
                "conversationId": "conv-nogit",
                "cwd": str(non_git_cwd),
                "transcriptPath": str(worker_tr),
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python3 -m unittest"}},
            }
        )
        self.assertEqual(deny_no_git_cmd["decision"], "deny")
        self.assertIn("[worker.context_horizon_exceeded]", deny_no_git_cmd["reason"])
        self.assertNotIn("git status/diff/log/add/commit", deny_no_git_cmd["reason"])
        self.assertNotIn("commit any verified branch changes", deny_no_git_cmd["reason"])

        deny_no_git_edit = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_xhigh,
                "conversationId": "conv-nogit",
                "cwd": str(non_git_cwd),
                "transcriptPath": str(worker_tr),
                "toolCall": {"name": "edit_file", "args": {"Path": str(non_git_cwd / "notes.py")}},
            }
        )
        self.assertEqual(deny_no_git_edit["decision"], "deny")
        self.assertIn("[worker.context_horizon_exceeded]", deny_no_git_edit["reason"])
        self.assertNotIn("commit any verified branch changes", deny_no_git_edit["reason"])

        # Same worker in a git repo cwd keeps the git handoff instructions.
        deny_git_cmd = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_xhigh,
                "conversationId": "conv-git",
                "cwd": str(git_cwd),
                "transcriptPath": str(worker_tr),
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python3 -m unittest"}},
            }
        )
        self.assertEqual(deny_git_cmd["decision"], "deny")
        self.assertIn("git status/diff/log/add/commit", deny_git_cmd["reason"])
        self.assertIn("commit any verified branch changes", deny_git_cmd["reason"])

    @unittest.skipIf(os.name != "posix" or not hasattr(socket, "AF_UNIX"), "POSIX AF_UNIX required")
    def test_v042_compiled_shim_large_frames_fallback_failopen_security_sidecar_and_sigterm(self) -> None:
        """Real compiled eutectic-shim verifies >100KiB..16MiB frames, fallback spill, fail-open/closed, security & SIGTERM."""
        with tempfile.TemporaryDirectory(prefix="eut42_") as td:
            root = Path(td)
            shim_dest = root / "bin" / "eutectic-shim"
            shim = compile_shim(shim_dest)
            if shim is None:
                self.skipTest("C compiler unavailable for eutectic-shim")

            # 1. .sha256 sidecar cache hit and automatic recompile on hash mismatch.
            sidecar = shim.with_name(f"{shim.name}.sha256")
            self.assertTrue(sidecar.is_file())
            src_hash = hashlib.sha256(
                (REPO_ROOT / "src" / "eutectic" / "eutectic_shim.c").read_bytes()
            ).hexdigest()
            self.assertEqual(sidecar.read_text(encoding="utf-8").strip(), src_hash)
            real_bytes = shim.read_bytes()
            shim.write_bytes(b"#!/bin/sh\necho stub\n")
            os.chmod(shim, 0o700)
            self.assertEqual(compile_shim(shim_dest), shim)
            self.assertEqual(shim.read_bytes(), b"#!/bin/sh\necho stub\n")  # sidecar matched -> skipped
            sidecar.write_text("0" * 64 + "\n", encoding="utf-8")
            self.assertEqual(compile_shim(shim_dest), shim)
            self.assertEqual(sidecar.read_text(encoding="utf-8").strip(), src_hash)
            self.assertNotEqual(shim.read_bytes(), b"#!/bin/sh\necho stub\n")
            self.assertGreater(len(real_bytes), 1000)

            # 2. Large frame round-trips (> 100 KiB and 2 MiB) + 16 MiB MAX_FRAME_BYTES boundary.
            self.assertEqual(daemon_mod.MAX_FRAME_BYTES, 16 * 1024 * 1024)
            self.assertEqual(len(daemon_mod.encode_frame(b"x" * daemon_mod.MAX_FRAME_BYTES)), 4 + daemon_mod.MAX_FRAME_BYTES)
            with self.assertRaises(ValueError):
                daemon_mod.encode_frame(b"x" * (daemon_mod.MAX_FRAME_BYTES + 1))

            sock_dir = root / "r"
            sock_path = sock_dir / "s.sock"
            daemon = daemon_mod.ensure_daemon(
                sock_path,
                handler=lambda p: {
                    "decision": "allow",
                    "echo_len": len(str(p.get("blob") or "")),
                    "sha256": hashlib.sha256(str(p.get("blob") or "").encode("utf-8")).hexdigest(),
                },
                idle_timeout_s=30.0,
            )
            self.assertIsNotNone(daemon)
            try:
                for blob_len in (160_000, 2_200_000):
                    blob = ("A" * 997 + "\n") * (blob_len // 998) + "Z" * (blob_len % 998)
                    payload = json.dumps({"blob": blob}, separators=(",", ":")).encode("utf-8")
                    self.assertGreater(len(payload), 100_000)
                    proc = subprocess.run(
                        [str(shim), str(sock_path)],
                        input=payload,
                        capture_output=True,
                        timeout=15,
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="ignore"))
                    resp = json.loads(proc.stdout.decode("utf-8"))
                    self.assertEqual(resp["decision"], "allow")
                    self.assertEqual(resp["echo_len"], len(blob))
                    self.assertEqual(resp["sha256"], hashlib.sha256(blob.encode("utf-8")).hexdigest())
            finally:
                daemon_mod.shutdown_daemon(sock_path)

            # 3. Prepare ENOENT missing socket & ECONNREFUSED stale socket for fallback / fail-open / fail-closed tests.
            missing_sock = root / "missing" / "s.sock"
            stale_dir = root / "stale"
            stale_dir.mkdir(mode=0o700)
            os.chmod(stale_dir, 0o700)
            stale_sock = stale_dir / "s.sock"
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(stale_sock))
            listener.listen(1)
            listener.close()  # Leaves stale socket file -> connect() returns ECONNREFUSED.

            fb_script = root / "fb.py"
            fb_script.write_text(
                "import hashlib, json, sys\n"
                "data = sys.stdin.buffer.read()\n"
                "obj = json.loads(data.decode('utf-8'))\n"
                "print(json.dumps({'via': 'fallback', 'bytes': len(data), "
                "'blob_len': len(obj.get('blob', '')), "
                "'sha256': hashlib.sha256(data).hexdigest()}))\n",
                encoding="utf-8",
            )
            big_payload = json.dumps({"blob": "B" * 140_000}, separators=(",", ":")).encode("utf-8")
            big_sha = hashlib.sha256(big_payload).hexdigest()

            # 3a. `-- <fallback>` mkstemp stdin spill & execvp on ENOENT and ECONNREFUSED.
            for label, target_sock in (("ENOENT", missing_sock), ("ECONNREFUSED", stale_sock)):
                proc = subprocess.run(
                    [str(shim), str(target_sock), "--", sys.executable, str(fb_script)],
                    input=big_payload,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=f"{label}: {proc.stderr!r}")
                fb_out = json.loads(proc.stdout.decode("utf-8"))
                self.assertEqual(fb_out["via"], "fallback", msg=label)
                self.assertEqual(fb_out["bytes"], len(big_payload), msg=label)
                self.assertEqual(fb_out["blob_len"], 140_000, msg=label)
                self.assertEqual(fb_out["sha256"], big_sha, msg=label)

            # 3b. EUTECTIC_FALLBACK_CMD env fallback on ECONNREFUSED.
            env_fb = {
                **os.environ,
                "EUTECTIC_FALLBACK_CMD": f'"{sys.executable}" "{fb_script}"',
            }
            proc_env_fb = subprocess.run(
                [str(shim), str(stale_sock)],
                input=big_payload,
                env=env_fb,
                capture_output=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc_env_fb.returncode, 0)
            self.assertEqual(json.loads(proc_env_fb.stdout.decode("utf-8"))["sha256"], big_sha)

            # 3c. Default fail-open ({} + stderr warning) without fallback on ENOENT & ECONNREFUSED.
            clean_env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("EUTECTIC_FALLBACK_CMD", "EUTECTIC_TRANSPORT_FAIL_CLOSED")
            }
            for label, target_sock in (("ENOENT", missing_sock), ("ECONNREFUSED", stale_sock)):
                proc_open = subprocess.run(
                    [str(shim), str(target_sock)],
                    input=b'{"ping":1}',
                    env=clean_env,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(proc_open.returncode, 0, msg=label)
                self.assertEqual(json.loads(proc_open.stdout.decode("utf-8")), {}, msg=label)
                self.assertIn(
                    "eutectic-shim: transport fallback open",
                    proc_open.stderr.decode("utf-8", errors="ignore"),
                    msg=label,
                )

            # 3d. EUTECTIC_TRANSPORT_FAIL_CLOSED=1 returns tagged deny on ENOENT & ECONNREFUSED.
            fc_env = {**clean_env, "EUTECTIC_TRANSPORT_FAIL_CLOSED": "1"}
            for label, target_sock in (("ENOENT", missing_sock), ("ECONNREFUSED", stale_sock)):
                proc_fc = subprocess.run(
                    [str(shim), str(target_sock)],
                    input=b'{"ping":1}',
                    env=fc_env,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(proc_fc.returncode, 0, msg=label)
                fc_json = json.loads(proc_fc.stdout.decode("utf-8"))
                self.assertEqual(fc_json["decision"], "deny", msg=label)
                self.assertIs(fc_json["continue"], False, msg=label)
                self.assertEqual(fc_json["reason"], "eutectic transport fail-closed", msg=label)

            # 4. Security validation fail-closed (!S_ISSOCK & insecure dir mode 0o755) EVEN WITH -- <fallback>!
            sec_dir = root / "sec"
            sec_dir.mkdir(mode=0o700)
            os.chmod(sec_dir, 0o700)
            reg_file = sec_dir / "not_a_sock.sock"
            reg_file.write_text("regular file", encoding="utf-8")

            bad_perm_dir = root / "badperm"
            bad_perm_dir.mkdir(mode=0o755)
            os.chmod(bad_perm_dir, 0o755)
            bad_perm_sock = bad_perm_dir / "s.sock"

            for label, bad_target in (("non_socket", reg_file), ("insecure_dir", bad_perm_sock)):
                proc_sec = subprocess.run(
                    [str(shim), str(bad_target), "--", sys.executable, str(fb_script)],
                    input=b'{"ping":1}',
                    env=clean_env,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(proc_sec.returncode, 0, msg=label)
                sec_json = json.loads(proc_sec.stdout.decode("utf-8"))
                self.assertEqual(sec_json["decision"], "deny", msg=label)
                self.assertIs(sec_json["continue"], False, msg=label)
                self.assertIn("socket_security_validation_failed", sec_json["reason"], msg=label)

            # 5. Daemon st_ino unlink on idle timeout, replacement-inode preservation, and SIGTERM subprocess.
            idle_sock = root / "idle" / "s.sock"
            idle_daemon = daemon_mod.ensure_daemon(
                idle_sock, handler=lambda _: {"ok": True}, idle_timeout_s=0.15
            )
            self.assertIsNotNone(idle_daemon)
            assert idle_daemon is not None
            self.assertTrue(idle_sock.exists())
            for _ in range(100):
                if not idle_sock.exists() and idle_daemon._closed:
                    break
                time.sleep(0.03)
            self.assertTrue(idle_daemon._closed)
            self.assertFalse(idle_sock.exists())

            # st_ino preservation: replacing socket path with a newer socket prevents old daemon from unlinking it.
            ino_sock = root / "ino" / "s.sock"
            d1 = FramedSuiteDaemon(ino_sock, handler=lambda _: {"d": 1}, idle_timeout_s=30.0)
            old_ino = os.lstat(ino_sock).st_ino
            ino_sock.unlink()
            d2 = FramedSuiteDaemon(ino_sock, handler=lambda _: {"d": 2}, idle_timeout_s=30.0)
            try:
                self.assertNotEqual(os.lstat(ino_sock).st_ino, old_ino)
                d1.server_close()
                self.assertTrue(ino_sock.exists())
            finally:
                d2.server_close()
            self.assertFalse(ino_sock.exists())

            # SIGTERM on real `python -m eutectic.daemon` subprocess unlinks socket cleanly.
            sig_sock = root / "sig" / "s.sock"
            sub_env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
            proc_d = subprocess.Popen(
                [sys.executable, "-m", "eutectic.daemon", str(sig_sock)],
                env=sub_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(150):
                    if daemon_mod.is_daemon_running(sig_sock):
                        break
                    time.sleep(0.02)
                self.assertTrue(daemon_mod.is_daemon_running(sig_sock))
                proc_d.send_signal(signal.SIGTERM)
                rc = proc_d.wait(timeout=10)
                self.assertEqual(rc, 0)
                self.assertFalse(sig_sock.exists())
            finally:
                if proc_d.poll() is None:
                    proc_d.kill()
                    proc_d.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
