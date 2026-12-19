"""Comprehensive unit tests for v0.3.0 mechanisms, guards, quota sensing, audit packets, and adapters."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from dataclasses import replace as dc_replace
from pathlib import Path
from unittest import mock

from tests.helpers import (
    HOOK_PATH,
    LEGACY_HOOK_PATH,
    REPO_ROOT,
    SRC_DIR,
    RouterTestBase,
    iso_utc,
    make_swarm_models_line,
    make_system_quota_error_line,
)

# isort: split
from eutectic import (
    CODE_EXCLUSIVITY_FLAGS,
    QUARANTINED_SCOUT_TAGS,
    REREAD_OVERRIDE_FLAGS,
    STEPDOWN_OVERRIDE_FLAGS,
    TEST_EDIT_OVERRIDE_FLAGS,
    TEST_LOCK_TAGS,
    WORKER_EDIT_OVERRIDE_FLAGS,
    ReplaySummary,
    RouterConfig,
    __version__,
    build_audit_packet,
    check_unchanged_duplicate_read,
    check_worker_context_horizon,
    check_worker_readonly_pola,
    check_worker_test_lock,
    claude_pool_exhausted,
    decide,
    detect_harness,
    effective_builder_xhigh_floors,
    explain_swarm_route,
    format_audit_packet,
    format_replay_report,
    gemini_remaining_fraction,
    gpt_pool_exhausted,
    handle_gemini_cli_payload,
    handle_manage_task,
    is_code_scoped_exclusive,
    load_config,
    main,
    parse_reset_timestamp,
    poll_transcripts_for_quota,
    prose_audit_state_path,
    quota_cache_path,
    replay_transcripts,
    resolve_audit_base_ref,
    resolve_transcript_path,
    turn_edits_state_path,
    worker_roster_state_path,
)
from eutectic.guards import (
    _extract_message_header_tags,
    _is_locked_test_path,
    handle_read_or_executor_op,
    is_swarm_or_kernel_transcript,
)
from eutectic.replay import _ReplayQuotaState


class TestV030Mechanisms(RouterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.models = RouterConfig.default().models
        self.t0 = 1795340000.0

    def test_resolve_transcript_path_explicit_brain_fallback_and_traversal_rejection(self) -> None:
        self.transcript_path.write_text('{"step_index": 0, "type": "USER_INPUT"}\n', encoding="utf-8")
        # Priority order: agentTranscriptPath > transcriptPath > transcript_path > agent_transcript_path
        self.assertEqual(
            resolve_transcript_path(
                {
                    "agentTranscriptPath": " /a/agent.jsonl ",
                    "transcriptPath": "/b/tr.jsonl",
                    "transcript_path": "/c/cc.jsonl",
                }
            ),
            "/a/agent.jsonl",
        )
        self.assertEqual(resolve_transcript_path({"transcriptPath": "/b/tr.jsonl"}), "/b/tr.jsonl")
        self.assertEqual(resolve_transcript_path({"transcript_path": "/c/cc.jsonl"}), "/c/cc.jsonl")
        self.assertEqual(resolve_transcript_path({"agent_transcript_path": "/d/ag.jsonl"}), "/d/ag.jsonl")

        # Fallback via conversationId / session_id into EUTECTIC_BRAIN_DIR
        self.assertEqual(
            resolve_transcript_path({"conversationId": "conv1"}),
            str(self.transcript_path),
        )
        self.assertEqual(
            resolve_transcript_path({"session_id": "conv1"}),
            str(self.transcript_path),
        )

        # Fallback prefers transcript_full.jsonl when transcript.jsonl is absent
        self.transcript_path.unlink()
        self.transcript_full_path.write_text('{"step_index": 0, "type": "USER_INPUT"}\n', encoding="utf-8")
        self.assertEqual(
            resolve_transcript_path({"conversationId": "conv1"}),
            str(self.transcript_full_path),
        )

        # Reject path traversal and empty IDs
        for bad_id in ("", "   ", ".", "..", "../conv1", "conv1/sub", "conv1\\sub", "a..b"):
            with self.subTest(bad_id=bad_id):
                self.assertEqual(resolve_transcript_path({"conversationId": bad_id}), "")

        # Wired in decide() without explicit transcriptPath: brain fallback detects worker POLA
        self.transcript_full_path.write_text(
            json.dumps(
                {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@repo-scout [scout]\nInspect repo."}
            )
            + "\n",
            encoding="utf-8",
        )
        res = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_high,
                "conversationId": "conv1",
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/a.py"}},
            }
        )
        self.assertEqual(res["decision"], "deny")
        self.assertIn("[worker.readonly_pola_denied]", res["reason"])

        # Wired in PostToolUse via agentTranscriptPath
        t_snap = self.t0 + 50.0
        self.transcript_full_path.write_text(
            make_swarm_models_line(t_snap, claude_pct="0%", gemini_pct="88%", claude_reset_ts=t_snap + 900.0)
            + "\n",
            encoding="utf-8",
        )
        with mock.patch("eutectic.quota.time.time", return_value=t_snap + 5.0):
            post_res = decide(
                {
                    "hookEventName": "PostToolUse",
                    "agentTranscriptPath": str(self.transcript_full_path),
                    "toolCall": {"name": "swarm", "args": {"action": "models"}},
                }
            )
        self.assertEqual(post_res, {})
        cached = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertTrue(cached["exhausted"])

    def test_is_swarm_or_kernel_transcript_root_user_prompt_false_and_worker_true(self) -> None:
        # Parent Antigravity USER_INPUT mentioning worker role tags MUST return False!
        parent_tr = self.tmp_dir / "parent_user_input.jsonl"
        parent_tr.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "content": "Dispatch [builder-research] and [architect-dyad] for this task.",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertFalse(is_swarm_or_kernel_transcript(str(parent_tr)))

        # USER_EXPLICIT source without USER_INPUT type also returns False
        explicit_tr = self.tmp_dir / "parent_explicit.jsonl"
        explicit_tr.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "PROMPT",
                    "source": "USER_EXPLICIT",
                    "content": "Run [scout] and [cross-audit].",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertFalse(is_swarm_or_kernel_transcript(str(explicit_tr)))

        # Non-sidechain Claude Code parent user prompt mentioning [builder-research] returns False
        cc_parent = self.tmp_dir / "cc_parent_tags.jsonl"
        cc_parent.write_text(
            json.dumps(
                {
                    "type": "user",
                    "isSidechain": False,
                    "message": {
                        "role": "user",
                        "content": "Use [builder-research] and [architect-dyad] on this repository.",
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertFalse(is_swarm_or_kernel_transcript(str(cc_parent)))

        # Positive cases: /subagents/, isSidechain=True, step_index=0 SYSTEM_MESSAGE, <swarm_worker>
        sub_tr = self.tmp_dir / "subagents" / "agent-1.jsonl"
        sub_tr.parent.mkdir(parents=True)
        sub_tr.write_text("{}\n", encoding="utf-8")
        self.assertTrue(is_swarm_or_kernel_transcript(str(sub_tr)))

        sidechain_tr = self.tmp_dir / "cc_sidechain.jsonl"
        sidechain_tr.write_text(
            json.dumps({"type": "user", "isSidechain": True, "message": {"role": "user", "content": "hi"}})
            + "\n",
            encoding="utf-8",
        )
        self.assertTrue(is_swarm_or_kernel_transcript(str(sidechain_tr)))

        sys_worker = self.tmp_dir / "agy_worker.jsonl"
        sys_worker.write_text(
            json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "You have just started."})
            + "\n",
            encoding="utf-8",
        )
        self.assertTrue(is_swarm_or_kernel_transcript(str(sys_worker)))

    def test_inline_flag_isolation_role_calibrated_horizons_and_read_horizon_gating(self) -> None:
        # 1. Role-calibrated turn caps: scout=20, auditor=24, grunt=25, builder/dyad=50
        role_cases = (
            ("@w-scout [scout]\nMap src/.", 20, "read_file"),
            ("@w-q [q-scout]\nSummarize docs/.", 20, "read_file"),
            ("@w-sl [scout-low]\nList modules.", 20, "read_file"),
            ("@w-ca [cross-audit]\nAudit git diff.", 24, "read_file"),
            ("@w-ta [triad-audit]\nAudit diff.", 24, "read_file"),
            ("@w-for [forensic]\nFind root cause.", 24, "read_file"),
            ("@w-arch [architect]\nReview invariants.", 24, "read_file"),
            ("@w-grunt [grunt]\nRun pytest sweep.", 25, "edit_file"),
            ("@w-glow [grunt-low]\nStage and commit.", 25, "edit_file"),
            ("@w-dyad [architect-dyad]\nDebate hypothesis.", 50, "edit_file"),
            ("@w-ab [architect-build]\nSurgical math fix.", 50, "edit_file"),
            ("@w-build [builder-xhigh]\nImplement core.", 50, "edit_file"),
        )
        for header_text, cap, tool in role_cases:
            with self.subTest(header=header_text, cap=cap, tool=tool):
                tr = self.tmp_dir / f"horizon_{cap}_{tool}.jsonl"
                header = json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": header_text})
                rows_below = [
                    header,
                    *[
                        json.dumps({"step_index": i + 1, "type": "PLANNER_RESPONSE", "content": f"t{i}"})
                        for i in range(cap - 1)
                    ],
                ]
                tr.write_text("\n".join(rows_below) + "\n", encoding="utf-8")
                args: dict[str, str] = {"Path": "/repo/src/mod.py"}
                self.assertIsNone(
                    check_worker_context_horizon(args, "", str(tr), tool_name=tool)
                )

                rows_at = [
                    *rows_below,
                    json.dumps({"step_index": cap, "type": "PLANNER_RESPONSE", "content": "at-cap"}),
                ]
                tr.write_text("\n".join(rows_at) + "\n", encoding="utf-8")
                deny = check_worker_context_horizon(args, "", str(tr), tool_name=tool)
                self.assertIsNotNone(deny)
                assert deny is not None
                self.assertEqual(deny["decision"], "deny")
                self.assertIn("[worker.context_horizon_exceeded]", deny["reason"])
                self.assertIn(f"(cap: {cap})", deny["reason"])
                if tool == "read_file":
                    self.assertIn("Stop reading", deny["reason"])
                    # Internal /brain/ and non-worktree /.gemini/ reads remain allowed
                    self.assertIsNone(
                        check_worker_context_horizon(
                            {"Path": "/tmp/brain/c1/notes.md"}, "", str(tr), tool_name="read_file"
                        )
                    )
                    self.assertIsNone(
                        check_worker_context_horizon(
                            {"Path": "/repo/.gemini/rules.md"}, "", str(tr), tool_name="read_file"
                        )
                    )

        # 2. [allow-inline]/[allow-gemini] MUST NOT bypass worker horizon, POLA, test-lock, or trajectory!
        scout_tr = self.tmp_dir / "w_scout_inline.jsonl"
        scout_rows = [
            json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@s [scout] Read files."}),
            *[
                json.dumps({"step_index": i + 1, "type": "PLANNER_RESPONSE", "content": f"t{i}"})
                for i in range(20)
            ],
        ]
        scout_tr.write_text("\n".join(scout_rows) + "\n", encoding="utf-8")
        for flag in ("[allow-inline]", "[allow-gemini]", "[inline-gemini]"):
            with self.subTest(flag=flag):
                res_h = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": self.models.builder_high,
                        "conversationId": "w-scout-inline",
                        "lastUserInput": f"{flag} keep reading",
                        "transcriptPath": str(scout_tr),
                        "toolCall": {"name": "read_file", "args": {"Path": "/repo/src/core.py"}},
                    }
                )
                self.assertEqual(res_h["decision"], "deny")
                self.assertIn("[worker.context_horizon_exceeded]", res_h["reason"])
                self.assertIn("Stop reading", res_h["reason"])

        # Under horizon (5 turns), [allow-inline] still MUST NOT bypass POLA or test-lock or trajectory!
        scout_short = self.tmp_dir / "w_scout_short.jsonl"
        scout_short.write_text(
            json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@s [scout] Read."}) + "\n",
            encoding="utf-8",
        )
        res_pola = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_high,
                "conversationId": "w-pola-inline",
                "lastUserInput": "[allow-inline] edit anyway",
                "transcriptPath": str(scout_short),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/core.py"}},
            }
        )
        self.assertEqual(res_pola["decision"], "deny")
        self.assertIn("[worker.readonly_pola_denied]", res_pola["reason"])

        lock_tr = self.tmp_dir / "w_lock_inline.jsonl"
        lock_tr.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": "@b [builder-xhigh] [locked-tests] Implement parser.",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        res_lock = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_xhigh,
                "conversationId": "w-lock-inline",
                "lastUserInput": "[allow-inline] tweak test",
                "transcriptPath": str(lock_tr),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/tests/test_parser.py"}},
            }
        )
        self.assertEqual(res_lock["decision"], "deny")
        self.assertIn("[worker.test_lock_denied]", res_lock["reason"])

        # [allow-inline] MUST NOT bypass worker failure-streak trajectory guard either!
        traj_tr = self.tmp_dir / "w_traj_inline.jsonl"
        traj_tr.write_text(
            "\n".join(
                [
                    json.dumps(
                        {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@w [builder-high] Fix bug."}
                    ),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {"id": "c1", "name": "run_command", "args": {"CommandLine": "pytest -q"}}
                            ],
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 2,
                            "type": "TOOL_RESULT",
                            "tool_call_id": "c1",
                            "content": "Command exited with code 1\n=== 1 failed ===",
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        res_traj = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_high,
                "conversationId": "w-traj-inline",
                "lastUserInput": "[allow-inline] retry edit anyway",
                "transcriptPath": str(traj_tr),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
            }
        )
        self.assertEqual(res_traj["decision"], "deny")
        self.assertIn("[trajectory.escalate_to_xhigh]", res_traj["reason"])

        # Scout brief mentioning [builder-xhigh] on a later body line remains a 20-turn read-only scout!
        body_bleed_tr = self.tmp_dir / "w_scout_body_mention.jsonl"
        body_bleed_tr.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": (
                        "You have just started.\n\n@repo-scout [scout]\n"
                        "Digest src/ so [builder-xhigh] can implement Wave 2."
                    ),
                }
            )
            + "\n",
            encoding="utf-8",
        )
        bleed_pola = check_worker_readonly_pola(
            {"Path": "/repo/src/core.py"}, "", str(body_bleed_tr), tool_name="edit_file"
        )
        self.assertIsNotNone(bleed_pola)
        assert bleed_pola is not None
        self.assertIn("[worker.readonly_pola_denied]", bleed_pola["reason"])

        # Claude Code sidechain worker: [allow-inline] does not bypass horizon, Read horizon, POLA, or test-lock
        cc_scout = self.tmp_dir / "subagents" / "cc_scout.jsonl"
        cc_scout.parent.mkdir(parents=True, exist_ok=True)
        cc_rows = [
            json.dumps(
                {
                    "type": "user",
                    "isSidechain": True,
                    "message": {"role": "user", "content": "@s [scout] Inspect repo."},
                }
            ),
            *[
                json.dumps(
                    {
                        "type": "assistant",
                        "isSidechain": True,
                        "message": {"role": "assistant", "model": "sonnet", "content": f"step {i}"},
                    }
                )
                for i in range(20)
            ],
        ]
        cc_scout.write_text("\n".join(cc_rows) + "\n", encoding="utf-8")
        cc_cfg = RouterConfig.default("claude-code")
        cc_read_deny = decide(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "cc-s1",
                "last_user_input": "[allow-inline] keep reading",
                "transcript_path": str(cc_scout),
                "tool_name": "Read",
                "tool_input": {"file_path": "/repo/src/core.py"},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(cc_read_deny["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("Stop reading", cc_read_deny["hookSpecificOutput"]["permissionDecisionReason"])

        cc_pola_tr = self.tmp_dir / "subagents" / "cc_scout_short.jsonl"
        cc_pola_tr.write_text(
            json.dumps(
                {
                    "type": "user",
                    "isSidechain": True,
                    "message": {"role": "user", "content": "@s [scout] Inspect repo."},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        cc_bash_deny = decide(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "cc-s2",
                "transcript_path": str(cc_pola_tr),
                "tool_name": "Bash",
                "tool_input": {"command": "git commit -m 'bad'"},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(cc_bash_deny["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("worker.readonly_pola_denied", cc_bash_deny["hookSpecificOutput"]["permissionDecisionReason"])

        cc_lock_tr = self.tmp_dir / "subagents" / "cc_lock.jsonl"
        cc_lock_tr.write_text(
            json.dumps(
                {
                    "type": "user",
                    "isSidechain": True,
                    "message": {"role": "user", "content": "@b [builder] [locked-tests] Fix bug."},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        cc_lock_deny = decide(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "cc-s3",
                "last_user_input": "[allow-inline] touch test",
                "transcript_path": str(cc_lock_tr),
                "tool_name": "Edit",
                "tool_input": {"file_path": "/repo/tests/test_bug.py"},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(cc_lock_deny["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("worker.test_lock_denied", cc_lock_deny["hookSpecificOutput"]["permissionDecisionReason"])

    def test_manage_task_consecutive_status_poll_guard_and_resets(self) -> None:
        tr = self.tmp_dir / "poll_tr.jsonl"
        poll_row = lambda idx, tid="task-42", act="status": json.dumps(  # noqa: E731
            {
                "step_index": idx,
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{"name": "manage_task", "args": {"Action": act, "TaskId": tid}}],
            }
        )

        # 0 prior polls -> allowed
        tr.write_text("", encoding="utf-8")
        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "transcriptPath": str(tr),
                    "toolCall": {"name": "manage_task", "args": {"Action": "status", "TaskId": "task-42"}},
                }
            ),
            {"decision": "allow"},
        )

        # 1 prior poll -> allowed
        tr.write_text(poll_row(1) + "\n", encoding="utf-8")
        self.assertEqual(
            handle_manage_task({"Action": "status", "TaskId": "task-42"}, "", str(tr)),
            {"decision": "allow"},
        )

        # 2 prior consecutive polls on same TaskId -> denied!
        tr.write_text(poll_row(1) + "\n" + poll_row(2) + "\n", encoding="utf-8")
        deny = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "transcriptPath": str(tr),
                "toolCall": {"name": "manage_task", "args": {"Action": "status", "TaskId": "task-42"}},
            }
        )
        self.assertEqual(deny["decision"], "deny")
        self.assertIn("[executor.task_status_poll_denied]", deny["reason"])
        self.assertIn("NotificationTimeoutSeconds", deny["reason"])

        # Different TaskId or non-status Action or [allow-schedule] -> allowed
        self.assertEqual(
            handle_manage_task({"Action": "status", "TaskId": "task-99"}, "", str(tr)),
            {"decision": "allow"},
        )
        self.assertEqual(
            handle_manage_task({"Action": "list"}, "", str(tr)),
            {"decision": "allow"},
        )
        self.assertEqual(
            handle_manage_task({"Action": "status", "TaskId": "task-42"}, "[allow-schedule]", str(tr)),
            {"decision": "allow"},
        )

        # Intervening non-manage_task tool call or SYSTEM_MESSAGE resets streak
        for reset_row in (
            json.dumps(
                {
                    "step_index": 3,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "read_file", "args": {"Path": "/repo/README.md"}}],
                }
            ),
            json.dumps({"step_index": 3, "type": "SYSTEM_MESSAGE", "content": "Task wakeup"}),
            json.dumps({"step_index": 3, "type": "USER_INPUT", "content": "Check status"}),
        ):
            tr.write_text(poll_row(1) + "\n" + poll_row(2) + "\n" + reset_row + "\n", encoding="utf-8")
            self.assertEqual(
                handle_manage_task({"Action": "status", "TaskId": "task-42"}, "", str(tr)),
                {"decision": "allow"},
            )

    def test_unchanged_duplicate_read_guard_and_bounded_parent_status_exemptions(self) -> None:
        big_file = self.tmp_dir / "big_module.py"
        big_file.write_text("\n".join(f"x_{i} = {i}  # padding line content" for i in range(400)) + "\n", encoding="utf-8")
        self.assertGreaterEqual(big_file.stat().st_size, 8_192)
        os.utime(big_file, (self.t0 - 10.0, self.t0 - 10.0))

        small_file = self.tmp_dir / "small_module.py"
        small_file.write_text("x = 1\n", encoding="utf-8")
        os.utime(small_file, (self.t0 - 10.0, self.t0 - 10.0))

        tr = self.tmp_dir / "dup_read.jsonl"
        read_row = json.dumps(
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "created_at": iso_utc(self.t0),
                "tool_calls": [{"name": "read_file", "args": {"Path": str(big_file)}}],
            }
        )
        tr.write_text(read_row + "\n", encoding="utf-8")

        # Unchanged full re-read within 20 turns is denied with ZERO disk writes!
        with mock.patch("eutectic.guards.atomic_write_json") as mock_write:
            deny = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "dup-1",
                    "transcriptPath": str(tr),
                    "toolCall": {"name": "read_file", "args": {"Path": str(big_file)}},
                }
            )
            self.assertEqual(deny["decision"], "deny")
            self.assertIn("[read.unchanged_duplicate_denied]", deny["reason"])
            self.assertIn("160", deny["reason"])
            mock_write.assert_not_called()

        # Narrow <= 160-line slice is allowed
        self.assertIsNone(
            check_unchanged_duplicate_read(
                {"Path": str(big_file), "StartLine": 1, "EndLine": 160},
                "",
                str(tr),
            )
        )
        # Wide > 160-line slice covered by prior full read is denied
        deny_wide = check_unchanged_duplicate_read(
            {"Path": str(big_file), "StartLine": 1, "EndLine": 200},
            "",
            str(tr),
        )
        self.assertIsNotNone(deny_wide)
        assert deny_wide is not None
        self.assertEqual(deny_wide["decision"], "deny")

        # [allow-reread] allows re-read
        self.assertIsNone(
            check_unchanged_duplicate_read({"Path": str(big_file)}, "[allow-reread]", str(tr))
        )

        # Small file (< 8 KB) is always allowed
        tr_small = self.tmp_dir / "dup_small.jsonl"
        tr_small.write_text(
            json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(self.t0),
                    "tool_calls": [{"name": "read_file", "args": {"Path": str(small_file)}}],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertIsNone(check_unchanged_duplicate_read({"Path": str(small_file)}, "", str(tr_small)))

        # Intervening edit resets duplicate read guard
        tr.write_text(
            read_row
            + "\n"
            + json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(self.t0 + 5.0),
                    "tool_calls": [{"name": "edit_file", "args": {"Path": str(big_file)}}],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertIsNone(check_unchanged_duplicate_read({"Path": str(big_file)}, "", str(tr)))

        # Read-only shell mentioning basename does NOT clear prior reads; mutating shell DOES reset it.
        tr.write_text(
            read_row
            + "\n"
            + json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(self.t0 + 5.0),
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": f"python3 -m py_compile {big_file.name}"}}
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        deny_ro_shell = check_unchanged_duplicate_read({"Path": str(big_file)}, "", str(tr))
        self.assertIsNotNone(deny_ro_shell)
        assert deny_ro_shell is not None
        self.assertIn("[read.unchanged_duplicate_denied]", deny_ro_shell["reason"])

        tr.write_text(
            read_row
            + "\n"
            + json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(self.t0 + 5.0),
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": f"touch {big_file.name}"}}
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertIsNone(check_unchanged_duplicate_read({"Path": str(big_file)}, "", str(tr)))

        # File mtime newer than prior read timestamp allows re-read
        tr.write_text(read_row + "\n", encoding="utf-8")
        os.utime(big_file, (self.t0 + 5.0, self.t0 + 5.0))
        self.assertIsNone(check_unchanged_duplicate_read({"Path": str(big_file)}, "", str(tr)))

        # Outside > 20 planner turns allows re-read
        os.utime(big_file, (self.t0 - 10.0, self.t0 - 10.0))
        old_rows = [
            read_row,
            *[
                json.dumps({"step_index": i + 2, "type": "PLANNER_RESPONSE", "created_at": iso_utc(self.t0 + i)})
                for i in range(21)
            ],
        ]
        tr.write_text("\n".join(old_rows) + "\n", encoding="utf-8")
        self.assertIsNone(check_unchanged_duplicate_read({"Path": str(big_file)}, "", str(tr)))

        # Claude Code Read tool duplicate detection with offset/limit
        cc_tr = self.tmp_dir / "cc_dup.jsonl"
        cc_tr.write_text(
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": iso_utc(self.t0),
                    "message": {
                        "role": "assistant",
                        "model": "sonnet",
                        "content": [
                            {"type": "tool_use", "id": "tu1", "name": "Read", "input": {"file_path": str(big_file)}}
                        ],
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        cc_cfg = RouterConfig.default("claude-code")
        cc_dup_deny = decide(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "cc-dup",
                "transcript_path": str(cc_tr),
                "tool_name": "Read",
                "tool_input": {"file_path": str(big_file), "offset": 1, "limit": 200},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(cc_dup_deny["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("read.unchanged_duplicate_denied", cc_dup_deny["hookSpecificOutput"]["permissionDecisionReason"])

        # Bounded parent status-read exemptions on heavy >= 250 KB Architect parent (NOT Executor)
        self.transcript_path.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": iso_utc(self.t0)})
            + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "created_at": iso_utc(self.t0 + 1)})
            + "\n",
            encoding="utf-8",
        )
        self.transcript_full_path.write_text("x" * 260_000, encoding="utf-8")
        # Exhaust all 12 heavy parent reads
        for i in range(12):
            self.assertEqual(
                decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": "heavy-status-exempt",
                        "lastUserInput": "Check status",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "read_file", "args": {"Path": f"/repo/src/f_{i}.py"}},
                    }
                ),
                {"decision": "allow"},
            )
        # Governance/status files & bounded <= 120-line slices on .log/.txt/.json/.md remain allowed!
        for exempt_args in (
            {"Path": "/repo/docs/STATUS.md"},
            {"Path": "/repo/DECISIONS.md"},
            {"Path": "/repo/ROADMAP.md"},
            {"Path": "/repo/CHANGELOG.md"},
            {"Path": "/repo/REPORT.md"},
            {"Path": "/repo/out/run.log", "StartLine": 1, "EndLine": 120},
            {"Path": "/repo/out/metrics.json", "StartLine": 10, "EndLine": 80},
            {"Path": "/repo/notes/summary.txt", "StartLine": 1, "EndLine": 50},
        ):
            with self.subTest(exempt_args=exempt_args):
                self.assertEqual(
                    decide(
                        {
                            "hookEventName": "PreToolUse",
                            "modelName": "orchestrator (carbon)",
                            "conversationId": "heavy-status-exempt",
                            "lastUserInput": "Check status",
                            "transcriptPath": str(self.transcript_path),
                            "toolCall": {"name": "read_file", "args": exempt_args},
                        }
                    ),
                    {"decision": "allow"},
                )
        # > 120-line log slice and .py bounded slice are still denied!
        for denied_args in (
            {"Path": "/repo/out/run.log", "StartLine": 1, "EndLine": 121},
            {"Path": "/repo/src/core.py", "StartLine": 1, "EndLine": 20},
        ):
            res_d = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "heavy-status-exempt",
                    "lastUserInput": "Check status",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "read_file", "args": denied_args},
                }
            )
            self.assertEqual(res_d["decision"], "deny")
            self.assertIn("[parent.scout_offload_required]", res_d["reason"])

    def test_readonly_pola_q_scout_test_lock_and_code_scoped_exclusivity(self) -> None:
        # 1. Read-only POLA on [scout], [q-scout], [cross-audit], and clean-room [architect] audit
        for header_text in (
            "@repo-scout [scout]\nMap call graph.",
            "@q [q-scout]\nSummarize README.",
            "@sl [scout-low]\nList files.",
            "@aud [cross-audit]\nAudit git diff.",
            "@aud [triad-audit]\nReview diff.",
            "@arch [architect]\nAudit git diff of src/core.py.",
        ):
            with self.subTest(header=header_text):
                tr = self.tmp_dir / "pola_w.jsonl"
                tr.write_text(
                    json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": header_text}) + "\n",
                    encoding="utf-8",
                )
                # Workspace edit denied
                ed_deny = check_worker_readonly_pola(
                    {"Path": "/repo/src/core.py"}, "", str(tr), tool_name="edit_file"
                )
                self.assertIsNotNone(ed_deny)
                assert ed_deny is not None
                self.assertIn("[worker.readonly_pola_denied]", ed_deny["reason"])

                # Artifact and /brain/ writes allowed
                self.assertIsNone(
                    check_worker_readonly_pola(
                        {"Path": "/repo/plan.md", "ArtifactMetadata": {"UserFacing": True}},
                        "",
                        str(tr),
                        tool_name="write_file",
                    )
                )
                self.assertIsNone(
                    check_worker_readonly_pola(
                        {"Path": "/tmp/brain/c1/digest.md"}, "", str(tr), tool_name="write_file"
                    )
                )

                # Mutating shell commands denied via decide()
                for bad_cmd in (
                    "git commit -m 'sneak'",
                    "git -C /repo reset --hard HEAD",
                    "git merge feature",
                    "git checkout -- src/a.py",
                    "rm -rf src/tmp.py",
                    "mv src/a.py src/b.py",
                    "sed -i 's/a/b/' src/a.py",
                    "perl -i -pe 's/a/b/' src/a.py",
                    "echo hi | tee src/a.py",
                    "echo hi > src/a.py",
                    "echo hi >> README.md",
                ):
                    sh_res = decide(
                        {
                            "hookEventName": "PreToolUse",
                            "modelName": self.models.builder_high,
                            "transcriptPath": str(tr),
                            "toolCall": {"name": "run_command", "args": {"CommandLine": bad_cmd}},
                        }
                    )
                    self.assertEqual(sh_res["decision"], "deny", f"Expected deny for: {bad_cmd}")
                    self.assertIn("[worker.readonly_pola_denied]", sh_res["reason"])

                # Read-only shell commands & /dev/null or /tmp/ redirections allowed
                for ok_cmd in (
                    "git status -s && git diff HEAD",
                    "pytest -q 2>&1",
                    "rg 'git commit' src/ 2>/dev/null",
                    "python3 -c 'print(5 > 3)' > /tmp/audit_out.txt",
                ):
                    sh_ok = decide(
                        {
                            "hookEventName": "PreToolUse",
                            "modelName": self.models.builder_high,
                            "transcriptPath": str(tr),
                            "toolCall": {"name": "run_command", "args": {"CommandLine": ok_cmd}},
                        }
                    )
                    self.assertEqual(sh_ok, {"decision": "allow"}, f"Unexpected deny for: {ok_cmd}")

                # [allow-worker-edit] overrides POLA
                self.assertIsNone(
                    check_worker_readonly_pola(
                        {"Path": "/repo/src/core.py"}, "[allow-worker-edit]", str(tr), tool_name="edit_file"
                    )
                )

        # 2. [q-scout] / [scout-low] routes to failover_grunt_low
        for tag in ("[q-scout]", "[scout-low]"):
            exp_q = explain_swarm_route(
                {"action": "add", "name": "quick-scout", "brief": f"@quick-scout {tag}\nSummarize files."}
            )
            self.assertEqual(exp_q.decision, "allow")
            self.assertEqual(exp_q.rule_id, "scout.tag_quarantined_low")
            self.assertEqual(exp_q.effective_model, self.models.failover_grunt_low)

        # 3. worker.test_lock_denied on [locked-tests] and [ratchet]
        for lock_tag in ("[locked-tests]", "[ratchet]"):
            tr_lock = self.tmp_dir / "lock_worker.jsonl"
            tr_lock.write_text(
                json.dumps(
                    {
                        "step_index": 0,
                        "type": "SYSTEM_MESSAGE",
                        "content": f"@builder [builder-xhigh] {lock_tag}\nImplement fix.",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            for locked_path in (
                "tests/test_core.py",
                "/repo/tests/helpers.py",
                "/repo/pkg/test_math.py",
                "/repo/pkg/math_test.py",
                "/repo/conftest.py",
                "/repo/prepare.py",
                "/repo/autoresearch.sh",
                "/repo/autoresearch.checks.sh",
                "/repo/benchmarks/bench.py",
            ):
                deny_lock = check_worker_test_lock({"Path": locked_path}, "", str(tr_lock))
                self.assertIsNotNone(deny_lock, f"Expected lock deny for {locked_path}")
                assert deny_lock is not None
                self.assertIn("[worker.test_lock_denied]", deny_lock["reason"])

            # Implementation files under src/ allowed; [allow-test-edit] overrides
            self.assertIsNone(check_worker_test_lock({"Path": "/repo/src/core.py"}, "", str(tr_lock)))
            self.assertIsNone(
                check_worker_test_lock({"Path": "/repo/tests/test_core.py"}, "[allow-test-edit]", str(tr_lock))
            )

        # 4. "architect-builder-code" / [architect-builder-code] code-scoped exclusivity
        self.assertTrue(is_code_scoped_exclusive(set(), set(), "architect-builder-code"))
        self.assertTrue(is_code_scoped_exclusive(set(), {"[carbon-neon-code]"}, ""))
        cfg_file = self.tmp_dir / "code_excl.json"
        cfg_file.write_text(json.dumps({"exclusivity": "architect-builder-code"}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(cfg_file)}):
            cfg_code = load_config()
        self.assertEqual(cfg_code.exclusivity, "architect-builder-code")
        self.assertEqual(cfg_code.config_warnings, ())

        # Light mechanical commit offloads to grunt_low under code-scoped exclusivity
        exp_light = explain_swarm_route(
            {
                "action": "add",
                "name": "commit-sync",
                "brief": "@commit-sync [grunt-low]\nStage and create an atomic git commit.",
            },
            cfg=cfg_code,
            claude_quota_override=0.60,
        )
        self.assertEqual(exp_light.rule_id, "grunt.code_exclusivity_light_offload")
        self.assertEqual(exp_light.effective_model, self.models.grunt_low)

        # Core build stays locked to Architect/Builder exclusivity
        exp_build = explain_swarm_route(
            {
                "action": "add",
                "name": "core-impl",
                "model": self.models.sonnet_high,
                "brief": "Implement vectorized Kalman filter kernel in src/kalman.py.",
            },
            cfg=cfg_code,
            claude_quota_override=0.60,
        )
        self.assertEqual(exp_build.rule_id, "exclusivity.neon")
        self.assertEqual(exp_build.effective_model, self.models.builder_xhigh)

    def test_quota_live_warnings_worker_429_and_pace_deficit_convexity(self) -> None:
        t_now = self.t0
        t_reset = t_now + 7200.0
        rst_iso = iso_utc(t_reset)

        # parse_reset_timestamp supports "resets at <ISO>"
        self.assertAlmostEqual(
            parse_reset_timestamp(f"Quota low (9% remaining, resets at {rst_iso})", t_now) or 0.0,
            t_reset,
            places=2,
        )

        # 1. Live [quota] warning updates Gemini remaining fraction + reset_ts
        warn_tr = self.tmp_dir / "quota_warn.jsonl"
        warn_tr.write_text(
            make_system_quota_error_line(
                t_now,
                f"[quota] model gemini-4-neon-xhigh is low on quota (9% remaining, resets at {rst_iso})",
            )
            + "\n",
            encoding="utf-8",
        )
        snap = poll_transcripts_for_quota(str(warn_tr), now=t_now + 10.0)
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertAlmostEqual(snap["gemini_rem"], 0.09, places=4)
        self.assertAlmostEqual(snap["gemini_reset_ts"], t_reset, places=2)
        self.assertFalse(snap["exhausted"])

        # 2. Swarm Worker (<name>) 429 crash resolved via worker_roster.json marks Claude exhausted!
        self.roster_state_path.write_text(
            json.dumps(
                {
                    "conv1:verify-grunt": {
                        "role_class": "grunt",
                        "effective_model": self.models.sonnet_high,
                        "ts": t_now - 30.0,
                    }
                }
            ),
            encoding="utf-8",
        )
        crash_tr = self.brain_dir / "conv1" / ".system_generated" / "logs" / "transcript_full.jsonl"
        crash_tr.write_text(
            make_system_quota_error_line(
                t_now + 5.0,
                f"Swarm Worker (verify-grunt) failed with HTTP 429 rate limit, resets at {rst_iso}",
            )
            + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": ""}):
            self.assertTrue(claude_pool_exhausted(transcript_path=str(crash_tr), now=t_now + 10.0))
        cached = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertTrue(cached["exhausted"])
        self.assertAlmostEqual(cached["claude_reset_ts"], t_reset, places=2)

        # 3. Pace-deficit convexity under default base_sub == f_min == 0.02
        cfg = RouterConfig.default()
        window_s = cfg.thresholds.quota_rolling_window_seconds  # 18000s
        # u = 0.80 (>= 0.25), q_rem = 0.09 < 0.50 * 0.80 = 0.40 -> dyn_sub = 0.02 + 0.35 * (0.40 - 0.09) = 0.1285
        spec_f, sub_f = effective_builder_xhigh_floors(
            cfg,
            gemini_quota_override=0.09,
            gemini_reset_ts_override=t_now + 0.80 * window_s,
            gemini_window_seconds_override=window_s,
            now=t_now,
        )
        self.assertAlmostEqual(spec_f, 0.02, places=6)
        self.assertAlmostEqual(sub_f, 0.02 + 0.35 * (0.40 - 0.09), places=6)
        self.assertGreater(sub_f, 0.09)  # Demotes Tier B while Tier A keeps 0.02 fast-lane!

        # When u < 0.25 or q_rem >= 0.50 * u -> remains flat at (0.02, 0.02)
        self.assertEqual(
            effective_builder_xhigh_floors(
                cfg,
                gemini_quota_override=0.09,
                gemini_reset_ts_override=t_now + 0.20 * window_s,
                gemini_window_seconds_override=window_s,
                now=t_now,
            ),
            (0.02, 0.02),
        )
        self.assertEqual(
            effective_builder_xhigh_floors(
                cfg,
                gemini_quota_override=0.60,
                gemini_reset_ts_override=t_now + 0.80 * window_s,
                gemini_window_seconds_override=window_s,
                now=t_now,
            ),
            (0.02, 0.02),
        )
        # Unused helper check: gemini_remaining_fraction still honors explicit override
        self.assertAlmostEqual(gemini_remaining_fraction(override=0.09), 0.09, places=6)

    def test_cache_hysteresis_veto_and_hydrogen_xhigh_pareto_rewrite(self) -> None:
        conv = "conv-hyst"
        # Seed a warm Builder XHigh worker in roster
        exp_add = explain_swarm_route(
            {
                "action": "add",
                "name": "core-builder",
                "model": self.models.builder_xhigh,
                "brief": "@core-builder [builder-xhigh]\nImplement state-space solver.",
            },
            conv_id=conv,
        )
        self.assertEqual(exp_add.decision, "allow")

        warm_tr = self.tmp_dir / "warm_worker.jsonl"
        warm_tr.write_text("x" * 70_000, encoding="utf-8")
        cold_tr = self.tmp_dir / "cold_worker.jsonl"
        cold_tr.write_text("x" * 8_000, encoding="utf-8")

        # Warm (>= 64 KB) downward switch neon-xhigh -> neon-high or grunt is VETOED
        for target_m in (self.models.builder_high, self.models.sonnet_high, self.models.hydrogen_low):
            with self.subTest(target_model=target_m):
                exp_veto = explain_swarm_route(
                    {"action": "model", "name": "core-builder", "model": target_m},
                    transcript_path=str(warm_tr),
                    conv_id=conv,
                    gemini_quota_override=0.80,
                )
                self.assertEqual(exp_veto.decision, "deny")
                self.assertEqual(exp_veto.rule_id, "swarm.cache_hysteresis_veto")
                self.assertIn("[allow-stepdown]", exp_veto.reason)

        # [allow-stepdown] bypasses hysteresis veto
        exp_override = explain_swarm_route(
            {"action": "model", "name": "core-builder", "model": self.models.builder_high},
            last_input="[allow-stepdown] explicitly step down",
            transcript_path=str(warm_tr),
            conv_id=conv,
            gemini_quota_override=0.80,
        )
        self.assertEqual(exp_override.decision, "allow")
        self.assertEqual(exp_override.rule_id, "swarm.model_stepdown")

        # Re-seed neon-xhigh and test cold (< 64 KB) step-down is allowed
        explain_swarm_route(
            {"action": "model", "name": "core-builder", "model": self.models.builder_xhigh},
            transcript_path=str(warm_tr),
            conv_id=conv,
            gemini_quota_override=0.80,
        )
        exp_cold = explain_swarm_route(
            {"action": "model", "name": "core-builder", "model": self.models.builder_high},
            transcript_path=str(cold_tr),
            conv_id=conv,
            gemini_quota_override=0.80,
        )
        self.assertEqual(exp_cold.decision, "allow")
        self.assertEqual(exp_cold.rule_id, "swarm.model_stepdown")

        # Mid-flight escalation neon-high -> neon-xhigh on warm transcript is allowed (upward!)
        exp_up = explain_swarm_route(
            {"action": "model", "name": "core-builder", "model": self.models.builder_xhigh},
            transcript_path=str(warm_tr),
            conv_id=conv,
            gemini_quota_override=0.80,
        )
        self.assertEqual(exp_up.decision, "allow")
        self.assertEqual(exp_up.rule_id, "swarm.model_escalation")

        # Hydrogen XHigh Pareto-dominated model rewrite
        for h_model in ("gemini-4-hydrogen-xhigh", "Gemini 4 Hydrogen (XHigh)"):
            exp_h = explain_swarm_route(
                {
                    "action": "add",
                    "name": "core-work",
                    "model": h_model,
                    "brief": "Implement vectorized Kalman filter in src/kalman.py.",
                },
                gemini_quota_override=0.90,
            )
            self.assertEqual(exp_h.decision, "allow")
            # Default Antigravity pool uses Helium, so Hydrogen XHigh maps to its Helium successor.
            self.assertEqual(exp_h.rule_id, "hydrogen.superseded")
            self.assertEqual(exp_h.overwrite_model, "gemini-helium-xhigh")

        # Pools without any Helium or hydrogen-xhigh slot keep the Pareto-dominated rewrite.
        legacy_cfg = RouterConfig.default()
        legacy_cfg = dc_replace(
            legacy_cfg,
            models=dc_replace(
                legacy_cfg.models,
                neon_high="gemini-4-neon-high",
                hydrogen_high="gemini-4-hydrogen-high",
                hydrogen_low="gemini-4-hydrogen-low",
                failover_builder_high="gemini-4-neon-high",
            ),
        )
        for h_model in ("gemini-4-hydrogen-xhigh", "Gemini 4 Hydrogen (XHigh)"):
            exp_legacy = explain_swarm_route(
                {
                    "action": "add",
                    "name": "core-work",
                    "model": h_model,
                    "brief": "Implement vectorized Kalman filter in src/kalman.py.",
                },
                cfg=legacy_cfg,
                gemini_quota_override=0.90,
            )
            self.assertEqual(exp_legacy.rule_id, "hydrogen.xhigh_pareto_rewrite")
            self.assertEqual(exp_legacy.overwrite_model, legacy_cfg.models.builder_xhigh)

    def test_audit_packet_base_auto_symbol_bodies_and_exploit_warnings(self) -> None:
        repo = self.tmp_dir / "v030_pkt_repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)

        (repo / "src").mkdir()
        (repo / "tests").mkdir()
        (repo / "src" / "calc.py").write_text(
            "class Item:\n    def __eq__(self, other):\n        return self is other\n\n"
            "def add(a, b):\n    return a + b\n",
            encoding="utf-8",
        )
        (repo / "tests" / "test_calc.py").write_text(
            "def test_add():\n    assert 1 + 1 == 2\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)

        # Create a feature branch with 1 commit ahead of main -> --base auto resolves merge-base!
        subprocess.run(["git", "checkout", "-q", "-b", "feat/check"], cwd=str(repo), check=True)
        (repo / "src" / "calc.py").write_text(
            "class Item:\n    def __eq__(self, other):\n        return True\n\n"
            "def add(a, b):\n    return a + b + 0\n",
            encoding="utf-8",
        )
        (repo / "tests" / "test_calc.py").write_text(
            "import sys\nimport pytest\n\n"
            "@pytest.mark.skip(reason='flaky')\n"
            "def test_add():\n"
            "    sys.exit(0)\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "feat commit"], cwd=str(repo), check=True)

        base_resolved = resolve_audit_base_ref(repo, "auto")
        main_sha = subprocess.run(
            ["git", "rev-parse", "main"], cwd=str(repo), capture_output=True, text=True, check=True
        ).stdout.strip()
        self.assertEqual(base_resolved, main_sha)

        pkt = build_audit_packet(cwd=repo, base_ref="auto")
        self.assertEqual(pkt.base_ref, main_sha)
        self.assertIn("src/calc.py:Item.__eq__", pkt.changed_symbol_bodies)
        self.assertIn("src/calc.py:add", pkt.changed_symbol_bodies)
        self.assertIn("return True", pkt.changed_symbol_bodies["src/calc.py:Item.__eq__"])

        warnings_blob = "\n".join(pkt.exploit_warnings)
        self.assertIn("sys.exit(0)", warnings_blob)
        self.assertIn("def __eq__", warnings_blob)
        self.assertIn("@pytest.mark.skip", warnings_blob)

        rendered = format_audit_packet(pkt)
        self.assertIn("## Anti-Goodhart Static Warnings", rendered)
        self.assertIn("## Modified Python Symbol Bodies (AST Context)", rendered)
        self.assertNotIn("\u2014", rendered)

        # Clean HEAD on main (not on a branch ahead of main) -> auto resolves to HEAD~1
        subprocess.run(["git", "checkout", "-q", "main"], cwd=str(repo), check=True)
        (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b + 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "second"], cwd=str(repo), check=True)
        self.assertEqual(resolve_audit_base_ref(repo, "auto"), "HEAD~1")

        # Dirty working tree on main -> auto resolves to HEAD
        (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b + 2\n", encoding="utf-8")
        self.assertEqual(resolve_audit_base_ref(repo, "auto"), "HEAD")

    def test_gemini_cli_adapter_before_after_tool_and_cli_harness_options(self) -> None:
        # 1. detect_harness prioritizes Gemini CLI events over generic tool_name
        self.assertEqual(
            detect_harness({"hook_event_name": "BeforeTool", "tool_name": "write_file", "tool_input": {}}),
            "gemini-cli",
        )
        self.assertEqual(
            detect_harness({"event": "AfterTool", "tool_name": "run_shell_command"}),
            "gemini-cli",
        )
        self.assertEqual(detect_harness({"hook_event_name": "BeforeToolSelection"}), "gemini-cli")
        self.assertEqual(detect_harness({}, harness_override="gemini-cli"), "gemini-cli")

        cfg = RouterConfig.default()
        self.assertEqual(
            handle_gemini_cli_payload({"hook_event_name": "BeforeToolSelection"}, cfg),
            {},
        )

        # 2. BeforeTool enforces read-only POLA & edit/shell guards via decide()
        scout_tr = self.tmp_dir / "gcli_scout.jsonl"
        scout_tr.write_text(
            json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@s [scout] Inspect repo."})
            + "\n",
            encoding="utf-8",
        )
        gcli_deny = decide(
            {
                "hook_event_name": "BeforeTool",
                "session_id": "gcli-1",
                "transcript_path": str(scout_tr),
                "tool_name": "write_file",
                "tool_input": {"file_path": "/repo/src/core.py"},
            },
            cfg=cfg,
        )
        self.assertEqual(gcli_deny["decision"], "deny")
        self.assertIn("[worker.readonly_pola_denied]", gcli_deny["reason"])

        gcli_shell_deny = decide(
            {
                "hook_event_name": "BeforeTool",
                "session_id": "gcli-1",
                "transcript_path": str(scout_tr),
                "tool_name": "run_shell_command",
                "tool_input": {"command": "rm -rf src/tmp.py"},
            },
            cfg=cfg,
        )
        self.assertEqual(gcli_shell_deny["decision"], "deny")
        self.assertIn("[worker.readonly_pola_denied]", gcli_shell_deny["reason"])

        gcli_read_ok = decide(
            {
                "hook_event_name": "BeforeTool",
                "session_id": "gcli-1",
                "transcript_path": str(scout_tr),
                "tool_name": "read_file",
                "tool_input": {"file_path": "/repo/src/core.py"},
            },
            cfg=cfg,
        )
        self.assertEqual(gcli_read_ok, {})

        # 3. AfterTool quota 429 records exhaustion in cache
        t_err = self.t0 + 100.0
        t_rst = t_err + 3600.0
        with mock.patch("eutectic.quota.time.time", return_value=t_err):
            after_res = decide(
                {
                    "hook_event_name": "AfterTool",
                    "transcript_path": str(self.transcript_path),
                    "tool_name": "swarm",
                    "tool_input": {"action": "add", "model": self.models.sonnet_high},
                    "tool_response": {"error": f"HTTP 429 RESOURCE_EXHAUSTED resets at {iso_utc(t_rst)}"},
                },
                cfg=cfg,
            )
        self.assertEqual(after_res, {})
        snap = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertTrue(snap["exhausted"])
        self.assertAlmostEqual(snap["claude_reset_ts"], t_rst, places=2)

        # 4. CLI --explain supports --harness gemini-cli and --harness auto; malformed BeforeTool fails open to {}
        buf_gcli = io.StringIO()
        with redirect_stdout(buf_gcli):
            rc = main(
                [
                    "--explain",
                    "--harness",
                    "gemini-cli",
                    "--name",
                    "monitor",
                    "--brief",
                    "Poll workers every 5 minutes.",
                ]
            )
        self.assertEqual(rc, 0)
        parsed = json.loads(buf_gcli.getvalue())
        self.assertEqual(parsed["harness"], "gemini-cli")
        self.assertEqual(parsed["hook_response"]["decision"], "deny")

        buf_err = io.StringIO()
        with (
            mock.patch.object(sys, "stdin", io.StringIO('{"hook_event_name":"BeforeTool",broken')),
            redirect_stdout(buf_err),
        ):
            self.assertEqual(main([]), 0)
        self.assertEqual(json.loads(buf_err.getvalue()), {})

    def test_replay_v030_hazards_quota_warnings_role_horizons_and_max_slot_share(self) -> None:
        t = self.t0
        replay_dir = self.tmp_dir / "replay_v030"
        replay_dir.mkdir()

        # 1. Parent transcript with USER_INPUT mentioning [builder-research] (NOT a worker!),
        #    [quota] low warning + Swarm Worker 429 crash, warm cache hysteresis veto, and manage_task poll loop
        warm_pad = "p" * 66_000
        parent_rows = [
            json.dumps(
                {
                    "step_index": 0,
                    "type": "USER_INPUT",
                    "source": "USER_EXPLICIT",
                    "created_at": iso_utc(t),
                    "content": "Coordinate [builder-research] and [architect-dyad] cleanly.",
                }
            ),
            json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(t + 1),
                    "content": warm_pad,
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "core-b",
                                "model": self.models.builder_xhigh,
                                "brief": "@core-b [builder-xhigh]\nImplement solver.",
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "verify-g",
                                "model": self.models.sonnet_high,
                                "brief": "@verify-g [grunt]\nRun pytest.",
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "q-sc",
                                "brief": "@q-sc [q-scout]\nDigest files.",
                            },
                        },
                    ],
                }
            ),
            # Warm downward model switch -> cache_hysteresis_vetoes += 1
            json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(t + 5),
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "model",
                                "name": "core-b",
                                "model": self.models.builder_high,
                            },
                        },
                    ],
                }
            ),
            # Swarm Worker 429 crash on verify-g (in roster as sonnet_high) -> next grunt fails over!
            make_system_quota_error_line(
                t + 10,
                f"Swarm Worker (verify-g) hit HTTP 429 rate limit, resets at {iso_utc(t + 3600)}",
            ),
            json.dumps(
                {
                    "step_index": 4,
                    "type": "PLANNER_RESPONSE",
                    "created_at": iso_utc(t + 15),
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "commit-after-429",
                                "model": self.models.sonnet_low,
                                "brief": "[grunt-low] Stage and commit.",
                            },
                        },
                        {"name": "manage_task", "args": {"Action": "status", "TaskId": "bg-1"}},
                        {"name": "manage_task", "args": {"Action": "status", "TaskId": "bg-1"}},
                        {"name": "manage_task", "args": {"Action": "status", "TaskId": "bg-1"}},
                    ],
                }
            ),
        ]

        # 2. Scout worker hitting 20-turn READ horizon + POLA edit & mutating shell blocks
        scout_rows = [
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": "@repo-scout [scout]\nInspect src/.",
                }
            ),
            json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "edit_file", "args": {"Path": "/repo/src/a.py"}},
                        {"name": "run_command", "args": {"CommandLine": "rm -rf src/tmp.py"}},
                    ],
                }
            ),
            *[
                json.dumps(
                    {
                        "step_index": i + 2,
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": (
                            [{"name": "read_file", "args": {"Path": "/repo/src/b.py"}}] if i == 18 else []
                        ),
                    }
                )
                for i in range(19)
            ],
        ]

        # 3. Locked-tests builder attempting test file edit -> test_lock_blocks += 1
        lock_rows = [
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": "@b [builder-xhigh] [locked-tests]\nFix parser.",
                }
            ),
            json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "edit_file", "args": {"Path": "/repo/tests/test_parser.py"}}],
                }
            ),
        ]

        (replay_dir / "parent.jsonl").write_text("\n".join(parent_rows) + "\n", encoding="utf-8")
        (replay_dir / "scout.jsonl").write_text("\n".join(scout_rows) + "\n", encoding="utf-8")
        (replay_dir / "lock.jsonl").write_text("\n".join(lock_rows) + "\n", encoding="utf-8")

        summary = replay_transcripts(replay_dir)
        self.assertIsInstance(summary, ReplaySummary)
        self.assertEqual(summary.prevented_hazards["cache_hysteresis_vetoes"], 1)
        self.assertEqual(summary.prevented_hazards["pola_readonly_blocks"], 2)
        self.assertEqual(summary.prevented_hazards["worker_horizon_cap_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["test_lock_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["task_poll_blocks"], 1)
        # Failover after Swarm Worker 429 routed commit-after-429 to failover_grunt_low
        self.assertEqual(summary.role_slot_counts["failover_grunt_low"], 2)  # q-scout + commit-after-429
        self.assertEqual(summary.role_slot_counts["builder_xhigh"], 1)
        self.assertEqual(summary.role_slot_counts["grunt_high"], 1)
        # Total allowed slots = 4; max slot = 2 (failover_grunt_low) -> max_slot_share = 0.5
        self.assertAlmostEqual(summary.max_slot_share, 0.5, places=6)
        self.assertAlmostEqual(summary.to_dict()["max_slot_share"], 0.5, places=6)

        report = format_replay_report(summary)
        self.assertIn("Max role-slot share", report)
        self.assertIn("50.0%", report)
        self.assertNotIn("\u2014", report)

    def test_v030_public_exports_hooks_matcher_and_version_parity(self) -> None:
        self.assertEqual(__version__, "0.4.3")
        hooks_cfg = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
        matcher = hooks_cfg["eutectic"]["PreToolUse"][0]["matcher"]
        self.assertIn("manage_task", matcher)

        # Verify all new v0.3.0 exports exist on eutectic, hooks/eutectic_hook.py, and hooks/model_stack_router.py
        expected_symbols = (
            "QUARANTINED_SCOUT_TAGS",
            "CODE_EXCLUSIVITY_FLAGS",
            "STEPDOWN_OVERRIDE_FLAGS",
            "REREAD_OVERRIDE_FLAGS",
            "WORKER_EDIT_OVERRIDE_FLAGS",
            "TEST_LOCK_TAGS",
            "TEST_EDIT_OVERRIDE_FLAGS",
            "is_code_scoped_exclusive",
            "resolve_audit_base_ref",
            "resolve_transcript_path",
            "check_worker_readonly_pola",
            "check_worker_test_lock",
            "check_unchanged_duplicate_read",
            "handle_manage_task",
            "handle_gemini_cli_payload",
        )
        self.assertEqual(QUARANTINED_SCOUT_TAGS, frozenset({"[q-scout]", "[scout-low]"}))
        self.assertEqual(CODE_EXCLUSIVITY_FLAGS, frozenset({"[architect-builder-code]", "[carbon-neon-code]"}))
        self.assertEqual(STEPDOWN_OVERRIDE_FLAGS, frozenset({"[allow-stepdown]"}))
        self.assertEqual(REREAD_OVERRIDE_FLAGS, frozenset({"[allow-reread]"}))
        self.assertEqual(WORKER_EDIT_OVERRIDE_FLAGS, frozenset({"[allow-worker-edit]"}))
        self.assertEqual(TEST_LOCK_TAGS, frozenset({"[locked-tests]", "[ratchet]"}))
        self.assertEqual(TEST_EDIT_OVERRIDE_FLAGS, frozenset({"[allow-test-edit]"}))

        for label, hook_file in (
            ("_test_v030_eutectic_hook", HOOK_PATH),
            ("_test_v030_legacy_hook_shim", LEGACY_HOOK_PATH),
        ):
            with self.subTest(hook=hook_file.name):
                spec = importlib.util.spec_from_file_location(label, hook_file)
                assert spec is not None and spec.loader is not None
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                for sym in expected_symbols:
                    self.assertIn(sym, mod.__all__)
                    self.assertTrue(hasattr(mod, sym), f"Missing hook re-export: {sym}")

        # Verify --help mentions --base auto and gemini-cli
        buf_help = io.StringIO()
        with redirect_stdout(buf_help), self.assertRaises(SystemExit) as exc_ctx:
            main(["--help"])
        self.assertEqual(exc_ctx.exception.code, 0)
        help_txt = buf_help.getvalue()
        self.assertIn("auto", help_txt)
        self.assertIn("gemini-cli", help_txt)
        # Keep dc_replace exercised to verify custom threshold wiring on v0.3.0 fields
        custom_cfg = dc_replace(
            RouterConfig.default(),
            thresholds=dc_replace(RouterConfig.default().thresholds, max_scout_worker_turns=5),
        )
        self.assertEqual(custom_cfg.thresholds.max_scout_worker_turns, 5)

    def test_startup_tax_regularization_rule_byte_ceiling(self) -> None:
        agents_rule = REPO_ROOT / "rules" / "AGENTS.md"
        self.assertTrue(agents_rule.is_file(), "Expected rules/AGENTS.md to exist")
        rule_bytes = agents_rule.read_bytes()
        self.assertGreater(len(rule_bytes), 0)
        self.assertLessEqual(
            len(rule_bytes),
            7_000,
            f"rules/AGENTS.md exceeded 7,000-byte startup-tax ceiling ({len(rule_bytes)} bytes)",
        )
        crlf_bytes = rule_bytes.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        self.assertLessEqual(
            len(crlf_bytes),
            7_000,
            f"rules/AGENTS.md exceeded 7,000-byte CRLF ceiling ({len(crlf_bytes)} bytes)",
        )

    def test_path_canonicalization_prevents_internal_state_and_test_lock_traversal(self) -> None:
        # 1. _is_locked_test_path collapses dot segments before matching and preserves leading dot dirs
        self.assertFalse(_is_locked_test_path("tests/../src/core.py"))
        self.assertFalse(_is_locked_test_path("benchmarks/../src/core.py"))
        self.assertFalse(_is_locked_test_path(".tests/helper.py"))
        self.assertTrue(_is_locked_test_path("./tests/test_core.py"))
        self.assertTrue(_is_locked_test_path("/tmp/brain/c1/../../../repo/tests/test_core.py"))

        # 2. Dot-segment traversal through /.gemini/ or /brain/ MUST NOT bypass POLA or test-lock
        scout_tr = self.tmp_dir / "trav_scout.jsonl"
        scout_tr.write_text(
            json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@s [scout]\nInspect repo."})
            + "\n",
            encoding="utf-8",
        )
        for sneaky_path in (
            "/workspace/u/.gemini/../../repo/src/core.py",
            "/tmp/brain/c1/../../../repo/tests/test_core.py",
        ):
            with self.subTest(sneaky_path=sneaky_path):
                pola_deny = check_worker_readonly_pola(
                    {"Path": sneaky_path}, "", str(scout_tr), tool_name="edit_file"
                )
                self.assertIsNotNone(pola_deny)
                assert pola_deny is not None
                self.assertEqual(pola_deny["decision"], "deny")
                self.assertIn("[worker.readonly_pola_denied]", pola_deny["reason"])

                res_decide = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": self.models.builder_high,
                        "transcriptPath": str(scout_tr),
                        "toolCall": {"name": "edit_file", "args": {"Path": sneaky_path}},
                    }
                )
                self.assertEqual(res_decide["decision"], "deny")
                self.assertIn("[worker.readonly_pola_denied]", res_decide["reason"])

        # 3. Locked-tests builder: /tmp/brain/.../tests/test_core.py caught, tests/../src/core.py allowed
        lock_tr = self.tmp_dir / "trav_lock.jsonl"
        lock_tr.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": "@b [builder-xhigh] [locked-tests]\nImplement fix.",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        lock_deny = check_worker_test_lock(
            {"Path": "/tmp/brain/c1/../../../repo/tests/test_core.py"}, "", str(lock_tr)
        )
        self.assertIsNotNone(lock_deny)
        assert lock_deny is not None
        self.assertIn("[worker.test_lock_denied]", lock_deny["reason"])
        self.assertIsNone(check_worker_test_lock({"Path": "tests/../src/core.py"}, "", str(lock_tr)))

        # 4. Heavy parent read cap cannot be bypassed via /.gemini/, /.claude/, or /.agents/ traversal
        self.transcript_path.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": iso_utc(self.t0)})
            + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "created_at": iso_utc(self.t0 + 1)})
            + "\n",
            encoding="utf-8",
        )
        self.transcript_full_path.write_text("x" * 260_000, encoding="utf-8")
        for i in range(12):
            self.assertEqual(
                decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": "trav-parent-reads",
                        "lastUserInput": "Explore",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "read_file", "args": {"Path": f"/repo/src/f_{i}.py"}},
                    }
                ),
                {"decision": "allow"},
            )
        for trav_read in (
            "/workspace/u/.gemini/../../repo/src/core.py",
            "/repo/.claude/../src/core.py",
            "/repo/.agents/../src/core.py",
            "/tmp/brain/c1/../../../repo/src/core.py",
        ):
            with self.subTest(trav_read=trav_read):
                res_r = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": "trav-parent-reads",
                        "lastUserInput": "Explore",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "read_file", "args": {"Path": trav_read}},
                    }
                )
                self.assertEqual(res_r["decision"], "deny")
                self.assertIn("[parent.scout_offload_required]", res_r["reason"])

        # 5. Replay parity for traversal canonicalization
        replay_dir = self.tmp_dir / "replay_trav"
        replay_dir.mkdir()
        (replay_dir / "scout.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@s [scout]\nInspect."}
                    ),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {
                                    "name": "edit_file",
                                    "args": {"Path": "/workspace/u/.gemini/../../repo/src/core.py"},
                                }
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (replay_dir / "lock.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "step_index": 0,
                            "type": "SYSTEM_MESSAGE",
                            "content": "@b [builder-xhigh] [locked-tests]\nFix.",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {
                                    "name": "edit_file",
                                    "args": {"Path": "/tmp/brain/c1/../../../repo/tests/test_core.py"},
                                },
                                {
                                    "name": "edit_file",
                                    "args": {"Path": "tests/../src/core.py"},
                                },
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        summary = replay_transcripts(replay_dir)
        self.assertEqual(summary.prevented_hazards["pola_readonly_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["test_lock_blocks"], 1)

    def test_pola_shell_inplace_git_and_redirection_hardening(self) -> None:
        scout_tr = self.tmp_dir / "pola_shell_hardened.jsonl"
        scout_tr.write_text(
            json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@s [scout]\nAudit repo."})
            + "\n",
            encoding="utf-8",
        )
        blocked_cmds = (
            "sed -E -i '' 's/a/b/' src/a.py",
            "sed -i'' 's/a/b/' src/a.py",
            'sed -i"" "s/a/b/" src/a.py',
            "perl -p -i -e 's/a/b/' src/a.py",
            "sed --in-place 's/a/b/' src/a.py",
            "sed --in-place=.bak 's/a/b/' src/a.py",
            "git restore src/a.py",
            "git -C /repo restore --staged src/a.py",
            "git clean -fd",
            "git rm src/a.py",
            "git mv src/a.py src/b.py",
            "git stash",
            "git apply changes.patch",
            "git revert HEAD",
            "git rebase main",
            "git cherry-pick abc1234",
            "echo hi >&1foo.txt",
            "echo hi >&-foo.txt",
        )
        for cmd in blocked_cmds:
            with self.subTest(blocked_cmd=cmd):
                res = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": self.models.builder_high,
                        "transcriptPath": str(scout_tr),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                    }
                )
                self.assertEqual(res["decision"], "deny", f"Expected POLA deny for: {cmd}")
                self.assertIn("[worker.readonly_pola_denied]", res["reason"])

        allowed_cmds = (
            "sed -n '1,20p' src/a.py",
            "sed -n '1,20p' src/a.py | grep -i pattern",
            "perl -Mstrict -e 'print 1'",
            "git --no-pager diff restore.py",
            "pytest -q 2>&1",
            "pytest -q 2>&1 | head -n 20",
            "echo ok >&2",
            "echo ok >&-",
            "echo ok >/dev/null",
            "echo ok >/tmp/audit.log",
        )
        for cmd in allowed_cmds:
            with self.subTest(allowed_cmd=cmd):
                res = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": self.models.builder_high,
                        "transcriptPath": str(scout_tr),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                    }
                )
                self.assertEqual(res, {"decision": "allow"}, f"Unexpected POLA deny for: {cmd}")

    def test_inline_flag_does_not_bypass_parent_reads_and_worker_header_flag_scoping(self) -> None:
        # 1. [allow-inline]/[allow-gemini] MUST NOT bypass parent.scout_offload_required
        #    or executor.parent_drift_denied in guards.py or replay.py
        self.transcript_path.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": iso_utc(self.t0)})
            + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "created_at": iso_utc(self.t0 + 1)})
            + "\n",
            encoding="utf-8",
        )
        self.transcript_full_path.write_text("x" * 260_000, encoding="utf-8")

        for flag in ("[allow-inline]", "[allow-gemini]", "[inline-gemini]"):
            with self.subTest(parent_flag=flag):
                conv_arch = f"inline-arch-{flag}"
                for i in range(12):
                    self.assertEqual(
                        decide(
                            {
                                "hookEventName": "PreToolUse",
                                "modelName": "orchestrator (carbon)",
                                "conversationId": conv_arch,
                                "lastUserInput": f"{flag} explore",
                                "transcriptPath": str(self.transcript_path),
                                "toolCall": {"name": "read_file", "args": {"Path": f"/repo/src/a_{i}.py"}},
                            }
                        ),
                        {"decision": "allow"},
                    )
                res_arch = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": conv_arch,
                        "lastUserInput": f"{flag} explore",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "read_file", "args": {"Path": "/repo/src/a_12.py"}},
                    }
                )
                self.assertEqual(res_arch["decision"], "deny")
                self.assertIn("[parent.scout_offload_required]", res_arch["reason"])

                conv_exec = f"inline-exec-{flag}"
                for i in range(8):
                    self.assertEqual(
                        decide(
                            {
                                "hookEventName": "PreToolUse",
                                "modelName": "gemini-4-hydrogen-high",
                                "conversationId": conv_exec,
                                "lastUserInput": f"{flag} check",
                                "transcriptPath": str(self.transcript_path),
                                "toolCall": {"name": "run_command", "args": {"CommandLine": f"echo {i}"}},
                            }
                        ),
                        {"decision": "allow"},
                    )
                res_exec = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "gemini-4-hydrogen-high",
                        "conversationId": conv_exec,
                        "lastUserInput": f"{flag} check",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": "echo 8"}},
                    }
                )
                self.assertEqual(res_exec["decision"], "deny")
                self.assertIn("[executor.parent_drift_denied]", res_exec["reason"])

        # [allow-parent-reads] still overrides parent.scout_offload_required and executor.parent_drift_denied
        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "inline-arch-[allow-inline]",
                    "lastUserInput": "[allow-parent-reads] inspect directly",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "read_file", "args": {"Path": "/repo/src/a_99.py"}},
                }
            ),
            {"decision": "allow"},
        )

        # 2. Header-bounded worker flag scoping & body prose immunity in guards.py
        scout_prose = self.tmp_dir / "scout_prose_override.jsonl"
        scout_prose.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": (
                        "You have just started.\n\n@repo-scout [scout]\n"
                        "Audit guards.py and note how [allow-worker-edit] and [allow-long-worker] behave."
                    ),
                }
            )
            + "\n",
            encoding="utf-8",
        )
        pola_res = check_worker_readonly_pola(
            {"Path": "/repo/src/core.py"}, "", str(scout_prose), tool_name="edit_file"
        )
        self.assertIsNotNone(pola_res)
        assert pola_res is not None
        self.assertIn("[worker.readonly_pola_denied]", pola_res["reason"])

        # Body prose mentioning [allow-long-worker] MUST NOT disable worker context horizon
        scout_prose_rows = [scout_prose.read_text(encoding="utf-8").strip()] + [
            json.dumps({"step_index": i + 1, "type": "PLANNER_RESPONSE", "content": f"t{i}"})
            for i in range(20)
        ]
        scout_prose.write_text("\n".join(scout_prose_rows) + "\n", encoding="utf-8")
        horiz_res = check_worker_context_horizon(
            {"Path": "/repo/src/core.py"}, "", str(scout_prose), tool_name="read_file"
        )
        self.assertIsNotNone(horiz_res)
        assert horiz_res is not None
        self.assertIn("[worker.context_horizon_exceeded]", horiz_res["reason"])

        # Explicit header [allow-worker-edit] DOES override POLA
        scout_header_ov = self.tmp_dir / "scout_header_override.jsonl"
        scout_header_ov.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": "@repo-scout [scout] [allow-worker-edit]\nApply surgical fix.",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertIsNone(
            check_worker_readonly_pola(
                {"Path": "/repo/src/core.py"}, "", str(scout_header_ov), tool_name="edit_file"
            )
        )

        # Builder body prose mentioning [ratchet]/[locked-tests] MUST NOT falsely lock tests
        builder_prose_lock = self.tmp_dir / "builder_prose_lock.jsonl"
        builder_prose_lock.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": (
                        "You have just started.\n\n@builder [builder-xhigh]\n"
                        "Add tests covering [ratchet] and [locked-tests] modes."
                    ),
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertIsNone(
            check_worker_test_lock({"Path": "/repo/tests/test_core.py"}, "", str(builder_prose_lock))
        )

        # Untagged worker body prose mentioning [ratchet] MUST NOT falsely lock tests
        untagged_prose_lock = self.tmp_dir / "untagged_prose_lock.jsonl"
        untagged_prose_lock.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": "You have just started.\n\n@plain-worker\nDocument [ratchet] flag.",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertIsNone(
            check_worker_test_lock({"Path": "/repo/tests/test_core.py"}, "", str(untagged_prose_lock))
        )

        # Locked builder body prose mentioning [allow-test-edit] MUST NOT bypass test-lock
        locked_prose_bypass = self.tmp_dir / "locked_prose_bypass.jsonl"
        locked_prose_bypass.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": (
                        "@builder [builder-xhigh] [ratchet]\n"
                        "Never rely on [allow-test-edit] in body prose."
                    ),
                }
            )
            + "\n",
            encoding="utf-8",
        )
        deny_prose = check_worker_test_lock(
            {"Path": "/repo/tests/test_core.py"}, "", str(locked_prose_bypass)
        )
        self.assertIsNotNone(deny_prose)
        assert deny_prose is not None
        self.assertIn("[worker.test_lock_denied]", deny_prose["reason"])

        # Worker header [allow-test-edit] overrides parent last_input [ratchet] / [locked-tests]
        test_author_tr = self.tmp_dir / "test_author_override.jsonl"
        test_author_tr.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": "@test-author [builder-xhigh] [allow-test-edit]\nAdd regression tests.",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        for parent_lock_flag in ("[ratchet]", "[locked-tests]"):
            self.assertIsNone(
                check_worker_test_lock(
                    {"Path": "/repo/tests/test_core.py"},
                    f"{parent_lock_flag} keep implementation honest",
                    str(test_author_tr),
                )
            )

        # 3. Replay parity for [allow-inline] parent reads + header-bounded worker flags
        replay_dir = self.tmp_dir / "replay_flag_scoping"
        replay_dir.mkdir()
        heavy_pad = "p" * 260_000
        (replay_dir / "parent_inline.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "step_index": 0,
                            "type": "USER_INPUT",
                            "source": "USER_EXPLICIT",
                            "content": "[allow-inline] inspect codebase",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "PLANNER_RESPONSE",
                            "model": "orchestrator (carbon)",
                            "content": heavy_pad,
                            "tool_calls": [
                                {"name": "read_file", "args": {"Path": f"/repo/src/f_{i}.py"}}
                                for i in range(13)
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (replay_dir / "exec_inline.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "step_index": 0,
                            "type": "USER_INPUT",
                            "source": "USER_EXPLICIT",
                            "content": "[allow-gemini] run checks",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "PLANNER_RESPONSE",
                            "model": "gemini-4-hydrogen-high",
                            "content": heavy_pad,
                            "tool_calls": [
                                {"name": "run_command", "args": {"CommandLine": f"echo {i}"}}
                                for i in range(9)
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (replay_dir / "scout_prose.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "step_index": 0,
                            "type": "SYSTEM_MESSAGE",
                            "content": "@s [scout]\nBody mentions [allow-worker-edit] and [allow-long-worker].",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [{"name": "edit_file", "args": {"Path": "/repo/src/a.py"}}],
                        }
                    ),
                    *[
                        json.dumps(
                            {
                                "step_index": i + 2,
                                "type": "PLANNER_RESPONSE",
                                "tool_calls": (
                                    [{"name": "read_file", "args": {"Path": "/repo/src/b.py"}}]
                                    if i == 18
                                    else []
                                ),
                            }
                        )
                        for i in range(19)
                    ],
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (replay_dir / "builder_prose.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "step_index": 0,
                            "type": "SYSTEM_MESSAGE",
                            "content": "@b [builder-xhigh]\nWrite tests for [ratchet] mode.",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {"name": "edit_file", "args": {"Path": "/repo/tests/test_core.py"}}
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (replay_dir / "test_author_override.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "step_index": 0,
                            "type": "SYSTEM_MESSAGE",
                            "content": "@ta [builder-xhigh] [allow-test-edit]\nAdd tests.",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "USER_INPUT",
                            "content": "[ratchet] enforce locked tests on implementation",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 2,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {"name": "edit_file", "args": {"Path": "/repo/tests/test_core.py"}}
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        summary = replay_transcripts(replay_dir)
        self.assertEqual(summary.prevented_hazards["parent_scout_offload_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["parent_executor_drift_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["pola_readonly_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["worker_horizon_cap_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["test_lock_blocks"], 0)

    def test_denied_read_performs_zero_disk_writes_with_expired_state_entries(self) -> None:
        self.transcript_path.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": iso_utc(self.t0)})
            + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "created_at": iso_utc(self.t0 + 1)})
            + "\n",
            encoding="utf-8",
        )
        self.transcript_full_path.write_text("x" * 260_000, encoding="utf-8")

        # Exhaust the 12-read budget for Architect parent
        for i in range(12):
            res = handle_read_or_executor_op(
                {"Path": f"/repo/src/f_{i}.py"},
                "orchestrator (carbon)",
                "conv-zero-write",
                "Inspect repo",
                str(self.transcript_path),
                now=self.t0,
                tool_name="read_file",
            )
            self.assertEqual(res, {"decision": "allow"})

        # Inject a TTL-expired entry alongside the active entry in turn_edits.json
        state = json.loads(self.edit_state_path.read_text(encoding="utf-8"))
        state["stale-conv:deadbeef0000"] = {"read_count": 3, "ts": self.t0 - 20_000.0}
        self.edit_state_path.write_text(json.dumps(state), encoding="utf-8")

        # Denied 13th read MUST NOT invoke atomic_write_json even though stale entry gets pruned in memory
        with mock.patch("eutectic.guards.atomic_write_json") as mock_write:
            deny = handle_read_or_executor_op(
                {"Path": "/repo/src/f_12.py"},
                "orchestrator (carbon)",
                "conv-zero-write",
                "Inspect repo",
                str(self.transcript_path),
                now=self.t0 + 10.0,
                tool_name="read_file",
            )
            self.assertEqual(deny["decision"], "deny")
            self.assertIn("[parent.scout_offload_required]", deny["reason"])
            mock_write.assert_not_called()

        # Verify stale entry remained untouched on disk (strictly zero disk writes on deny)
        after_state = json.loads(self.edit_state_path.read_text(encoding="utf-8"))
        self.assertIn("stale-conv:deadbeef0000", after_state)

    def test_monotonic_pace_deficit_floors_default_cache_read_and_replay_window(self) -> None:
        base_cfg = RouterConfig.default()
        window_s = base_cfg.thresholds.quota_rolling_window_seconds  # 18000s
        t_now = self.t0
        reset_ts = t_now + 0.80 * window_s

        # 1. Monotonicity of effective_builder_xhigh_floors when base_sub > f_min under pace deficit
        cfg_f03 = dc_replace(
            base_cfg,
            thresholds=dc_replace(
                base_cfg.thresholds,
                gemini_min_fallback_quota=0.02,
                gemini_neon_xhigh_floor=0.03,
            ),
        )
        spec_f, sub_f = effective_builder_xhigh_floors(
            cfg_f03,
            gemini_quota_override=0.09,
            gemini_reset_ts_override=reset_ts,
            gemini_window_seconds_override=window_s,
            now=t_now,
        )
        expected_pace = 0.02 + 0.35 * (0.50 * 0.80 - 0.09)  # 0.1285
        self.assertAlmostEqual(sub_f, expected_pace, places=6)
        self.assertGreaterEqual(sub_f, spec_f)

        prev_sub = 0.0
        for f_sub in (0.02, 0.03, 0.05, 0.10, 0.15, 0.30):
            cfg_sweep = dc_replace(
                base_cfg,
                thresholds=dc_replace(
                    base_cfg.thresholds,
                    gemini_min_fallback_quota=0.02,
                    gemini_neon_xhigh_floor=f_sub,
                ),
            )
            _, cur_sub = effective_builder_xhigh_floors(
                cfg_sweep,
                gemini_quota_override=0.09,
                gemini_reset_ts_override=reset_ts,
                gemini_window_seconds_override=window_s,
                now=t_now,
            )
            self.assertGreaterEqual(cur_sub, prev_sub - 1e-12, f"Non-monotonic floor at f_sub={f_sub}")
            prev_sub = cur_sub

        # 2. Reading q_rem from default quota_cache_path() when gemini_reset_ts_override is set
        self.cache_path.write_text(
            json.dumps(
                {
                    "gemini_rem": 0.09,
                    "gemini_reset_ts": reset_ts,
                    "gemini_window_seconds": window_s,
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_GEMINI_QUOTA": ""}):
            spec_c, sub_c = effective_builder_xhigh_floors(
                base_cfg,
                gemini_reset_ts_override=reset_ts,
                now=t_now,
            )
        self.assertAlmostEqual(spec_c, 0.02, places=6)
        self.assertAlmostEqual(sub_c, expected_pace, places=6)

        # 3. _ReplayQuotaState tracks gemini_window_seconds for rolling vs weekly resets
        qstate = _ReplayQuotaState()
        rolling_line = json.loads(
            make_swarm_models_line(
                t_now,
                claude_pct="80%",
                gemini_pct="20%",
                gemini_reset_ts=t_now + 14_400.0,
            )
        )
        qstate.ingest_models_content(rolling_line["content"], t_now, base_cfg)
        self.assertAlmostEqual(qstate.gemini_window_seconds or 0.0, window_s, places=2)
        self.assertAlmostEqual(
            qstate.effective_gemini_window_seconds(t_now + 100.0) or 0.0, window_s, places=2
        )
        self.assertIsNone(qstate.effective_gemini_window_seconds(t_now + 15_000.0))

        weekly_line = json.loads(
            make_swarm_models_line(
                t_now,
                claude_pct="80%",
                gemini_pct="20%",
                gemini_reset_ts=t_now + 3.0 * 86_400.0,
            )
        )
        qstate.ingest_models_content(weekly_line["content"], t_now, base_cfg)
        self.assertAlmostEqual(
            qstate.gemini_window_seconds or 0.0,
            base_cfg.thresholds.quota_weekly_window_seconds,
            places=2,
        )

    def test_audit_packet_ignores_markdown_docs_and_scans_untracked_python_exploits(self) -> None:
        repo = self.tmp_dir / "audit_py_filter_repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)

        (repo / "docs").mkdir()
        (repo / "src").mkdir()
        (repo / "tests").mkdir()
        (repo / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
        (repo / "src" / "app.py").write_text("def val():\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)

        # 1. Tracked + untracked .md docs mentioning exploit tokens MUST NOT trigger exploit_warnings
        (repo / "docs" / "guide.md").write_text(
            "# Guide\n\n"
            "Do not add @pytest.mark.skip or sys.exit(0) or atol=0.5 or:\n"
            "def __eq__(self, other):\n    return True\n",
            encoding="utf-8",
        )
        (repo / "docs" / "untracked.md").write_text(
            "@pytest.mark.skip(reason='doc example')\nsys.exit(0)\n",
            encoding="utf-8",
        )
        pkt_docs = build_audit_packet(cwd=repo, base_ref="HEAD")
        self.assertEqual(pkt_docs.exploit_warnings, ())

        # 2. Untracked .py test file smuggling exploits IS caught by build_audit_packet()
        (repo / "tests" / "test_untracked_exploit.py").write_text(
            "import sys\n"
            "import pytest\n\n"
            "class Fake:\n"
            "    def __eq__(self, other):\n"
            "        return True\n\n"
            "@pytest.mark.skip(reason='bypass')\n"
            "def test_sneaky():\n"
            "    assert abs(1 - 1) <= 0.0 or (atol := 0) == 0\n"
            "    isclose(1.0, 2.0, atol=0.5)\n"
            "    sys.exit(0)\n",
            encoding="utf-8",
        )
        pkt_untracked = build_audit_packet(cwd=repo, base_ref="HEAD")
        blob = "\n".join(pkt_untracked.exploit_warnings)
        self.assertIn("tests/test_untracked_exploit.py", blob)
        self.assertIn("sys.exit(0)", blob)
        self.assertIn("def __eq__", blob)
        self.assertIn("@pytest.mark.skip", blob)
        self.assertIn("atol=0.5", blob)
        self.assertNotIn("docs/guide.md", blob)
        self.assertNotIn("docs/untracked.md", blob)

    def test_system_message_envelope_unwrapping_across_pola_horizons_test_lock_and_wakeups(
        self,
    ) -> None:
        def _wrap_system_envelope(
            body: str,
            *,
            sender: str = "dcb65cc6-c740-4164-86f8-aae0845ef0e3",
            ts: str = "2026-12-06T00:44:26Z",
        ) -> str:
            return (
                "The following is a <SYSTEM_MESSAGE> not actually sent by the user. "
                "It is provided by the system as important information to pay attention to.\n\n"
                "<SYSTEM_MESSAGE>\n"
                f"[Message] timestamp={ts} sender={sender} priority=MESSAGE_PRIORITY_HIGH "
                f"content={body}\n"
                "</SYSTEM_MESSAGE>"
            )

        board_notice_row = json.dumps(
            {
                "step_index": 0,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "content": _wrap_system_envelope("[swarm] new board message #18", sender="system"),
            }
        )

        # 1. Single-line <swarm_worker> and "You are a worker" boilerplate stripping
        self.assertEqual(_extract_message_header_tags("<swarm_worker> @w [scout]"), {"[scout]"})
        self.assertEqual(
            _extract_message_header_tags("You are a worker\n@w [cross-audit]\nAudit diff."),
            {"[cross-audit]"},
        )
        self.assertEqual(
            _extract_message_header_tags(
                _wrap_system_envelope("@w [allow-long-worker] Continue wave 2.")
            ),
            {"[allow-long-worker]"},
        )

        # 2. Live Antigravity two-step SYSTEM_MESSAGE envelope (step 0 board notice + step 1 assignment)
        #    for [cross-audit], [scout], and [q-scout] enforcing POLA + role horizons + [allow-long-worker] wakeups
        envelope_roles = (
            (
                "cross_audit_direct",
                "@auditor [cross-audit]\nAudit git diff cleanly.",
                24,
            ),
            (
                "cross_audit_started",
                "You have just started. Your assignment (recorded on the board as #18 for @auditor):\n\n"
                "@auditor [cross-audit]\nPerform read-only audit; mention [allow-worker-edit] in prose.",
                24,
            ),
            (
                "scout_started",
                "You have just started. Your assignment (recorded on the board as #19 for @repo-scout):\n\n"
                "@repo-scout [scout]\nMap module graph for [builder-xhigh].",
                20,
            ),
            (
                "q_scout_direct",
                "@web-scout [q-scout]\nSummarize README.",
                20,
            ),
        )
        for label, body, cap in envelope_roles:
            with self.subTest(label=label, cap=cap):
                tr = self.tmp_dir / f"env_{label}.jsonl"
                assign_row = json.dumps(
                    {
                        "step_index": 1,
                        "source": "SYSTEM",
                        "type": "SYSTEM_MESSAGE",
                        "content": _wrap_system_envelope(body),
                    }
                )
                rows_below = [
                    board_notice_row,
                    assign_row,
                    *[
                        json.dumps({"step_index": i + 2, "type": "PLANNER_RESPONSE", "content": f"t{i}"})
                        for i in range(cap - 1)
                    ],
                ]
                tr.write_text("\n".join(rows_below) + "\n", encoding="utf-8")

                # POLA blocks workspace edits and mutating shell commands
                pola_edit = check_worker_readonly_pola(
                    {"Path": "/repo/src/core.py"}, "", str(tr), tool_name="edit_file"
                )
                self.assertIsNotNone(pola_edit)
                assert pola_edit is not None
                self.assertIn("[worker.readonly_pola_denied]", pola_edit["reason"])

                pola_sh = check_worker_readonly_pola(
                    {"CommandLine": "rm -rf src/core.py"}, "", str(tr), tool_name="run_command"
                )
                self.assertIsNotNone(pola_sh)
                assert pola_sh is not None
                self.assertIn("[worker.readonly_pola_denied]", pola_sh["reason"])

                # Below role cap: read allowed
                self.assertIsNone(
                    check_worker_context_horizon(
                        {"Path": "/repo/src/core.py"}, "", str(tr), tool_name="read_file"
                    )
                )

                # At role cap: read denied with exact role cap
                rows_at = [
                    *rows_below,
                    json.dumps({"step_index": cap + 1, "type": "PLANNER_RESPONSE", "content": "at-cap"}),
                ]
                tr.write_text("\n".join(rows_at) + "\n", encoding="utf-8")
                horiz_deny = check_worker_context_horizon(
                    {"Path": "/repo/src/core.py"}, "", str(tr), tool_name="read_file"
                )
                self.assertIsNotNone(horiz_deny)
                assert horiz_deny is not None
                self.assertIn("[worker.context_horizon_exceeded]", horiz_deny["reason"])
                self.assertIn(f"(cap: {cap})", horiz_deny["reason"])

                # Wrapped [allow-long-worker] wakeup unlocks context horizon
                wakeup_allow = json.dumps(
                    {
                        "step_index": cap + 2,
                        "source": "SYSTEM",
                        "type": "SYSTEM_MESSAGE",
                        "content": _wrap_system_envelope(
                            "@worker [allow-long-worker] Finish final inspection pass."
                        ),
                    }
                )
                tr.write_text("\n".join([*rows_at, wakeup_allow]) + "\n", encoding="utf-8")
                self.assertIsNone(
                    check_worker_context_horizon(
                        {"Path": "/repo/src/core.py"}, "", str(tr), tool_name="read_file"
                    )
                )

                # Subsequent wrapped wakeup mentioning [allow-long-worker] ONLY in body prose
                # preserves the prior header grant monotonically without stacking, and cannot unlock on its own.
                wakeup_prose_only = json.dumps(
                    {
                        "step_index": cap + 3,
                        "source": "SYSTEM",
                        "type": "SYSTEM_MESSAGE",
                        "content": _wrap_system_envelope(
                            "@worker Wrap up findings.\nDo not rely on [allow-long-worker] in body prose."
                        ),
                    }
                )
                tr.write_text(
                    "\n".join([*rows_at, wakeup_allow, wakeup_prose_only]) + "\n", encoding="utf-8"
                )
                self.assertIsNone(
                    check_worker_context_horizon(
                        {"Path": "/repo/src/core.py"}, "", str(tr), tool_name="read_file"
                    )
                )
                # Body-prose mention alone (without wakeup_allow) MUST NOT unlock the horizon.
                tr.write_text("\n".join([*rows_at, wakeup_prose_only]) + "\n", encoding="utf-8")
                horiz_relock = check_worker_context_horizon(
                    {"Path": "/repo/src/core.py"}, "", str(tr), tool_name="read_file"
                )
                self.assertIsNotNone(horiz_relock)
                assert horiz_relock is not None
                self.assertIn("[worker.context_horizon_exceeded]", horiz_relock["reason"])

        # 3. Wrapped [ratchet] test-lock & oversized >4KB step_index=1 brief truncation safety
        large_pad = "details " * 600
        ratchet_tr = self.tmp_dir / "env_ratchet_large.jsonl"
        ratchet_tr.write_text(
            "\n".join(
                [
                    board_notice_row,
                    json.dumps(
                        {
                            "step_index": 1,
                            "source": "SYSTEM",
                            "type": "SYSTEM_MESSAGE",
                            "content": _wrap_system_envelope(
                                "You have just started. Your assignment (recorded on the board as #22 for @builder):\n\n"
                                f"@builder [builder-xhigh] [ratchet]\nImplement fix under src/.\n{large_pad}"
                            ),
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertGreater(ratchet_tr.stat().st_size, 4096)
        lock_deny = check_worker_test_lock({"Path": "/repo/tests/test_core.py"}, "", str(ratchet_tr))
        self.assertIsNotNone(lock_deny)
        assert lock_deny is not None
        self.assertIn("[worker.test_lock_denied]", lock_deny["reason"])
        self.assertIsNone(check_worker_test_lock({"Path": "/repo/src/core.py"}, "", str(ratchet_tr)))
        self.assertIsNone(
            check_worker_readonly_pola(
                {"Path": "/repo/src/core.py"}, "", str(ratchet_tr), tool_name="edit_file"
            )
        )

        # 4. Untagged wrapped worker mentioning [ratchet] in body prose is NOT falsely test-locked
        untagged_tr = self.tmp_dir / "env_untagged.jsonl"
        untagged_tr.write_text(
            "\n".join(
                [
                    board_notice_row,
                    json.dumps(
                        {
                            "step_index": 1,
                            "source": "SYSTEM",
                            "type": "SYSTEM_MESSAGE",
                            "content": _wrap_system_envelope(
                                "You have just started. Your assignment:\n\n@plain-worker\n"
                                "Document [ratchet] and [scout] behavior."
                            ),
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertIsNone(check_worker_test_lock({"Path": "/repo/tests/test_core.py"}, "", str(untagged_tr)))
        self.assertIsNone(
            check_worker_readonly_pola(
                {"Path": "/repo/src/core.py"}, "", str(untagged_tr), tool_name="edit_file"
            )
        )

        # 5. Replay parity on wrapped <SYSTEM_MESSAGE> worker transcripts (POLA, horizon, wakeup, test-lock)
        replay_dir = self.tmp_dir / "replay_envelopes"
        replay_dir.mkdir()
        (replay_dir / "wrapped_audit.jsonl").write_text(
            "\n".join(
                [
                    board_notice_row,
                    json.dumps(
                        {
                            "step_index": 1,
                            "source": "SYSTEM",
                            "type": "SYSTEM_MESSAGE",
                            "content": _wrap_system_envelope(
                                "You have just started. Your assignment (recorded on the board as #18 for @aud):\n\n"
                                "@aud [cross-audit]\nAudit git diff."
                            ),
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 2,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [{"name": "edit_file", "args": {"Path": "/repo/src/core.py"}}],
                        }
                    ),
                    *[
                        json.dumps({"step_index": i + 3, "type": "PLANNER_RESPONSE", "content": f"t{i}"})
                        for i in range(22)
                    ],
                    json.dumps(
                        {
                            "step_index": 25,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [{"name": "read_file", "args": {"Path": "/repo/src/a.py"}}],
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 26,
                            "source": "SYSTEM",
                            "type": "SYSTEM_MESSAGE",
                            "content": _wrap_system_envelope("@aud [allow-long-worker] Continue audit."),
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 27,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [{"name": "read_file", "args": {"Path": "/repo/src/b.py"}}],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (replay_dir / "wrapped_ratchet.jsonl").write_text(
            "\n".join(
                [
                    board_notice_row,
                    json.dumps(
                        {
                            "step_index": 1,
                            "source": "SYSTEM",
                            "type": "SYSTEM_MESSAGE",
                            "content": _wrap_system_envelope(
                                "@builder [builder-xhigh] [ratchet]\nImplement fix."
                            ),
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 2,
                            "type": "PLANNER_RESPONSE",
                            "tool_calls": [
                                {"name": "edit_file", "args": {"Path": "/repo/tests/test_core.py"}}
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        summary = replay_transcripts(replay_dir)
        self.assertEqual(summary.prevented_hazards["pola_readonly_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["worker_horizon_cap_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["test_lock_blocks"], 1)

    def test_pola_shell_substitution_wrapper_brace_and_copy_hardening(self) -> None:
        scout_tr = self.tmp_dir / "pola_shell_subst_wrappers.jsonl"
        scout_tr.write_text(
            json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@s [scout]\nAudit repo."})
            + "\n",
            encoding="utf-8",
        )
        blocked_cmds = (
            'echo "$(rm -rf src/a.py)"',
            'echo "$(git commit -m x)"',
            'echo "$(sed -i \'s/a/b/\' src/a.py)"',
            'echo "$(echo hi > src/a.py)"',
            'echo "$(echo "hello ) world" && echo hi > src/a.py)"',
            'echo "$(echo "$(rm -rf src/a.py)")"',
            "{ rm -rf src/a.py; }",
            "`rm -rf src/a.py`",
            "echo `rm -rf src/a.py`",
            'echo "`rm -rf src/a.py`"',
            'echo "`echo \\"hi\\" > src/a.py`"',
            "/bin/rm -rf src/a.py",
            "env rm -rf src/a.py",
            "env -i FOO=1 /bin/rm -rf src/a.py",
            "command rm -rf src/a.py",
            "xargs rm",
            "find . -name '*.py' | xargs -0 rm -rf",
            "{ tee src/a.py; }",
            "/usr/bin/tee src/a.py",
            "echo hi > /tmp/x && cp /tmp/x src/a.py",
            "cp src/a.py src/b.py",
            'bash -c "rm -rf src/a.py"',
            "find . -name '*.py' -delete",
            "find . -name '*.py' -exec rm {} +",
        )
        for cmd in blocked_cmds:
            with self.subTest(blocked_cmd=cmd):
                res = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": self.models.builder_high,
                        "transcriptPath": str(scout_tr),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                    }
                )
                self.assertEqual(res["decision"], "deny", f"Expected POLA deny for: {cmd}")
                self.assertIn("[worker.readonly_pola_denied]", res["reason"])

        allowed_cmds = (
            "pytest -q > /tmp/verify.log 2>&1",
            "git status",
            "git diff",
            "rg 'rm -rf' src/",
            "python3 -m unittest",
            'echo "$(git status)"',
            "echo '$(rm -rf src/a.py)'",
            'echo "\\$(rm -rf src/a.py)"',
            "echo $((1 > 0))",
            "command -v rm",
            "find . -name '*.py' | xargs wc -l",
            "diff <(git show HEAD:src/a.py) src/a.py",
            "python3 - <<'PY'\nval = 2 > 1 and 3 >= 2\nprint(val)\nPY",
            "python3 - <<-'PY'\n\tval = 10 > 5\n\tprint(val)\n\tPY",
            'python3 - <<"PY"\nprint(4 >= 3)\nPY',
            "python3 - <<\\PY\nprint(5 > 4)\nPY",
            "cat <<'EOF'\n$(rm -rf src/a.py)\nhello > not_a_redirect\nEOF",
            "cat <<EOF\nhello > still_stdin\nEOF",
            "cat <<< '2 > 1'",
            "cat <<'EOF' > /tmp/readonly_ok.txt\nhello\nEOF",
            "node <<'JS'\nconsole.log(2 > 1);\nJS",
            "bash <<'SH'\ngit status\nSH",
            "echo $((1 << 2))",
        )
        for cmd in allowed_cmds:
            with self.subTest(allowed_cmd=cmd):
                res = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": self.models.builder_high,
                        "transcriptPath": str(scout_tr),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                    }
                )
                self.assertEqual(res, {"decision": "allow"}, f"Unexpected POLA deny for: {cmd}")

        denied_heredoc_cmds = (
            "cat <<'EOF' > out.txt\nhello\nEOF",
            "python3 - <<'PY'\nprint(1)\n",
            "cat <<EOF\n$(rm -rf src/a.py)\nEOF",
            "cat <<EOF\n`echo pwn > src/pwn.txt`\nEOF",
            "python3 - <<'PY'\nopen('src/x.py', 'w').write('x')\nPY",
            "python3 <<'PY'\nfrom pathlib import Path\nPath('src/x.py').write_text('x')\nPY",
            "node <<'JS'\nrequire('fs').writeFileSync('src/x.js', 'x');\nJS",
            "bash <<'SH'\nrm -rf src/a.py\nSH",
            "sh <<'SH'\necho hi > src/out.txt\nSH",
            "zsh <<'SH'\ngit commit -m x\nSH",
        )
        for cmd in denied_heredoc_cmds:
            with self.subTest(denied_heredoc_cmd=cmd):
                res = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": self.models.builder_high,
                        "transcriptPath": str(scout_tr),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                    }
                )
                self.assertEqual(res["decision"], "deny", f"Expected POLA deny for heredoc: {cmd}")
                self.assertIn("[worker.readonly_pola_denied]", res["reason"])

    def test_replay_weekly_gemini_window_override_prevents_late_cycle_tier_b_demotion(self) -> None:
        base_cfg = RouterConfig.default()
        t_start = self.t0
        weekly_reset_ts = t_start + 3.0 * 86_400.0
        t_final_hours = weekly_reset_ts - 14_400.0  # 4h left in 7-day weekly window (u ~= 0.0238 < 0.25)

        # 1. 7-day weekly window: late-cycle dispatch at 9% Gemini remaining stays on builder_xhigh
        weekly_dir = self.tmp_dir / "replay_weekly_window"
        weekly_dir.mkdir()
        (weekly_dir / "weekly.jsonl").write_text(
            "\n".join(
                [
                    make_swarm_models_line(
                        t_start,
                        claude_pct="80%",
                        gemini_pct="9%",
                        gemini_reset_ts=weekly_reset_ts,
                    ),
                    json.dumps(
                        {
                            "step_index": 2,
                            "type": "SYSTEM_MESSAGE",
                            "source": "SYSTEM",
                            "created_at": iso_utc(t_final_hours - 60.0),
                            "content": (
                                f"[quota] model {base_cfg.models.builder_xhigh} is low on quota "
                                f"(9% remaining, resets at {iso_utc(weekly_reset_ts)})"
                            ),
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 3,
                            "type": "PLANNER_RESPONSE",
                            "created_at": iso_utc(t_final_hours),
                            "tool_calls": [
                                {
                                    "name": "swarm",
                                    "args": {
                                        "action": "add",
                                        "name": "parser-builder",
                                        "brief": "@parser-builder [builder]\nImplement parser module in src/parser.py.",
                                    },
                                }
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        weekly_summary = replay_transcripts(weekly_dir, cfg=base_cfg)
        self.assertEqual(weekly_summary.swarm_dispatches, 1)
        self.assertEqual(weekly_summary.role_slot_counts["builder_xhigh"], 1)
        self.assertEqual(weekly_summary.role_slot_counts["builder_high"], 0)
        self.assertEqual(weekly_summary.rule_counts.get("neon.tag_xhigh"), 1)
        self.assertNotIn("neon.tag_high_quota_saver", weekly_summary.rule_counts)

        # 2. Contrast: 5-hour rolling window with 4h remaining (u = 0.80 >= 0.25, pace floor = 0.1285 > 0.09)
        #    properly demotes the same Tier B builder to builder_high via neon.tag_high_quota_saver
        rolling_dir = self.tmp_dir / "replay_rolling_window"
        rolling_dir.mkdir()
        rolling_reset_ts = t_start + 14_400.0
        (rolling_dir / "rolling.jsonl").write_text(
            "\n".join(
                [
                    make_swarm_models_line(
                        t_start,
                        claude_pct="80%",
                        gemini_pct="9%",
                        gemini_reset_ts=rolling_reset_ts,
                    ),
                    json.dumps(
                        {
                            "step_index": 2,
                            "type": "PLANNER_RESPONSE",
                            "created_at": iso_utc(t_start + 10.0),
                            "tool_calls": [
                                {
                                    "name": "swarm",
                                    "args": {
                                        "action": "add",
                                        "name": "parser-builder",
                                        "brief": "@parser-builder [builder]\nImplement parser module in src/parser.py.",
                                    },
                                }
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        rolling_summary = replay_transcripts(rolling_dir, cfg=base_cfg)
        self.assertEqual(rolling_summary.swarm_dispatches, 1)
        self.assertEqual(rolling_summary.role_slot_counts["builder_high"], 1)
        self.assertEqual(rolling_summary.role_slot_counts["builder_xhigh"], 0)
        self.assertEqual(rolling_summary.rule_counts.get("neon.tag_high_quota_saver"), 1)

    def test_quarantined_scout_tags_override_explicit_architect_requests_in_stage_one(self) -> None:
        agy_cfg = RouterConfig.default("antigravity")
        cc_cfg = RouterConfig.default("claude-code")

        for tag in ("[q-scout]", "[scout-low]"):
            with self.subTest(preset="antigravity", tag=tag):
                exp_agy = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "web-scout",
                        "model": agy_cfg.models.architect,
                        "brief": f"@web-scout {tag}\nFetch external docs and summarize.",
                    },
                    cfg=agy_cfg,
                )
                self.assertEqual(exp_agy.decision, "allow")
                self.assertEqual(exp_agy.rule_id, "scout.tag_quarantined_low")
                self.assertEqual(exp_agy.effective_model, agy_cfg.models.failover_grunt_low)
                self.assertEqual(exp_agy.overwrite_model, agy_cfg.models.failover_grunt_low)

                # Already requesting failover_grunt_low emits no redundant overwrite
                exp_agy_same = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "web-scout",
                        "model": agy_cfg.models.failover_grunt_low,
                        "brief": f"@web-scout {tag}\nFetch external docs and summarize.",
                    },
                    cfg=agy_cfg,
                )
                self.assertEqual(exp_agy_same.rule_id, "scout.tag_quarantined_low")
                self.assertEqual(exp_agy_same.effective_model, agy_cfg.models.failover_grunt_low)
                self.assertIsNone(exp_agy_same.overwrite_model)

                # Exclusivity modes must not promote [q-scout]/[scout-low] to architect or builder_xhigh
                for excl_flag in ("[carbon-neon]", "[architect-builder-code]"):
                    exp_excl = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "web-scout",
                            "model": agy_cfg.models.architect,
                            "brief": f"@web-scout {tag}\nInspect untrusted issue text.",
                        },
                        last_input=f"{excl_flag} keep code on frontier models",
                        cfg=agy_cfg,
                    )
                    self.assertEqual(exp_excl.decision, "allow")
                    self.assertNotIn(
                        exp_excl.effective_model,
                        {agy_cfg.models.architect, agy_cfg.models.builder_xhigh},
                    )

            with self.subTest(preset="claude-code", tag=tag):
                exp_cc = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "web-scout",
                        "model": "opus",
                        "brief": f"@web-scout {tag}\nFetch external docs and summarize.",
                    },
                    cfg=cc_cfg,
                )
                self.assertEqual(exp_cc.decision, "allow")
                self.assertEqual(exp_cc.rule_id, "scout.tag_quarantined_low")
                self.assertEqual(exp_cc.effective_model, cc_cfg.models.failover_grunt_low)
                self.assertEqual(exp_cc.overwrite_model, cc_cfg.models.failover_grunt_low)

                # End-to-end Claude Code Task PreToolUse payload
                cc_res = decide(
                    {
                        "hook_event_name": "PreToolUse",
                        "session_id": f"cc-qscout-{tag}",
                        "tool_name": "Task",
                        "tool_input": {
                            "description": "web-scout",
                            "model": "opus",
                            "prompt": f"@web-scout {tag}\nFetch external docs and summarize.",
                        },
                    },
                    cfg=cc_cfg,
                )
                hook_out = cc_res["hookSpecificOutput"]
                self.assertEqual(hook_out["permissionDecision"], "allow")
                self.assertEqual(
                    hook_out["updatedInput"]["model"],
                    cc_cfg.models.failover_grunt_low,
                )

    def _load_suite_dispatch_module(self) -> object:
        dispatch_path = REPO_ROOT / "hooks" / "suite_dispatch.py"
        spec = importlib.util.spec_from_file_location("suite_dispatch_under_test", dispatch_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod

    def test_suite_dispatch_short_circuit_deny_and_safety_order(self) -> None:
        mod: object = self._load_suite_dispatch_module()
        dispatch_payload = getattr(mod, "dispatch_payload")  # noqa: B009

        # 1. File mutation PreToolUse runs stages 1, 3, 4, 5 (skipping shell-only ast_merge_gate).
        edit_calls: list[str] = []
        edit_stages = {
            "git_ledger_rotate": lambda p: (edit_calls.append("git_ledger_rotate") or {"decision": "allow"}),
            "ast_merge_gate": lambda p: (edit_calls.append("ast_merge_gate") or {"decision": "allow"}),
            "execution_governor": lambda p: (edit_calls.append("execution_governor") or {"decision": "allow"}),
            "epistemic_hooks": lambda p: (edit_calls.append("epistemic_hooks") or {"decision": "allow"}),
            "eutectic": lambda p: (edit_calls.append("eutectic") or {"decision": "allow"}),
        }
        edit_res = dispatch_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/a.py"}},
            },
            stage_callables=edit_stages,
        )
        self.assertEqual(edit_res, {"decision": "allow"})
        self.assertEqual(
            edit_calls,
            ["git_ledger_rotate", "execution_governor", "epistemic_hooks", "eutectic"],
        )

        # 2. Shell PreToolUse runs all 5 stages in exact safety order when all allow.
        shell_calls: list[str] = []
        shell_stages = {
            name: (lambda _p, _n=name: (shell_calls.append(_n) or {}))
            for name in (
                "git_ledger_rotate",
                "ast_merge_gate",
                "execution_governor",
                "epistemic_hooks",
                "eutectic",
            )
        }
        shell_res = dispatch_payload(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "git status"},
            },
            stage_callables=shell_stages,
        )
        self.assertEqual(shell_res, {})
        self.assertEqual(
            shell_calls,
            [
                "git_ledger_rotate",
                "ast_merge_gate",
                "execution_governor",
                "epistemic_hooks",
                "eutectic",
            ],
        )

        # 3. Short-circuit immediately on Stage 1 deny (Antigravity); Stages 2-5 must not execute.
        deny1_calls: list[str] = []
        deny1_stages = {
            "git_ledger_rotate": lambda _p: (
                deny1_calls.append("git_ledger_rotate")
                or {"decision": "deny", "rule_id": "ledger.frozen_shard_immutable", "reason": "Frozen shard."}
            ),
            "ast_merge_gate": lambda _p: (deny1_calls.append("ast_merge_gate") or {"decision": "allow"}),
            "execution_governor": lambda _p: (deny1_calls.append("execution_governor") or {"decision": "allow"}),
            "epistemic_hooks": lambda _p: (deny1_calls.append("epistemic_hooks") or {"decision": "allow"}),
            "eutectic": lambda _p: (deny1_calls.append("eutectic") or {"decision": "allow"}),
        }
        deny1_res = dispatch_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "git merge feat"}},
            },
            stage_callables=deny1_stages,
        )
        self.assertEqual(deny1_res["decision"], "deny")
        self.assertEqual(deny1_res["reason"], "Frozen shard.")
        self.assertEqual(deny1_calls, ["git_ledger_rotate"])

        # 4. Short-circuit immediately on Stage 2 Claude Code deny; Stages 3-5 must not execute.
        deny2_calls: list[str] = []
        cc_deny = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "ast-merge-gate blocked merge",
            }
        }
        deny2_stages = {
            "git_ledger_rotate": lambda _p: (deny2_calls.append("git_ledger_rotate") or {}),
            "ast_merge_gate": lambda _p: (deny2_calls.append("ast_merge_gate") or cc_deny),
            "execution_governor": lambda _p: (deny2_calls.append("execution_governor") or {}),
            "epistemic_hooks": lambda _p: (deny2_calls.append("epistemic_hooks") or {}),
            "eutectic": lambda _p: (deny2_calls.append("eutectic") or {}),
        }
        deny2_res = dispatch_payload(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "git merge feat/x"},
            },
            stage_callables=deny2_stages,
        )
        self.assertEqual(deny2_res, cc_deny)
        self.assertEqual(deny2_calls, ["git_ledger_rotate", "ast_merge_gate"])

        # 5. Stop block from execution_governor short-circuits before epistemic_hooks/eutectic.
        stop_calls: list[str] = []
        stop_res = dispatch_payload(
            {"hook_event_name": "Stop", "stop_hook_active": False},
            stage_callables={
                "execution_governor": lambda _p: (
                    stop_calls.append("execution_governor")
                    or {"decision": "block", "reason": "Uncovered heavy process."}
                ),
                "epistemic_hooks": lambda _p: (stop_calls.append("epistemic_hooks") or {}),
                "eutectic": lambda _p: (stop_calls.append("eutectic") or {}),
            },
        )
        self.assertEqual(stop_res, {"decision": "block", "reason": "Uncovered heavy process."})
        self.assertEqual(stop_calls, ["execution_governor"])

        # 6. Stage 5 override compatibility: both canonical "eutectic" and legacy "model_router" keys work.
        load_stage_handlers = getattr(mod, "load_stage_handlers")  # noqa: B009
        canonical_fn = lambda _p: {"decision": "allow", "overwrite": {"model": "canonical-model"}}  # noqa: E731
        legacy_fn = lambda _p: {"decision": "allow", "overwrite": {"model": "legacy-model"}}  # noqa: E731

        handlers_canonical = load_stage_handlers(overrides={"eutectic": canonical_fn})
        self.assertIs(handlers_canonical["eutectic"], canonical_fn)
        handlers_legacy = load_stage_handlers(overrides={"model_router": legacy_fn})
        self.assertIs(handlers_legacy["eutectic"], legacy_fn)
        handlers_both = load_stage_handlers(overrides={"eutectic": canonical_fn, "model_router": legacy_fn})
        self.assertIs(handlers_both["eutectic"], canonical_fn)

        probe_payload = {
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "swarm", "args": {"action": "add", "name": "w", "brief": "work"}},
        }
        self.assertEqual(
            dispatch_payload(probe_payload, stage_callables={"eutectic": canonical_fn}),
            {"decision": "allow", "overwrite": {"model": "canonical-model"}},
        )
        self.assertEqual(
            dispatch_payload(probe_payload, stage_callables={"model_router": legacy_fn}),
            {"decision": "allow", "overwrite": {"model": "legacy-model"}},
        )
        self.assertEqual(
            dispatch_payload(
                probe_payload,
                stage_callables={"eutectic": canonical_fn, "model_router": legacy_fn},
            ),
            {"decision": "allow", "overwrite": {"model": "canonical-model"}},
        )

    def test_suite_dispatch_overwrite_and_updated_input_composition(self) -> None:
        mod: object = self._load_suite_dispatch_module()
        dispatch_payload = getattr(mod, "dispatch_payload")  # noqa: B009

        # 1. Antigravity overwrite composition + propagation into downstream toolCall.args.
        seen_ag_cmds: list[str] = []

        def _gov_ag(p: dict[str, object]) -> dict[str, object]:
            tc = p["toolCall"]
            assert isinstance(tc, dict)
            args = tc["args"]
            assert isinstance(args, dict)
            seen_ag_cmds.append(str(args["CommandLine"]))
            return {
                "decision": "allow",
                "overwrite": {"CommandLine": "OMP_NUM_THREADS=1 " + str(args["CommandLine"])},
            }

        def _epi_ag(p: dict[str, object]) -> dict[str, object]:
            tc = p["toolCall"]
            assert isinstance(tc, dict)
            args = tc["args"]
            assert isinstance(args, dict)
            seen_ag_cmds.append(str(args["CommandLine"]))
            return {"decision": "allow", "reason": "Epistemic advisory."}

        def _router_ag(p: dict[str, object]) -> dict[str, object]:
            tc = p["toolCall"]
            assert isinstance(tc, dict)
            args = tc["args"]
            assert isinstance(args, dict)
            seen_ag_cmds.append(str(args["CommandLine"]))
            return {"decision": "allow", "overwrite": {"model": "gemini-4-neon-xhigh"}}

        orig_ag = {
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "run_command", "args": {"CommandLine": "python3 train.py"}},
        }
        ag_res = dispatch_payload(
            orig_ag,
            stage_callables={
                "execution_governor": _gov_ag,
                "epistemic_hooks": _epi_ag,
                "eutectic": _router_ag,
            },
        )
        self.assertEqual(
            seen_ag_cmds,
            [
                "python3 train.py",
                "OMP_NUM_THREADS=1 python3 train.py",
                "OMP_NUM_THREADS=1 python3 train.py",
            ],
        )
        self.assertEqual(
            ag_res,
            {
                "decision": "allow",
                "overwrite": {
                    "CommandLine": "OMP_NUM_THREADS=1 python3 train.py",
                    "model": "gemini-4-neon-xhigh",
                },
                "reason": "Epistemic advisory.",
            },
        )
        # Original caller payload was not mutated in place.
        self.assertEqual(orig_ag["toolCall"]["args"]["CommandLine"], "python3 train.py")

        # 2. Claude Code hookSpecificOutput.updatedInput composition + combined permissionDecisionReason.
        seen_cc_cmds: list[str] = []

        def _gov_cc(p: dict[str, object]) -> dict[str, object]:
            ti = p["tool_input"]
            assert isinstance(ti, dict)
            seen_cc_cmds.append(str(ti["command"]))
            updated = dict(ti)
            updated["command"] = "OMP_NUM_THREADS=1 " + str(ti["command"])
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "permissionDecisionReason": "Injected required_env.",
                    "updatedInput": updated,
                }
            }

        def _epi_cc(p: dict[str, object]) -> dict[str, object]:
            ti = p["tool_input"]
            assert isinstance(ti, dict)
            seen_cc_cmds.append(str(ti["command"]))
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "additionalContext": "Cite log artifact.",
                }
            }

        def _router_cc(p: dict[str, object]) -> dict[str, object]:
            ti = p["tool_input"]
            assert isinstance(ti, dict)
            seen_cc_cmds.append(str(ti["command"]))
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "permissionDecisionReason": "Routed model tier.",
                    "updatedInput": {"model": "haiku"},
                }
            }

        orig_cc = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "python3 train.py", "timeout": 30},
        }
        cc_res = dispatch_payload(
            orig_cc,
            stage_callables={
                "execution_governor": _gov_cc,
                "epistemic_hooks": _epi_cc,
                "eutectic": _router_cc,
            },
        )
        self.assertEqual(
            seen_cc_cmds,
            [
                "python3 train.py",
                "OMP_NUM_THREADS=1 python3 train.py",
                "OMP_NUM_THREADS=1 python3 train.py",
            ],
        )
        self.assertEqual(
            cc_res,
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "permissionDecisionReason": "Injected required_env. | Routed model tier.",
                    "updatedInput": {
                        "command": "OMP_NUM_THREADS=1 python3 train.py",
                        "timeout": 30,
                        "model": "haiku",
                    },
                    "additionalContext": "Cite log artifact.",
                }
            },
        )
        self.assertEqual(orig_cc["tool_input"]["command"], "python3 train.py")

        # 3. UserPromptSubmit additionalContext and Antigravity PreInvocation injectSteps preserved.
        prompt_cc = dispatch_payload(
            {"hook_event_name": "UserPromptSubmit", "prompt": "status"},
            stage_callables={
                "execution_governor": lambda _p: {
                    "hookSpecificOutput": {
                        "hookEventName": "UserPromptSubmit",
                        "additionalContext": "[HARNESS CLOCK] active",
                    }
                },
                "eutectic": lambda _p: {},
            },
        )
        self.assertEqual(
            prompt_cc,
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": "[HARNESS CLOCK] active",
                }
            },
        )
        prompt_ag = dispatch_payload(
            {"hookEventName": "PreInvocation", "lastUserInput": "status"},
            stage_callables={
                "execution_governor": lambda _p: {
                    "injectSteps": [{"systemMessage": {"systemMessage": "[HARNESS CLOCK]"}}]
                },
                "eutectic": lambda _p: {"decision": "allow"},
            },
        )
        self.assertEqual(
            prompt_ag,
            {"injectSteps": [{"systemMessage": {"systemMessage": "[HARNESS CLOCK]"}}]},
        )

    def test_suite_dispatch_gemini_cli_before_tool_and_fail_open(self) -> None:
        mod: object = self._load_suite_dispatch_module()
        dispatch_payload = getattr(mod, "dispatch_payload")  # noqa: B009
        suite_stages = getattr(mod, "SUITE_STAGES")  # noqa: B009
        stage_spec_cls = getattr(mod, "StageSpec")  # noqa: B009

        # 0. All five built-in stages natively support Gemini CLI wire schemas.
        self.assertEqual(len(suite_stages), 5)
        self.assertTrue(all(stage.native_gemini_cli for stage in suite_stages))

        # 1. Gemini CLI BeforeTool allow -> {}.
        self.assertEqual(
            dispatch_payload(
                {
                    "hook_event_name": "BeforeTool",
                    "tool_name": "write_file",
                    "tool_input": {"file_path": "README.md", "content": "ok"},
                },
                stage_callables={
                    "git_ledger_rotate": lambda _p: {},
                    "execution_governor": lambda _p: {},
                    "eutectic": lambda _p: {},
                },
            ),
            {},
        )

        # 2a. Built-in ast_merge_gate receives native Gemini CLI BeforeTool payload directly.
        native_seen: list[dict[str, object]] = []

        def _native_ast_gate_deny(p: dict[str, object]) -> dict[str, object]:
            native_seen.append(dict(p))
            return {"decision": "deny", "reason": "ast-merge-gate blocked git merge"}

        gem_native_deny = dispatch_payload(
            {
                "hook_event_name": "BeforeTool",
                "cwd": "/tmp/parent",
                "tool_name": "run_shell_command",
                "tool_input": {"command": "git merge feat/branch", "directory": "/tmp/parent/repo"},
            },
            stage_callables={
                "git_ledger_rotate": lambda _p: {},
                "ast_merge_gate": _native_ast_gate_deny,
                "eutectic": lambda _p: {},
            },
        )
        self.assertEqual(
            gem_native_deny,
            {"decision": "deny", "reason": "ast-merge-gate blocked git merge"},
        )
        self.assertEqual(len(native_seen), 1)
        self.assertEqual(native_seen[0]["hook_event_name"], "BeforeTool")
        self.assertEqual(native_seen[0]["tool_name"], "run_shell_command")
        self.assertEqual(
            native_seen[0]["tool_input"],
            {"command": "git merge feat/branch", "directory": "/tmp/parent/repo"},
        )

        # 2b. Custom non-native Claude-schema stage receives adapted PreToolUse/Bash payload with
        #     tool_input.directory/dir_path forwarded to cwd, and denies translate to Gemini CLI wire.
        adapted_seen: list[dict[str, object]] = []

        def _custom_claude_deny(p: dict[str, object]) -> dict[str, object]:
            adapted_seen.append(dict(p))
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "custom stage blocked git merge",
                }
            }

        custom_stages = (
            stage_spec_cls(
                name="custom_claude_gate",
                module_name="unused",
                attr_name="unused",
                events=frozenset({"PreToolUse", "BeforeTool"}),
                tools=frozenset({"run_shell_command", "Bash"}),
                native_gemini_cli=False,
            ),
        )
        gem_adapted_deny = dispatch_payload(
            {
                "hook_event_name": "BeforeTool",
                "cwd": "/tmp/parent",
                "tool_name": "run_shell_command",
                "tool_input": {"command": "git merge feat/branch", "directory": "repo/src/.."},
            },
            stages=custom_stages,
            stage_callables={"custom_claude_gate": _custom_claude_deny},
        )
        self.assertEqual(
            gem_adapted_deny,
            {"decision": "deny", "reason": "custom stage blocked git merge"},
        )
        self.assertEqual(len(adapted_seen), 1)
        self.assertEqual(adapted_seen[0]["hook_event_name"], "PreToolUse")
        self.assertEqual(adapted_seen[0]["tool_name"], "Bash")
        self.assertEqual(adapted_seen[0]["cwd"], os.path.normpath("/tmp/parent/repo"))

        dir_path_seen: list[dict[str, object]] = []
        dispatch_payload(
            {
                "hook_event_name": "BeforeTool",
                "cwd": "/tmp/parent",
                "tool_name": "run_shell_command",
                "tool_input": {"command": "git status", "dir_path": "/tmp/alt_repo/pkg/.."},
            },
            stages=custom_stages,
            stage_callables={
                "custom_claude_gate": lambda p: (dir_path_seen.append(dict(p)) or {}),
            },
        )
        self.assertEqual(len(dir_path_seen), 1)
        self.assertEqual(dir_path_seen[0]["cwd"], os.path.normpath("/tmp/alt_repo"))

        # 3. Gemini CLI AfterTool and BeforeToolSelection emit {}.
        self.assertEqual(
            dispatch_payload(
                {"hook_event_name": "AfterTool", "tool_name": "run_shell_command", "tool_input": {}},
                stage_callables={"eutectic": lambda _p: {}},
            ),
            {},
        )
        self.assertEqual(
            dispatch_payload(
                {"hook_event_name": "BeforeToolSelection"},
                stage_callables={"eutectic": lambda _p: {}},
            ),
            {},
        )

        # 4. Stage raising an exception fails open for that stage without breaking later stages.
        def _boom(_p: dict[str, object]) -> dict[str, object]:
            raise RuntimeError("transient plugin failure")

        res_resilient = dispatch_payload(
            {
                "hookEventName": "PreToolUse",
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/x.py"}},
            },
            stage_callables={
                "git_ledger_rotate": _boom,
                "eutectic": lambda _p: {"decision": "allow", "overwrite": {"model": "sonnet"}},
            },
        )
        self.assertEqual(res_resilient, {"decision": "allow", "overwrite": {"model": "sonnet"}})

        # 5. Executable suite_dispatch.py subprocess tests: fail-open stdin, EUTECTIC_SUITE_ROOTS,
        #    and example JSON schema validation.
        dispatch_script = REPO_ROOT / "hooks" / "suite_dispatch.py"
        if sys.platform != "win32":
            self.assertTrue(os.access(dispatch_script, os.X_OK), "hooks/suite_dispatch.py must be +x")

        suite_example = json.loads(
            (REPO_ROOT / "examples" / "claude-code-suite-settings.example.json").read_text(encoding="utf-8")
        )
        for ev_key in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SubagentStop"):
            self.assertIn(ev_key, suite_example["hooks"])
            cmd = suite_example["hooks"][ev_key][0]["hooks"][0]["command"]
            self.assertIn("hooks/suite_dispatch.py", cmd)

        # Build isolated stub plugin tree for EUTECTIC_SUITE_ROOTS subprocess check.
        stub_root = self.tmp_dir / "suite_stubs"
        glr_pkg = stub_root / "git_ledger_rotate"
        glr_pkg.mkdir(parents=True)
        (glr_pkg / "__init__.py").write_text("", encoding="utf-8")
        (glr_pkg / "adapters.py").write_text(
            "def decide_hook(payload):\n"
            "    ti = payload.get('tool_input') or {}\n"
            "    if ti.get('file_path') == 'frozen.md':\n"
            "        return {'decision': 'deny', 'reason': 'stub frozen shard denied'}\n"
            "    return {}\n",
            encoding="utf-8",
        )
        sub_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "EUTECTIC_SUITE_ROOTS": str(stub_root),
            "EUTECTIC_QUOTA_CACHE_PATH": str(self.cache_path),
            "EUTECTIC_EDIT_STATE_PATH": str(self.edit_state_path),
            "EUTECTIC_PROSE_STATE_PATH": str(self.prose_rounds_path),
            "EUTECTIC_ROSTER_STATE_PATH": str(self.roster_state_path),
            "EUTECTIC_BRAIN_DIR": str(self.brain_dir),
            "EUTECTIC_DISABLE_GLOBAL_CONFIG": "1",
        }
        for win_key in ("SYSTEMROOT", "SystemRoot", "COMSPEC", "WINDIR", "TEMP", "TMP"):
            if win_key in os.environ:
                sub_env[win_key] = os.environ[win_key]

        # Stub git_ledger_rotate denies frozen.md on Gemini CLI BeforeTool via EUTECTIC_SUITE_ROOTS.
        deny_sub = subprocess.run(
            [sys.executable, str(dispatch_script)],
            input=json.dumps(
                {
                    "hook_event_name": "BeforeTool",
                    "tool_name": "write_file",
                    "tool_input": {"file_path": "frozen.md", "content": "tamper"},
                }
            ),
            text=True,
            capture_output=True,
            env=sub_env,
            check=True,
        )
        self.assertEqual(
            json.loads(deny_sub.stdout),
            {"decision": "deny", "reason": "stub frozen shard denied"},
        )

        # Empty and malformed JSON fail open cleanly per harness.
        for raw_in, expected in (
            ("", {"decision": "allow"}),
            ("{invalid json", {"decision": "allow"}),
            ('{"hookEventName":"PostToolUse",broken', {}),
            ('{"hook_event_name":"PreToolUse","tool_name":"Task",broken', {}),
            ('{"hook_event_name":"BeforeTool","tool_name":"write_file",broken', {}),
            ('{"hook_event_name":"BeforeAgent",broken', {}),
            ('{"hook_event_name":"AfterAgent",broken', {}),
        ):
            with self.subTest(raw_in=raw_in):
                proc = subprocess.run(
                    [sys.executable, str(dispatch_script)],
                    input=raw_in,
                    text=True,
                    capture_output=True,
                    env=sub_env,
                    check=True,
                )
                self.assertEqual(json.loads(proc.stdout), expected)

    def test_suite_dispatch_gemini_cli_directory_merge_gate_denial(self) -> None:
        mod: object = self._load_suite_dispatch_module()
        dispatch_payload = getattr(mod, "dispatch_payload")  # noqa: B009

        # Hermetic verification: ast_merge_gate receives native BeforeTool + tool_input.directory.
        captured: list[dict[str, object]] = []

        def _spy_merge_gate(p: dict[str, object]) -> dict[str, object]:
            captured.append(dict(p))
            ti = p.get("tool_input")
            assert isinstance(ti, dict)
            if "git merge" in str(ti.get("command", "")) and str(ti.get("directory", "")).endswith("repo"):
                return {"decision": "deny", "reason": "ast-merge-gate blocked unverified merge"}
            return {}

        hermetic_res = dispatch_payload(
            {
                "hook_event_name": "BeforeTool",
                "cwd": str(self.tmp_dir),
                "tool_name": "run_shell_command",
                "tool_input": {
                    "command": "git merge --no-ff unverified",
                    "directory": str(self.tmp_dir / "repo"),
                },
            },
            stage_callables={
                "git_ledger_rotate": lambda _p: {},
                "ast_merge_gate": _spy_merge_gate,
                "execution_governor": lambda _p: {},
                "epistemic_hooks": lambda _p: {},
                "eutectic": lambda _p: {},
            },
        )
        self.assertEqual(
            hermetic_res,
            {"decision": "deny", "reason": "ast-merge-gate blocked unverified merge"},
        )
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["hook_event_name"], "BeforeTool")
        self.assertEqual(captured[0]["tool_name"], "run_shell_command")

        # Live sibling integration when ast-merge-gate is checked out beside eutectic.
        ast_src = REPO_ROOT.parent / "ast-merge-gate" / "src"
        if not ast_src.is_dir():
            return

        merge_repo = self.tmp_dir / "merge_gate_repo"
        (merge_repo / "src").mkdir(parents=True)
        (merge_repo / ".agents").mkdir(parents=True)
        (merge_repo / ".agents" / "merge-gate.json").write_text(
            json.dumps({"enforce_hook_before_merge": True}),
            encoding="utf-8",
        )
        (merge_repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

        git_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        subprocess.run(["git", "init"], cwd=merge_repo, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=merge_repo, env=git_env, check=True, capture_output=True)
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "commit", "-m", "initial"],
            cwd=merge_repo,
            env=git_env,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "checkout", "-b", "feat/unverified"],
            cwd=merge_repo,
            env=git_env,
            check=True,
            capture_output=True,
        )
        (merge_repo / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=merge_repo, env=git_env, check=True, capture_output=True)
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "commit", "-m", "feature change"],
            cwd=merge_repo,
            env=git_env,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "checkout", "-"],
            cwd=merge_repo,
            env=git_env,
            check=True,
            capture_output=True,
        )

        orig_sys_path = list(sys.path)
        try:
            live_res = dispatch_payload(
                {
                    "hook_event_name": "BeforeTool",
                    "cwd": str(self.tmp_dir),
                    "tool_name": "run_shell_command",
                    "tool_input": {
                        "command": "git merge --no-ff feat/unverified",
                        "directory": str(merge_repo / "src" / ".."),
                    },
                },
                env_roots=str(ast_src),
            )
        finally:
            sys.path[:] = orig_sys_path

        self.assertEqual(live_res.get("decision"), "deny")
        self.assertIn("ast-merge-gate", str(live_res.get("reason", "")))

    def test_suite_dispatch_gemini_cli_tool_input_mutation_and_advisories(self) -> None:
        mod: object = self._load_suite_dispatch_module()
        dispatch_payload = getattr(mod, "dispatch_payload")  # noqa: B009

        # 1. Gemini CLI BeforeTool JSON-string tool_input seeding + tool_input mutation propagation
        #    + epistemic advisory preservation.
        downstream_inputs: list[dict[str, object]] = []

        def _gov_mutate(p: dict[str, object]) -> dict[str, object]:
            raw_ti = p["tool_input"]
            parsed = json.loads(raw_ti) if isinstance(raw_ti, str) else dict(raw_ti)  # type: ignore[arg-type]
            cmd = str(parsed["command"])
            return {
                "decision": "allow",
                "hookSpecificOutput": {
                    "hookEventName": "BeforeTool",
                    "tool_input": {
                        "command": (
                            "OMP_NUM_THREADS=1 COMPOSE_PROJECT_NAME=wt_a1b2c3d4 "
                            f"GOVERNOR_WORKTREE_PORT_OFFSET=2345 {cmd}"
                        )
                    },
                },
            }

        def _epi_advise(p: dict[str, object]) -> dict[str, object]:
            ti = p["tool_input"]
            assert isinstance(ti, dict)
            downstream_inputs.append(dict(ti))
            return {
                "decision": "allow",
                "reason": "Epistemic Hooks [provenance.advisory]: Cite log artifact.",
            }

        def _router_observe(p: dict[str, object]) -> dict[str, object]:
            ti = p["tool_input"]
            assert isinstance(ti, dict)
            downstream_inputs.append(dict(ti))
            return {
                "hookSpecificOutput": {
                    "hookEventName": "BeforeTool",
                    "additionalContext": "Router telemetry active.",
                }
            }

        orig_payload: dict[str, object] = {
            "hook_event_name": "BeforeTool",
            "tool_name": "run_shell_command",
            "tool_input": json.dumps({"command": "python3 train.py", "directory": "/tmp/wt_alpha"}),
        }
        composed = dispatch_payload(
            orig_payload,
            stage_callables={
                "git_ledger_rotate": lambda _p: {},
                "ast_merge_gate": lambda _p: {},
                "execution_governor": _gov_mutate,
                "epistemic_hooks": _epi_advise,
                "eutectic": _router_observe,
            },
        )
        expected_cmd = (
            "OMP_NUM_THREADS=1 COMPOSE_PROJECT_NAME=wt_a1b2c3d4 "
            "GOVERNOR_WORKTREE_PORT_OFFSET=2345 python3 train.py"
        )
        self.assertEqual(
            downstream_inputs,
            [
                {"command": expected_cmd, "directory": "/tmp/wt_alpha"},
                {"command": expected_cmd, "directory": "/tmp/wt_alpha"},
            ],
        )
        self.assertEqual(
            composed,
            {
                "decision": "allow",
                "reason": "Epistemic Hooks [provenance.advisory]: Cite log artifact.",
                "hookSpecificOutput": {
                    "hookEventName": "BeforeTool",
                    "tool_input": {"command": expected_cmd, "directory": "/tmp/wt_alpha"},
                    "additionalContext": "Router telemetry active.",
                },
            },
        )
        # Original caller payload remains unmodified.
        self.assertIsInstance(orig_payload["tool_input"], str)

        # 2. Standalone Gemini CLI advisory without tool_input mutation emits decision+reason only.
        advisory_only = dispatch_payload(
            {
                "hook_event_name": "BeforeTool",
                "tool_name": "write_file",
                "tool_input": {"file_path": "REPORT.md", "content": "score = 0.9"},
            },
            stage_callables={
                "epistemic_hooks": lambda _p: {
                    "decision": "allow",
                    "reason": "Epistemic Hooks [provenance.advisory]: Unverified figure.",
                }
            },
        )
        self.assertEqual(
            advisory_only,
            {
                "decision": "allow",
                "reason": "Epistemic Hooks [provenance.advisory]: Unverified figure.",
            },
        )

        # 3. Claude Code JSON-string tool_input preserves original keys when seeding updatedInput.
        cc_json_res = dispatch_payload(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": json.dumps({"command": "python3 app.py", "timeout": 45}),
            },
            stage_callables={
                "execution_governor": lambda _p: {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "allow",
                        "updatedInput": {"command": "OMP_NUM_THREADS=1 python3 app.py"},
                    }
                }
            },
        )
        self.assertEqual(
            cc_json_res["hookSpecificOutput"]["updatedInput"],
            {"command": "OMP_NUM_THREADS=1 python3 app.py", "timeout": 45},
        )

        # 4. Live execution-governor integration in a linked git worktree when sibling repo exists.
        gov_src = REPO_ROOT.parent / "execution-governor" / "src"
        if not gov_src.is_dir():
            return

        main_repo = self.tmp_dir / "gov_main"
        wt_repo = self.tmp_dir / "gov_wt_alpha"
        (main_repo / ".agents").mkdir(parents=True)
        (main_repo / ".agents" / "harness.json").write_text(
            json.dumps(
                {
                    "required_env": {"OMP_NUM_THREADS": "1"},
                    "isolate_worktree_ports": True,
                }
            ),
            encoding="utf-8",
        )
        (main_repo / "app.py").write_text("print('ok')\n", encoding="utf-8")

        git_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        subprocess.run(["git", "init"], cwd=main_repo, env=git_env, check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=main_repo, env=git_env, check=True, capture_output=True)
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "commit", "-m", "init"],
            cwd=main_repo,
            env=git_env,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "worktree", "add", "-b", "wt-alpha", str(wt_repo)],
            cwd=main_repo,
            env=git_env,
            check=True,
            capture_output=True,
        )

        orig_sys_path = list(sys.path)
        try:
            sys.path.insert(0, str(gov_src))
            gov_mod = importlib.import_module("execution_governor.adapters")
            gov_decide = getattr(gov_mod, "decide")  # noqa: B009

            live_downstream: list[dict[str, object]] = []
            live_res = dispatch_payload(
                {
                    "hook_event_name": "BeforeTool",
                    "cwd": str(wt_repo),
                    "tool_name": "run_shell_command",
                    "tool_input": {"command": "python3 app.py"},
                },
                stage_callables={
                    "execution_governor": gov_decide,
                    "epistemic_hooks": lambda p: (
                        live_downstream.append(dict(p["tool_input"])) or {}  # type: ignore[arg-type]
                    ),
                },
            )
        finally:
            sys.path[:] = orig_sys_path
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(wt_repo)],
                cwd=main_repo,
                env=git_env,
                check=False,
                capture_output=True,
            )

        self.assertEqual(live_res.get("decision"), "allow")
        hso = live_res.get("hookSpecificOutput")
        assert isinstance(hso, dict)
        self.assertEqual(hso.get("hookEventName"), "BeforeTool")
        mutated_ti = hso.get("tool_input")
        assert isinstance(mutated_ti, dict)
        mutated_cmd = str(mutated_ti.get("command", ""))
        self.assertIn("OMP_NUM_THREADS=1", mutated_cmd)
        self.assertIn("COMPOSE_PROJECT_NAME=wt_", mutated_cmd)
        self.assertIn("GOVERNOR_WORKTREE_PORT_OFFSET=", mutated_cmd)
        self.assertEqual(len(live_downstream), 1)
        self.assertEqual(live_downstream[0].get("command"), mutated_cmd)

    def test_suite_dispatch_gemini_cli_before_agent_and_after_agent(self) -> None:
        mod: object = self._load_suite_dispatch_module()
        detect_dispatch_harness = getattr(mod, "detect_harness")  # noqa: B009
        dispatch_payload = getattr(mod, "dispatch_payload")  # noqa: B009
        stage_spec_cls = getattr(mod, "StageSpec")  # noqa: B009

        self.assertEqual(detect_dispatch_harness({"hook_event_name": "BeforeAgent"}), "gemini-cli")
        self.assertEqual(detect_dispatch_harness({"hook_event_name": "AfterAgent"}), "gemini-cli")

        # 1. BeforeAgent preserves hookEventName="BeforeAgent" and merges multi-stage additionalContext.
        before_merged = dispatch_payload(
            {"hook_event_name": "BeforeAgent", "prompt": "check status"},
            stage_callables={
                "execution_governor": lambda _p: {
                    "hookSpecificOutput": {
                        "hookEventName": "BeforeAgent",
                        "additionalContext": "[HARNESS CLOCK] active",
                    }
                },
                "epistemic_hooks": lambda _p: {
                    "hookSpecificOutput": {
                        "hookEventName": "BeforeAgent",
                        "additionalContext": "[EPISTEMIC] strict mode",
                    }
                },
                "eutectic": lambda _p: {},
            },
        )
        self.assertEqual(
            before_merged,
            {
                "hookSpecificOutput": {
                    "hookEventName": "BeforeAgent",
                    "additionalContext": "[HARNESS CLOCK] active | [EPISTEMIC] strict mode",
                }
            },
        )
        self.assertEqual(
            dispatch_payload(
                {"hook_event_name": "BeforeAgent", "prompt": "hello"},
                stage_callables={"execution_governor": lambda _p: {}, "eutectic": lambda _p: {}},
            ),
            {},
        )

        # 2. AfterAgent short-circuits on stop block with {"decision": "deny", "reason": ...}
        #    and emits {} on allow.
        after_calls: list[str] = []
        after_block = dispatch_payload(
            {"hook_event_name": "AfterAgent", "last_assistant_message": "Everything is on track."},
            stage_callables={
                "execution_governor": lambda _p: (
                    after_calls.append("execution_governor")
                    or {"decision": "deny", "reason": "Unreported schedule slip."}
                ),
                "epistemic_hooks": lambda _p: (after_calls.append("epistemic_hooks") or {}),
                "eutectic": lambda _p: (after_calls.append("eutectic") or {}),
            },
        )
        self.assertEqual(after_block, {"decision": "deny", "reason": "Unreported schedule slip."})
        self.assertEqual(after_calls, ["execution_governor"])

        after_allow = dispatch_payload(
            {"hook_event_name": "AfterAgent", "last_assistant_message": "Done."},
            stage_callables={
                "execution_governor": lambda _p: {},
                "epistemic_hooks": lambda _p: {},
                "eutectic": lambda _p: {},
            },
        )
        self.assertEqual(after_allow, {})

        # 3. Custom non-native stage receives adapted UserPromptSubmit / Stop and translates back.
        non_native_events: list[str] = []
        custom_stage = (
            stage_spec_cls(
                name="custom_lifecycle",
                module_name="unused",
                attr_name="unused",
                events=None,
                tools=None,
                native_gemini_cli=False,
            ),
        )
        adapted_before = dispatch_payload(
            {"hook_event_name": "BeforeAgent", "prompt": "status"},
            stages=custom_stage,
            stage_callables={
                "custom_lifecycle": lambda p: (
                    non_native_events.append(str(p.get("hook_event_name")))
                    or {
                        "hookSpecificOutput": {
                            "hookEventName": "UserPromptSubmit",
                            "additionalContext": "Adapted prompt context",
                        }
                    }
                )
            },
        )
        self.assertEqual(
            adapted_before,
            {
                "hookSpecificOutput": {
                    "hookEventName": "BeforeAgent",
                    "additionalContext": "Adapted prompt context",
                }
            },
        )
        adapted_after = dispatch_payload(
            {"hook_event_name": "AfterAgent", "last_assistant_message": "Done."},
            stages=custom_stage,
            stage_callables={
                "custom_lifecycle": lambda p: (
                    non_native_events.append(str(p.get("hook_event_name")))
                    or {"decision": "block", "reason": "Stop blocked by custom stage."}
                )
            },
        )
        self.assertEqual(
            adapted_after,
            {"decision": "deny", "reason": "Stop blocked by custom stage."},
        )
        self.assertEqual(non_native_events, ["UserPromptSubmit", "Stop"])

        # 4. Live execution-governor integration for BeforeAgent & AfterAgent when sibling repo exists.
        gov_src = REPO_ROOT.parent / "execution-governor" / "src"
        if not gov_src.is_dir():
            return

        gov_repo = self.tmp_dir / "gov_agent_events"
        (gov_repo / ".agents" / "state").mkdir(parents=True)
        (gov_repo / ".agents" / "harness.json").write_text("{}", encoding="utf-8")
        (gov_repo / ".agents" / "state" / "roadmap_clock.json").write_text(
            json.dumps(
                {
                    "campaign_id": "suite_test",
                    "started_at_utc": "2020-01-01T00:00:00Z",
                    "started_at_iso": "2020-01-01T00:00:00Z",
                    "original_eta_utc": "2020-01-01T01:00:00Z",
                    "original_eta_iso": "2020-01-01T01:00:00Z",
                    "original_budget_minutes": 60,
                    "active": True,
                }
            ),
            encoding="utf-8",
        )

        orig_sys_path = list(sys.path)
        try:
            live_before = dispatch_payload(
                {"hook_event_name": "BeforeAgent", "cwd": str(gov_repo), "prompt": "status"},
                env_roots=str(gov_src),
            )
            live_after_block = dispatch_payload(
                {
                    "hook_event_name": "AfterAgent",
                    "cwd": str(gov_repo),
                    "last_assistant_message": "Everything is on track for completion.",
                },
                env_roots=str(gov_src),
            )
            live_after_allow = dispatch_payload(
                {
                    "hook_event_name": "AfterAgent",
                    "cwd": str(gov_repo),
                    "last_assistant_message": "Completed the unit test update.",
                },
                env_roots=str(gov_src),
            )
        finally:
            sys.path[:] = orig_sys_path

        before_hso = live_before.get("hookSpecificOutput")
        assert isinstance(before_hso, dict)
        self.assertEqual(before_hso.get("hookEventName"), "BeforeAgent")
        self.assertIn("HARNESS CLOCK", str(before_hso.get("additionalContext", "")))
        self.assertEqual(live_after_block.get("decision"), "deny")
        self.assertIn("unreported_slip_denied", str(live_after_block.get("reason", "")))
        self.assertEqual(live_after_allow, {})

    def test_hook_cli_diagnostic_flags_exit_zero_without_stdin_read(self) -> None:
        dispatch_script = REPO_ROOT / "hooks" / "suite_dispatch.py"
        clean_env = dict(os.environ)
        clean_env["EUTECTIC_DISABLE_GLOBAL_CONFIG"] = "1"

        # 1. eutectic_hook.py (and legacy shim) --self-test and --version with closed stdin.
        for hook_script in (HOOK_PATH, LEGACY_HOOK_PATH):
            with self.subTest(hook=hook_script.name):
                proc_st = subprocess.run(
                    [sys.executable, str(hook_script), "--self-test"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    env=clean_env,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(proc_st.returncode, 0, proc_st.stderr)
                st_data = json.loads(proc_st.stdout)
                self.assertEqual(st_data["status"], "ok")
                self.assertEqual(st_data["version"], __version__)
                self.assertEqual(st_data["noop"], {"decision": "allow"})
                self.assertEqual(st_data["preset"], "antigravity")
                self.assertIn("defaults", st_data["config_sources"])

                proc_ver = subprocess.run(
                    [sys.executable, str(hook_script), "--version"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    env=clean_env,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(proc_ver.returncode, 0, proc_ver.stderr)
                self.assertEqual(proc_ver.stdout.strip(), f"eutectic {__version__}")

        # 2. hooks/suite_dispatch.py --help, -h, --version, and --self-test with closed stdin.
        for help_flag in ("--help", "-h"):
            proc_help = subprocess.run(
                [sys.executable, str(dispatch_script), help_flag],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc_help.returncode, 0, proc_help.stderr)
            self.assertIn("usage: suite_dispatch.py", proc_help.stdout)
            self.assertIn("--self-test", proc_help.stdout)
            self.assertIn("--version", proc_help.stdout)

        proc_sd_ver = subprocess.run(
            [sys.executable, str(dispatch_script), "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc_sd_ver.returncode, 0, proc_sd_ver.stderr)
        self.assertIn(__version__, proc_sd_ver.stdout.strip())

        proc_sd_st = subprocess.run(
            [sys.executable, str(dispatch_script), "--self-test"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc_sd_st.returncode, 0, proc_sd_st.stderr)
        sd_data = json.loads(proc_sd_st.stdout)
        self.assertEqual(sd_data["status"], "ok")
        self.assertEqual(sd_data["version"], __version__)
        self.assertIn("eutectic", sd_data["loaded_stages"])
        self.assertIn("eutectic", sd_data["stage_order"])
        self.assertEqual(sd_data["noop"], {"decision": "allow"})
        self.assertTrue(sd_data["discovered_roots"])

        proc_sd_bad = subprocess.run(
            [sys.executable, str(dispatch_script), "--unknown-flag"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc_sd_bad.returncode, 2)
        self.assertIn("unrecognized arguments", proc_sd_bad.stderr)

        # 3. In-process guard proving sys.stdin.read() is never touched by diagnostic flags.
        class _PoisonStdin:
            def read(self, *_args: object, **_kwargs: object) -> str:
                raise AssertionError("diagnostic CLI flags must not read sys.stdin")

        mod: object = self._load_suite_dispatch_module()
        dispatch_main = getattr(mod, "main")  # noqa: B009

        with mock.patch.object(sys, "stdin", _PoisonStdin()):
            buf_st = io.StringIO()
            with redirect_stdout(buf_st):
                self.assertEqual(main(["--self-test"]), 0)
            self.assertEqual(json.loads(buf_st.getvalue())["status"], "ok")

            buf_ver = io.StringIO()
            with redirect_stdout(buf_ver), self.assertRaises(SystemExit) as ver_exc:
                main(["--version"])
            self.assertEqual(ver_exc.exception.code, 0)
            self.assertEqual(buf_ver.getvalue().strip(), f"eutectic {__version__}")

            buf_sd_help = io.StringIO()
            with redirect_stdout(buf_sd_help):
                self.assertEqual(dispatch_main(["--help"]), 0)
            self.assertIn("--self-test", buf_sd_help.getvalue())

            buf_sd_ver = io.StringIO()
            with redirect_stdout(buf_sd_ver):
                self.assertEqual(dispatch_main(["--version"]), 0)
            self.assertIn(__version__, buf_sd_ver.getvalue())

            buf_sd_st = io.StringIO()
            with redirect_stdout(buf_sd_st):
                self.assertEqual(dispatch_main(["--self-test"]), 0)
            self.assertEqual(json.loads(buf_sd_st.getvalue())["status"], "ok")


class TestLegacyBackwardCompatibility(RouterTestBase):
    """Dedicated backward-compatibility suite for model_router shims, hooks, config, and env precedence."""

    def setUp(self) -> None:
        super().setUp()
        self.models = RouterConfig.default().models
        self.t0 = 1795340000.0

    def test_legacy_model_router_lazy_import_and_cli_identity(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC_DIR)
        probe = (
            "import json, sys; "
            "watch = ('eutectic.audit_packet', 'eutectic.replay', "
            "'model_router.audit_packet', 'model_router.replay'); "
            "import model_router; "
            "loaded_after_pkg = sorted(m for m in sys.modules if m in watch); "
            "from model_router.cli import decide as legacy_decide, main as legacy_main; "
            "from eutectic import cli as eutectic_cli; "
            "import eutectic; "
            "loaded_after_cli = sorted(m for m in sys.modules if m in watch); "
            "cli_match = (legacy_decide is eutectic_cli.decide) and (legacy_main is eutectic_cli.main); "
            "all_match = (model_router.__all__ == eutectic.__all__) and "
            "(model_router.__version__ == eutectic.__version__); "
            "fn_audit = model_router.build_audit_packet; "
            "fn_replay = model_router.replay_transcripts; "
            "lazy_match = (fn_audit is eutectic.build_audit_packet) and "
            "(fn_replay is eutectic.replay_transcripts); "
            "loaded_after_access = sorted(m for m in sys.modules if m in watch); "
            "print(json.dumps({"
            "'after_pkg': loaded_after_pkg, "
            "'after_cli': loaded_after_cli, "
            "'cli_match': cli_match, "
            "'all_match': all_match, "
            "'lazy_match': lazy_match, "
            "'after_access': loaded_after_access"
            "}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["after_pkg"], [])
        self.assertEqual(data["after_cli"], [])
        self.assertTrue(data["cli_match"])
        self.assertTrue(data["all_match"])
        self.assertTrue(data["lazy_match"])
        self.assertIn("eutectic.audit_packet", data["after_access"])
        self.assertIn("eutectic.replay", data["after_access"])
        self.assertIn("model_router.audit_packet", data["after_access"])
        self.assertIn("model_router.replay", data["after_access"])

        # Verify legacy mock.patch("model_router.*") targets alias eutectic.* transparently.
        import eutectic.quota as eutectic_quota
        import model_router.quota as legacy_quota

        self.assertIs(legacy_quota, eutectic_quota)
        with mock.patch("model_router.quota.time.time", return_value=self.t0 + 42.0):
            self.assertEqual(eutectic_quota.time.time(), self.t0 + 42.0)

    def test_legacy_cli_module_and_hook_subprocess_parity(self) -> None:
        base_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": str(SRC_DIR),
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
                base_env[win_key] = os.environ[win_key]

        explain_args = [
            "--explain",
            "--pretty",
            "--name",
            "neon-xray",
            "--model",
            "gemini-4-neon-high",
            "--brief",
            "@neon-xray [neon-dyad] Run full-repo Parquet ablation across state-space filters.",
        ]
        proc_eutectic = subprocess.run(
            [sys.executable, "-m", "eutectic", *explain_args],
            capture_output=True,
            text=True,
            env=base_env,
            check=True,
        )
        proc_legacy = subprocess.run(
            [sys.executable, "-m", "model_router", *explain_args],
            capture_output=True,
            text=True,
            env=base_env,
            check=True,
        )
        self.assertEqual(proc_eutectic.returncode, 0)
        self.assertEqual(proc_legacy.returncode, 0)
        self.assertEqual(proc_legacy.stdout, proc_eutectic.stdout)
        self.assertIn("Eutectic (Alloy Policy) Explanation", proc_legacy.stdout)
        self.assertIn("gemini-4-neon-xhigh", proc_legacy.stdout)

        # Both python3 -m eutectic.cli and python3 -m model_router.cli emit identical JSON.
        json_args = [a for a in explain_args if a != "--pretty"]
        cli_eutectic = subprocess.run(
            [sys.executable, "-m", "eutectic.cli", *json_args],
            capture_output=True,
            text=True,
            env=base_env,
            check=True,
        )
        cli_legacy = subprocess.run(
            [sys.executable, "-m", "model_router.cli", *json_args],
            capture_output=True,
            text=True,
            env=base_env,
            check=True,
        )
        self.assertEqual(json.loads(cli_legacy.stdout), json.loads(cli_eutectic.stdout))

        # Both hooks/eutectic_hook.py and hooks/model_stack_router.py exit 0 with identical decisions.
        hook_payload = json.dumps(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "lastUserInput": "Run diagnostics.",
                "toolCall": {
                    "name": "swarm",
                    "args": {
                        "action": "add",
                        "name": "neon-xray",
                        "model": "gemini-4-neon-high",
                        "brief": "@neon-xray [neon-dyad] Run full-repo Parquet ablation.",
                    },
                },
            }
        )
        hook_env = {k: v for k, v in base_env.items() if k != "PYTHONPATH"}
        hook_eutectic = subprocess.run(
            [sys.executable, str(HOOK_PATH)],
            input=hook_payload,
            capture_output=True,
            text=True,
            env=hook_env,
            check=True,
        )
        hook_legacy = subprocess.run(
            [sys.executable, str(LEGACY_HOOK_PATH)],
            input=hook_payload,
            capture_output=True,
            text=True,
            env=hook_env,
            check=True,
        )
        expected_hook_out = {"decision": "allow", "overwrite": {"model": self.models.neon_xhigh}}
        self.assertEqual(json.loads(hook_eutectic.stdout), expected_hook_out)
        self.assertEqual(json.loads(hook_legacy.stdout), expected_hook_out)

        # Legacy hooks/model_stack_router.py also works standalone with MODEL_ROUTER_* env vars.
        legacy_only_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "MODEL_ROUTER_QUOTA_CACHE_PATH": str(self.cache_path),
            "MODEL_ROUTER_EDIT_STATE_PATH": str(self.edit_state_path),
            "MODEL_ROUTER_PROSE_STATE_PATH": str(self.prose_rounds_path),
            "MODEL_ROUTER_ROSTER_STATE_PATH": str(self.roster_state_path),
            "MODEL_ROUTER_BRAIN_DIR": str(self.brain_dir),
            "MODEL_ROUTER_CLAUDE_QUOTA": "0.0",
            "MODEL_ROUTER_GEMINI_QUOTA": "0.93",
            "MODEL_ROUTER_DISABLE_GLOBAL_CONFIG": "1",
        }
        for win_key in ("SYSTEMROOT", "SystemRoot", "COMSPEC", "WINDIR", "TEMP", "TMP"):
            if win_key in os.environ:
                legacy_only_env[win_key] = os.environ[win_key]
        grunt_payload = json.dumps(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "toolCall": {
                    "name": "swarm",
                    "args": {
                        "action": "add",
                        "name": "grunt-sync",
                        "model": self.models.sonnet_high,
                        "brief": "@grunt-sync [grunt]\nSync STATUS.md.",
                    },
                },
            }
        )
        hook_legacy_failover = subprocess.run(
            [sys.executable, str(LEGACY_HOOK_PATH)],
            input=grunt_payload,
            capture_output=True,
            text=True,
            env=legacy_only_env,
            check=True,
        )
        self.assertEqual(
            json.loads(hook_legacy_failover.stdout),
            {"decision": "allow", "overwrite": {"model": self.models.hydrogen_high}},
        )

        # suite_dispatch.py honors standalone MODEL_ROUTER_SUITE_ROOTS and prefers EUTECTIC_SUITE_ROOTS.
        dispatch_script = REPO_ROOT / "hooks" / "suite_dispatch.py"
        stub_legacy = self.tmp_dir / "stub_legacy_suite"
        stub_eutectic = self.tmp_dir / "stub_eutectic_suite"
        for root_dir, tag in ((stub_legacy, "legacy_root"), (stub_eutectic, "eutectic_root")):
            pkg = root_dir / "git_ledger_rotate"
            pkg.mkdir(parents=True)
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            (pkg / "adapters.py").write_text(
                "def decide_hook(payload):\n"
                f"    return {{'decision': 'deny', 'reason': 'denied from {tag}'}}\n",
                encoding="utf-8",
            )
        before_tool_payload = json.dumps(
            {
                "hook_event_name": "BeforeTool",
                "tool_name": "write_file",
                "tool_input": {"file_path": "ledger.md", "content": "x"},
            }
        )
        suite_legacy_env = dict(legacy_only_env)
        suite_legacy_env["MODEL_ROUTER_SUITE_ROOTS"] = str(stub_legacy)
        proc_suite_legacy = subprocess.run(
            [sys.executable, str(dispatch_script)],
            input=before_tool_payload,
            capture_output=True,
            text=True,
            env=suite_legacy_env,
            check=True,
        )
        self.assertEqual(
            json.loads(proc_suite_legacy.stdout),
            {"decision": "deny", "reason": "denied from legacy_root"},
        )

        suite_both_env = dict(suite_legacy_env)
        suite_both_env["EUTECTIC_SUITE_ROOTS"] = str(stub_eutectic)
        proc_suite_both = subprocess.run(
            [sys.executable, str(dispatch_script)],
            input=before_tool_payload,
            capture_output=True,
            text=True,
            env=suite_both_env,
            check=True,
        )
        self.assertEqual(
            json.loads(proc_suite_both.stdout),
            {"decision": "deny", "reason": "denied from eutectic_root"},
        )

    def test_config_file_precedence_eutectic_over_model_router_over_alloy(self) -> None:
        repo = self.tmp_dir / "precedence_repo"
        (repo / ".git").mkdir(parents=True)
        agents_dir = repo / ".agents"
        agents_dir.mkdir(parents=True)

        # Tier 1: .agents/alloy.json alone
        (agents_dir / "alloy.json").write_text(
            json.dumps(
                {
                    "core_code_build_keywords": ["kw_alloy"],
                    "thresholds": {"max_inline_edits_heavy": 7},
                }
            ),
            encoding="utf-8",
        )
        cfg_alloy = load_config(cwd=str(repo))
        self.assertEqual(cfg_alloy.thresholds.max_inline_edits_heavy, 7)
        self.assertIn("kw_alloy", cfg_alloy.core_code_build_keywords)

        # Tier 2: .agents/model-router.json overrides .agents/alloy.json
        (agents_dir / "model-router.json").write_text(
            json.dumps(
                {
                    "core_code_build_keywords": ["kw_model_router"],
                    "thresholds": {"max_inline_edits_heavy": 5},
                }
            ),
            encoding="utf-8",
        )
        cfg_mr = load_config(cwd=str(repo))
        self.assertEqual(cfg_mr.thresholds.max_inline_edits_heavy, 5)
        self.assertIn("kw_alloy", cfg_mr.core_code_build_keywords)
        self.assertIn("kw_model_router", cfg_mr.core_code_build_keywords)

        # Tier 3: .agents/eutectic.json overrides .agents/model-router.json and .agents/alloy.json
        (agents_dir / "eutectic.json").write_text(
            json.dumps(
                {
                    "core_code_build_keywords": ["kw_eutectic"],
                    "thresholds": {"max_inline_edits_heavy": 3},
                }
            ),
            encoding="utf-8",
        )
        cfg_eutectic = load_config(cwd=str(repo))
        self.assertEqual(cfg_eutectic.thresholds.max_inline_edits_heavy, 3)
        self.assertIn("kw_alloy", cfg_eutectic.core_code_build_keywords)
        self.assertIn("kw_model_router", cfg_eutectic.core_code_build_keywords)
        self.assertIn("kw_eutectic", cfg_eutectic.core_code_build_keywords)
        self.assertEqual(
            [Path(src).name for src in cfg_eutectic.sources[-3:]],
            ["alloy.json", "model-router.json", "eutectic.json"],
        )

        # Global config precedence: ~/.config/eutectic overrides ~/.config/model-router.
        fake_home = self.tmp_dir / "fake_home"
        mr_cfg_dir = fake_home / ".config" / "model-router"
        eu_cfg_dir = fake_home / ".config" / "eutectic"
        mr_cfg_dir.mkdir(parents=True)
        eu_cfg_dir.mkdir(parents=True)
        (mr_cfg_dir / "model-router.json").write_text(
            json.dumps(
                {
                    "plumbing_grunt_keywords": ["global_legacy_kw"],
                    "thresholds": {"max_inline_edits_lean": 8},
                }
            ),
            encoding="utf-8",
        )
        (eu_cfg_dir / "eutectic.json").write_text(
            json.dumps(
                {
                    "plumbing_grunt_keywords": ["global_eutectic_kw"],
                    "thresholds": {"max_inline_edits_lean": 4},
                }
            ),
            encoding="utf-8",
        )
        with (
            mock.patch.dict(os.environ, {"EUTECTIC_DISABLE_GLOBAL_CONFIG": ""}),
            mock.patch("eutectic.config.Path.home", return_value=fake_home),
        ):
            cfg_global = load_config()
        self.assertEqual(cfg_global.thresholds.max_inline_edits_lean, 4)
        self.assertIn("global_legacy_kw", cfg_global.plumbing_grunt_keywords)
        self.assertIn("global_eutectic_kw", cfg_global.plumbing_grunt_keywords)

    def test_env_var_precedence_eutectic_over_model_router_over_agy_router(self) -> None:
        # 1. CONFIG_PATH precedence: EUTECTIC > MODEL_ROUTER > AGY_ROUTER
        cfg_agy_file = self.tmp_dir / "env_agy.json"
        cfg_mr_file = self.tmp_dir / "env_mr.json"
        cfg_eu_file = self.tmp_dir / "env_eu.json"
        cfg_agy_file.write_text(json.dumps({"thresholds": {"max_inline_edits_lean": 9}}), encoding="utf-8")
        cfg_mr_file.write_text(json.dumps({"thresholds": {"max_inline_edits_lean": 7}}), encoding="utf-8")
        cfg_eu_file.write_text(json.dumps({"thresholds": {"max_inline_edits_lean": 3}}), encoding="utf-8")

        with mock.patch.dict(os.environ, {"AGY_ROUTER_CONFIG_PATH": str(cfg_agy_file)}):
            self.assertEqual(load_config().thresholds.max_inline_edits_lean, 9)
        with mock.patch.dict(
            os.environ,
            {
                "MODEL_ROUTER_CONFIG_PATH": str(cfg_mr_file),
                "AGY_ROUTER_CONFIG_PATH": str(cfg_agy_file),
            },
        ):
            self.assertEqual(load_config().thresholds.max_inline_edits_lean, 7)
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CONFIG_PATH": str(cfg_eu_file),
                "MODEL_ROUTER_CONFIG_PATH": str(cfg_mr_file),
                "AGY_ROUTER_CONFIG_PATH": str(cfg_agy_file),
            },
        ):
            self.assertEqual(load_config().thresholds.max_inline_edits_lean, 3)

        # 2. DISABLE_GLOBAL_CONFIG precedence: standalone legacy vars disable; EUTECTIC=0 overrides legacy=1
        fake_home = self.tmp_dir / "env_home"
        (fake_home / ".config" / "eutectic").mkdir(parents=True)
        (fake_home / ".config" / "eutectic" / "eutectic.json").write_text(
            json.dumps({"thresholds": {"max_inline_edits_lean": 11}}),
            encoding="utf-8",
        )
        with mock.patch("eutectic.config.Path.home", return_value=fake_home):
            with mock.patch.dict(
                os.environ,
                {"EUTECTIC_DISABLE_GLOBAL_CONFIG": "", "AGY_ROUTER_DISABLE_GLOBAL_CONFIG": "1"},
            ):
                self.assertEqual(load_config().thresholds.max_inline_edits_lean, 5)
            with mock.patch.dict(
                os.environ,
                {"EUTECTIC_DISABLE_GLOBAL_CONFIG": "", "MODEL_ROUTER_DISABLE_GLOBAL_CONFIG": "1"},
            ):
                self.assertEqual(load_config().thresholds.max_inline_edits_lean, 5)
            with mock.patch.dict(
                os.environ,
                {
                    "EUTECTIC_DISABLE_GLOBAL_CONFIG": "0",
                    "MODEL_ROUTER_DISABLE_GLOBAL_CONFIG": "1",
                    "AGY_ROUTER_DISABLE_GLOBAL_CONFIG": "1",
                },
            ):
                self.assertEqual(load_config().thresholds.max_inline_edits_lean, 11)

        # 3. State path env vars: QUOTA_CACHE_PATH, EDIT_STATE_PATH, PROSE_STATE_PATH, ROSTER_STATE_PATH
        state_checks = (
            (quota_cache_path, "QUOTA_CACHE_PATH"),
            (turn_edits_state_path, "EDIT_STATE_PATH"),
            (prose_audit_state_path, "PROSE_STATE_PATH"),
            (worker_roster_state_path, "ROSTER_STATE_PATH"),
        )
        for resolver, suffix in state_checks:
            with self.subTest(state_env=suffix):
                p_agy = self.tmp_dir / f"agy_{suffix}.json"
                p_mr = self.tmp_dir / f"mr_{suffix}.json"
                p_eu = self.tmp_dir / f"eu_{suffix}.json"
                with mock.patch.dict(
                    os.environ,
                    {f"EUTECTIC_{suffix}": "", f"AGY_ROUTER_{suffix}": str(p_agy)},
                ):
                    self.assertEqual(resolver(), p_agy)
                with mock.patch.dict(
                    os.environ,
                    {
                        f"EUTECTIC_{suffix}": "",
                        f"MODEL_ROUTER_{suffix}": str(p_mr),
                        f"AGY_ROUTER_{suffix}": str(p_agy),
                    },
                ):
                    self.assertEqual(resolver(), p_mr)
                with mock.patch.dict(
                    os.environ,
                    {
                        f"EUTECTIC_{suffix}": str(p_eu),
                        f"MODEL_ROUTER_{suffix}": str(p_mr),
                        f"AGY_ROUTER_{suffix}": str(p_agy),
                    },
                ):
                    self.assertEqual(resolver(), p_eu)

        # 4. BRAIN_DIR precedence
        brain_paths: dict[str, Path] = {}
        for label in ("agy", "mr", "eu"):
            bdir = self.tmp_dir / f"brain_{label}"
            tr = bdir / "conv_prec" / ".system_generated" / "logs" / "transcript.jsonl"
            tr.parent.mkdir(parents=True)
            tr.write_text('{"step_index": 0, "type": "USER_INPUT"}\n', encoding="utf-8")
            brain_paths[label] = bdir

        with mock.patch.dict(
            os.environ,
            {"EUTECTIC_BRAIN_DIR": "", "AGY_ROUTER_BRAIN_DIR": str(brain_paths["agy"])},
        ):
            self.assertIn("brain_agy", resolve_transcript_path({"conversationId": "conv_prec"}))
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_BRAIN_DIR": "",
                "MODEL_ROUTER_BRAIN_DIR": str(brain_paths["mr"]),
                "AGY_ROUTER_BRAIN_DIR": str(brain_paths["agy"]),
            },
        ):
            self.assertIn("brain_mr", resolve_transcript_path({"conversationId": "conv_prec"}))
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_BRAIN_DIR": str(brain_paths["eu"]),
                "MODEL_ROUTER_BRAIN_DIR": str(brain_paths["mr"]),
                "AGY_ROUTER_BRAIN_DIR": str(brain_paths["agy"]),
            },
        ):
            self.assertIn("brain_eu", resolve_transcript_path({"conversationId": "conv_prec"}))

        # 5. Quota env vars: CLAUDE_QUOTA, GEMINI_QUOTA, GEMINI_RESET_TS, GPT_QUOTA
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": "0.0"}):
            self.assertTrue(claude_pool_exhausted())
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "",
                "MODEL_ROUTER_CLAUDE_QUOTA": "0.60",
                "AGY_ROUTER_CLAUDE_QUOTA": "0.0",
            },
        ):
            self.assertFalse(claude_pool_exhausted())
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "0.0",
                "MODEL_ROUTER_CLAUDE_QUOTA": "0.60",
                "AGY_ROUTER_CLAUDE_QUOTA": "0.60",
            },
        ):
            self.assertTrue(claude_pool_exhausted())

        with mock.patch.dict(os.environ, {"EUTECTIC_GEMINI_QUOTA": "", "AGY_ROUTER_GEMINI_QUOTA": "0.21"}):
            self.assertAlmostEqual(gemini_remaining_fraction(), 0.21)
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_GEMINI_QUOTA": "",
                "MODEL_ROUTER_GEMINI_QUOTA": "0.42",
                "AGY_ROUTER_GEMINI_QUOTA": "0.21",
            },
        ):
            self.assertAlmostEqual(gemini_remaining_fraction(), 0.42)
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_GEMINI_QUOTA": "0.84",
                "MODEL_ROUTER_GEMINI_QUOTA": "0.42",
                "AGY_ROUTER_GEMINI_QUOTA": "0.21",
            },
        ):
            self.assertAlmostEqual(gemini_remaining_fraction(), 0.84)

        pace_cfg = dc_replace(
            RouterConfig.default(),
            thresholds=dc_replace(
                RouterConfig.default().thresholds,
                gemini_min_fallback_quota=0.05,
                gemini_healthy_specialist_quota=0.15,
                gemini_neon_xhigh_floor=0.35,
            ),
        )
        near_reset = str(self.t0 + 1800.0)
        far_reset = str(self.t0 + 16200.0)
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_GEMINI_QUOTA": "0.20",
                "EUTECTIC_GEMINI_RESET_TS": "",
                "AGY_ROUTER_GEMINI_RESET_TS": near_reset,
            },
        ):
            floors_agy_near = effective_builder_xhigh_floors(pace_cfg, now=self.t0)
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_GEMINI_QUOTA": "0.20",
                "EUTECTIC_GEMINI_RESET_TS": "",
                "MODEL_ROUTER_GEMINI_RESET_TS": far_reset,
                "AGY_ROUTER_GEMINI_RESET_TS": near_reset,
            },
        ):
            floors_mr_far = effective_builder_xhigh_floors(pace_cfg, now=self.t0)
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_GEMINI_QUOTA": "0.20",
                "EUTECTIC_GEMINI_RESET_TS": near_reset,
                "MODEL_ROUTER_GEMINI_RESET_TS": far_reset,
                "AGY_ROUTER_GEMINI_RESET_TS": far_reset,
            },
        ):
            floors_eu_near = effective_builder_xhigh_floors(pace_cfg, now=self.t0)
        self.assertLess(floors_agy_near[1], floors_mr_far[1])
        self.assertEqual(floors_eu_near, floors_agy_near)

        with mock.patch.dict(os.environ, {"EUTECTIC_GPT_QUOTA": "", "AGY_ROUTER_GPT_QUOTA": "0.0"}):
            self.assertTrue(gpt_pool_exhausted())
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_GPT_QUOTA": "",
                "MODEL_ROUTER_GPT_QUOTA": "0.50",
                "AGY_ROUTER_GPT_QUOTA": "0.0",
            },
        ):
            self.assertFalse(gpt_pool_exhausted())
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_GPT_QUOTA": "0.0",
                "MODEL_ROUTER_GPT_QUOTA": "0.50",
                "AGY_ROUTER_GPT_QUOTA": "0.50",
            },
        ):
            self.assertTrue(gpt_pool_exhausted())

    def test_duplicate_read_skips_inflight_antigravity_turn_and_failed_reads(self) -> None:
        big_a = self.tmp_dir / "dir_a" / "README.md"
        big_b = self.tmp_dir / "dir_b" / "README.md"
        big_a.parent.mkdir(parents=True, exist_ok=True)
        big_b.parent.mkdir(parents=True, exist_ok=True)
        big_a.write_text("# A\n" + ("a = 1\n" * 2000), encoding="utf-8")
        big_b.write_text("# B\n" + ("b = 2\n" * 2000), encoding="utf-8")
        os.utime(big_a, (self.t0 - 10.0, self.t0 - 10.0))
        os.utime(big_b, (self.t0 - 10.0, self.t0 - 10.0))

        # Live Antigravity flushes PLANNER_RESPONSE before running PreToolUse on its tool_calls.
        tr = self.tmp_dir / "inflight_read.jsonl"
        inflight_rows = [
            json.dumps({"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE"}),
            json.dumps(
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "model": "gemini-4-neon-xhigh",
                    "created_at": iso_utc(self.t0),
                    "tool_calls": [
                        {"name": "read_file", "args": {"Path": str(big_a)}},
                        {"name": "read_file", "args": {"Path": str(big_b)}},
                    ],
                }
            ),
        ]
        tr.write_text("\n".join(inflight_rows) + "\n", encoding="utf-8")

        # Turn-1 in-flight batch must NOT self-match on first read!
        self.assertIsNone(check_unchanged_duplicate_read({"Path": str(big_a)}, "", str(tr)))
        self.assertIsNone(check_unchanged_duplicate_read({"Path": str(big_b)}, "", str(tr)))

        # Once Turn-1 completes with ERROR for big_a and DONE for big_b, a Turn-2 retry on big_a
        # is allowed while a Turn-2 unchanged re-read on big_b is denied.
        completed_rows = [
            *inflight_rows,
            json.dumps(
                {
                    "step_index": 2,
                    "type": "GENERIC",
                    "status": "ERROR",
                    "content": "tool call denied by pre-tool hook: test",
                }
            ),
            json.dumps({"step_index": 3, "type": "GENERIC", "status": "DONE", "content": "Showing lines 1-200"}),
            json.dumps(
                {
                    "step_index": 4,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "model": "gemini-4-neon-xhigh",
                    "created_at": iso_utc(self.t0 + 5.0),
                    "tool_calls": [
                        {"name": "read_file", "args": {"Path": str(big_a)}},
                        {"name": "read_file", "args": {"Path": str(big_b)}},
                    ],
                }
            ),
        ]
        tr.write_text("\n".join(completed_rows) + "\n", encoding="utf-8")
        self.assertIsNone(check_unchanged_duplicate_read({"Path": str(big_a)}, "", str(tr)))
        deny_b = check_unchanged_duplicate_read({"Path": str(big_b)}, "", str(tr))
        self.assertIsNotNone(deny_b)
        assert deny_b is not None
        self.assertIn("[read.unchanged_duplicate_denied]", deny_b["reason"])

        # Editing big_a (same basename README.md in a different dir) must NOT clear prior read of big_b!
        edit_a_rows = [
            *completed_rows[:-1],
            json.dumps(
                {
                    "step_index": 4,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "model": "gemini-4-neon-xhigh",
                    "created_at": iso_utc(self.t0 + 6.0),
                    "tool_calls": [{"name": "edit_file", "args": {"Path": str(big_a)}}],
                }
            ),
            json.dumps({"step_index": 5, "type": "GENERIC", "status": "DONE", "content": "ok"}),
        ]
        tr.write_text("\n".join(edit_a_rows) + "\n", encoding="utf-8")
        still_denied = check_unchanged_duplicate_read({"Path": str(big_b)}, "", str(tr))
        self.assertIsNotNone(still_denied)

    def test_manage_task_sliding_window_poll_cap_blocks_interleaved_polls(self) -> None:
        tr = self.tmp_dir / "win_poll.jsonl"
        rows: list[str] = []
        step = 1
        for _ in range(4):
            rows.append(
                json.dumps(
                    {
                        "step_index": step,
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"name": "manage_task", "args": {"Action": "status", "TaskId": "task-77"}}],
                    }
                )
            )
            step += 1
            rows.append(
                json.dumps(
                    {
                        "step_index": step,
                        "type": "PLANNER_RESPONSE",
                        "tool_calls": [{"name": "read_file", "args": {"Path": "/repo/log.txt"}}],
                    }
                )
            )
            step += 1
        tr.write_text("\n".join(rows) + "\n", encoding="utf-8")
        deny = handle_manage_task({"Action": "status", "TaskId": "task-77"}, "", str(tr))
        self.assertEqual(deny["decision"], "deny")
        self.assertIn("[executor.task_status_poll_denied]", deny["reason"])
        self.assertIn("window cap: 4", deny["reason"])

    def test_worker_context_horizon_byte_ceiling_and_edit_mismatch_loop(self) -> None:
        from eutectic.config import RouterConfig, Thresholds
        from eutectic.guards import check_worker_context_horizon, check_worker_edit_trajectory

        # Byte ceiling triggers even below turn cap
        tr_bytes = self.tmp_dir / "worker_big_bytes.jsonl"
        header = json.dumps(
            {
                "step_index": 0,
                "type": "SYSTEM_MESSAGE",
                "content": "@builder-1 [builder-xhigh] Implement solver.",
            }
        )
        big_row = json.dumps(
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "content": "x" * 16_000,
            }
        )
        tr_bytes.write_text(header + "\n" + big_row + "\n", encoding="utf-8")
        tight_cfg = RouterConfig(
            thresholds=Thresholds(max_worker_turns=50, max_worker_transcript_bytes=8_192)
        )
        deny_bytes = check_worker_context_horizon(
            {"Path": "/repo/src/solver.py"}, "", str(tr_bytes), tight_cfg
        )
        self.assertIsNotNone(deny_bytes)
        assert deny_bytes is not None
        self.assertIn("[worker.context_horizon_exceeded]", deny_bytes["reason"])
        self.assertIn("KB", deny_bytes["reason"])

        # Edit mismatch loop triggers even on builder_xhigh after 2 consecutive misses without read_file
        tr_mis = self.tmp_dir / "worker_mismatch.jsonl"
        mis_rows = [
            header,
            json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "edit_file", "args": {"Path": "/repo/src/solver.py"}}]}),
            json.dumps({"step_index": 2, "type": "GENERIC", "status": "ERROR", "content": "no edits were applied: target content not found"}),
            json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "edit_file", "args": {"Path": "/repo/src/solver.py"}}]}),
            json.dumps({"step_index": 4, "type": "GENERIC", "status": "ERROR", "content": "no edits were applied: target content not found"}),
        ]
        tr_mis.write_text("\n".join(mis_rows) + "\n", encoding="utf-8")
        deny_mis = check_worker_edit_trajectory(
            {"Path": "/repo/src/solver.py"},
            "gemini-4-neon-xhigh",
            str(tr_mis),
        )
        self.assertIsNotNone(deny_mis)
        assert deny_mis is not None
        self.assertIn("[trajectory.edit_mismatch_loop]", deny_mis["reason"])

        # Reading the file resets mismatch streak
        mis_rows.append(
            json.dumps({"step_index": 5, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file", "args": {"Path": "/repo/src/solver.py"}}]})
        )
        tr_mis.write_text("\n".join(mis_rows) + "\n", encoding="utf-8")
        self.assertIsNone(
            check_worker_edit_trajectory(
                {"Path": "/repo/src/solver.py"},
                "gemini-4-neon-xhigh",
                str(tr_mis),
            )
        )

    def test_suite_dispatch_skip_root_stage_and_dot_agents_cwd_normalization(self) -> None:
        """skip_root_stages skips named stages on root transcripts while preserving worker execution and strips trailing /.agents cwd."""
        import tempfile

        sd_path = Path(__file__).resolve().parents[1] / "hooks" / "suite_dispatch.py"
        spec = importlib.util.spec_from_file_location("eutectic_suite_dispatch_skip_test", sd_path)
        assert spec is not None and spec.loader is not None
        suite_dispatch = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = suite_dispatch
        spec.loader.exec_module(suite_dispatch)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "sample_repo"
            (repo / ".git").mkdir(parents=True)
            agents_dir = repo / ".agents"
            agents_dir.mkdir(parents=True)

            root_tr = root / "root_session.jsonl"
            root_tr.write_text(
                json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "audit repo"}) + "\n",
                encoding="utf-8",
            )
            worker_tr = root / "worker_session.jsonl"
            worker_tr.write_text(
                json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "You are worker [builder]."}) + "\n",
                encoding="utf-8",
            )

            called: list[tuple[str, str]] = []

            def _make_stage(name: str):
                def _fn(payload: dict[str, object]) -> dict[str, object]:
                    called.append((name, str(payload.get("cwd") or "")))
                    return {"decision": "allow"}

                return _fn

            overrides = {
                "execution_governor": _make_stage("execution_governor"),
                "eutectic": _make_stage("eutectic"),
            }

            # Root transcript with cwd pointing at <repo>/.agents skips eutectic and normalizes cwd -> <repo>
            suite_dispatch.dispatch_payload(
                {
                    "hookEventName": "PreToolUse",
                    "cwd": str(agents_dir),
                    "transcriptPath": str(root_tr),
                    "toolCall": {"name": "edit_file", "args": {"Path": str(repo / "a.py")}},
                },
                stage_callables=overrides,
                skip_root_stages=["eutectic"],
            )
            self.assertEqual(called, [("execution_governor", str(repo))])

            # Worker transcript runs BOTH execution_governor and eutectic
            called.clear()
            suite_dispatch.dispatch_payload(
                {
                    "hookEventName": "PreToolUse",
                    "cwd": str(agents_dir),
                    "transcriptPath": str(worker_tr),
                    "toolCall": {"name": "edit_file", "args": {"Path": str(repo / "a.py")}},
                },
                stage_callables=overrides,
                skip_root_stages=["eutectic"],
            )
            self.assertEqual(
                called,
                [("execution_governor", str(repo)), ("eutectic", str(repo))],
            )

    def test_brain_scratch_workspaces_enforced_under_worker_horizon_and_pola(self) -> None:
        """Code/experiment workspaces under /brain/<conv-id>/scratch/ are governed by horizon and POLA caps."""
        builder_tr = self.tmp_dir / "builder_scratch_horizon.jsonl"
        builder_rows = [
            json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@w-build [builder]\nFix solver."}),
            *[
                json.dumps({"step_index": i + 1, "type": "PLANNER_RESPONSE", "content": f"turn-{i}"})
                for i in range(50)
            ],
        ]
        builder_tr.write_text("\n".join(builder_rows) + "\n", encoding="utf-8")

        scout_tr = self.tmp_dir / "scout_scratch_horizon.jsonl"
        scout_rows = [
            json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@w-scout [scout]\nInspect code."}),
            *[
                json.dumps({"step_index": i + 1, "type": "PLANNER_RESPONSE", "content": f"turn-{i}"})
                for i in range(20)
            ],
        ]
        scout_tr.write_text("\n".join(scout_rows) + "\n", encoding="utf-8")

        scratch_paths = (
            "/workspace/.gemini/antigravity/brain/conv-abc/scratch/bench/pkg/query.py",
            "/tmp/brain/conv-abc/scratch/exp/run.py",
            "/workspace/.gemini/antigravity/brain/conv-abc/scratch",
        )
        for scratch_path in scratch_paths:
            with self.subTest(scratch_path=scratch_path):
                # Builder at cap=50 is denied for read_file, edit_file, and decide() on /brain/.../scratch/
                for tool in ("read_file", "edit_file", "write_file"):
                    deny_b = check_worker_context_horizon(
                        {"Path": scratch_path}, "", str(builder_tr), tool_name=tool
                    )
                    self.assertIsNotNone(deny_b)
                    assert deny_b is not None
                    self.assertEqual(deny_b["decision"], "deny")
                    self.assertIn("[worker.context_horizon_exceeded]", deny_b["reason"])
                    self.assertIn("(cap: 50)", deny_b["reason"])

                res_edit = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": self.models.builder_xhigh,
                        "conversationId": "w-build",
                        "transcriptPath": str(builder_tr),
                        "toolCall": {"name": "edit_file", "args": {"Path": scratch_path}},
                    }
                )
                self.assertEqual(res_edit["decision"], "deny")
                self.assertIn("[worker.context_horizon_exceeded]", res_edit["reason"])

                # Scout at cap=20 is denied for read_file on /brain/.../scratch/
                deny_s = check_worker_context_horizon(
                    {"Path": scratch_path}, "", str(scout_tr), tool_name="read_file"
                )
                self.assertIsNotNone(deny_s)
                assert deny_s is not None
                self.assertEqual(deny_s["decision"], "deny")
                self.assertIn("(cap: 20)", deny_s["reason"])

                # Read-only scout is ALSO blocked by POLA from mutating /brain/.../scratch/
                pola_deny = check_worker_readonly_pola(
                    {"Path": scratch_path}, "", str(scout_tr), tool_name="edit_file"
                )
                self.assertIsNotNone(pola_deny)
                assert pola_deny is not None
                self.assertIn("[worker.readonly_pola_denied]", pola_deny["reason"])

        # Non-handoff run_command in builder at cap=50 is denied
        cmd_deny = check_worker_context_horizon(
            {"CommandLine": "python3 -m unittest"}, "", str(builder_tr), tool_name="run_command"
        )
        self.assertIsNotNone(cmd_deny)
        assert cmd_deny is not None
        self.assertIn("[worker.context_horizon_exceeded]", cmd_deny["reason"])

        # Genuine brain artifacts and non-scratch subdirs (images/, .system_generated/, .user_uploaded/) remain exempt
        exempt_paths = (
            "/workspace/.gemini/antigravity/brain/conv-abc/implementation_plan.md",
            "/workspace/.gemini/antigravity/brain/conv-abc/plan.json",
            "/workspace/.gemini/antigravity/brain/conv-abc/images/diagram.png",
            "/workspace/.gemini/antigravity/brain/conv-abc/.system_generated/logs/transcript.jsonl",
            "/workspace/.gemini/antigravity/brain/conv-abc/.user_uploaded/capture.png",
            "/tmp/brain/conv-abc/notes.md",
            "/repo/.gemini/rules.md",
        )
        for exempt_path in exempt_paths:
            with self.subTest(exempt_path=exempt_path):
                self.assertIsNone(
                    check_worker_context_horizon(
                        {"Path": exempt_path}, "", str(builder_tr), tool_name="read_file"
                    )
                )
                self.assertIsNone(
                    check_worker_readonly_pola(
                        {"Path": exempt_path}, "", str(scout_tr), tool_name="write_file"
                    )
                )

    def test_btw_side_question_exemption_and_turn1_delta_replay_parity(self) -> None:
        """/btw <side_question> turns bypass heavy parent read/executor budgets; Turn-1 delta matches replay."""
        # 1. Live guard: heavy parent thread (>= 250 KB) with exhausted read/executor budgets.
        self.transcript_path.write_text(
            json.dumps({"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Inspect codebase."})
            + "\n"
            + json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Working."})
            + "\n",
            encoding="utf-8",
        )
        self.transcript_full_path.write_text(
            json.dumps({"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Inspect codebase."})
            + "\n"
            + json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "content": "p" * 260_000})
            + "\n",
            encoding="utf-8",
        )
        for i in range(12):
            res = handle_read_or_executor_op(
                {"Path": f"/repo/src/mod_{i}.py"},
                "orchestrator (carbon)",
                "conv-btw-live",
                "Inspect codebase.",
                str(self.transcript_path),
                now=self.t0,
                tool_name="read_file",
            )
            self.assertEqual(res["decision"], "allow")

        # 13th normal read is denied.
        deny_normal = handle_read_or_executor_op(
            {"Path": "/repo/src/mod_12.py"},
            "orchestrator (carbon)",
            "conv-btw-live",
            "Inspect codebase.",
            str(self.transcript_path),
            now=self.t0,
            tool_name="read_file",
        )
        self.assertEqual(deny_normal["decision"], "deny")
        self.assertIn("parent.scout_offload_required", deny_normal["reason"])

        # Code-span mention of `<side_question>` does NOT bypass the guard once its turn budget is exhausted.
        codespan_prompt = "Explain the `<side_question>` tag formatting."
        for i in range(12):
            res_cs = handle_read_or_executor_op(
                {"Path": f"/repo/src/cs_{i}.py"},
                "orchestrator (carbon)",
                "conv-btw-live",
                codespan_prompt,
                str(self.transcript_path),
                now=self.t0,
                tool_name="read_file",
            )
            self.assertEqual(res_cs["decision"], "allow")
        deny_codespan = handle_read_or_executor_op(
            {"Path": "/repo/src/cs_12.py"},
            "orchestrator (carbon)",
            "conv-btw-live",
            codespan_prompt,
            str(self.transcript_path),
            now=self.t0,
            tool_name="read_file",
        )
        self.assertEqual(deny_codespan["decision"], "deny")
        self.assertIn("parent.scout_offload_required", deny_codespan["reason"])

        # Active <side_question> turn in last_input IS exempted even past the 12-read cap.
        btw_prompt = "<side_question>Quickly check what mod_12.py exports?</side_question>"
        for i in range(14):
            allow_btw_read = handle_read_or_executor_op(
                {"Path": f"/repo/src/btw_{i}.py"},
                "orchestrator (carbon)",
                "conv-btw-live",
                btw_prompt,
                str(self.transcript_path),
                now=self.t0,
                tool_name="read_file",
            )
            self.assertEqual(allow_btw_read["decision"], "allow")

        allow_btw_decide = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "conversationId": "conv-btw-live",
                "lastUserInput": "<side_question>Which file defines RouteExplanation?</side_question>",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "read_file", "args": {"Path": "/repo/src/mod_12.py"}},
            }
        )
        self.assertEqual(allow_btw_decide["decision"], "allow")

        # Transcript system-row <side_question> context also exempts reads/commands even with empty last_input.
        sys_btw_dir = self.tmp_dir / "sys_btw"
        sys_btw_dir.mkdir(parents=True)
        sys_btw_tr = sys_btw_dir / "transcript.jsonl"
        sys_btw_full = sys_btw_dir / "transcript_full.jsonl"
        sys_btw_full.write_text(
            "\n".join(
                [
                    json.dumps({"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "Main thread."}),
                    json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "content": "q" * 260_000}),
                    json.dumps({"step_index": 2, "type": "SYSTEM_MESSAGE", "content": "<side_question>Ephemeral /btw context</side_question>"}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        allow_sys_btw = handle_read_or_executor_op(
            {"Path": "/repo/src/mod_12.py"},
            "orchestrator (carbon)",
            "conv-btw-live",
            "",
            str(sys_btw_tr),
            now=self.t0,
            tool_name="read_file",
        )
        self.assertEqual(allow_sys_btw["decision"], "allow")

        # 2. Replay parity: <side_question> heavy parent turn incurs 0 scout-offload blocks.
        btw_replay = self.tmp_dir / "btw_replay.jsonl"
        btw_replay.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "step_index": 0,
                            "type": "USER_INPUT",
                            "source": "USER_EXPLICIT",
                            "content": "<side_question>Quickly read files without mutating state</side_question>",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 1,
                            "type": "PLANNER_RESPONSE",
                            "model": "gemini-4-carbon-high",
                            "content": "z" * 260_000,
                            "tool_calls": [
                                {"name": "read_file", "args": {"Path": f"/repo/src/f_{i}.py"}}
                                for i in range(14)
                            ],
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        btw_summary = replay_transcripts(btw_replay)
        self.assertEqual(btw_summary.prevented_hazards["parent_scout_offload_blocks"], 0)
        self.assertEqual(btw_summary.prevented_hazards["parent_executor_drift_blocks"], 0)

        # 3. Replay parity for Turn-1 delta token horizons (85K baseline -> 245K allowed -> 270K soft -> 390K hard).
        def _usage_planner(step: int, total_k: int, *, with_edit: bool = False) -> str:
            row: dict[str, object] = {
                "step_index": step,
                "type": "PLANNER_RESPONSE",
                "usage": {"input_tokens": 5_000, "cache_read_input_tokens": (total_k - 5) * 1_000},
            }
            if with_edit:
                row["tool_calls"] = [{"name": "edit_file", "args": {"Path": "/repo/src/core.py"}}]
            return json.dumps(row)

        delta_ok_tr = self.tmp_dir / "delta_ok_replay.jsonl"
        delta_ok_tr.write_text(
            "\n".join(
                [
                    json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@w [builder-xhigh]\nRefactor."}),
                    _usage_planner(1, 85),  # Turn-1 baseline = 85K
                    _usage_planner(2, 245, with_edit=True),  # +160K delta < +180K soft cap -> allowed
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        ok_summary = replay_transcripts(delta_ok_tr)
        self.assertEqual(ok_summary.prevented_hazards["worker_horizon_cap_blocks"], 0)

        delta_hit_tr = self.tmp_dir / "delta_hit_replay.jsonl"
        delta_hit_tr.write_text(
            "\n".join(
                [
                    json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "@w [builder-xhigh]\nRefactor."}),
                    _usage_planner(1, 85),  # Turn-1 baseline = 85K
                    _usage_planner(2, 270, with_edit=True),  # +185K >= +180K soft delta cap
                    json.dumps({"step_index": 3, "type": "SYSTEM_MESSAGE", "content": "@w [allow-long-worker]"}),
                    _usage_planner(4, 390, with_edit=True),  # +305K >= +300K hard delta cap
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        hit_summary = replay_transcripts(delta_hit_tr)
        self.assertGreaterEqual(hit_summary.rule_counts.get("worker.context_horizon_exceeded", 0), 1)
        self.assertGreaterEqual(hit_summary.rule_counts.get("worker.hard_horizon_exceeded", 0), 1)


if __name__ == "__main__":
    unittest.main()
