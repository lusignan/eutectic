"""Unit tests for the read side of the cumulative-intelligence loop: session brief, prior lessons, seeding."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

from tests.helpers import SRC_DIR  # noqa: F401

# isort: split
from eutectic import store as store_mod
from eutectic.adapters import handle_claude_code_payload, handle_gemini_cli_payload
from eutectic.cli import _handle_antigravity_payload, main
from eutectic.compiler import compile_context_packet
from eutectic.config import RouterConfig
from eutectic.store import CurriculumStore, build_session_memory_brief, seed_curriculum_from_ratchet

_LONG = " ".join(f"diagnostic{i}" for i in range(60))


def _lesson(status: str, note: str, ts: str) -> dict[str, Any]:
    return {"status": status, "note": note, "ts": ts, "metric": None}


class _HomeIsolated(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "home"
        self.repo = Path(self._tmp.name) / "repo"
        (self.repo / ".agents" / "state").mkdir(parents=True)
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "EUTECTIC_CURRICULUM_DIR": "", "EUTECTIC_SESSION_MEMORY": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _fill(self) -> CurriculumStore:
        st = CurriculumStore(self.repo)
        st.record_lessons([_lesson("keep", "age35 pillar ablation lowers DVR50", "2026-01-02T00:00:00Z"), _lesson("discard", "kin_readiness feature regressed rw_p gate", "2026-01-03T00:00:00Z")])
        return st

    def _write_ratchet(self, history: list[dict[str, Any]]) -> None:
        (self.repo / ".agents" / "state" / "ratchet_state.json").write_text(json.dumps({"history": history}), encoding="utf-8")


class TestSessionMemoryBrief(_HomeIsolated):
    def test_empty_noop_without_store_and_creates_no_state(self) -> None:
        self.assertEqual(build_session_memory_brief(self.repo), "")
        self.assertFalse((self.home / ".local").exists())

    def test_brief_lists_wins_deadends_and_trial_count(self) -> None:
        self._fill()
        (self.repo / ".agents" / "state" / "epistemic_trials.jsonl").write_text('{"a":1}\n\n{"a":2}\n{"a":3}\n', encoding="utf-8")
        brief = build_session_memory_brief(self.repo)
        self.assertIn("Wins:", brief)
        self.assertIn("age35 pillar", brief)
        self.assertIn("Dead-ends:", brief)
        self.assertIn("kin_readiness", brief)
        self.assertIn("K=3", brief)

    def test_brief_respects_token_cap(self) -> None:
        st = CurriculumStore(self.repo)
        st.record_lessons([_lesson("keep" if i % 2 else "discard", f"{_LONG} case{i}", f"2026-02-{i + 1:02d}T00:00:00Z") for i in range(25)])
        for cap in (240, 60):
            brief = build_session_memory_brief(self.repo, max_tokens=cap)
            self.assertTrue(brief)
            self.assertLessEqual(store_mod.estimate_tokens(brief), cap)
        self.assertLessEqual(len(build_session_memory_brief(self.repo)), 960)

    def test_unauthenticated_store_is_ignored(self) -> None:
        st = self._fill()
        st.store_path.write_text(st.store_path.read_text(encoding="utf-8").replace("age35", "AGE35"), encoding="utf-8")
        self.assertEqual(build_session_memory_brief(self.repo), "")


class TestTurnOneOnlyEmission(_HomeIsolated):
    def test_claude_and_gemini_emit_brief_only_on_first_turn(self) -> None:
        self._fill()
        cfg = RouterConfig.default("claude-code")
        claude = {"hook_event_name": "UserPromptSubmit", "session_id": "sess-c", "cwd": str(self.repo)}
        first = handle_claude_code_payload(claude, cfg)
        self.assertEqual(first["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("Cumulative Memory", first["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(handle_claude_code_payload(claude, cfg), {})
        self.assertEqual(handle_claude_code_payload(claude, cfg), {})
        gem = {"hook_event_name": "BeforeAgent", "session_id": "sess-g", "cwd": str(self.repo / ".agents")}
        gfirst = handle_gemini_cli_payload(gem, cfg)
        self.assertEqual(gfirst["hookSpecificOutput"]["hookEventName"], "BeforeAgent")
        self.assertIn("Dead-ends:", gfirst["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(handle_gemini_cli_payload(gem, cfg), {})

    def test_new_session_gets_its_own_first_turn(self) -> None:
        self._fill()
        cfg = RouterConfig.default("claude-code")
        for sid in ("s1", "s2"):
            out = handle_claude_code_payload({"hook_event_name": "UserPromptSubmit", "session_id": sid, "cwd": str(self.repo)}, cfg)
            self.assertIn("additionalContext", out["hookSpecificOutput"])

    def test_antigravity_pre_invocation_injects_once(self) -> None:
        self._fill()
        cfg = RouterConfig.default("antigravity")
        payload = {"hookEventName": "PreInvocation", "conversationId": "conv-1", "cwd": str(self.repo), "workspacePaths": [str(self.repo)]}
        first = _handle_antigravity_payload(payload, cfg)
        self.assertEqual(first["decision"], "allow")
        self.assertIn("Cumulative Memory", first["injectSteps"][0]["systemMessage"]["systemMessage"])
        self.assertEqual(_handle_antigravity_payload(payload, cfg), {"decision": "allow"})

    def test_no_store_no_marker_and_kill_switch(self) -> None:
        cfg = RouterConfig.default("claude-code")
        claude = {"hook_event_name": "UserPromptSubmit", "session_id": "sess-n", "cwd": str(self.repo)}
        self.assertEqual(handle_claude_code_payload(claude, cfg), {})
        self.assertFalse((self.home / ".local").exists())
        self._fill()
        with mock.patch.dict(os.environ, {"EUTECTIC_SESSION_MEMORY": "0"}):
            self.assertEqual(handle_claude_code_payload(claude, cfg), {})
        self.assertIn("additionalContext", handle_claude_code_payload(claude, cfg)["hookSpecificOutput"])


class TestPriorLessonsAndSeeding(_HomeIsolated):
    def _repo_source(self) -> None:
        (self.repo / "codec.py").write_text("def encode_item(x):\n    return x\n", encoding="utf-8")

    def test_packet_attaches_overlapping_lessons_then_falls_back(self) -> None:
        self._repo_source()
        st = CurriculumStore(self.repo)
        notes = [("discard", "kin_readiness feature regressed"), ("keep", "age35 ablation passed"), ("discard", "encode_item tuple bug TypeError")]
        st.record_lessons([_lesson(s, n, f"2026-03-0{i + 1}T00:00:00Z") for i, (s, n) in enumerate(notes)])
        hit = compile_context_packet(self.repo, issue="encode_item raises TypeError")
        self.assertEqual([x["note"] for x in hit["prior_lessons"]], ["encode_item tuple bug TypeError"])
        self.assertTrue(hit["packet_text"].startswith("# prior_lessons\n- [discard] encode_item tuple bug"))
        miss = compile_context_packet(self.repo, issue="zzzz unrelated words")
        self.assertEqual(miss["prior_lessons"][0]["note"], "encode_item tuple bug TypeError")
        self.assertEqual(len(miss["prior_lessons"]), 3)

    def test_packet_caps_lessons_and_is_empty_without_store(self) -> None:
        self._repo_source()
        self.assertEqual(compile_context_packet(self.repo, issue="encode_item")["prior_lessons"], [])
        CurriculumStore(self.repo).record_lessons([_lesson("keep", f"{_LONG} item{i}", f"2026-04-{i + 1:02d}T00:00:00Z") for i in range(9)])
        lessons = compile_context_packet(self.repo, issue="")["prior_lessons"]
        self.assertLessEqual(len(lessons), 5)
        self.assertLessEqual(store_mod.estimate_tokens(json.dumps(lessons, separators=(",", ":"))), 240)

    def test_seed_is_idempotent_and_read_only(self) -> None:
        self._write_ratchet([
            _lesson("keep", "good run", "t1"), _lesson("discard", "bad run", "t2"), _lesson("discard", "", "t3"),
            _lesson("reset", "owner reset", "t4"), _lesson("infra_auto", "fast fail", "t5"),
        ])
        ratchet = self.repo / ".agents" / "state" / "ratchet_state.json"
        before = (ratchet.read_bytes(), ratchet.stat().st_mtime_ns)
        first = seed_curriculum_from_ratchet(self.repo)
        self.assertEqual((first["eligible"], first["seeded"], first["already_present"]), (2, 2, 0))
        second = seed_curriculum_from_ratchet(self.repo)
        self.assertEqual((second["seeded"], second["already_present"]), (0, 2))
        self.assertEqual({x["status"] for x in store_mod.load_lessons(self.repo)}, {"keep", "discard"})
        self.assertEqual(len(CurriculumStore(self.repo).read_snapshot()["lessons"]), 2)
        self.assertEqual(before, (ratchet.read_bytes(), ratchet.stat().st_mtime_ns))

    def test_seed_cli_flag_and_missing_state(self) -> None:
        self._write_ratchet([_lesson("keep", "good run", "t1")])
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--seed-curriculum", str(self.repo), "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["seeded"], 1)
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(main(["--seed-curriculum", str(self.repo / "nope"), "--json"]), 2)


if __name__ == "__main__":
    unittest.main()
