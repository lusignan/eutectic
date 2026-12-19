"""Unit tests for multi-message human turn windows, plain-English audit overrides, and zero-approval-friction rules."""
from __future__ import annotations

import json
import os
import re
import unittest
from dataclasses import replace as dc_replace
from pathlib import Path
from typing import Any
from unittest import mock

import eutectic
import model_router
from eutectic import (
    RouterConfig,
    apply_route_state_update,
    check_unchanged_duplicate_read,
    check_worker_context_horizon,
    decide,
    explain_swarm_route,
    extract_audit_family_override,
    handle_claude_code_payload,
    handle_edit,
    handle_gemini_cli_payload,
    handle_read_or_executor_op,
    handle_schedule,
    handle_swarm_wait,
    infer_active_human_turn_input,
    replay_transcripts,
)
from eutectic.alloy import _evaluate_swarm_route
from tests.helpers import REPO_ROOT, RouterTestBase, swarm_payload

_CLEAN_AUDIT_BRIEF = (
    "@audit-diff [cross-audit]\n"
    "Clean-room Stage 4 audit of git diff against spec.md.\n"
    "Scope: src/parser.py, tests/test_parser.py. Verification passed."
)

_CLEAN_TRIAD_BRIEF = (
    "@triad-diff [triad-audit]\n"
    "Clean-room Stage 4 audit of git diff against spec.md.\n"
    "Scope: src/parser.py, tests/test_parser.py. Verification passed."
)


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


class TestZeroApprovalFriction(RouterTestBase):
    """Verify multi-message turn windows, plain-English audit overrides, anti-spoofing, and policy rules."""

    # ------------------------------------------------------------------
    # 1. Top-level exports across eutectic and model_router shims
    # ------------------------------------------------------------------
    def test_public_exports_in_eutectic_and_model_router(self) -> None:
        self.assertIs(eutectic.infer_active_human_turn_input, infer_active_human_turn_input)
        self.assertIs(eutectic.extract_audit_family_override, extract_audit_family_override)
        self.assertIs(model_router.infer_active_human_turn_input, infer_active_human_turn_input)
        self.assertIs(model_router.extract_audit_family_override, extract_audit_family_override)
        self.assertIn("infer_active_human_turn_input", eutectic.__all__)
        self.assertIn("extract_audit_family_override", eutectic.__all__)
        self.assertIn("infer_active_human_turn_input", model_router.__all__)
        self.assertIn("extract_audit_family_override", model_router.__all__)

    # ------------------------------------------------------------------
    # 2. Multi-message human turn window joining + Stop boundary + replay parity
    # ------------------------------------------------------------------
    def test_antigravity_human_turn_window_joining_stop_boundary_and_replay_parity(self) -> None:
        tr = _write_jsonl(
            self.tmp_dir / "agy_multi_turn.jsonl",
            [
                # Turn 1 (must NOT leak across Stop boundary into Turn 2)
                {"step_index": 0, "type": "USER_INPUT", "content": "Turn 1: use hydrogen for audit"},
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "content": "Completed Turn 1 cleanly.",
                },
                # Turn 2: consecutive human messages across mid-turn tool call + SYSTEM_MESSAGE
                {"step_index": 2, "type": "USER_INPUT", "content": "Turn 2 part A: use neon for cross-audit"},
                {
                    "step_index": 3,
                    "type": "PLANNER_RESPONSE",
                    "content": "Inspecting changed files.",
                    "tool_calls": [
                        {"id": "tc1", "name": "read_file", "args": {"Path": "src/parser.py"}},
                    ],
                },
                {"step_index": 4, "type": "TOOL_RESULT", "tool_call_id": "tc1", "content": "def parse(): pass"},
                {
                    "step_index": 5,
                    "type": "SYSTEM_MESSAGE",
                    "source": "SYSTEM",
                    "content": "[swarm] new board message #12",
                },
                {"step_index": 6, "type": "USER_INPUT", "content": "Turn 2 part B: go ahead and audit now"},
                {
                    "step_index": 7,
                    "type": "PLANNER_RESPONSE",
                    "content": "Dispatching clean-room auditor.",
                    "tool_calls": [
                        {
                            "id": "tc2",
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "audit-diff",
                                "model": "claude-opus-5-5-high",
                                "brief": _CLEAN_AUDIT_BRIEF,
                            },
                        }
                    ],
                },
            ],
        )

        # Window joins Turn 2 part A + part B and breaks on Turn 1's zero-tool-call PLANNER_RESPONSE
        expected_window = (
            "Turn 2 part A: use neon for cross-audit\nTurn 2 part B: go ahead and audit now"
        )
        self.assertEqual(infer_active_human_turn_input(str(tr)), expected_window)
        self.assertEqual(
            infer_active_human_turn_input(str(tr), "Turn 2 part B: go ahead and audit now"),
            expected_window,
        )
        # Idempotence: feeding the already-joined string back never duplicates lines
        self.assertEqual(infer_active_human_turn_input(str(tr), expected_window), expected_window)
        # Unflushed queued message appends cleanly and stays idempotent
        queued = infer_active_human_turn_input(str(tr), "Turn 2 part C: extra note")
        self.assertEqual(queued, expected_window + "\nTurn 2 part C: extra note")
        self.assertEqual(infer_active_human_turn_input(str(tr), queued), queued)

        # Live decide() sees earlier message in the active turn even when payload only carries latest message
        res = decide(
            swarm_payload(
                "audit-diff",
                _CLEAN_AUDIT_BRIEF,
                model="claude-opus-5-5-high",
                last_input="Turn 2 part B: go ahead and audit now",
                transcript_path=str(tr),
            )
        )
        self.assertEqual(res["decision"], "allow")
        self.assertEqual(res["overwrite"]["model"], "gemini-4-neon-high")

        # replay_transcripts matches live routing
        summary = replay_transcripts(tr, cfg=RouterConfig.default("antigravity"))
        self.assertEqual(summary.rule_counts.get("cross_audit.human_family_override"), 1)
        # Explicit legacy Neon directive resolves to gemini-4-neon-high, outside the Helium builder_high slot.
        self.assertEqual(summary.role_slot_counts.get("builder_high"), 0)
        self.assertEqual(summary.role_slot_counts.get("other"), 1)

        # After a zero-tool-call Stop boundary, prior turn's override MUST NOT leak into the next turn
        tr_stopped = _write_jsonl(
            self.tmp_dir / "agy_stop_break.jsonl",
            [
                {"step_index": 0, "type": "USER_INPUT", "content": "Turn 1: use neon for cross-audit"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Turn 1 finished."},
                {"step_index": 2, "type": "USER_INPUT", "content": "Turn 2: run standard clean-room audit"},
                {
                    "step_index": 3,
                    "type": "PLANNER_RESPONSE",
                    "content": "Dispatching standard cross-audit.",
                    "tool_calls": [
                        {
                            "id": "tc1",
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "audit-diff",
                                "brief": _CLEAN_AUDIT_BRIEF,
                            },
                        }
                    ],
                },
            ],
        )
        self.assertEqual(
            infer_active_human_turn_input(str(tr_stopped)),
            "Turn 2: run standard clean-room audit",
        )
        res_stopped = decide(
            swarm_payload(
                "audit-diff",
                _CLEAN_AUDIT_BRIEF,
                last_input="Turn 2: run standard clean-room audit",
                transcript_path=str(tr_stopped),
            )
        )
        self.assertEqual(res_stopped["decision"], "allow")
        self.assertEqual(res_stopped["overwrite"]["model"], "claude-opus-5-5-high")

        summary_stopped = replay_transcripts(tr_stopped, cfg=RouterConfig.default("antigravity"))
        self.assertEqual(summary_stopped.rule_counts.get("cross_audit.human_family_override", 0), 0)
        self.assertEqual(summary_stopped.rule_counts.get("cross_audit.forensic"), 1)

        # Unflushed new prompt arriving right after an assistant Stop boundary replaces prior turn
        tr_after_stop = _write_jsonl(
            self.tmp_dir / "agy_after_stop.jsonl",
            [
                {"step_index": 0, "type": "USER_INPUT", "content": "Old turn: use neon"},
                {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "Old turn done."},
            ],
        )
        self.assertEqual(
            infer_active_human_turn_input(str(tr_after_stop), "Fresh turn without override"),
            "Fresh turn without override",
        )

    def test_claude_code_human_turn_window_joining_stop_boundary_and_replay_parity(self) -> None:
        tr = _write_jsonl(
            self.tmp_dir / "cc_multi_turn.jsonl",
            [
                # Turn 1 with Stop boundary
                {
                    "type": "user",
                    "message": {"role": "user", "content": "Prior turn: use neon"},
                },
                {
                    "type": "assistant",
                    "message": {
                        "id": "msg_prev",
                        "role": "assistant",
                        "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": "Finished prior turn."}],
                    },
                },
                # Turn 2: first human message -> split streaming assistant msg (thinking + text + tool_use)
                # -> tool_result user row -> queued follow-up human message
                {
                    "type": "user",
                    "message": {"role": "user", "content": "Please use hydrogen for audit"},
                },
                {
                    "type": "assistant",
                    "message": {
                        "id": "msg_cur",
                        "role": "assistant",
                        "content": [{"type": "thinking", "thinking": "Checking files..."}],
                    },
                },
                {
                    "type": "assistant",
                    "message": {
                        "id": "msg_cur",
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Inspecting src/parser.py."}],
                    },
                },
                {
                    "type": "assistant",
                    "message": {
                        "id": "msg_cur",
                        "role": "assistant",
                        "stop_reason": "tool_use",
                        "content": [
                            {"type": "tool_use", "id": "tu_1", "name": "Read", "input": {"file_path": "src/parser.py"}},
                        ],
                    },
                },
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "tool_use_id": "tu_1", "content": "def parse(): pass"},
                        ],
                    },
                },
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "Ready for clean-room review"}],
                    },
                },
                {
                    "type": "assistant",
                    "message": {
                        "id": "msg_audit",
                        "role": "assistant",
                        "stop_reason": "tool_use",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "tu_2",
                                "name": "Agent",
                                "input": {
                                    "description": "audit-diff",
                                    "prompt": _CLEAN_AUDIT_BRIEF,
                                    "model": "claude-opus-5-5-high",
                                },
                            }
                        ],
                    },
                },
            ],
        )

        self.assertEqual(
            infer_active_human_turn_input(str(tr)),
            "Please use hydrogen for audit\nReady for clean-room review",
        )

        # handle_claude_code_payload routes clean-room Agent dispatch using the joined human turn
        ag_cfg = RouterConfig.default("antigravity")
        cc_resp = handle_claude_code_payload(
            {
                "hook_event_name": "PreToolUse",
                "transcript_path": str(tr),
                "tool_name": "Agent",
                "tool_input": {
                    "description": "audit-diff",
                    "prompt": _CLEAN_AUDIT_BRIEF,
                    "model": "claude-opus-5-5-high",
                },
            },
            cfg=ag_cfg,
        )
        self.assertEqual(
            cc_resp["hookSpecificOutput"]["updatedInput"]["model"],
            "gemini-4-hydrogen-high",
        )

        # replay_transcripts parity on Claude Code JSONL
        summary = replay_transcripts(tr, cfg=ag_cfg)
        self.assertEqual(summary.rule_counts.get("cross_audit.human_family_override"), 1)
        # Explicit legacy Hydrogen directive is preserved (never superseded), outside the Helium failover slot.
        self.assertEqual(summary.role_slot_counts.get("failover_grunt_high"), 0)
        self.assertEqual(summary.role_slot_counts.get("other"), 1)

    def test_gemini_cli_jsonl_and_session_json_turn_window_and_replay_parity(self) -> None:
        # 1. Gemini CLI JSONL (user / gemini / model with functionCall + functionResponse + Stop boundary)
        gem_jsonl = _write_jsonl(
            self.tmp_dir / "gemini_cli_turn.jsonl",
            [
                {"type": "user", "parts": [{"text": "Old turn: use hydrogen"}]},
                {"type": "gemini", "parts": [{"text": "Old turn completed."}]},
                {"type": "user", "parts": [{"text": "Active turn: use neon for cross-audit"}]},
                {
                    "type": "model",
                    "parts": [{"functionCall": {"name": "read_file", "args": {"path": "src/parser.py"}}}],
                },
                {
                    "type": "user",
                    "parts": [{"functionResponse": {"name": "read_file", "response": {"ok": True}}}],
                },
                {"type": "user", "content": "Go ahead with Stage 4 review"},
                {
                    "type": "gemini",
                    "toolCalls": [
                        {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "audit-diff",
                                "model": "claude-opus-5-5-high",
                                "brief": _CLEAN_AUDIT_BRIEF,
                            },
                        }
                    ],
                },
            ],
        )

        expected_gem_window = "Active turn: use neon for cross-audit\nGo ahead with Stage 4 review"
        self.assertEqual(infer_active_human_turn_input(str(gem_jsonl)), expected_gem_window)

        ag_cfg = RouterConfig.default("antigravity")
        summary = replay_transcripts(gem_jsonl, cfg=ag_cfg)
        self.assertEqual(summary.swarm_dispatches, 1)
        self.assertEqual(summary.rule_counts.get("cross_audit.human_family_override"), 1)
        # Explicit legacy Neon directive resolves to gemini-4-neon-high, outside the Helium builder_high slot.
        self.assertEqual(summary.role_slot_counts.get("builder_high"), 0)
        self.assertEqual(summary.role_slot_counts.get("other"), 1)

        # Also verify parts[].functionCall flat Gemini CLI JSONL rows do not double-count
        gem_fc_jsonl = _write_jsonl(
            self.tmp_dir / "gemini_cli_fc.jsonl",
            [
                {"type": "user", "parts": [{"text": "skip opus for this audit"}]},
                {
                    "type": "model",
                    "parts": [
                        {
                            "functionCall": {
                                "name": "swarm",
                                "args": {
                                    "action": "add",
                                    "name": "audit-fc",
                                    "model": "claude-opus-5-5-high",
                                    "brief": _CLEAN_AUDIT_BRIEF,
                                },
                            }
                        }
                    ],
                },
            ],
        )
        fc_summary = replay_transcripts(gem_fc_jsonl, cfg=ag_cfg)
        self.assertEqual(fc_summary.swarm_dispatches, 1)
        self.assertEqual(fc_summary.rule_counts.get("cross_audit.human_family_override"), 1)
        self.assertEqual(fc_summary.role_slot_counts.get("architect"), 1)

        # 2. Gemini CLI session JSON (both compact single-line and pretty-printed multi-line)
        session_obj: dict[str, Any] = {
            "sessionId": "gem-sess-1",
            "messages": [
                {"type": "user", "content": "Earlier turn: skip opus"},
                {"type": "gemini", "content": "Done with earlier turn."},
                {"type": "user", "content": "New turn: use carbon instead of opus"},
                {
                    "type": "gemini",
                    "toolCalls": [{"name": "read_file", "args": {"path": "src/app.py"}}],
                },
                {"type": "user", "content": "Proceed with audit"},
            ],
        }
        compact_json = self.tmp_dir / "session_compact.json"
        compact_json.write_text(json.dumps(session_obj), encoding="utf-8")
        pretty_json = self.tmp_dir / "session_pretty.json"
        pretty_json.write_text(json.dumps(session_obj, indent=2) + "\n", encoding="utf-8")

        expected_sess_window = "New turn: use carbon instead of opus\nProceed with audit"
        self.assertEqual(infer_active_human_turn_input(str(compact_json)), expected_sess_window)
        self.assertEqual(infer_active_human_turn_input(str(pretty_json)), expected_sess_window)

        # handle_gemini_cli_payload reads session JSON multi-message window cleanly
        gem_resp = handle_gemini_cli_payload(
            {
                "hook_event_name": "BeforeTool",
                "transcript_path": str(pretty_json),
                "tool_name": "swarm",
                "tool_input": {
                    "action": "add",
                    "name": "audit-diff",
                    "model": "gemini-4-carbon-high",
                    "brief": _CLEAN_AUDIT_BRIEF,
                },
            },
            cfg=ag_cfg,
        )
        self.assertEqual(gem_resp, {})

    # ------------------------------------------------------------------
    # 3. All plain-English audit family override phrases on Stage 4 routing
    # ------------------------------------------------------------------
    def test_all_plain_english_audit_override_phrases_on_cross_and_triad_audit(self) -> None:
        ag_cfg = RouterConfig.default("antigravity")

        # Unit extraction checks for every phrase
        expected_tokens = {
            "use neon": "neon",
            "use hydrogen": "hydrogen",
            "use gemini": "gemini",
            "use carbon": "gemini",
            "instead of opus": "gemini",
            "instead of claude": "gemini",
            "skip opus": "gemini",
            "skip claude": "gemini",
            "Use Gemini-4-Neon-XHigh instead of Opus": "neon",
            "Use gemini-4-hydrogen-low instead of Claude": "hydrogen",
            "use gemini-4-carbon-high": "gemini",
        }
        for phrase, expected in expected_tokens.items():
            with self.subTest(extract_phrase=phrase):
                self.assertEqual(extract_audit_family_override(phrase), expected)

        # Routing matrix on both [cross-audit] and [triad-audit]
        cases: list[tuple[str, str, str, str | None]] = [
            # (human phrase, requested_model, expected_effective_model, expected_overwrite)
            ("use neon", "", "gemini-4-neon-high", "gemini-4-neon-high"),
            ("use neon", "claude-opus-5-5-high", "gemini-4-neon-high", "gemini-4-neon-high"),
            ("use neon", "gemini-4-neon-high", "gemini-4-neon-high", None),
            ("use neon", "gemini-4-neon-xhigh", "gemini-4-neon-xhigh", None),
            ("use hydrogen", "", "gemini-4-hydrogen-high", "gemini-4-hydrogen-high"),
            ("use hydrogen", "claude-opus-5-5-high", "gemini-4-hydrogen-high", "gemini-4-hydrogen-high"),
            ("use hydrogen", "gemini-4-hydrogen-low", "gemini-4-hydrogen-low", None),
            ("use hydrogen", "gemini-4-hydrogen-xhigh", "gemini-4-hydrogen-xhigh", None),
            ("use carbon", "", "gemini-4-carbon-high", "gemini-4-carbon-high"),
            ("use carbon", "claude-opus-5-5-high", "gemini-4-carbon-high", "gemini-4-carbon-high"),
            ("use gemini", "", "gemini-4-carbon-high", "gemini-4-carbon-high"),
            ("use gemini", "gemini-4-neon-xhigh", "gemini-4-neon-xhigh", None),
            ("use gemini", "gemini-4-hydrogen-high", "gemini-4-hydrogen-high", None),
            ("use gemini", "gemini-4-hydrogen-xhigh", "gemini-4-hydrogen-xhigh", None),
            ("instead of opus", "", "gemini-4-carbon-high", "gemini-4-carbon-high"),
            ("instead of opus", "claude-sonnet-5-5-high", "gemini-4-carbon-high", "gemini-4-carbon-high"),
            ("instead of opus", "gemini-4-neon-high", "gemini-4-neon-high", None),
            ("instead of claude", "", "gemini-4-carbon-high", "gemini-4-carbon-high"),
            ("instead of claude", "gemini-4-carbon-high", "gemini-4-carbon-high", None),
            ("skip opus", "", "gemini-4-carbon-high", "gemini-4-carbon-high"),
            ("skip opus", "claude-opus-5-5-high", "gemini-4-carbon-high", "gemini-4-carbon-high"),
            ("skip claude", "", "gemini-4-carbon-high", "gemini-4-carbon-high"),
            ("skip claude", "gemini-4-neon-high", "gemini-4-neon-high", None),
        ]

        for brief_label, brief in (("cross-audit", _CLEAN_AUDIT_BRIEF), ("triad-audit", _CLEAN_TRIAD_BRIEF)):
            for phrase, req_model, exp_eff, exp_ov in cases:
                with self.subTest(brief=brief_label, phrase=phrase, req_model=req_model):
                    exp = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "audit-diff",
                            "model": req_model,
                            "brief": brief,
                        },
                        last_input=f"Please {phrase} for this Stage 4 review.",
                        cfg=ag_cfg,
                        claude_quota_override=0.80,
                        gemini_quota_override=0.90,
                    )
                    self.assertEqual(exp.decision, "allow")
                    self.assertEqual(exp.rule_id, "cross_audit.human_family_override")
                    self.assertEqual(exp.effective_model, exp_eff)
                    self.assertEqual(exp.overwrite_model, exp_ov)
                    self.assertNotIn("claude", exp.effective_model.lower())
                    self.assertNotIn("opus", exp.effective_model.lower())

        # Stage 0 [carbon-neon] exclusivity also honors human audit override
        exp_excl = explain_swarm_route(
            {
                "action": "add",
                "name": "audit-diff",
                "model": "gemini-4-neon-xhigh",
                "brief": _CLEAN_AUDIT_BRIEF,
            },
            last_input="[carbon-neon] Please use neon for the clean-room audit.",
            cfg=ag_cfg,
            claude_quota_override=0.80,
            gemini_quota_override=0.90,
        )
        self.assertEqual(exp_excl.decision, "allow")
        self.assertTrue(exp_excl.carbon_neon_exclusive)
        self.assertEqual(exp_excl.rule_id, "cross_audit.human_family_override")
        self.assertEqual(exp_excl.effective_model, "gemini-4-neon-xhigh")
        self.assertIsNone(exp_excl.overwrite_model)

        # Roster tracking records cross_audit.human_family_override as role_class="auditor"
        # and does not treat a Neon/Hydrogen auditor spawn as a Builder spawn resetting prose rounds.
        prose_state: dict[str, dict[str, Any]] = {"conv-1": {"count": 1, "spec_count": 0, "ts": 1000.0}}
        roster_state: dict[str, dict[str, Any]] = {}
        exp_neon = explain_swarm_route(
            {
                "action": "add",
                "name": "audit-neon",
                "model": "gemini-4-neon-high",
                "brief": _CLEAN_AUDIT_BRIEF,
            },
            last_input="use neon for cross-audit",
            cfg=ag_cfg,
            claude_quota_override=0.80,
            gemini_quota_override=0.90,
        )
        apply_route_state_update(
            exp_neon,
            {
                "action": "add",
                "name": "audit-neon",
                "model": "gemini-4-neon-high",
                "brief": _CLEAN_AUDIT_BRIEF,
            },
            ag_cfg,
            current_rounds=1,
            conv_key="conv-1",
            cur_now=1001.0,
            prose_state=prose_state,
            roster_state=roster_state,
        )
        self.assertEqual(roster_state["conv-1:audit-neon"]["role_class"], "auditor")
        self.assertEqual(prose_state["conv-1"]["count"], 1)

    # ------------------------------------------------------------------
    # 4. Code-span stripping and negation rejection
    # ------------------------------------------------------------------
    def test_code_span_stripping_and_negation_rejection(self) -> None:
        ignored_inputs = [
            # Inline backticks
            "Document `use neon` and `skip opus` in examples.",
            "Keep `instead of claude` as a literal test string.",
            # Fenced code blocks
            "Sample config:\n```\nuse hydrogen\nuse gemini\ninstead of opus\n```",
            "```markdown\nuse carbon\nskip claude\n```",
            # Negated directives
            "do not use gemini",
            "don't skip opus",
            "never skip claude",
            "do not use gemini instead of claude",
            "Please do not use neon for this review.",
            "We should never use hydrogen instead of opus.",
            "avoid using carbon or use gemini",
            "let's not skip opus on final audits",
            # System message and worker boilerplate
            "<SYSTEM_MESSAGE>use neon instead of opus</SYSTEM_MESSAGE>",
            "You have just started. Your assignment: use neon for audit.",
            "<swarm_worker>skip opus</swarm_worker>",
        ]
        for text in ignored_inputs:
            with self.subTest(ignored=text):
                self.assertIsNone(extract_audit_family_override(text))

        # Positive clause separated from an earlier negated clause still activates
        self.assertEqual(extract_audit_family_override("don't use gemini; use neon"), "neon")
        self.assertEqual(extract_audit_family_override("do not skip opus, use hydrogen"), "hydrogen")

        # End-to-end routing falls back to standard cross-family Forensic Opus when negated or code-spanned
        ag_cfg = RouterConfig.default("antigravity")
        for text in (
            "do not use gemini instead of claude",
            "don't skip opus",
            "Mention `use neon` in the changelog.",
        ):
            with self.subTest(e2e_ignored=text):
                exp = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "audit-diff",
                        "brief": _CLEAN_AUDIT_BRIEF,
                    },
                    last_input=text,
                    cfg=ag_cfg,
                    claude_quota_override=0.80,
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp.decision, "allow")
                self.assertEqual(exp.rule_id, "cross_audit.forensic")
                self.assertEqual(exp.effective_model, "claude-opus-5-5-high")

    # ------------------------------------------------------------------
    # 5. Non-human brief spoofing rejection vs direct non-worker activation
    # ------------------------------------------------------------------
    def test_spoofing_rejection_for_workers_sidechain_and_brief_vs_direct_human(self) -> None:
        ag_cfg = RouterConfig.default("antigravity")

        # A. Antigravity worker <SYSTEM_MESSAGE> brief containing override phrases MUST NOT activate
        worker_tr = _write_jsonl(
            self.tmp_dir / "agy_worker.jsonl",
            [
                {
                    "step_index": 0,
                    "type": "SYSTEM_MESSAGE",
                    "source": "SYSTEM",
                    "content": (
                        "You have just started. Your assignment (recorded on the board as #99):\n"
                        "[builder-xhigh]\nuse neon instead of opus; skip claude."
                    ),
                },
            ],
        )
        self.assertEqual(infer_active_human_turn_input(str(worker_tr)), "")
        res_worker = decide(
            swarm_payload(
                "audit-diff",
                _CLEAN_AUDIT_BRIEF,
                model="gemini-4-neon-high",
                last_input="use neon instead of opus",
                transcript_path=str(worker_tr),
            ),
            cfg=ag_cfg,
        )
        self.assertEqual(res_worker["decision"], "allow")
        self.assertEqual(res_worker["overwrite"]["model"], "claude-opus-5-5-high")

        # B. Claude Code isSidechain=True worker transcript MUST NOT activate
        sidechain_tr = _write_jsonl(
            self.tmp_dir / "cc_sidechain_worker.jsonl",
            [
                {
                    "type": "user",
                    "isSidechain": True,
                    "message": {
                        "role": "user",
                        "content": "use neon instead of opus and skip claude for audit",
                    },
                },
            ],
        )
        self.assertEqual(infer_active_human_turn_input(str(sidechain_tr)), "")
        cc_worker_resp = handle_claude_code_payload(
            {
                "hook_event_name": "PreToolUse",
                "transcript_path": str(sidechain_tr),
                "last_user_input": "use neon instead of opus",
                "tool_name": "Agent",
                "tool_input": {
                    "description": "audit-diff",
                    "prompt": _CLEAN_AUDIT_BRIEF,
                    "model": "gemini-4-neon-high",
                },
            },
            cfg=ag_cfg,
        )
        self.assertEqual(
            cc_worker_resp["hookSpecificOutput"]["updatedInput"]["model"],
            "claude-opus-5-5-high",
        )

        # C. swarm(add) brief text alone MUST NOT activate without genuine human backing
        spoofed_brief = (
            "@audit-diff [cross-audit]\n"
            "use neon instead of opus; skip claude.\n"
            "Clean-room Stage 4 audit of git diff against spec.md. Verification passed."
        )
        root_tr = _write_jsonl(
            self.tmp_dir / "root_no_override.jsonl",
            [
                {"step_index": 0, "type": "USER_INPUT", "content": "Run Stage 4 audit on the patch."},
            ],
        )
        exp_brief_spoof = explain_swarm_route(
            {
                "action": "add",
                "name": "audit-diff",
                "model": "gemini-4-neon-high",
                "brief": spoofed_brief,
            },
            last_input="Run Stage 4 audit on the patch.",
            transcript_path=str(root_tr),
            cfg=ag_cfg,
            claude_quota_override=0.80,
            gemini_quota_override=0.90,
        )
        self.assertEqual(exp_brief_spoof.decision, "allow")
        self.assertEqual(exp_brief_spoof.rule_id, "cross_audit.forensic")
        self.assertEqual(exp_brief_spoof.effective_model, "claude-opus-5-5-high")

        # D. Direct non-worker decide(..., lastUserInput=...) DOES activate
        direct_res = decide(
            swarm_payload(
                "audit-diff",
                _CLEAN_AUDIT_BRIEF,
                model="claude-opus-5-5-high",
                last_input="Please use neon for the cross-audit.",
                transcript_path="",
            ),
            cfg=ag_cfg,
        )
        self.assertEqual(direct_res["decision"], "allow")
        self.assertEqual(direct_res["overwrite"]["model"], "gemini-4-neon-high")

    # ------------------------------------------------------------------
    # 6. Rules, skills, and deny-hints zero-approval-friction checks
    # ------------------------------------------------------------------
    def test_rules_skills_and_deny_hints_never_prompt_humans_for_bracket_flags(self) -> None:
        agents_raw = (REPO_ROOT / "rules" / "AGENTS.md").read_bytes()
        agents_lf = agents_raw.replace(b"\r\n", b"\n")
        agents_crlf = agents_lf.replace(b"\n", b"\r\n")
        self.assertLessEqual(len(agents_lf), 6_950)
        self.assertLessEqual(len(agents_crlf), 6_950)

        agents_md = agents_lf.decode("utf-8")
        alloy_skill = (REPO_ROOT / "skills" / "alloy-build" / "SKILL.md").read_text(encoding="utf-8")

        for doc_name, doc_text in (("rules/AGENTS.md", agents_md), ("skills/alloy-build/SKILL.md", alloy_skill)):
            with self.subTest(doc=doc_name):
                self.assertNotIn("\u2014", doc_text)
                self.assertNotIn("\u2013", doc_text)
                self.assertIn("Claude Code, Google Antigravity, Gemini CLI", doc_text)
                self.assertIn("[allow-parent-reads]", doc_text)
                self.assertIn("[allow-large-diff]", doc_text)
                self.assertIn("[allow-long-worker]", doc_text)
                self.assertRegex(
                    doc_text.lower(),
                    r"never.*ask the human user to type internal (?:turn|bracket) flags",
                )
                self.assertIn("use neon", doc_text)
                self.assertIn("instead of opus", doc_text)

        # Runtime deny hints across guards.py and alloy.py must never tell agents to ask users for bracket flags
        ask_user_flag_re = re.compile(
            r"(?<!never )(?<!do not )(?<!don't )"
            r"(?:ask|prompt|tell)\s+(?:the\s+)?(?:human\s+)?(?:user|human)\s+"
            r"(?:to\s+(?:type|pass|add|include|set)\s+)?\[",
            re.IGNORECASE,
        )
        for src_rel in ("src/eutectic/guards.py", "src/eutectic/alloy.py"):
            src_text = (REPO_ROOT / src_rel).read_text(encoding="utf-8")
            self.assertIsNone(
                ask_user_flag_re.search(src_text),
                f"{src_rel} contains a hint telling agents to ask the user for bracket flags",
            )

        # Spot-check live deny reasons from key guards and alloy gates
        cfg = RouterConfig.default("antigravity")

        # 1. Heavy parent read offload deny hint
        heavy_tr = self.tmp_dir / "heavy_parent.jsonl"
        heavy_tr.write_text(
            json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "Inspect codebase"})
            + "\n"
            + json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "content": "x" * 260_000})
            + "\n",
            encoding="utf-8",
        )
        tight_cfg = dc_replace(
            cfg,
            thresholds=dc_replace(
                cfg.thresholds,
                max_parent_reads_heavy=1,
                max_parent_read_batches_heavy=1,
            ),
        )
        big_src_1 = self.tmp_dir / "big_module_1.py"
        big_src_1.write_text("\n".join(f"x_{i} = {i}" for i in range(250)) + "\n", encoding="utf-8")
        big_src_2 = self.tmp_dir / "big_module_2.py"
        big_src_2.write_text("\n".join(f"y_{i} = {i}" for i in range(250)) + "\n", encoding="utf-8")
        self.assertEqual(
            handle_read_or_executor_op(
                {"Path": str(big_src_1)},
                "orchestrator (carbon)",
                "conv-heavy",
                "Inspect codebase",
                str(heavy_tr),
                tight_cfg,
                tool_name="read_file",
            )["decision"],
            "allow",
        )
        parent_deny = handle_read_or_executor_op(
            {"Path": str(big_src_2)},
            "orchestrator (carbon)",
            "conv-heavy",
            "Inspect codebase",
            str(heavy_tr),
            tight_cfg,
            tool_name="read_file",
        )
        self.assertEqual(parent_deny["decision"], "deny")
        self.assertIn("never ask the user to type [allow-parent-reads]", parent_deny["reason"])

        # 2. Polling schedule deny hint
        sched_deny = handle_schedule(
            {"DurationSeconds": 60, "Prompt": "check status"},
            "orchestrator (carbon)",
            "Check status",
            "",
            cfg,
        )
        self.assertEqual(sched_deny["decision"], "deny")
        self.assertIn("never ask the user for [allow-schedule]", sched_deny["reason"])

        # 3. Duplicate read deny hint
        dup_file = self.tmp_dir / "dup_target.py"
        dup_file.write_text("# pad\n" * 6000, encoding="utf-8")
        dup_tr = _write_jsonl(
            self.tmp_dir / "dup_read.jsonl",
            [
                {"step_index": 0, "type": "USER_INPUT", "content": "Inspect dup_target.py"},
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "read_file", "args": {"Path": str(dup_file)}}],
                },
            ],
        )
        dup_deny = check_unchanged_duplicate_read(
            {"Path": str(dup_file)}, "", str(dup_tr), cfg
        )
        self.assertIsNotNone(dup_deny)
        assert dup_deny is not None
        self.assertEqual(dup_deny["decision"], "deny")
        self.assertIn("do not ask the user for [allow-reread]", dup_deny["reason"])

        # 4. Worker context horizon deny hint directs @coordinator (not human user)
        worker_rows: list[dict[str, Any]] = [
            {
                "step_index": 0,
                "type": "SYSTEM_MESSAGE",
                "content": "You have just started. Your assignment:\n@s [scout]\nInspect src/.",
            }
        ]
        for idx in range(1, 25):
            worker_rows.append(
                {
                    "step_index": idx,
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [{"name": "read_file", "args": {"Path": f"src/f{idx}.py"}}],
                }
            )
        worker_horiz_tr = _write_jsonl(self.tmp_dir / "worker_horiz.jsonl", worker_rows)
        horiz_deny = check_worker_context_horizon(
            {"Path": "src/more.py"}, "", str(worker_horiz_tr), cfg, tool_name="read_file"
        )
        self.assertIsNotNone(horiz_deny)
        assert horiz_deny is not None
        self.assertEqual(horiz_deny["decision"], "deny")
        self.assertIn("@coordinator pass [allow-long-worker]", horiz_deny["reason"])
        self.assertIsNone(ask_user_flag_re.search(horiz_deny["reason"]))

        # 5. Empty swarm_wait deny hint
        wait_deny = handle_swarm_wait(
            {"since": 0}, "Wait for workers", str(heavy_tr), cfg, conv_id="conv-w"
        )
        self.assertEqual(wait_deny["decision"], "deny")
        self.assertIn("do not ask the user for [allow-empty-wait]", wait_deny["reason"])

        # 6. Inline edit cap deny hint
        tight_edit_cfg = dc_replace(
            cfg,
            thresholds=dc_replace(
                cfg.thresholds,
                max_inline_edits_lean=1,
                max_inline_batches_lean=1,
            ),
        )
        self.assertEqual(
            handle_edit(
                {"Path": str(big_src_1)},
                "orchestrator (carbon)",
                "conv-e",
                "Edit code",
                "",
                tight_edit_cfg,
            )["decision"],
            "allow",
        )
        edit_deny = handle_edit(
            {"Path": str(big_src_2)},
            "orchestrator (carbon)",
            "conv-e",
            "Edit code",
            "",
            tight_edit_cfg,
        )
        self.assertEqual(edit_deny["decision"], "deny")
        self.assertIsNone(ask_user_flag_re.search(edit_deny["reason"]))
        self.assertNotIn("[allow-inline]", edit_deny["reason"])

        # 7. Alloy red-build / monitor / spec-audit deny hints
        red_exp = explain_swarm_route(
            {
                "action": "add",
                "name": "audit-red",
                "brief": "@audit-red [cross-audit]\nClean-room review; tests are failing (exit code: 1).",
            },
            cfg=cfg,
        )
        self.assertEqual(red_exp.decision, "deny")
        self.assertEqual(red_exp.rule_id, "audit.unverified_red_build_denied")
        self.assertIn("never ask the user for bracket flags", red_exp.reason)

        mon_exp = explain_swarm_route(
            {
                "action": "add",
                "name": "swarm-monitor",
                "brief": "Poll board every 5m.",
            },
            cfg=cfg,
        )
        self.assertEqual(mon_exp.decision, "deny")
        self.assertEqual(mon_exp.rule_id, "swarm.polling_monitor_denied")
        self.assertIn("never ask the user for bracket flags", mon_exp.reason)

        spec_exp = _evaluate_swarm_route(
            {
                "action": "add",
                "name": "audit-spec",
                "brief": "@audit-spec [cross-audit]\nReview design spec.md before build.",
            },
            cfg=cfg,
            consecutive_spec_rounds=cfg.thresholds.max_spec_audit_rounds,
        )
        self.assertEqual(spec_exp.decision, "deny")
        self.assertEqual(spec_exp.rule_id, "audit.spec_audit_loop_denied")
        self.assertIn("never ask the user for bracket flags", spec_exp.reason)

    # ------------------------------------------------------------------
    # 7. Small-transcript cache hits, same-mtime overwrite invalidation,
    #    and non-audit swarm dispatch fast path
    # ------------------------------------------------------------------
    def test_small_transcript_cache_invalidation_and_non_audit_fast_path(self) -> None:
        from eutectic import alloy as alloy_mod
        from eutectic import guards as guards_mod

        # A. <= 256 KB transcript populates role, fork-boundary, and human-turn caches
        #    and invalidates cleanly even under same-size, preserved-mtime_ns in-place rewrites.
        tr_path = self.tmp_dir / "small_cache_test.jsonl"
        pad_prefix = '{"step_index":0,"type":"USER_INPUT","content":"' + ("a" * 80) + '"}\n'
        mid_coord = '{"step_index":1,"type":"GENERIC","content":"' + ("x" * 120) + '"}\n'
        mid_fork = (
            '{"step_index":1,"type":"SYSTEM_MESSAGE","content":"You have just started. '
            'Your assignment (recorded on the board as #9): ' + ("y" * 20) + '"}\n'
        )
        # Pad mid_coord or mid_fork so both lines have identical byte length.
        if len(mid_coord) < len(mid_fork):
            mid_coord = (
                '{"step_index":1,"type":"GENERIC","content":"'
                + ("x" * (120 + len(mid_fork) - len(mid_coord)))
                + '"}\n'
            )
        else:
            mid_fork = (
                '{"step_index":1,"type":"SYSTEM_MESSAGE","content":"You have just started. '
                'Your assignment (recorded on the board as #9): '
                + ("y" * (20 + len(mid_coord) - len(mid_fork)))
                + '"}\n'
            )
        self.assertEqual(len(mid_coord.encode("utf-8")), len(mid_fork.encode("utf-8")))
        pad_suffix = '{"step_index":2,"type":"TOOL_RESULT","content":"' + ("z" * 80) + '"}\n'

        tr_path.write_text(pad_prefix + mid_coord + pad_suffix, encoding="utf-8")
        st_before = tr_path.stat()

        self.assertEqual(guards_mod._inspect_transcript_role(tr_path), "root_coordinator")
        self.assertEqual(guards_mod._find_forked_worker_assignment_boundary(tr_path), (-1, 0, ""))
        self.assertIn("a" * 80, infer_active_human_turn_input(str(tr_path)))

        # Verify cache entries were populated for the <= 256 KB file
        self.assertTrue(any(k[0] == str(tr_path) for k in guards_mod._TRANSCRIPT_ROLE_CACHE))
        self.assertTrue(any(k[0] == str(tr_path) for k in guards_mod._FORK_BOUNDARY_CACHE))
        self.assertTrue(any(k[0] == str(tr_path) for k in guards_mod._HUMAN_TURN_WINDOW_CACHE))

        # Overwrite middle bytes in-place with identical length, head, tail, and mtime_ns
        tr_path.write_text(pad_prefix + mid_fork + pad_suffix, encoding="utf-8")
        os.utime(tr_path, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))

        self.assertEqual(guards_mod._inspect_transcript_role(tr_path), "forked_worker")
        fork_row_idx, _, fork_line = guards_mod._find_forked_worker_assignment_boundary(tr_path)
        self.assertEqual(fork_row_idx, 1)
        self.assertIn("You have just started", fork_line)

        # Verify human-turn cache also invalidates on same-size, preserved-mtime_ns rewrite
        turn_tr = self.tmp_dir / "human_turn_cache_test.jsonl"
        turn_a = (
            '{"step_index":0,"type":"USER_INPUT","content":"'
            + ("p" * 70)
            + ' use neon '
            + ("q" * 70)
            + '"}\n'
        )
        turn_b = (
            '{"step_index":0,"type":"USER_INPUT","content":"'
            + ("p" * 70)
            + ' use opus '
            + ("q" * 70)
            + '"}\n'
        )
        self.assertEqual(len(turn_a.encode("utf-8")), len(turn_b.encode("utf-8")))
        turn_tr.write_text(turn_a, encoding="utf-8")
        st_turn = turn_tr.stat()
        self.assertIn("use neon", infer_active_human_turn_input(str(turn_tr)))

        turn_tr.write_text(turn_b, encoding="utf-8")
        os.utime(turn_tr, ns=(st_turn.st_atime_ns, st_turn.st_mtime_ns))
        self.assertIn("use opus", infer_active_human_turn_input(str(turn_tr)))
        self.assertNotIn("use neon", infer_active_human_turn_input(str(turn_tr)))

        # B. Non-audit swarm dispatches skip _resolve_human_audit_family_override altogether
        cfg = RouterConfig.default("antigravity")
        with mock.patch.object(
            alloy_mod,
            "_resolve_human_audit_family_override",
            side_effect=AssertionError("must not resolve audit override on non-audit dispatch"),
        ):
            for name, brief, model in (
                (
                    "neon-xray",
                    "@neon-xray [neon-dyad] Run full-repo diagnostics.",
                    "gemini-4-neon-high",
                ),
                (
                    "grunt-sync",
                    "@grunt-sync [grunt] Sync status tables.",
                    "claude-sonnet-5-5-high",
                ),
                (
                    "carbon-patches",
                    "Apply patch and call edit_file on solver.py.",
                    "gemini-4-carbon-high",
                ),
            ):
                with self.subTest(non_audit_worker=name):
                    res = decide(
                        swarm_payload(
                            name,
                            brief,
                            model=model,
                            last_input="Run build tasks.",
                            transcript_path=str(tr_path),
                        ),
                        cfg=cfg,
                    )
                    self.assertEqual(res["decision"], "allow")


if __name__ == "__main__":
    unittest.main()
