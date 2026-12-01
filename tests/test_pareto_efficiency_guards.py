"""Tests for v0.2.3 Pareto-efficiency guards: [scout], parent offload, polling blocks, 50-turn horizon, red-build audit, and audit packets."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from dataclasses import replace as dc_replace
from unittest import mock

from tests.helpers import HOOK_PATH, SRC_DIR, RouterTestBase, iso_utc, swarm_payload

# isort: split
from model_router import (
    AuditPacket,
    RouterConfig,
    build_audit_packet,
    decide,
    explain_swarm_route,
    format_audit_packet,
    infer_transcript_model,
    is_parent_executor,
    is_substantive_builder_task,
    main,
    replay_transcripts,
)


class TestParetoEfficiencyGuards(RouterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.models = RouterConfig.default().models
        self.t0 = 1795340000.0

    def test_scout_tag_routing_exclusivity_roster_and_prose_reset(self) -> None:
        scout_brief = (
            "@repo-scout [scout]\n"
            "Read src/ and docs/STATUS.md to produce a compact structural digest and call-graph map."
        )
        self.assertFalse(is_substantive_builder_task("repo-scout", scout_brief))

        for req_model, expect_ow in (
            ("", self.models.builder_high),
            (self.models.builder_xhigh, self.models.builder_high),
            (self.models.sonnet_high, self.models.builder_high),
            (self.models.builder_high, None),
        ):
            with self.subTest(req_model=req_model):
                exp = explain_swarm_route(
                    {"action": "add", "name": "repo-scout", "model": req_model, "brief": scout_brief},
                    claude_quota_override=0.60,
                    gemini_quota_override=0.95,
                )
                self.assertEqual(exp.decision, "allow")
                self.assertEqual(exp.rule_id, "scout.tag_high")
                self.assertEqual(exp.overwrite_model, expect_ow)
                self.assertEqual(exp.effective_model, self.models.builder_high)

        # [scout] + [builder-xhigh] upgrades to builder_xhigh.
        exp_up = explain_swarm_route(
            {
                "action": "add",
                "name": "deep-scout",
                "model": self.models.builder_high,
                "brief": "@deep-scout [scout] [builder-xhigh]\nRun full-repo empirical ablation.",
            }
        )
        self.assertEqual(exp_up.rule_id, "neon.dyad_or_kernel_upgrade")
        self.assertEqual(exp_up.overwrite_model, self.models.builder_xhigh)

        # Under [architect-builder-only] exclusivity, [scout] locks to builder_high (Tier C).
        exp_excl = explain_swarm_route(
            {
                "action": "add",
                "name": "repo-scout",
                "model": self.models.builder_xhigh,
                "brief": scout_brief,
            },
            last_input="[architect-builder-only] Lock stack.",
        )
        self.assertTrue(exp_excl.carbon_neon_exclusive)
        self.assertEqual(exp_excl.rule_id, "exclusivity.neon")
        self.assertEqual(exp_excl.overwrite_model, self.models.builder_high)

        # [scout] records role_class="tier_c" in worker_roster.json and resets prose_audit_rounds.
        conv = "conv-scout-state"
        audit_brief = "@arch-audit [architect]\nAudit invariants; do NOT call edit_file."
        for idx in (1, 2):
            decide(
                swarm_payload(f"arch-{idx}", audit_brief, model=self.models.architect, conv_id=conv)
            )
        exp_scout = explain_swarm_route(
            {"action": "add", "name": "repo-scout", "brief": scout_brief},
            conv_id=conv,
        )
        self.assertEqual(exp_scout.rule_id, "scout.tag_high")
        roster = json.loads(self.roster_state_path.read_text(encoding="utf-8"))
        self.assertEqual(roster[f"{conv}:repo-scout"]["role_class"], "tier_c")

        # Prose audit counter was reset by scout Builder spawn -> Architect allowed again.
        exp_arch_after = explain_swarm_route(
            {"action": "add", "name": "arch-3", "model": self.models.architect, "brief": audit_brief},
            conv_id=conv,
        )
        self.assertEqual(exp_arch_after.rule_id, "carbon.explicit_authorized")

        # In-place scout -> Auditor switch is denied (Builder != Auditor).
        exp_sg = explain_swarm_route(
            {"action": "model", "name": "repo-scout", "model": self.models.architect},
            conv_id=conv,
        )
        self.assertEqual(exp_sg.decision, "deny")
        self.assertEqual(exp_sg.rule_id, "audit.model_switch_self_grade_denied")

    def test_heavy_parent_read_offload_antigravity_and_claude_code_with_model_inference(self) -> None:
        # 1. Lean (< 250 KB) parent: unlimited reads with zero disk writes.
        self.transcript_path.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": iso_utc(self.t0)})
            + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "created_at": iso_utc(self.t0 + 1)})
            + "\n",
            encoding="utf-8",
        )
        with mock.patch("model_router.guards.atomic_write_json") as mock_write:
            for i in range(15):
                res = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": "conv-lean-read",
                        "lastUserInput": "Explore codebase",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "read_file", "args": {"Path": f"/repo/src/f_{i}.py"}},
                    }
                )
                self.assertEqual(res, {"decision": "allow"})
            mock_write.assert_not_called()

        # 2. Heavy (>= 250 KB) parent: 12 reads across <= 2 batches allowed; 13th denied without redundant writes.
        self.transcript_full_path.write_text("x" * 260_000, encoding="utf-8")
        for i in range(8):
            res = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-heavy-read",
                    "lastUserInput": "Explore codebase",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "read_file", "args": {"Path": f"/repo/src/f_{i}.py"}},
                }
            )
            self.assertEqual(res, {"decision": "allow"})

        # Batch 2: 4 more reads (total 12) allowed.
        with self.transcript_path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "created_at": iso_utc(self.t0 + 5)})
                + "\n"
            )
        for i in range(8, 12):
            res = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-heavy-read",
                    "lastUserInput": "Explore codebase",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "grep_search", "args": {"SearchPath": f"/repo/src/f_{i}.py"}},
                }
            )
            self.assertEqual(res, {"decision": "allow"})

        # 13th read denied with parent.scout_offload_required and zero disk writes.
        with mock.patch("model_router.guards.atomic_write_json") as mock_write:
            res_13 = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-heavy-read",
                    "lastUserInput": "Explore codebase",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "read_file", "args": {"Path": "/repo/src/f_12.py"}},
                }
            )
            self.assertEqual(res_13["decision"], "deny")
            self.assertTrue(set(res_13.keys()).issubset({"decision", "reason", "overwrite"}))
            self.assertIn("[parent.scout_offload_required]", res_13["reason"])
            self.assertIn("[scout]", res_13["reason"])
            mock_write.assert_not_called()

        # Config/internal paths and [allow-parent-reads] override are exempt.
        for exempt_path in ("/repo/.gemini/rules.md", "/tmp/brain/conv/spec.md", "/repo/.agents/model-router.json"):
            self.assertEqual(
                decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": "conv-heavy-read",
                        "lastUserInput": "Explore codebase",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "read_file", "args": {"Path": exempt_path}},
                    }
                ),
                {"decision": "allow"},
            )
        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-heavy-read",
                    "lastUserInput": "[allow-parent-reads] inspect directly",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "read_file", "args": {"Path": "/repo/src/f_13.py"}},
                }
            ),
            {"decision": "allow"},
        )

        # Interleaved edit preserves read_count/read_batches in turn_edits.json.
        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-heavy-read",
                    "lastUserInput": "Explore codebase",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/mod.py"}},
                }
            ),
            {"decision": "allow"},
        )
        state = json.loads(self.edit_state_path.read_text(encoding="utf-8"))
        entry = next(iter(state.values()))
        self.assertEqual(entry["read_count"], 12)
        self.assertEqual(entry["count"], 1)

        # 3rd read batch denied even when read_count < 12.
        for step_idx in (4, 5, 6):
            with self.transcript_path.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {"step_index": step_idx, "type": "PLANNER_RESPONSE", "created_at": iso_utc(self.t0 + step_idx)}
                    )
                    + "\n"
                )
            r_b = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-heavy-read-batches",
                    "lastUserInput": "Batch check",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "list_dir", "args": {"DirectoryPath": f"/repo/pkg_{step_idx}"}},
                }
            )
            if step_idx in (4, 5):
                self.assertEqual(r_b, {"decision": "allow"})
            else:
                self.assertEqual(r_b["decision"], "deny")
                self.assertTrue(set(r_b.keys()).issubset({"decision", "reason", "overwrite"}))
                self.assertIn("[parent.scout_offload_required]", r_b["reason"])

        # 3. Claude Code Read/Grep/Glob + infer_transcript_model (skipping <synthetic>).
        cc_tr = self.tmp_dir / "cc_heavy_parent.jsonl"
        cc_lines = [
            json.dumps({"type": "user", "message": {"role": "user", "content": "Inspect architecture"}}),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"role": "assistant", "model": "claude-opus-4-6", "content": "x" * 260_000},
                }
            ),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"role": "assistant", "model": "<synthetic>", "content": "system note"},
                }
            ),
        ]
        cc_tr.write_text("\n".join(cc_lines) + "\n", encoding="utf-8")
        self.assertEqual(infer_transcript_model(str(cc_tr)), "claude-opus-4-6")

        cc_cfg = RouterConfig.default("claude-code")
        for i in range(12):
            res_cc = decide(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "cc-heavy-r",
                    "transcript_path": str(cc_tr),
                    "tool_name": "Read" if i % 2 == 0 else "Grep",
                    "tool_input": {"file_path": f"/repo/src/cc_{i}.py"},
                },
                cfg=cc_cfg,
            )
            self.assertEqual(res_cc, {})

        res_cc_13 = decide(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "cc-heavy-r",
                "transcript_path": str(cc_tr),
                "tool_name": "Glob",
                "tool_input": {"path": "/repo/src", "pattern": "*.py"},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(res_cc_13["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn(
            "parent.scout_offload_required",
            res_cc_13["hookSpecificOutput"]["permissionDecisionReason"],
        )

        # Claude Code multi-batch Read cap (3rd assistant batch denied even with < 12 total reads),
        # cross-turn non-tool_result user prompt reset, and [allow-parent-reads] inferred from transcript.
        cc_batch_tr = self.tmp_dir / "cc_multi_batch.jsonl"
        cc_batch_lines = [
            json.dumps(
                {
                    "type": "user",
                    "uuid": "u-turn-1",
                    "timestamp": iso_utc(self.t0),
                    "message": {"role": "user", "content": "Inspect architecture"},
                }
            ),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"id": "msg_b1", "role": "assistant", "model": "claude-opus-4-6", "content": "x" * 260_000},
                }
            ),
        ]
        cc_batch_tr.write_text("\n".join(cc_batch_lines) + "\n", encoding="utf-8")
        # Batch 1: 1 read allowed.
        self.assertEqual(
            decide(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "cc-batch-cap",
                    "transcript_path": str(cc_batch_tr),
                    "tool_name": "Read",
                    "tool_input": {"file_path": "/repo/src/b1.py"},
                },
                cfg=cc_cfg,
            ),
            {},
        )
        # Batch 2 (distinct assistant msg id): 1 read allowed.
        cc_batch_lines.append(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"id": "msg_b2", "role": "assistant", "model": "claude-opus-4-6", "content": "step 2"},
                }
            )
        )
        cc_batch_tr.write_text("\n".join(cc_batch_lines) + "\n", encoding="utf-8")
        self.assertEqual(
            decide(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "cc-batch-cap",
                    "transcript_path": str(cc_batch_tr),
                    "tool_name": "Read",
                    "tool_input": {"file_path": "/repo/src/b2.py"},
                },
                cfg=cc_cfg,
            ),
            {},
        )
        # Batch 3 (3rd assistant turn): denied even though only 2 reads occurred!
        cc_batch_lines.append(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"id": "msg_b3", "role": "assistant", "model": "claude-opus-4-6", "content": "step 3"},
                }
            )
        )
        cc_batch_tr.write_text("\n".join(cc_batch_lines) + "\n", encoding="utf-8")
        res_cc_b3 = decide(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "cc-batch-cap",
                "transcript_path": str(cc_batch_tr),
                "tool_name": "Read",
                "tool_input": {"file_path": "/repo/src/b3.py"},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(res_cc_b3["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn(
            "parent.scout_offload_required",
            res_cc_b3["hookSpecificOutput"]["permissionDecisionReason"],
        )

        # New real user turn resets read/batch budget cleanly across same session_id!
        cc_batch_lines.append(
            json.dumps(
                {
                    "type": "user",
                    "uuid": "u-turn-2",
                    "timestamp": iso_utc(self.t0 + 60),
                    "message": {"role": "user", "content": "Now inspect tests"},
                }
            )
        )
        cc_batch_lines.append(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"id": "msg_b4", "role": "assistant", "model": "claude-opus-4-6", "content": "turn 2"},
                }
            )
        )
        cc_batch_tr.write_text("\n".join(cc_batch_lines) + "\n", encoding="utf-8")
        self.assertEqual(
            decide(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "cc-batch-cap",
                    "transcript_path": str(cc_batch_tr),
                    "tool_name": "Read",
                    "tool_input": {"file_path": "/repo/tests/t1.py"},
                },
                cfg=cc_cfg,
            ),
            {},
        )

        # User turn with [allow-parent-reads] in Claude Code transcript (no last_user_input in payload) allows > 12 reads.
        cc_batch_lines.append(
            json.dumps(
                {
                    "type": "user",
                    "uuid": "u-turn-3",
                    "timestamp": iso_utc(self.t0 + 120),
                    "message": {"role": "user", "content": "[allow-parent-reads] Read all files directly."},
                }
            )
        )
        cc_batch_tr.write_text("\n".join(cc_batch_lines) + "\n", encoding="utf-8")
        for i in range(14):
            self.assertEqual(
                decide(
                    {
                        "hook_event_name": "PreToolUse",
                        "session_id": "cc-batch-cap",
                        "transcript_path": str(cc_batch_tr),
                        "tool_name": "Read",
                        "tool_input": {"file_path": f"/repo/tests/allow_{i}.py"},
                    },
                    cfg=cc_cfg,
                ),
                {},
            )

    def test_polling_monitor_and_polling_schedule_blocks_plus_overrides(self) -> None:
        # 1. Standing polling monitors denied across names, tags, and exclusivity.
        for name, brief in (
            ("monitor", "Watch the swarm board and report stalls."),
            ("monitor-1", "Check worker status every 5 minutes."),
            ("swarm-monitor", "Monitor workers."),
            ("board-monitor-2", "Poll board."),
            ("swarm_monitor", "Poll board."),
            ("helper", "@helper [swarm-monitor]\nCheck progress on a timer."),
        ):
            with self.subTest(monitor=name):
                exp = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    conv_id="conv-mon",
                )
                self.assertEqual(exp.decision, "deny")
                self.assertEqual(exp.rule_id, "swarm.polling_monitor_denied")
                self.assertEqual(exp.to_hook_response()["decision"], "deny")

        # Denied monitors do not create state files.
        self.assertFalse(self.roster_state_path.exists())

        # [allow-monitor] (header or turn), [bypass-router], and allow_polling_monitors=1 allow it.
        self.assertEqual(
            explain_swarm_route(
                {"action": "add", "name": "swarm-monitor", "brief": "@swarm-monitor [allow-monitor]\nWatch."}
            ).decision,
            "allow",
        )
        self.assertEqual(
            explain_swarm_route(
                {"action": "add", "name": "swarm-monitor", "brief": "Watch."},
                last_input="[allow-monitor] watch long run",
            ).decision,
            "allow",
        )
        cfg_allow_mon = dc_replace(
            RouterConfig.default(),
            thresholds=dc_replace(RouterConfig.default().thresholds, allow_polling_monitors=1),
        )
        self.assertEqual(
            explain_swarm_route(
                {"action": "add", "name": "swarm-monitor", "brief": "Watch."},
                cfg=cfg_allow_mon,
            ).decision,
            "allow",
        )

        # 2. One-shot polling schedule(DurationSeconds=...) denied unless daemon/cron/explicit user timer/[allow-schedule].
        deny_sched = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "gemini-4-hydrogen-high",
                "lastUserInput": "Run the build and tell me when done.",
                "toolCall": {
                    "name": "schedule",
                    "args": {"DurationSeconds": 120, "Prompt": "Check on builder worker"},
                },
            }
        )
        self.assertEqual(deny_sched["decision"], "deny")
        self.assertTrue(set(deny_sched.keys()).issubset({"decision", "reason", "overwrite"}))
        self.assertIn("[executor.polling_schedule_denied]", deny_sched["reason"])

        # Subprocess Antigravity hook JSON stdout must strictly obey protojson schema (no top-level rule_id).
        proc_sched = subprocess.run(
            [sys.executable, str(HOOK_PATH)],
            input=json.dumps(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "gemini-4-hydrogen-high",
                    "lastUserInput": "Run the build and tell me when done.",
                    "toolCall": {
                        "name": "schedule",
                        "args": {"DurationSeconds": 120, "Prompt": "Check on builder worker"},
                    },
                }
            ),
            text=True,
            capture_output=True,
            check=True,
        )
        stdout_sched = json.loads(proc_sched.stdout.strip())
        self.assertEqual(stdout_sched["decision"], "deny")
        self.assertNotIn("rule_id", stdout_sched)
        self.assertTrue(set(stdout_sched.keys()).issubset({"decision", "reason", "overwrite"}))
        self.assertIn("[executor.polling_schedule_denied]", stdout_sched["reason"])

        # Backticked `timer` does not authorize polling schedule.
        deny_backtick = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "gemini-4-hydrogen-high",
                "lastUserInput": "Remove the `timer` helper from utils.py.",
                "toolCall": {"name": "schedule", "args": {"DurationSeconds": 60, "Prompt": "Poll"}},
            }
        )
        self.assertEqual(deny_backtick["decision"], "deny")

        # Allowed schedule cases: IsDaemon, CronExpression, [allow-schedule], and explicit user request.
        for label, last_in, sched_args in (
            ("daemon", "Run build", {"IsDaemon": True, "CronExpression": "0 * * * *", "Prompt": "Sync"}),
            ("cron", "Run build", {"CronExpression": "*/15 * * * *", "Prompt": "Check"}),
            ("flag", "[allow-schedule] wait 60s", {"DurationSeconds": 60, "Prompt": "Wake"}),
            ("user_remind", "Remind me in 5m to review PR", {"DurationSeconds": 300, "Prompt": "Remind"}),
            ("slash_schedule", "/schedule ping me in 10m", {"DurationSeconds": 600, "Prompt": "Ping"}),
        ):
            with self.subTest(schedule_allow=label):
                res = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "gemini-4-hydrogen-high",
                        "lastUserInput": last_in,
                        "toolCall": {"name": "schedule", "args": sched_args},
                    }
                )
                self.assertEqual(res, {"decision": "allow"})

    def test_heavy_parent_executor_drift_cap(self) -> None:
        self.assertTrue(is_parent_executor("gemini-4-hydrogen-high"))
        self.assertTrue(is_parent_executor("gemini-4-hydrogen-low"))
        self.assertTrue(is_parent_executor("gemini-2.5-flash"))
        self.assertTrue(is_parent_executor("haiku"))
        self.assertFalse(is_parent_executor("gemini-4-carbon-high"))
        self.assertFalse(is_parent_executor("orchestrator (carbon)"))
        self.assertFalse(is_parent_executor("gemini-4-neon-xhigh"))
        self.assertFalse(is_parent_executor("claude-opus-5-5-high"))
        self.assertFalse(is_parent_executor(""))

        self.transcript_path.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": iso_utc(self.t0)})
            + "\n"
            + json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "created_at": iso_utc(self.t0 + 1)})
            + "\n",
            encoding="utf-8",
        )
        self.transcript_full_path.write_text("x" * 260_000, encoding="utf-8")

        # Architect parent calling run_command is NOT blocked by executor drift cap.
        for i in range(12):
            self.assertEqual(
                decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": "conv-arch-cmd",
                        "lastUserInput": "Check status",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": f"echo {i}"}},
                    }
                ),
                {"decision": "allow"},
            )

        # Swarm coordination read_board stays allowed across 10+ calls and batches on heavy Executor parent.
        for i in range(12):
            if i % 3 == 0:
                with self.transcript_path.open("a", encoding="utf-8") as fh:
                    fh.write(
                        json.dumps(
                            {
                                "step_index": 20 + i,
                                "type": "PLANNER_RESPONSE",
                                "created_at": iso_utc(self.t0 + 20 + i),
                            }
                        )
                        + "\n"
                    )
            self.assertEqual(
                decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "gemini-4-hydrogen-high",
                        "conversationId": "conv-exec-board",
                        "lastUserInput": "Coordinate build",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "read_board", "args": {"since": i}},
                    }
                ),
                {"decision": "allow"},
            )

        # Heavy Executor parent allows 8 ops (reads + run_command), denies 9th with strict protojson keys.
        tools = ["read_file", "grep_search", "run_command"]
        for i in range(8):
            tname = tools[i % len(tools)]
            args = {"CommandLine": "git status"} if tname == "run_command" else {"Path": f"/repo/f_{i}.py"}
            res = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "gemini-4-hydrogen-high",
                    "conversationId": "conv-exec-drift",
                    "lastUserInput": "Coordinate build",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": tname, "args": args},
                }
            )
            self.assertEqual(res, {"decision": "allow"})

        with mock.patch("model_router.guards.atomic_write_json") as mock_write:
            res_9 = decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "gemini-4-hydrogen-high",
                    "conversationId": "conv-exec-drift",
                    "lastUserInput": "Coordinate build",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "git diff"}},
                }
            )
            self.assertEqual(res_9["decision"], "deny")
            self.assertTrue(set(res_9.keys()).issubset({"decision", "reason", "overwrite"}))
            self.assertIn("[executor.parent_drift_denied]", res_9["reason"])
            mock_write.assert_not_called()

        # Spawned Hydrogen worker on a >= 250 KB transcript is exempt from executor.parent_drift_denied.
        worker_tr = self.tmp_dir / "hydrogen_worker.jsonl"
        worker_tr.write_text(
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "content": "<swarm_worker> @grunt-failover [grunt]\nRun full test sweep.",
                }
            )
            + "\n"
            + json.dumps({"step_index": 1, "type": "GENERIC", "content": "x" * 260_000})
            + "\n",
            encoding="utf-8",
        )
        for i in range(12):
            self.assertEqual(
                decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "gemini-4-hydrogen-high",
                        "conversationId": "conv-hydro-worker",
                        "lastUserInput": "",
                        "transcriptPath": str(worker_tr),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": f"echo {i}"}},
                    }
                ),
                {"decision": "allow"},
            )

    def test_worker_50_turn_context_horizon_cap_antigravity_and_claude_code(self) -> None:
        # 1. Antigravity builder_xhigh worker: 49 turns allowed, 50th turn denied!
        header = json.dumps(
            {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "<swarm_worker> @w-xhigh [builder-xhigh]"}
        )
        rows_49 = [
            header,
            *[
                json.dumps({"step_index": i + 1, "type": "PLANNER_RESPONSE", "content": f"step {i}"})
                for i in range(49)
            ],
        ]
        self.transcript_path.write_text(header + "\n", encoding="utf-8")
        self.transcript_full_path.write_text("\n".join(rows_49) + "\n", encoding="utf-8")

        res_49 = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_xhigh,
                "conversationId": "w-horizon",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/core.py"}},
            }
        )
        self.assertEqual(res_49, {"decision": "allow"})

        rows_50 = [
            *rows_49,
            json.dumps({"step_index": 50, "type": "PLANNER_RESPONSE", "content": "step 49"}),
        ]
        self.transcript_full_path.write_text("\n".join(rows_50) + "\n", encoding="utf-8")
        res_50 = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_xhigh,
                "conversationId": "w-horizon",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/core.py"}},
            }
        )
        self.assertEqual(res_50["decision"], "deny")
        self.assertTrue(set(res_50.keys()).issubset({"decision", "reason", "overwrite"}))
        self.assertIn("[worker.context_horizon_exceeded]", res_50["reason"])
        self.assertIn("50 turns", res_50["reason"])

        # [allow-long-worker] in latest @mention prompt overrides; subsequent @mention without it re-arms.
        rows_override = [
            *rows_50,
            json.dumps(
                {
                    "step_index": 51,
                    "type": "SYSTEM_MESSAGE",
                    "content": "@w-xhigh [allow-long-worker] finish the last file",
                }
            ),
        ]
        self.transcript_full_path.write_text("\n".join(rows_override) + "\n", encoding="utf-8")
        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": self.models.builder_xhigh,
                    "conversationId": "w-horizon",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/core.py"}},
                }
            ),
            {"decision": "allow"},
        )

        rows_rearm = [
            *rows_override,
            json.dumps({"step_index": 52, "type": "SYSTEM_MESSAGE", "content": "@w-xhigh next task"}),
        ]
        self.transcript_full_path.write_text("\n".join(rows_rearm) + "\n", encoding="utf-8")
        res_rearm = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_xhigh,
                "conversationId": "w-horizon",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/core.py"}},
            }
        )
        self.assertEqual(res_rearm["decision"], "deny")
        self.assertTrue(set(res_rearm.keys()).issubset({"decision", "reason", "overwrite"}))
        self.assertIn("[worker.context_horizon_exceeded]", res_rearm["reason"])

        # 2. Claude Code sidechain worker (sonnet / builder_xhigh) also capped at 50 turns!
        sub_dir = self.tmp_dir / "proj" / "subagents"
        sub_dir.mkdir(parents=True)
        cc_worker = sub_dir / "agent-xhigh.jsonl"
        cc_rows = [
            json.dumps(
                {
                    "type": "user",
                    "isSidechain": True,
                    "message": {"role": "user", "content": "@w-cc [builder-xhigh] Build core."},
                }
            ),
            *[
                json.dumps(
                    {
                        "type": "assistant",
                        "isSidechain": True,
                        "message": {"role": "assistant", "model": "sonnet", "content": f"turn {i}"},
                    }
                )
                for i in range(50)
            ],
        ]
        cc_worker.write_text("\n".join(cc_rows) + "\n", encoding="utf-8")
        cc_cfg = RouterConfig.default("claude-code")
        res_cc_deny = decide(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "cc-sub-1",
                "transcript_path": str(cc_worker),
                "tool_name": "Edit",
                "tool_input": {"file_path": "/repo/src/core.py"},
            },
            cfg=cc_cfg,
        )
        self.assertEqual(res_cc_deny["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn(
            "worker.context_horizon_exceeded",
            res_cc_deny["hookSpecificOutput"]["permissionDecisionReason"],
        )

    def test_clean_room_red_build_audit_guard_and_audit_packet_cli(self) -> None:
        # 1. Red-build signals denied on Stage 4 clean-room audits, allowed in code spans or with [allow-red-audit].
        red_snippets = (
            "Command exited with code 1\nAudit git diff of src/parser.py.",
            "Exit code: 2\nAudit git diff of src/parser.py.",
            "FAILED (failures=3)\nAudit git diff of src/parser.py.",
            "=== 2 failed, 10 passed ===\nAudit git diff of src/parser.py.",
            "=== 10 passed, 2 failed ===\nAudit git diff of src/parser.py.",
            "=== 10 passed, 1 error ===\nAudit git diff of src/parser.py.",
            "Audit git diff of src/parser.py while tests are failing.",
            "Audit git diff of src/parser.py; build is red right now.",
        )
        for idx, snippet in enumerate(red_snippets):
            with self.subTest(red_case=idx):
                brief = f"@reviewer [cross-audit]\n{snippet}"
                exp = explain_swarm_route(
                    {"action": "add", "name": "reviewer", "model": self.models.forensic, "brief": brief}
                )
                self.assertEqual(exp.decision, "deny")
                self.assertEqual(exp.rule_id, "audit.unverified_red_build_denied")

                exp_ov = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "reviewer",
                        "model": self.models.forensic,
                        "brief": f"@reviewer [cross-audit] [allow-red-audit]\n{snippet}",
                    }
                )
                self.assertEqual(exp_ov.decision, "allow")

        # "=== 10 passed, 0 failed ===" must NOT trigger red-build audit block OR 1-strike worker failure escalation!
        exp_zero_failed = explain_swarm_route(
            {
                "action": "add",
                "name": "reviewer",
                "model": self.models.forensic,
                "brief": "@reviewer [cross-audit]\nAudit git diff of src/parser.py.\n=== 10 passed, 0 failed ===",
            }
        )
        self.assertEqual(exp_zero_failed.decision, "allow")

        w_zero_tr = self.tmp_dir / "w_zero_failed.jsonl"
        w_zero_tr.write_text(
            "\n".join(
                [
                    json.dumps(
                        {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "<swarm_worker> @w [builder-high]"}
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
                            "content": "=== 10 passed, 0 failed in 0.4s ===",
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": self.models.builder_high,
                    "conversationId": "w-zero-fail",
                    "transcriptPath": str(w_zero_tr),
                    "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
                }
            ),
            {"decision": "allow"},
        )

        # "=== 10 passed, 2 failed ===" DOES trigger 1-strike worker failure escalation.
        w_two_tr = self.tmp_dir / "w_two_failed.jsonl"
        w_two_tr.write_text(
            "\n".join(
                [
                    json.dumps(
                        {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "<swarm_worker> @w [builder-high]"}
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
                            "content": "=== 10 passed, 2 failed in 0.4s ===",
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        res_two = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_high,
                "conversationId": "w-two-fail",
                "transcriptPath": str(w_two_tr),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/parser.py"}},
            }
        )
        self.assertEqual(res_two["decision"], "deny")
        self.assertTrue(set(res_two.keys()).issubset({"decision", "reason", "overwrite"}))
        self.assertIn("[trajectory.escalate_to_xhigh]", res_two["reason"])

        # Backticked/fenced failure patterns do not false-positive.
        safe_brief = (
            "@reviewer [cross-audit]\nAudit git diff of src/alloy.py; verify regex matches "
            "`Command exited with code 1` and:\n```text\nFAILED (failures=1)\n```\n"
        )
        exp_safe = explain_swarm_route(
            {"action": "add", "name": "reviewer", "model": self.models.forensic, "brief": safe_brief}
        )
        self.assertEqual(exp_safe.decision, "allow")

        # 2. build_audit_packet & --audit-packet CLI on a real temporary git repo.
        repo = self.tmp_dir / "packet_repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)

        mod_py = repo / "engine.py"
        mod_py.write_text(
            "def untouched():\n"
            "    return 0\n\n"
            "def compute(x):\n"
            "    return x + 1\n\n"
            "class Solver:\n"
            "    def run(self, v):\n"
            "        return v * 2\n\n"
            "class Box:\n"
            "    @staticmethod\n"
            "    def prop():\n"
            "        return 1\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "engine.py"], cwd=str(repo), check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)

        # Modify compute(), Solver.run(), and ONLY the decorator on Box.prop(); add untracked helper.py and spec.md.
        mod_py.write_text(
            "def untouched():\n"
            "    return 0\n\n"
            "def compute(x):\n"
            "    return x + 2\n\n"
            "class Solver:\n"
            "    def run(self, v):\n"
            "        return v * 3\n\n"
            "class Box:\n"
            "    @classmethod\n"
            "    def prop(cls):\n"
            "        return 1\n",
            encoding="utf-8",
        )
        (repo / "helper.py").write_text("def new_helper():\n    return 42\n", encoding="utf-8")
        spec_file = repo / "SPEC.md"
        spec_file.write_text("# Locked Spec\n- compute(x) returns x + 2\n", encoding="utf-8")

        pkt = build_audit_packet(
            cwd=repo,
            base_ref="HEAD",
            spec_path=spec_file,
            max_diff_chars=120,
            verify_cmd=f'"{sys.executable}" -c "print(\'ALL_OK\')"',
        )
        self.assertIsInstance(pkt, AuditPacket)
        self.assertIn("engine.py", pkt.changed_files)
        self.assertIn("helper.py", pkt.changed_files)
        self.assertEqual(pkt.changed_symbols["engine.py"], ("compute", "Solver.run", "Box.prop"))
        self.assertEqual(pkt.changed_symbols["helper.py"], ("new_helper",))
        self.assertTrue(pkt.diff_truncated)
        self.assertLessEqual(len(pkt.diff_excerpt), 120)
        self.assertTrue(pkt.verify_passed)
        self.assertIn("ALL_OK", pkt.verify_output)
        self.assertIn("compute(x) returns x + 2", pkt.spec_excerpt)

        rendered = format_audit_packet(pkt)
        self.assertNotIn("\u2014", rendered)
        self.assertNotIn("Builder rationale:", rendered)
        # Passing rendered packet passes clean-room Stage 4 audit dispatch cleanly!
        exp_pkt_audit = explain_swarm_route(
            {
                "action": "add",
                "name": "stage4-audit",
                "model": self.models.architect,
                "brief": f"@stage4-audit [architect]\nAudit diff:\n{rendered}",
            }
        )
        self.assertEqual(exp_pkt_audit.decision, "allow")

        # Failing rendered audit packet MUST be blocked by audit.unverified_red_build_denied!
        pkt_fail = build_audit_packet(
            cwd=repo,
            base_ref="HEAD",
            verify_cmd=f'"{sys.executable}" -c "import sys; print(\'boom\'); sys.exit(1)"',
        )
        self.assertFalse(pkt_fail.verify_passed)
        self.assertIn("boom", pkt_fail.verify_output)
        rendered_fail = format_audit_packet(pkt_fail)
        exp_pkt_fail = explain_swarm_route(
            {
                "action": "add",
                "name": "stage4-audit",
                "model": self.models.architect,
                "brief": f"@stage4-audit [architect]\nAudit diff:\n{rendered_fail}",
            }
        )
        self.assertEqual(exp_pkt_fail.decision, "deny")
        self.assertEqual(exp_pkt_fail.rule_id, "audit.unverified_red_build_denied")

        # CLI --audit-packet --json returns 0 on passing verify-cmd and 1 on failing verify-cmd.
        buf_ok = io.StringIO()
        with redirect_stdout(buf_ok):
            rc_ok = main(
                [
                    "--audit-packet",
                    "--cwd",
                    str(repo),
                    "--spec",
                    str(spec_file),
                    "--verify-cmd",
                    f'"{sys.executable}" -c "print(\'PASS\')"',
                    "--json",
                ]
            )
        self.assertEqual(rc_ok, 0)
        parsed = json.loads(buf_ok.getvalue())
        self.assertTrue(parsed["verify_passed"])
        self.assertEqual(parsed["changed_symbols"]["engine.py"], ["compute", "Solver.run", "Box.prop"])

        buf_fail = io.StringIO()
        with redirect_stdout(buf_fail):
            rc_fail = main(
                [
                    "--audit-packet",
                    "--cwd",
                    str(repo),
                    "--verify-cmd",
                    f'"{sys.executable}" -c "import sys; sys.exit(1)"',
                ]
            )
        self.assertEqual(rc_fail, 1)
        self.assertIn("Verification: FAIL", buf_fail.getvalue())

    def test_replay_simulates_all_five_v023_hazards_read_only(self) -> None:
        replay_dir = self.tmp_dir / "v023_replay"
        replay_dir.mkdir()

        # 1. Heavy AGY Architect parent: 13 reads + scout dispatch + polling monitor + red-build audit + polling schedule.
        pad = json.dumps({"step_index": 0, "type": "GENERIC", "content": "x" * 260_000})
        parent_rows = [
            pad,
            json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": iso_utc(self.t0), "content": "Work."}),
            json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-carbon-high",
                    "created_at": iso_utc(self.t0 + 1),
                    "tool_calls": [
                        *[{"name": "read_file", "args": {"Path": f"/repo/f_{i}.py"}} for i in range(13)],
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "repo-scout",
                                "brief": "@repo-scout [scout]\nMap src/.",
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "swarm-monitor",
                                "brief": "Poll board every 5m.",
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "red-audit",
                                "model": self.models.architect,
                                "brief": "@red-audit [architect]\nAudit git diff; Command exited with code 1.",
                            },
                        },
                        {
                            "name": "schedule",
                            "args": {"DurationSeconds": 120, "Prompt": "Poll worker"},
                        },
                    ],
                }
            ),
        ]
        # 2. Heavy AGY Executor parent: 9 ops -> 1 parent_executor_drift_blocks.
        exec_rows = [
            pad,
            json.dumps({"step_index": 1, "type": "USER_INPUT", "created_at": iso_utc(self.t0), "content": "Run."}),
            json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-hydrogen-high",
                    "created_at": iso_utc(self.t0 + 1),
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": f"echo {i}"}} for i in range(9)
                    ],
                }
            ),
        ]
        # 3. 50-turn worker: 50th turn edit -> 1 worker_horizon_cap_blocks.
        worker_rows = [
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "model": self.models.builder_xhigh,
                    "content": "<swarm_worker> @w-long [builder-xhigh] Implement module.",
                }
            ),
            *[
                json.dumps(
                    {
                        "step_index": i + 1,
                        "type": "PLANNER_RESPONSE",
                        "model": self.models.builder_xhigh,
                        "tool_calls": (
                            [{"name": "edit_file", "args": {"Path": "/repo/src/a.py"}}] if i == 49 else []
                        ),
                    }
                )
                for i in range(50)
            ],
        ]

        (replay_dir / "parent.jsonl").write_text("\n".join(parent_rows) + "\n", encoding="utf-8")
        (replay_dir / "executor.jsonl").write_text("\n".join(exec_rows) + "\n", encoding="utf-8")
        (replay_dir / "worker.jsonl").write_text("\n".join(worker_rows) + "\n", encoding="utf-8")

        with (
            mock.patch("model_router.quota.read_quota_cache", side_effect=AssertionError("disk read")),
            mock.patch("model_router.quota.atomic_write_json", side_effect=AssertionError("disk write")),
        ):
            summary = replay_transcripts(replay_dir)

        self.assertEqual(summary.role_slot_counts["builder_high"], 1)
        self.assertEqual(summary.prevented_hazards["polling_monitor_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["clean_room_audit_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["parent_scout_offload_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["parent_executor_drift_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["polling_schedule_blocks"], 1)
        self.assertEqual(summary.prevented_hazards["worker_horizon_cap_blocks"], 1)
        self.assertEqual(summary.rule_counts["scout.tag_high"], 1)
        self.assertEqual(summary.rule_counts["swarm.polling_monitor_denied"], 1)
        self.assertEqual(summary.rule_counts["audit.unverified_red_build_denied"], 1)
        self.assertEqual(summary.rule_counts["parent.scout_offload_required"], 1)
        self.assertEqual(summary.rule_counts["executor.parent_drift_denied"], 1)
        self.assertEqual(summary.rule_counts["executor.polling_schedule_denied"], 1)
        self.assertEqual(summary.rule_counts["worker.context_horizon_exceeded"], 1)

    def test_hot_path_lazy_pep562_exports_keep_replay_and_audit_packet_unloaded(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC_DIR)
        probe_cli = (
            "import json, sys; "
            "from model_router.cli import decide; "
            "decide({'hookEventName':'PreToolUse','modelName':'orchestrator (carbon)',"
            "'toolCall':{'name':'swarm','args':{'action':'add','name':'commit-crew','brief':'git commit'}}}); "
            "loaded = sorted(m for m in sys.modules if m in ('model_router.audit_packet', 'model_router.replay')); "
            "import model_router; "
            "has_lazy = callable(model_router.build_audit_packet) and callable(model_router.replay_transcripts); "
            "loaded_after = sorted(m for m in sys.modules if m in ('model_router.audit_packet', 'model_router.replay')); "
            "print(json.dumps({'before': loaded, 'has_lazy': has_lazy, 'after': loaded_after}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe_cli],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["before"], [])
        self.assertTrue(data["has_lazy"])
        self.assertEqual(data["after"], ["model_router.audit_packet", "model_router.replay"])

        probe_hook = (
            "import importlib.util, json, sys; "
            f"spec = importlib.util.spec_from_file_location('hook_mod', {str(HOOK_PATH)!r}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod); "
            "loaded = sorted(m for m in sys.modules if m in ('model_router.audit_packet', 'model_router.replay')); "
            "has_lazy = callable(mod.build_audit_packet) and callable(mod.replay_transcripts); "
            "print(json.dumps({'before': loaded, 'has_lazy': has_lazy}))"
        )
        proc_hook = subprocess.run(
            [sys.executable, "-c", probe_hook],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        hook_data = json.loads(proc_hook.stdout.strip())
        self.assertEqual(hook_data["before"], [])
        self.assertTrue(hook_data["has_lazy"])


if __name__ == "__main__":
    unittest.main()
