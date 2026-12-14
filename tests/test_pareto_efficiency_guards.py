"""Tests for v0.2.3/v0.2.4 Pareto-efficiency and spec-audit convergence guards."""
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
from eutectic import (
    SPEC_AUDIT_OVERRIDE_FLAGS,
    AuditPacket,
    RouterConfig,
    build_audit_packet,
    decide,
    explain_swarm_route,
    format_audit_packet,
    infer_transcript_model,
    is_doc_only_revision_dispatch,
    is_parent_executor,
    is_spec_only_audit_dispatch,
    is_substantive_builder_task,
    load_config,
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

        # [scout] records role_class="tier_c" in worker_roster.json and does NOT reset prose_audit_rounds.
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

        # Read-only [scout] does NOT reset prose_audit_rounds -> 3rd Architect audit overflows to Forensic.
        exp_arch_after_scout = explain_swarm_route(
            {"action": "add", "name": "arch-3", "model": self.models.architect, "brief": audit_brief},
            conv_id=conv,
        )
        self.assertEqual(exp_arch_after_scout.rule_id, "carbon.prose_audit_cap_redirect")
        self.assertEqual(exp_arch_after_scout.overwrite_model, self.models.forensic)

        # Intervening code-mutating Builder resets prose_audit_rounds -> Architect allowed again.
        exp_code = explain_swarm_route(
            {
                "action": "add",
                "name": "core-builder",
                "brief": "@core-builder [builder]\nImplement parser updates in src/parser.py.",
            },
            conv_id=conv,
        )
        self.assertEqual(exp_code.decision, "allow")
        exp_arch_after_code = explain_swarm_route(
            {"action": "add", "name": "arch-4", "model": self.models.architect, "brief": audit_brief},
            conv_id=conv,
        )
        self.assertEqual(exp_arch_after_code.rule_id, "carbon.explicit_authorized")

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
        with mock.patch("eutectic.guards.atomic_write_json") as mock_write:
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
        with mock.patch("eutectic.guards.atomic_write_json") as mock_write:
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
        for exempt_path in (
            "/repo/.gemini/rules.md",
            "/tmp/brain/conv/spec.md",
            "/repo/.agents/eutectic.json",
            "/repo/.agents/model-router.json",
            "/repo/.agents/alloy.json",
        ):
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

        with mock.patch("eutectic.guards.atomic_write_json") as mock_write:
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

        # [allow-long-worker] grants a monotonic +25 turn extension that survives follow-up @mentions
        # omitting the tag, and still denies once the bounded 75-turn extension is exhausted.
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

        rows_followup = [
            *rows_override,
            json.dumps({"step_index": 52, "type": "SYSTEM_MESSAGE", "content": "@w-xhigh next task"}),
        ]
        self.transcript_full_path.write_text("\n".join(rows_followup) + "\n", encoding="utf-8")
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

        rows_exhausted = [
            *rows_followup,
            *[
                json.dumps({"step_index": 53 + i, "type": "PLANNER_RESPONSE", "content": f"step {50 + i}"})
                for i in range(25)
            ],
        ]
        self.transcript_full_path.write_text("\n".join(rows_exhausted) + "\n", encoding="utf-8")
        res_exhausted = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": self.models.builder_xhigh,
                "conversationId": "w-horizon",
                "transcriptPath": str(self.transcript_path),
                "toolCall": {"name": "edit_file", "args": {"Path": "/repo/src/core.py"}},
            }
        )
        self.assertEqual(res_exhausted["decision"], "deny")
        self.assertTrue(set(res_exhausted.keys()).issubset({"decision", "reason", "overwrite"}))
        self.assertIn("[worker.context_horizon_exceeded]", res_exhausted["reason"])
        self.assertIn("75", res_exhausted["reason"])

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
            mock.patch("eutectic.quota.read_quota_cache", side_effect=AssertionError("disk read")),
            mock.patch("eutectic.quota.atomic_write_json", side_effect=AssertionError("disk write")),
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
            "from eutectic.cli import decide; "
            "decide({'hookEventName':'PreToolUse','modelName':'orchestrator (carbon)',"
            "'toolCall':{'name':'swarm','args':{'action':'add','name':'commit-crew','brief':'git commit'}}}); "
            "loaded = sorted(m for m in sys.modules if m in ('eutectic.audit_packet', 'eutectic.replay')); "
            "import eutectic; "
            "has_lazy = callable(eutectic.build_audit_packet) and callable(eutectic.replay_transcripts); "
            "loaded_after = sorted(m for m in sys.modules if m in ('eutectic.audit_packet', 'eutectic.replay')); "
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
        self.assertEqual(data["after"], ["eutectic.audit_packet", "eutectic.replay"])

        probe_hook = (
            "import importlib.util, json, sys; "
            f"spec = importlib.util.spec_from_file_location('hook_mod', {str(HOOK_PATH)!r}); "
            "mod = importlib.util.module_from_spec(spec); "
            "spec.loader.exec_module(mod); "
            "loaded = sorted(m for m in sys.modules if m in ('eutectic.audit_packet', 'eutectic.replay')); "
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

    def test_pre_build_spec_audit_convergence_cap_and_doc_only_non_reset(self) -> None:
        cfg = RouterConfig.default()
        self.assertEqual(SPEC_AUDIT_OVERRIDE_FLAGS, frozenset({"[allow-spec-audit]"}))
        self.assertEqual(cfg.thresholds.max_spec_audit_rounds, 2)

        # 1. Direct classifier checks for is_doc_only_revision_dispatch.
        doc_only_cases = (
            ("repo-scout", "@repo-scout [scout]\nMap src/ modules.", {"[scout]"}, "scout.tag_high"),
            ("research-xray", "@research-xray [builder-research]\nInspect OOS slices.", {"[builder-research]"}, ""),
            ("neon-dyad", "@neon-dyad [neon-dyad]\nFalsify hypothesis.", {"[neon-dyad]"}, ""),
            ("spec-editor", "Make zero edits to src/, tests/, or configs/.", {"[builder-xhigh]"}, ""),
            ("spec-editor", "Keep zero edits to `src/` while updating notes.", {"[builder]"}, ""),
            ("spec-editor", "Make 0 edits outside the spec document.", {"[builder]"}, ""),
            ("builder-doc-scope", "zero edits outside docs/spec.md", {"[builder]"}, ""),
            ("spec-editor", "Do not modify any tracked files in src/ or tests/.", {"[builder]"}, ""),
            ("spec-editor", "Must not touch .py files in this revision pass.", {"[builder]"}, ""),
            ("spec-editor", "Write only docs/locked_spec.md with finalized equations.", {"[builder]"}, ""),
            ("builder-spec-rev", "@builder-spec-rev [builder-xhigh]\nRevise specification.", {"[builder-xhigh]"}, ""),
            ("builder-spec-rev2", "@builder-spec-rev2 [builder]\nPatch plan details.", {"[builder]"}, ""),
            ("plan-update", "Sync design plan sections.", set(), ""),
        )
        for name, brief, tags, rid in doc_only_cases:
            with self.subTest(doc_only=name, brief=brief[:32]):
                self.assertTrue(is_doc_only_revision_dispatch(name, brief, tags, rid))

        # Code-mutating builders and explicit [architect-build] are NOT doc-only.
        self.assertFalse(
            is_doc_only_revision_dispatch(
                "core-builder",
                "@core-builder [builder-xhigh]\nImplement solver in src/solver.py and tests/test_solver.py.",
                {"[builder-xhigh]"},
                "neon.tag_xhigh",
            )
        )
        self.assertFalse(
            is_doc_only_revision_dispatch(
                "spec-rev",
                "@spec-rev [architect-build]\nImplement changes.",
                {"[architect-build]"},
                "carbon.explicit_authorized",
            )
        )

        # 2. Direct classifier checks for is_spec_only_audit_dispatch.
        spec_audit_cases = (
            (
                "spec-cross-audit-1",
                "@spec-cross-audit-1 [cross-audit]\nAudit mathematical invariants; do NOT call edit_file.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
            (
                "spec-review-2",
                "@spec-review-2 [architect]\nReview causal assumptions; do NOT call edit_file.",
                {"[architect]"},
                self.models.architect.lower(),
            ),
            (
                "reviewer",
                "@reviewer [cross-audit]\nRun specification cross-audit on docs/plan.md.",
                {"[cross-audit]"},
                "",
            ),
            (
                "reviewer",
                "@reviewer [architect]\nAudit of docs/locked_spec.md before Stage 2 build.",
                {"[architect]"},
                self.models.architect.lower(),
            ),
            (
                "reviewer",
                "@reviewer [cross-audit]\nAudit the docs/module_spec_v2.md document.",
                {"[cross-audit]"},
                "",
            ),
            (
                "spec-cross-audit-3",
                "[cross-audit] Perform a clean-room specification cross-audit of "
                "docs/specs/locked_spec.md and verify call-site signatures in src/foo.py.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
            (
                "cross-audit-3",
                "[cross-audit] Audit docs/specs/locked_spec.md against src/foo.py.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
            (
                "spec-cross-audit-4",
                "[cross-audit] Re-verify §3.2 equations after revision 3 (read src/foo.py for context).",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
        )
        for name, brief, tags, req_low in spec_audit_cases:
            with self.subTest(spec_audit=name, brief=brief[:36]):
                self.assertTrue(is_spec_only_audit_dispatch(name, brief, tags, req_low, cfg))

        # Stage 4 post-build git diff / --audit-packet dispatches are NOT spec-only audits.
        stage4_diff_cases = (
            (
                "stage4-audit",
                "@stage4-audit [cross-audit]\nAudit git diff of src/parser.py against docs/locked_spec.md.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
            (
                "arch-audit",
                "@arch-audit [architect]\nAudit frozen git diff against docs/spec.md; do NOT call edit_file.",
                {"[architect]"},
                self.models.architect.lower(),
            ),
            (
                "spec-cross-audit",
                "@spec-cross-audit [cross-audit]\nReview --audit-packet output against docs/locked_spec.md.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
            (
                "gate-audit",
                "@gate-audit [architect]\nAudit frozen build of src/engine.py against spec.md.",
                {"[architect]"},
                self.models.architect.lower(),
            ),
            (
                "spec-audit-3",
                "[cross-audit] Audit src/foo.py against locked_spec.md.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
            (
                "router-audit-4",
                "[cross-audit] Perform a Stage 4 audit of git -C /repo diff.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
            (
                "spec-audit-4",
                "[cross-audit] Perform a Stage 4 audit of git -C /repo diff.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
        )
        for name, brief, tags, req_low in stage4_diff_cases:
            with self.subTest(stage4_diff=name, brief=brief[:36]):
                self.assertFalse(is_spec_only_audit_dispatch(name, brief, tags, req_low, cfg))

        # 3. End-to-end ping-pong under healthy Forensic AND exhausted Architect fallback.
        for mode, claude_q, expect_rule, expect_model in (
            ("forensic", 0.60, "cross_audit.forensic", self.models.forensic),
            ("architect_fallback", 0.0, "cross_audit.dyad_fallback", self.models.architect),
        ):
            with self.subTest(mode=mode):
                conv = f"conv-spec-cap-{mode}"
                spec_brief = (
                    "@spec-cross-audit [cross-audit]\n"
                    "Audit non-mechanical causal invariants in docs/locked_spec.md; do NOT call edit_file."
                )

                # Round 1 allowed -> spec_count == 1.
                exp1 = explain_swarm_route(
                    {"action": "add", "name": "spec-cross-audit-1", "model": "", "brief": spec_brief},
                    claude_quota_override=claude_q,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp1.decision, "allow")
                self.assertEqual(exp1.rule_id, expect_rule)
                self.assertEqual(exp1.effective_model, expect_model)
                st1 = json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
                self.assertEqual(st1[conv]["spec_count"], 1)

                # Doc-only builder, [scout], and [builder-research] MUST NOT reset spec_count.
                non_reset_workers = (
                    (
                        "builder-spec-rev1",
                        "@builder-spec-rev1 [builder-xhigh]\n"
                        "Update docs/locked_spec.md. Make zero edits to src/, tests/, or configs/.",
                    ),
                    ("repo-scout", "@repo-scout [scout]\nProduce structural digest of src/."),
                    (
                        "research-xray",
                        "@research-xray [builder-research]\nInspect call graph and OOS slices.",
                    ),
                )
                for w_name, w_brief in non_reset_workers:
                    exp_nr = explain_swarm_route(
                        {"action": "add", "name": w_name, "brief": w_brief},
                        claude_quota_override=claude_q,
                        gemini_quota_override=0.90,
                        conv_id=conv,
                    )
                    self.assertEqual(exp_nr.decision, "allow")
                st_after_nr = json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
                self.assertEqual(st_after_nr[conv]["spec_count"], 1)

                # Round 2 allowed -> spec_count == 2.
                exp2 = explain_swarm_route(
                    {"action": "add", "name": "spec-cross-audit-2", "model": "", "brief": spec_brief},
                    claude_quota_override=claude_q,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp2.decision, "allow")
                self.assertEqual(exp2.rule_id, expect_rule)
                st2 = json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
                self.assertEqual(st2[conv]["spec_count"], 2)

                # Another doc-only builder revision still does not reset spec_count.
                explain_swarm_route(
                    {
                        "action": "add",
                        "name": "builder-spec-rev2",
                        "brief": "@builder-spec-rev2 [builder]\nWrite only docs/locked_spec.md.",
                    },
                    claude_quota_override=claude_q,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )

                # Round 3 DENIED with audit.spec_audit_loop_denied and ZERO state mutation on deny!
                before_prose = self.prose_rounds_path.read_text(encoding="utf-8")
                before_roster = self.roster_state_path.read_text(encoding="utf-8")
                with mock.patch("eutectic.alloy.atomic_write_json") as mock_write:
                    exp3 = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "spec-cross-audit-3",
                            "model": "",
                            "brief": spec_brief,
                        },
                        claude_quota_override=claude_q,
                        gemini_quota_override=0.90,
                        conv_id=conv,
                    )
                    self.assertEqual(exp3.decision, "deny")
                    self.assertEqual(exp3.rule_id, "audit.spec_audit_loop_denied")
                    self.assertIn("max_spec_audit_rounds=2", exp3.reason)
                    self.assertIn("[allow-spec-audit]", exp3.reason)
                    mock_write.assert_not_called()
                self.assertEqual(self.prose_rounds_path.read_text(encoding="utf-8"), before_prose)
                self.assertEqual(self.roster_state_path.read_text(encoding="utf-8"), before_roster)

                # Stage 4 post-build git diff / --audit-packet dispatches stay allowed even at spec_count=2.
                exp_s4_cross = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "stage4-cross",
                        "model": "",
                        "brief": (
                            "@stage4-cross [cross-audit]\n"
                            "Audit git diff of src/engine.py against docs/locked_spec.md; do NOT call edit_file."
                        ),
                    },
                    claude_quota_override=claude_q,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp_s4_cross.decision, "allow")
                self.assertNotEqual(exp_s4_cross.rule_id, "audit.spec_audit_loop_denied")

                exp_s4_pkt = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "spec-cross-audit-pkt",
                        "model": self.models.architect,
                        "brief": (
                            "@spec-cross-audit-pkt [architect]\n"
                            "Audit --audit-packet diff against docs/locked_spec.md; do NOT call edit_file."
                        ),
                    },
                    claude_quota_override=claude_q,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp_s4_pkt.decision, "allow")
                self.assertNotEqual(exp_s4_pkt.rule_id, "audit.spec_audit_loop_denied")

                # [allow-spec-audit] overrides in worker header and turn input.
                exp_ov_hdr = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "spec-cross-audit-ov1",
                        "model": "",
                        "brief": f"@spec-cross-audit-ov1 [cross-audit] [allow-spec-audit]\n{spec_brief}",
                    },
                    claude_quota_override=claude_q,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp_ov_hdr.decision, "allow")

                exp_ov_turn = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "spec-cross-audit-ov2",
                        "model": "",
                        "brief": spec_brief,
                    },
                    last_input="[allow-spec-audit] one extra spec check",
                    claude_quota_override=claude_q,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp_ov_turn.decision, "allow")

                # Intervening code-mutating Builder resets BOTH count=0 and spec_count=0!
                exp_code_build = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "core-builder",
                        "brief": (
                            "@core-builder [builder-xhigh]\n"
                            "Implement locked spec in src/engine.py and tests/test_engine.py."
                        ),
                    },
                    claude_quota_override=claude_q,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp_code_build.decision, "allow")
                st_reset = json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
                self.assertEqual(st_reset[conv]["count"], 0)
                self.assertEqual(st_reset[conv]["spec_count"], 0)

                # Subsequent spec audit allowed again with spec_count=1.
                exp_after_reset = explain_swarm_route(
                    {"action": "add", "name": "spec-cross-audit-4", "model": "", "brief": spec_brief},
                    claude_quota_override=claude_q,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp_after_reset.decision, "allow")
                self.assertEqual(exp_after_reset.rule_id, expect_rule)
                st_post = json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
                self.assertEqual(st_post[conv]["spec_count"], 1)

        # 4. JSON thresholds.max_spec_audit_rounds override (cap=1 denies on 2nd; cap=0 disables).
        cfg_file_1 = self.tmp_dir / "spec_cap_1.json"
        cfg_file_1.write_text(json.dumps({"thresholds": {"max_spec_audit_rounds": 1}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(cfg_file_1)}):
            cfg1 = load_config()
        self.assertEqual(cfg1.thresholds.max_spec_audit_rounds, 1)
        self.assertEqual(cfg1.config_warnings, ())
        spec_brief_c = "@spec-cross-audit [cross-audit]\nAudit docs/locked_spec.md; do NOT call edit_file."
        self.assertEqual(
            explain_swarm_route(
                {"action": "add", "name": "spec-cross-audit-1", "brief": spec_brief_c},
                cfg=cfg1,
                conv_id="conv-spec-cap1",
            ).decision,
            "allow",
        )
        exp_c2 = explain_swarm_route(
            {"action": "add", "name": "spec-cross-audit-2", "brief": spec_brief_c},
            cfg=cfg1,
            conv_id="conv-spec-cap1",
        )
        self.assertEqual(exp_c2.decision, "deny")
        self.assertEqual(exp_c2.rule_id, "audit.spec_audit_loop_denied")

        cfg0 = dc_replace(cfg, thresholds=dc_replace(cfg.thresholds, max_spec_audit_rounds=0))
        self.assertEqual(
            explain_swarm_route(
                {"action": "add", "name": "spec-cross-audit-3", "brief": spec_brief_c},
                cfg=cfg0,
                conv_id="conv-spec-cap1",
            ).decision,
            "allow",
        )

    def test_negative_constraint_code_builds_reset_audit_counters(self) -> None:
        negative_constraint_code_briefs = (
            (
                "builder-neg-fixtures",
                "@builder-neg-fixtures [builder-xhigh]\n"
                "Implement classifier updates in src/eutectic/alloy.py. Do not modify tests/fixtures.",
                {"[builder-xhigh]"},
            ),
            (
                "builder-neg-configs",
                "@builder-neg-configs [builder-xhigh]\n"
                "Fix routing behavior in src/eutectic/alloy.py; do not change configs/.",
                {"[builder-xhigh]"},
            ),
            (
                "builder-neg-legacy",
                "@builder-neg-legacy [builder-xhigh]\n"
                "Patch helper in src/eutectic/alloy.py and tests/test_pareto_efficiency_guards.py; "
                "never touch src/legacy/.",
                {"[builder-xhigh]"},
            ),
            (
                "builder-impl-spec-no-path",
                "[builder] Implement locked_spec.md. Do not modify tests/fixtures.",
                {"[builder]"},
            ),
            (
                "builder-est-no-configs",
                "[builder] Build the new estimator. Do not change configs/.",
                {"[builder]"},
            ),
            (
                "builder-est-no-legacy",
                "[builder] Build the new estimator. Never touch src/legacy/.",
                {"[builder]"},
            ),
            (
                "builder-outside-core",
                "[builder] Fix the bug. Do not modify any .py files outside src/core/.",
                {"[builder]"},
            ),
        )
        for idx, (w_name, w_brief, w_tags) in enumerate(negative_constraint_code_briefs, start=1):
            with self.subTest(neg_constraint_code_build=w_name):
                self.assertFalse(
                    is_doc_only_revision_dispatch(w_name, w_brief, w_tags, "neon.tag_xhigh")
                )
                conv_neg = f"conv-neg-reset-{idx}"
                self.prose_rounds_path.write_text(
                    json.dumps({conv_neg: {"count": 2, "spec_count": 2, "ts": self.t0}}),
                    encoding="utf-8",
                )
                exp_build = explain_swarm_route(
                    {"action": "add", "name": w_name, "brief": w_brief},
                    claude_quota_override=0.60,
                    gemini_quota_override=0.90,
                    conv_id=conv_neg,
                    now=self.t0 + 1.0,
                )
                self.assertEqual(exp_build.decision, "allow")
                st_neg = json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
                self.assertEqual(st_neg[conv_neg]["count"], 0)
                self.assertEqual(st_neg[conv_neg]["spec_count"], 0)

        # Broad code freezes and doc-only briefs still remain doc-only and do NOT reset count/spec_count.
        broad_freeze_doc_only_briefs = (
            (
                "spec-editor-zero-edits",
                "Make zero edits to src/, tests/, or configs/.",
                {"[builder-xhigh]"},
            ),
            (
                "spec-editor-zero-edits-tagged",
                "[builder] Make zero edits to src/, tests/, or configs/.",
                {"[builder]"},
            ),
            (
                "spec-editor-write-only-md",
                "[builder] Write only docs/spec.md; do not edit any .py files.",
                {"[builder]"},
            ),
            (
                "spec-editor-fix-broad-freeze",
                "[builder] Fix equations in docs/spec.md. Make zero edits to src/, tests/, or configs/.",
                {"[builder]"},
            ),
            (
                "builder-spec-rev",
                "@builder-spec-rev [builder]\nImplement spec table updates.",
                {"[builder]"},
            ),
            (
                "spec-editor",
                "Update docs/locked_spec.md. Do not edit src/foo.py or modify tests/bar.py.",
                {"[builder]"},
            ),
            (
                "builder-outside-doc",
                "[builder] Fix equations in docs/spec.md. Make zero edits outside docs/spec.md.",
                {"[builder]"},
            ),
        )
        for idx, (w_name, w_brief, w_tags) in enumerate(broad_freeze_doc_only_briefs, start=1):
            with self.subTest(doc_only_non_reset=w_name):
                self.assertTrue(is_doc_only_revision_dispatch(w_name, w_brief, w_tags, ""))
                conv_doc = f"conv-doc-nonreset-{idx}"
                self.prose_rounds_path.write_text(
                    json.dumps({conv_doc: {"count": 2, "spec_count": 2, "ts": self.t0}}),
                    encoding="utf-8",
                )
                exp_doc = explain_swarm_route(
                    {"action": "add", "name": w_name, "brief": w_brief},
                    claude_quota_override=0.60,
                    gemini_quota_override=0.90,
                    conv_id=conv_doc,
                    now=self.t0 + 1.0,
                )
                self.assertEqual(exp_doc.decision, "allow")
                st_doc = json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
                self.assertEqual(st_doc[conv_doc]["count"], 2)
                self.assertEqual(st_doc[conv_doc]["spec_count"], 2)

    def test_post_build_implementation_audit_not_classified_as_spec_only(self) -> None:
        cfg = RouterConfig.default()
        impl_brief = (
            "[cross-audit] Audit the implementation of locked_spec.md "
            "in src/eutectic/alloy.py (tests green)."
        )
        post_build_cases = (
            ("stage4-impl-audit", impl_brief, {"[cross-audit]"}, self.models.forensic.lower()),
            ("spec-cross-audit", impl_brief, {"[cross-audit]"}, self.models.forensic.lower()),
            (
                "reviewer",
                "[cross-audit] Audit src/eutectic/alloy.py against docs/locked_spec.md.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
            (
                "reviewer",
                "[cross-audit] Audit the patch diff against docs/locked_spec.md.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
            ),
        )
        for name, brief, tags, req_low in post_build_cases:
            with self.subTest(post_build_audit=name, brief=brief[:40]):
                self.assertFalse(is_spec_only_audit_dispatch(name, brief, tags, req_low, cfg))

        # Spec-only audit whose brief mentions code paths strictly inside negation remains spec-only.
        self.assertTrue(
            is_spec_only_audit_dispatch(
                "reviewer",
                "@reviewer [cross-audit]\nAudit docs/locked_spec.md. Do not edit src/foo.py or tests/.",
                {"[cross-audit]"},
                self.models.forensic.lower(),
                cfg,
            )
        )

        # Allowed even when spec_count >= 2 (cap reached).
        conv = "conv-post-build-impl-audit"
        self.prose_rounds_path.write_text(
            json.dumps({conv: {"count": 1, "spec_count": 2, "ts": self.t0}}),
            encoding="utf-8",
        )
        exp_impl = explain_swarm_route(
            {"action": "add", "name": "stage4-impl-audit", "model": "", "brief": impl_brief},
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
            now=self.t0 + 1.0,
        )
        self.assertEqual(exp_impl.decision, "allow")
        self.assertNotEqual(exp_impl.rule_id, "audit.spec_audit_loop_denied")

        conv_spec_named = "conv-spec-named-code-audit"
        self.prose_rounds_path.write_text(
            json.dumps({conv_spec_named: {"count": 1, "spec_count": 2, "ts": self.t0}}),
            encoding="utf-8",
        )
        exp_spec_named_code = explain_swarm_route(
            {
                "action": "add",
                "name": "spec-audit-3",
                "model": "",
                "brief": "[cross-audit] Audit src/foo.py against locked_spec.md.",
            },
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv_spec_named,
            now=self.t0 + 2.0,
        )
        self.assertEqual(exp_spec_named_code.decision, "allow")
        self.assertNotEqual(exp_spec_named_code.rule_id, "audit.spec_audit_loop_denied")

    def test_spec_audit_roster_backfill_and_read_only_replay(self) -> None:
        t0 = self.t0
        spec_brief = "@spec-cross-audit [cross-audit]\nAudit docs/locked_spec.md; do NOT call edit_file."

        # 1. Mid-flight upgrade backfill: prose_audit_rounds.json lacks "spec_count",
        #    while worker_roster.json holds 2 prior spec-cross-audit rounds + doc-only builder + scout.
        conv_bf = "conv-backfill-legacy"
        self.prose_rounds_path.write_text(
            json.dumps({conv_bf: {"count": 1, "ts": t0}}),
            encoding="utf-8",
        )
        self.roster_state_path.write_text(
            json.dumps(
                {
                    f"{conv_bf}:spec-cross-audit-1": {
                        "role_class": "auditor",
                        "brief": spec_brief,
                        "tags": ["[cross-audit]"],
                        "effective_model": self.models.forensic,
                        "ts": t0 - 300.0,
                    },
                    f"{conv_bf}:builder-spec-rev1": {
                        "role_class": "tier_b",
                        "brief": "Update docs/locked_spec.md. Make zero edits to src/, tests/, or configs/.",
                        "tags": ["[builder-xhigh]"],
                        "effective_model": self.models.builder_xhigh,
                        "ts": t0 - 200.0,
                    },
                    f"{conv_bf}:repo-scout": {
                        "role_class": "tier_c",
                        "brief": "@repo-scout [scout]\nMap src/ layout.",
                        "tags": ["[scout]"],
                        "effective_model": self.models.builder_high,
                        "ts": t0 - 150.0,
                    },
                    f"{conv_bf}:spec-cross-audit-2": {
                        "role_class": "auditor",
                        "brief": spec_brief,
                        "tags": ["[cross-audit]"],
                        "effective_model": self.models.forensic,
                        "ts": t0 - 100.0,
                    },
                }
            ),
            encoding="utf-8",
        )
        exp_bf_deny = explain_swarm_route(
            {"action": "add", "name": "spec-cross-audit-3", "brief": spec_brief},
            conv_id=conv_bf,
            now=t0,
        )
        self.assertEqual(exp_bf_deny.decision, "deny")
        self.assertEqual(exp_bf_deny.rule_id, "audit.spec_audit_loop_denied")

        # Backfill also works when prose_audit_rounds.json does not exist at all,
        # and resets to 0 when a code-mutating Builder appears later in worker_roster.json.
        self.prose_rounds_path.unlink()
        exp_no_prose_deny = explain_swarm_route(
            {"action": "add", "name": "spec-cross-audit-3", "brief": spec_brief},
            conv_id=conv_bf,
            now=t0,
        )
        self.assertEqual(exp_no_prose_deny.decision, "deny")
        self.assertEqual(exp_no_prose_deny.rule_id, "audit.spec_audit_loop_denied")

        roster_with_code = json.loads(self.roster_state_path.read_text(encoding="utf-8"))
        roster_with_code[f"{conv_bf}:core-builder"] = {
            "role_class": "tier_a",
            "brief": "@core-builder [builder-xhigh]\nImplement solver updates in src/solver.py.",
            "tags": ["[builder-xhigh]"],
            "effective_model": self.models.builder_xhigh,
            "ts": t0 - 50.0,
        }
        self.roster_state_path.write_text(json.dumps(roster_with_code), encoding="utf-8")
        exp_bf_reset = explain_swarm_route(
            {"action": "add", "name": "spec-cross-audit-3", "brief": spec_brief},
            conv_id=conv_bf,
            now=t0,
        )
        self.assertEqual(exp_bf_reset.decision, "allow")
        self.assertEqual(exp_bf_reset.rule_id, "cross_audit.forensic")

        # 2. replay_transcripts counts audit.spec_audit_loop_denied under clean_room_audit_blocks (read-only).
        replay_file = self.tmp_dir / "spec_loop_replay.jsonl"
        replay_rows = [
            json.dumps(
                {
                    "step_index": 1,
                    "type": "USER_INPUT",
                    "created_at": iso_utc(t0),
                    "content": "Lock spec and implement.",
                }
            ),
            json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "model": self.models.architect,
                    "created_at": iso_utc(t0 + 1),
                    "tool_calls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "spec-cross-audit-1",
                                "brief": spec_brief,
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "builder-spec-rev1",
                                "brief": (
                                    "@builder-spec-rev1 [builder-xhigh]\n"
                                    "Update docs/locked_spec.md. Make zero edits to src/, tests/, or configs/."
                                ),
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "spec-cross-audit-2",
                                "brief": spec_brief,
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "repo-scout",
                                "brief": "@repo-scout [scout]\nMap src/ layout.",
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "spec-cross-audit-3",
                                "brief": spec_brief,
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "core-builder",
                                "brief": "@core-builder [builder-xhigh]\nImplement changes in src/solver.py.",
                            },
                        },
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "stage4-audit",
                                "brief": (
                                    "@stage4-audit [cross-audit]\n"
                                    "Audit git diff of src/solver.py against docs/locked_spec.md."
                                ),
                            },
                        },
                    ],
                }
            ),
        ]
        replay_file.write_text("\n".join(replay_rows) + "\n", encoding="utf-8")

        with (
            mock.patch("eutectic.quota.read_quota_cache", side_effect=AssertionError("disk read")),
            mock.patch("eutectic.quota.atomic_write_json", side_effect=AssertionError("disk write")),
        ):
            summary = replay_transcripts(replay_file)

        self.assertEqual(summary.rule_counts["audit.spec_audit_loop_denied"], 1)
        self.assertEqual(summary.prevented_hazards["clean_room_audit_blocks"], 1)
        self.assertEqual(summary.rule_counts["cross_audit.forensic"], 3)

    def test_cli_module_main_entrypoint_executes_replay_json(self) -> None:
        t0 = self.t0
        spec_brief = "@spec-cross-audit [cross-audit]\nAudit docs/locked_spec.md; do NOT call edit_file."
        replay_file = self.tmp_dir / "cli_main_replay.jsonl"
        replay_rows = [
            json.dumps(
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "model": self.models.architect,
                    "created_at": iso_utc(t0),
                    "tool_calls": [
                        {"name": "swarm", "args": {"action": "add", "name": "spec-cross-audit-1", "brief": spec_brief}},
                        {"name": "swarm", "args": {"action": "add", "name": "spec-cross-audit-2", "brief": spec_brief}},
                        {"name": "swarm", "args": {"action": "add", "name": "spec-cross-audit-3", "brief": spec_brief}},
                    ],
                }
            )
        ]
        replay_file.write_text("\n".join(replay_rows) + "\n", encoding="utf-8")

        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC_DIR)
        proc = subprocess.run(
            [
                sys.executable,
                "-W",
                "error::RuntimeWarning",
                "-m",
                "eutectic.cli",
                "--replay",
                str(replay_file),
                "--json",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(proc.stderr, "")
        cli_payload = json.loads(proc.stdout)
        self.assertEqual(cli_payload["rule_counts"]["audit.spec_audit_loop_denied"], 1)
        self.assertEqual(cli_payload["prevented_hazards"]["clean_room_audit_blocks"], 1)

    def test_worktree_paths_governed_by_horizon_and_trajectory_while_brain_stays_exempt(self) -> None:
        wt_unix = "/workspace/.gemini/antigravity/worktrees/conv-1/wt-a/research/mod.py"
        wt_win = r"C:\workspace\.gemini\antigravity\worktrees\conv-1\wt-a\research\mod.py"
        brain_path = "/workspace/.gemini/antigravity/brain/conv-1/plan.json"
        gemini_cfg_path = "/workspace/.gemini/config/settings.json"

        # 1. Worker context horizon governs worktree edits at/above max_worker_turns, not brain/config paths.
        header = json.dumps(
            {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "<swarm_worker> @w-wt [builder-xhigh]"}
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

        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": self.models.builder_xhigh,
                    "conversationId": "w-wt-horizon",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "edit_file", "args": {"Path": wt_unix}},
                }
            ),
            {"decision": "allow"},
        )

        rows_51 = [
            *rows_49,
            json.dumps({"step_index": 50, "type": "PLANNER_RESPONSE", "content": "step 49"}),
            json.dumps({"step_index": 51, "type": "PLANNER_RESPONSE", "content": "step 50"}),
        ]
        self.transcript_full_path.write_text("\n".join(rows_51) + "\n", encoding="utf-8")

        for wt_path in (wt_unix, wt_win):
            with self.subTest(wt_path=wt_path):
                res_wt = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": self.models.builder_xhigh,
                        "conversationId": "w-wt-horizon",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "edit_file", "args": {"Path": wt_path}},
                    }
                )
                self.assertEqual(res_wt["decision"], "deny")
                self.assertTrue(set(res_wt.keys()).issubset({"decision", "reason", "overwrite"}))
                self.assertIn("[worker.context_horizon_exceeded]", res_wt["reason"])
                self.assertIn("post_message", res_wt["reason"])
                self.assertIn("@coordinator", res_wt["reason"])
                self.assertIn("swarm_wait", res_wt["reason"])

        for exempt_path in (brain_path, gemini_cfg_path):
            with self.subTest(exempt_path=exempt_path):
                self.assertEqual(
                    decide(
                        {
                            "hookEventName": "PreToolUse",
                            "modelName": self.models.builder_xhigh,
                            "conversationId": "w-wt-horizon",
                            "transcriptPath": str(self.transcript_path),
                            "toolCall": {"name": "write_file", "args": {"Path": exempt_path}},
                        }
                    ),
                    {"decision": "allow"},
                )

        # 2. Edit-trajectory failure-streak guard governs worktree edits, while brain stays exempt.
        wt_fail_tr = self.tmp_dir / "w_wt_fail.jsonl"
        wt_fail_tr.write_text(
            "\n".join(
                [
                    json.dumps(
                        {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "<swarm_worker> @w-wt [builder-high]"}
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
                            "content": "=== 1 failed, 4 passed in 0.2s ===",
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
                "conversationId": "w-wt-traj",
                "transcriptPath": str(wt_fail_tr),
                "toolCall": {"name": "edit_file", "args": {"Path": wt_unix}},
            }
        )
        self.assertEqual(res_traj["decision"], "deny")
        self.assertIn("[trajectory.escalate_to_xhigh]", res_traj["reason"])

        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": self.models.builder_high,
                    "conversationId": "w-wt-traj",
                    "transcriptPath": str(wt_fail_tr),
                    "toolCall": {"name": "write_file", "args": {"Path": brain_path}},
                }
            ),
            {"decision": "allow"},
        )

        # 3. Inline parent edit cap also governs worktree files while keeping brain/config exempt.
        parent_tr = self.tmp_dir / "parent_wt_edits.jsonl"
        parent_tr.write_text(
            "\n".join(
                [
                    json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "Patch files"}),
                    json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "content": "batch 1"}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        for idx in range(5):
            self.assertEqual(
                decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "conversationId": "conv-parent-wt",
                        "lastUserInput": "Patch files",
                        "transcriptPath": str(parent_tr),
                        "toolCall": {
                            "name": "edit_file",
                            "args": {"Path": f"/workspace/.gemini/antigravity/worktrees/conv-1/wt-a/research/m{idx}.py"},
                        },
                    }
                ),
                {"decision": "allow"},
            )
        res_parent_wt = decide(
            {
                "hookEventName": "PreToolUse",
                "modelName": "orchestrator (carbon)",
                "conversationId": "conv-parent-wt",
                "lastUserInput": "Patch files",
                "transcriptPath": str(parent_tr),
                "toolCall": {"name": "edit_file", "args": {"Path": wt_unix}},
            }
        )
        self.assertEqual(res_parent_wt["decision"], "deny")
        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "conv-parent-wt",
                    "lastUserInput": "Patch files",
                    "transcriptPath": str(parent_tr),
                    "toolCall": {"name": "write_file", "args": {"Path": brain_path}},
                }
            ),
            {"decision": "allow"},
        )

    def test_shell_horizon_cap_enforced_with_clean_git_handoff_exemption(self) -> None:
        header = json.dumps(
            {"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "<swarm_worker> @w-shell [builder-xhigh]"}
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

        # Under horizon (49 turns), normal python shell commands are allowed.
        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": self.models.builder_xhigh,
                    "conversationId": "w-shell-horizon",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "python3 -m unittest"}},
                }
            ),
            {"decision": "allow"},
        )

        # At/above horizon (51 turns), non-handoff shell commands and shell-chaining bypasses are denied.
        rows_51 = [
            *rows_49,
            json.dumps({"step_index": 50, "type": "PLANNER_RESPONSE", "content": "step 49"}),
            json.dumps({"step_index": 51, "type": "PLANNER_RESPONSE", "content": "step 50"}),
        ]
        self.transcript_full_path.write_text("\n".join(rows_51) + "\n", encoding="utf-8")

        denied_commands = (
            "python3 -c 'print(1)'",
            "pytest -q",
            "git status && python3 probe.py",
            "git status; python3 probe.py",
            "git status || python3 probe.py",
            "git log | python3 -c 'import sys'",
            "git status & python3 probe.py",
            "git status\npython3 probe.py",
            'git commit -m "$(python3 probe.py)"',
            'git commit -m "`python3 probe.py`"',
            'git -c core.pager="python3 probe.py" log',
            "GIT_EXTERNAL_DIFF=python3 git diff",
            "git diff --ext-diff",
            "git diff --output=/tmp/patch.py",
            "git status > /tmp/status.txt",
            "git checkout main",
            "git push origin main",
            "cd /workspace/.gemini/antigravity/worktrees/conv-1/wt-a",
        )
        for cmd in denied_commands:
            with self.subTest(denied_cmd=cmd):
                res = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": self.models.builder_xhigh,
                        "conversationId": "w-shell-horizon",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                    }
                )
                self.assertEqual(res["decision"], "deny")
                self.assertTrue(set(res.keys()).issubset({"decision", "reason", "overwrite"}))
                self.assertIn("[worker.context_horizon_exceeded]", res["reason"])
                self.assertIn("post_message", res["reason"])
                self.assertIn("@coordinator", res["reason"])
                self.assertIn("swarm_wait", res["reason"])

        # Clean read-only / commit handoff git commands remain permitted.
        allowed_handoff_commands = (
            "git status",
            "git status -s",
            "git diff",
            "git diff --stat HEAD",
            "git log -n 5 --oneline",
            "git add research/mod.py",
            'git commit -m "checkpoint: verified worktree changes"',
            'git commit -m "checkpoint: handle a && b; c > d"',
            "git commit -m 'literal $(not_executed) ok'",
            "git -C /workspace/.gemini/antigravity/worktrees/conv-1/wt-a status -s",
            'git --no-pager diff --cached',
            'git add research/mod.py && git commit -m "checkpoint"',
            'cd /workspace/.gemini/antigravity/worktrees/conv-1/wt-a && git add research/mod.py && git commit -m "checkpoint"',
        )
        for cmd in allowed_handoff_commands:
            with self.subTest(allowed_cmd=cmd):
                self.assertEqual(
                    decide(
                        {
                            "hookEventName": "PreToolUse",
                            "modelName": self.models.builder_xhigh,
                            "conversationId": "w-shell-horizon",
                            "transcriptPath": str(self.transcript_path),
                            "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                        }
                    ),
                    {"decision": "allow"},
                )

        # [allow-long-worker] override re-allows python shell commands.
        rows_override = [
            *rows_51,
            json.dumps(
                {
                    "step_index": 52,
                    "type": "SYSTEM_MESSAGE",
                    "content": "@w-shell [allow-long-worker] run final verification command",
                }
            ),
        ]
        self.transcript_full_path.write_text("\n".join(rows_override) + "\n", encoding="utf-8")
        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": self.models.builder_xhigh,
                    "conversationId": "w-shell-horizon",
                    "transcriptPath": str(self.transcript_path),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "python3 -m unittest"}},
                }
            ),
            {"decision": "allow"},
        )

        # Non-worker parent session running run_command at 55 turns is not blocked by worker horizon.
        parent_long_tr = self.tmp_dir / "parent_long.jsonl"
        parent_long_rows = [
            json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "Run probe."}),
            *[
                json.dumps({"step_index": i + 1, "type": "PLANNER_RESPONSE", "content": f"turn {i}"})
                for i in range(55)
            ],
        ]
        parent_long_tr.write_text("\n".join(parent_long_rows) + "\n", encoding="utf-8")
        self.assertEqual(
            decide(
                {
                    "hookEventName": "PreToolUse",
                    "modelName": "orchestrator (carbon)",
                    "conversationId": "parent-long",
                    "lastUserInput": "Run probe.",
                    "transcriptPath": str(parent_long_tr),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "python3 -c 'print(1)'"}},
                }
            ),
            {"decision": "allow"},
        )

        # Claude Code sidechain worker Bash tool obeys the same horizon cap + git handoff exemption.
        sub_dir = self.tmp_dir / "proj_bash" / "subagents"
        sub_dir.mkdir(parents=True)
        cc_worker = sub_dir / "agent-bash.jsonl"
        cc_rows = [
            json.dumps(
                {
                    "type": "user",
                    "isSidechain": True,
                    "message": {"role": "user", "content": "@w-cc [builder-xhigh] Implement module."},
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
                for i in range(51)
            ],
        ]
        cc_worker.write_text("\n".join(cc_rows) + "\n", encoding="utf-8")
        cc_cfg = RouterConfig.default("claude-code")

        for cc_denied in ("python3 probe.py", "git status && python3 probe.py"):
            res_cc = decide(
                {
                    "hook_event_name": "PreToolUse",
                    "session_id": "cc-bash-1",
                    "transcript_path": str(cc_worker),
                    "tool_name": "Bash",
                    "tool_input": {"command": cc_denied},
                },
                cfg=cc_cfg,
            )
            self.assertEqual(res_cc["hookSpecificOutput"]["permissionDecision"], "deny")
            reason_cc = res_cc["hookSpecificOutput"]["permissionDecisionReason"]
            self.assertIn("worker.context_horizon_exceeded", reason_cc)
            self.assertIn("@coordinator", reason_cc)
            self.assertIn("swarm_wait", reason_cc)

        for cc_allowed in ("git status -s", 'git add src/mod.py && git commit -m "checkpoint"'):
            self.assertEqual(
                decide(
                    {
                        "hook_event_name": "PreToolUse",
                        "session_id": "cc-bash-1",
                        "transcript_path": str(cc_worker),
                        "tool_name": "Bash",
                        "tool_input": {"command": cc_allowed},
                    },
                    cfg=cc_cfg,
                ),
                {},
            )

        # Replay tracks over-horizon worktree edits and non-handoff shell commands while exempting clean git handoff.
        replay_wt = self.tmp_dir / "replay_wt_shell.jsonl"
        replay_wt_rows = [
            json.dumps(
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "model": self.models.builder_xhigh,
                    "content": "<swarm_worker> @w-wt-shell [builder-xhigh] Implement.",
                }
            ),
            *[
                json.dumps(
                    {
                        "step_index": i + 1,
                        "type": "PLANNER_RESPONSE",
                        "model": self.models.builder_xhigh,
                        "tool_calls": (
                            [
                                {
                                    "name": "edit_file",
                                    "args": {
                                        "Path": "/workspace/.gemini/antigravity/worktrees/c1/wt/research/mod.py"
                                    },
                                },
                                {
                                    "name": "write_file",
                                    "args": {"Path": "/workspace/.gemini/antigravity/brain/c1/plan.json"},
                                },
                                {"name": "run_command", "args": {"CommandLine": "git status -s"}},
                                {"name": "run_command", "args": {"CommandLine": "git status && python3 probe.py"}},
                            ]
                            if i == 50
                            else []
                        ),
                    }
                )
                for i in range(51)
            ],
        ]
        replay_wt.write_text("\n".join(replay_wt_rows) + "\n", encoding="utf-8")
        with (
            mock.patch("eutectic.quota.read_quota_cache", side_effect=AssertionError("disk read")),
            mock.patch("eutectic.quota.atomic_write_json", side_effect=AssertionError("disk write")),
        ):
            summary = replay_transcripts(replay_wt)
        self.assertEqual(summary.rule_counts["worker.context_horizon_exceeded"], 2)
        self.assertEqual(summary.prevented_hazards["worker_horizon_cap_blocks"], 2)


if __name__ == "__main__":
    unittest.main()
