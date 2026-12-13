"""Tests for the dual-window resetTime-aware quota polling and PostToolUse flush-race state machine."""
from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from tests.helpers import (
    RouterTestBase,
    iso_utc,
    make_swarm_models_line,
    make_system_quota_error_line,
)

# isort: split
from eutectic import (
    TRANSIENT_429_POOLS,
    RouterConfig,
    active_429_pools,
    claude_pool_exhausted,
    decide,
    effective_builder_xhigh_floors,
    explain_swarm_route,
    gemini_remaining_fraction,
    gpt_pool_exhausted,
    is_pool_in_429_cooldown,
    model_pool_for,
    parse_iso_utc,
    parse_pct_fraction,
    parse_reset_timestamp,
    poll_ls_for_quota,
    poll_transcripts_for_quota,
    refresh_quota_snapshot,
)
from eutectic.quota import candidate_full_transcripts


class TestQuotaStateMachine(RouterTestBase):
    def test_post_tool_use_flush_race_picks_up_newly_flushed_exhausted_step(self) -> None:
        t_step1 = 1795342586.0
        t_post = 1795343186.83
        t_step2 = 1795343186.60
        t_reset = 1795350000.0

        self.transcript_full_path.write_text(
            make_swarm_models_line(t_step1, "55%", "93%", claude_reset_ts=t_reset) + "\n",
            encoding="utf-8",
        )

        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_step1 + 5.0))
            warm_cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(warm_cache["step_ts"], t_step1, places=3)

            with mock.patch("eutectic.quota.time.time", return_value=t_post):
                out = decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "swarm", "args": {"action": "models"}},
                    }
                )
            self.assertEqual(out, {})
            post_cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(post_cache["step_ts"], t_step1, places=3)
            self.assertEqual(post_cache["ts"], 0.0)

            self.transcript_full_path.write_text(
                make_swarm_models_line(t_step1, "55%", "93%", claude_reset_ts=t_reset)
                + "\n"
                + make_swarm_models_line(t_step2, "0%", "93%", claude_reset_ts=t_reset)
                + "\n",
                encoding="utf-8",
            )

            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_post + 0.2))
            after_cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(after_cache["step_ts"], t_step2, places=3)
            self.assertTrue(after_cache["exhausted"])
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_post + 35.0))

    def test_reverse_recovery_from_exhausted_to_100pct_with_prestamped_cache(self) -> None:
        t_step1 = 1795340000.0
        t_step2 = 1795343186.60
        t_post = 1795343186.83
        t_reset = 1795350000.0

        self.transcript_full_path.write_text(
            make_swarm_models_line(t_step1, "0%", "93%", claude_reset_ts=t_reset)
            + "\n"
            + make_swarm_models_line(t_step2, "100%", "93%", claude_reset_ts=t_reset)
            + "\n",
            encoding="utf-8",
        )
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t_post - 40.0,
                    "step_ts": t_step1,
                    "exhausted": True,
                    "claude_rem": 0.0,
                    "claude_reset_ts": t_reset,
                    "gemini_rem": 0.93,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )

        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_post + 1.0))
            updated = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(updated["step_ts"], t_step2, places=3)
            self.assertEqual(updated["claude_rem"], 1.0)

    def test_cold_cache_post_tool_use_does_not_arm_ttl_on_stale_step(self) -> None:
        t_old = 1795340000.0
        t_post = t_old + 500.0
        t_reset = t_post + 3600.0
        self.transcript_full_path.write_text(
            make_swarm_models_line(t_old, "80%", "90%", claude_reset_ts=t_reset) + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            with mock.patch("eutectic.quota.time.time", return_value=t_post):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "swarm", "args": {"action": "models"}},
                    }
                )
            cached = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertEqual(cached["ts"], 0.0)
            self.assertAlmostEqual(cached["step_ts"], t_old, places=3)

    def test_asymmetric_ls_5h_window_never_clears_active_weekly_transcript_exhaustion(self) -> None:
        now = 1795343000.0
        t_reset = now + 7200.0
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": now - 60.0,
                    "step_ts": now - 120.0,
                    "exhausted": True,
                    "claude_rem": 0.0,
                    "claude_reset_ts": t_reset,
                    "gemini_rem": 0.50,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        ls_healthy = {
            "addr": "127.0.0.1:9999",
            "ts": now,
            "exhausted": False,
            "claude_rem": 1.0,
            "claude_reset_ts": now + 1800.0,
            "gemini_rem": 0.87,
            "gemini_reset_ts": now + 3600.0,
            "source": "ls",
        }
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_healthy):
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=now))
            merged = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertTrue(merged["exhausted"])
            self.assertAlmostEqual(merged["gemini_rem"], 0.87, places=3)
            self.assertEqual(merged["source"], "transcript")

    def test_claude_reset_ts_expiration_auto_clears_exhaustion_without_polling(self) -> None:
        now = 1795350100.0
        t_reset = 1795350000.0
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": now - 5.0,
                    "step_ts": t_reset - 600.0,
                    "exhausted": True,
                    "claude_rem": 0.0,
                    "claude_reset_ts": t_reset,
                    "gemini_rem": 0.90,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=now))
            expired = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertFalse(expired["exhausted"])

    def test_post_tool_use_quota_error_parses_until_iso_and_blocks_older_transcripts(self) -> None:
        t_old_step = 1795340000.0
        t_err = 1795342000.0
        t_reset = 1795350000.0
        self.transcript_full_path.write_text(
            make_swarm_models_line(t_old_step, "85%", "92%", claude_reset_ts=t_reset) + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            with mock.patch("eutectic.quota.time.time", return_value=t_err):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "error": f"HTTP 429 RESOURCE_EXHAUSTED until {iso_utc(t_reset)}",
                        "toolCall": {
                            "name": "swarm",
                            "args": {"action": "add", "name": "grunt-sync", "model": "claude-sonnet-5-5-high"},
                        },
                    }
                )
            snap = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertEqual(snap["source"], "post_tool_error")
            self.assertTrue(snap["exhausted"])
            self.assertAlmostEqual(snap["claude_reset_ts"], t_reset, places=2)
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_err + 45.0))

    def test_legacy_exhaustion_without_reset_ts_honors_grace_window(self) -> None:
        t0 = 1795340000.0
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t0,
                    "exhausted": True,
                    "claude_rem": 0.0,
                    "claude_reset_ts": None,
                    "gemini_rem": 0.90,
                    "source": "post_tool_error",
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t0 + 600.0))
            self.cache_path.write_text(
                json.dumps(
                    {
                        "ts": t0,
                        "exhausted": True,
                        "claude_rem": 0.0,
                        "claude_reset_ts": None,
                        "gemini_rem": 0.90,
                        "source": "post_tool_error",
                    }
                ),
                encoding="utf-8",
            )
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t0 + 2500.0))

    def test_parse_iso_utc_and_pct_fraction_python39_edge_cases(self) -> None:
        ts_z = parse_iso_utc("2026-11-23T20:00:00Z")
        ts_ns = parse_iso_utc("2026-11-23T20:00:00.123456789Z")
        ts_short = parse_iso_utc("2026-11-23T20:00:00.5+00:00")
        self.assertIsNotNone(ts_z)
        self.assertIsNotNone(ts_ns)
        self.assertIsNotNone(ts_short)
        assert ts_z is not None and ts_ns is not None and ts_short is not None
        self.assertAlmostEqual(ts_ns - ts_z, 0.123456, places=6)
        self.assertAlmostEqual(ts_short - ts_z, 0.5, places=6)
        self.assertIsNone(parse_iso_utc("not-a-timestamp"))
        self.assertAlmostEqual(parse_pct_fraction("55%") or 0.0, 0.55, places=6)
        self.assertAlmostEqual(parse_pct_fraction("0.2") or 0.0, 0.2, places=6)
        self.assertIsNone(parse_pct_fraction(""))

    def test_refresh_quota_snapshot_merges_transcript_claude_with_ls_gemini(self) -> None:
        now = 1795343000.0
        t_reset = now + 7200.0
        self.transcript_full_path.write_text(
            make_swarm_models_line(now - 60.0, "0%", "60%", claude_reset_ts=t_reset) + "\n",
            encoding="utf-8",
        )
        ls_snap = {
            "addr": "127.0.0.1:9999",
            "ts": now,
            "exhausted": False,
            "claude_rem": 1.0,
            "claude_reset_ts": now + 1800.0,
            "gemini_rem": 0.91,
            "gemini_reset_ts": now + 3600.0,
            "source": "ls",
        }
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_snap):
            refreshed = refresh_quota_snapshot(
                cfg=RouterConfig.default(),
                transcript_path=str(self.transcript_path),
                now=now,
            )
            self.assertTrue(refreshed["exhausted"])
            self.assertAlmostEqual(refreshed["snapshot"]["gemini_rem"], 0.91, places=3)
            self.assertEqual(refreshed["snapshot"]["claude_rem"], 0.0)

    def test_parse_reset_timestamp_iso_and_relative_durations(self) -> None:
        base = 1795340000.0
        t_iso = base + 7200.0
        parsed_iso = parse_reset_timestamp(f"HTTP 429 until {iso_utc(t_iso)}", base)
        self.assertIsNotNone(parsed_iso)
        assert parsed_iso is not None
        self.assertAlmostEqual(parsed_iso, t_iso, places=2)

        # 98h45m24s = 98*3600 + 45*60 + 24 = 355524s
        parsed_rel = parse_reset_timestamp("Third-party quota reached. Resets in 98h45m24s.", base)
        self.assertAlmostEqual(parsed_rel or 0.0, base + 355524.0, places=3)

        # Days + hours + minutes + fractional seconds
        parsed_full = parse_reset_timestamp("Resets in 4d 2h 10m 5.5s", base)
        expected_full = base + 4 * 86400.0 + 2 * 3600.0 + 10 * 60.0 + 5.5
        self.assertAlmostEqual(parsed_full or 0.0, expected_full, places=3)

        # Single units and negative cases (ms, zero duration, prose without numbers)
        self.assertAlmostEqual(parse_reset_timestamp("Resets in 15m", base) or 0.0, base + 900.0, places=3)
        self.assertAlmostEqual(parse_reset_timestamp("Resets in 30s", base) or 0.0, base + 30.0, places=3)
        self.assertIsNone(parse_reset_timestamp("Resets in 5ms", base))
        self.assertIsNone(parse_reset_timestamp("Resets in 0s", base))
        self.assertIsNone(parse_reset_timestamp("Resets in Monday", base))
        self.assertIsNone(parse_reset_timestamp("", base))

        # PostToolUse 429 with relative duration records exact reset timestamp for Claude & GPT.
        with mock.patch("eutectic.quota.time.time", return_value=base):
            decide(
                {
                    "hookEventName": "PostToolUse",
                    "transcriptPath": str(self.transcript_path),
                    "error": "HTTP 429 Third-party quota reached. Resets in 98h45m24s.",
                    "toolCall": {
                        "name": "swarm",
                        "args": {"action": "add", "name": "grunt-sync", "model": "claude-sonnet-5-5-high"},
                    },
                }
            )
        snap = json.loads(self.cache_path.read_text(encoding="utf-8"))
        self.assertTrue(snap["exhausted"])
        self.assertAlmostEqual(snap["claude_reset_ts"], base + 355524.0, places=2)
        self.assertAlmostEqual(snap["gpt_reset_ts"], base + 355524.0, places=2)

    def test_ls_vs_transcript_preemption_race_weekly_exhaustion_wins(self) -> None:
        now = 1795343200.0
        t_step = now - 20.0
        t_reset = now + 7200.0

        # Transcript records weekly Claude exhaustion (0%), while LS 5h RPC still reports 100% healthy.
        self.transcript_full_path.write_text(
            make_swarm_models_line(t_step, "0%", "60%", claude_reset_ts=t_reset) + "\n",
            encoding="utf-8",
        )
        ls_healthy = {
            "addr": "127.0.0.1:9999",
            "ts": now,
            "exhausted": False,
            "claude_rem": 1.0,
            "claude_reset_ts": now + 1800.0,
            "gpt_rem": 1.0,
            "gpt_reset_ts": now + 1800.0,
            "gemini_rem": 0.88,
            "gemini_reset_ts": now + 3600.0,
            "source": "ls",
        }
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_healthy):
            # Cold cache: transcript must be polled before LS so LS cannot preempt weekly exhaustion.
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=now))
            merged = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertTrue(merged["exhausted"])
            self.assertEqual(merged["claude_rem"], 0.0)
            self.assertAlmostEqual(merged["gemini_rem"], 0.88, places=3)
            self.assertEqual(merged["source"], "transcript")

        # Reverse: transcript is healthy (80%), but LS 5h RPC reports 0% exhausted -> must fail over.
        self.cache_path.unlink()
        self.transcript_full_path.write_text(
            make_swarm_models_line(t_step, "80%", "90%", claude_reset_ts=t_reset) + "\n",
            encoding="utf-8",
        )
        ls_exhausted = dict(ls_healthy, exhausted=True, claude_rem=0.0)
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_exhausted):
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=now))
            merged2 = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertTrue(merged2["exhausted"])
            self.assertEqual(merged2["claude_rem"], 0.0)

        # If LS reports Gemini below fallback floor (<= 5%), failover must re-evaluate to False.
        self.cache_path.unlink()
        self.transcript_full_path.write_text(
            make_swarm_models_line(t_step, "0%", "90%", claude_reset_ts=t_reset) + "\n",
            encoding="utf-8",
        )
        ls_low_gem = dict(ls_healthy, gemini_rem=0.02)
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_low_gem):
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=now))

    def test_system_message_third_party_429_detection_and_prose_immunity(self) -> None:
        t_err = 1795342000.0
        expected_rst = t_err + 98 * 3600.0 + 45 * 60.0 + 24.0
        alert_text = "Worker failed: Third-party quota reached (HTTP 429). Resets in 98h45m24s."

        # Immunity check: USER_INPUT, PLANNER_RESPONSE, TOOL_RESULT, and non-SYSTEM source are ignored.
        self.transcript_full_path.write_text(
            "\n".join(
                [
                    make_system_quota_error_line(t_err, alert_text, source="USER", msg_type="USER_INPUT"),
                    make_system_quota_error_line(t_err + 1, alert_text, source="AGENT", msg_type="PLANNER_RESPONSE"),
                    make_system_quota_error_line(t_err + 2, alert_text, source="SYSTEM", msg_type="TOOL_RESULT"),
                    make_system_quota_error_line(t_err + 3, alert_text, source="AGENT", msg_type="SYSTEM_MESSAGE"),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertIsNone(poll_transcripts_for_quota(str(self.transcript_path), now=t_err + 10.0))
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_err + 10.0))

        # Genuine SYSTEM_MESSAGE third-party 429 triggers exhaustion for Claude and GPT until reset_ts.
        self.transcript_full_path.write_text(
            make_swarm_models_line(t_err - 30.0, "65%", "91%", gpt_pct="65%")
            + "\n"
            + make_system_quota_error_line(t_err, alert_text, source="SYSTEM", msg_type="SYSTEM_MESSAGE")
            + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_err + 15.0))
            snap = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertTrue(snap["exhausted"])
            self.assertEqual(snap["claude_rem"], 0.0)
            self.assertEqual(snap["gpt_rem"], 0.0)
            self.assertAlmostEqual(snap["claude_reset_ts"], expected_rst, places=2)
            self.assertAlmostEqual(snap["gpt_reset_ts"], expected_rst, places=2)
            self.assertAlmostEqual(snap["error_ts"], t_err, places=2)
            self.assertTrue(gpt_pool_exhausted(now=t_err + 15.0))

            # During capacity-429 cooldown (< 180s), a newer 100% swarm(models) snapshot does NOT clear exhaustion.
            with self.transcript_full_path.open("a", encoding="utf-8") as fh:
                fh.write(make_swarm_models_line(t_err + 60.0, "100%", "90%", gpt_pct="100%") + "\n")
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_err + 120.0))

            # Once the capacity-429 cooldown elapses (>= 180s), the newer healthy swarm(models) snapshot
            # supersedes the older error_ts + reset_ts and auto-recovers cleanly.
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_err + 240.0))
            self.assertFalse(gpt_pool_exhausted(now=t_err + 240.0))
            recovered = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertFalse(recovered["exhausted"])
            self.assertEqual(recovered["claude_rem"], 1.0)
            self.assertIsNone(recovered["claude_reset_ts"])
            self.assertEqual(recovered["gpt_rem"], 1.0)
            self.assertIsNone(recovered["gpt_reset_ts"])
            self.assertNotIn("error_ts", recovered)

        # Verify 7-day candidate horizon discovers a 3-day-old sibling transcript (within 604800s).
        sib_log = self.brain_dir / "conv_old" / ".system_generated" / "logs" / "transcript_full.jsonl"
        sib_log.parent.mkdir(parents=True, exist_ok=True)
        sib_log.write_text("{}\n", encoding="utf-8")
        three_days_ago = t_err - 3 * 86400.0
        os.utime(sib_log, (three_days_ago, three_days_ago))
        cands = candidate_full_transcripts(str(self.transcript_path), now=t_err)
        self.assertIn(sib_log, cands)

    def test_gpt_pool_exhausted_and_stage7_failover(self) -> None:
        now = 1795343000.0
        t_reset = now + 7200.0

        # Snapshot with healthy Claude (55%) and exhausted GPT (0%): only GPT pool is exhausted.
        self.transcript_full_path.write_text(
            make_swarm_models_line(
                now - 10.0,
                claude_pct="55%",
                gemini_pct="92%",
                gpt_pct="0%",
                gpt_reset_ts=t_reset,
            )
            + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=now))
            self.assertTrue(gpt_pool_exhausted(now=now))
            self.assertFalse(gpt_pool_exhausted(now=t_reset + 10.0))

        # Stage 7: explicit gpt-5 fails over when gpt_pool_exhausted is True (via cache or env).
        with mock.patch("eutectic.quota.time.time", return_value=now):
            exp_fail = explain_swarm_route(
                {
                    "action": "add",
                    "name": "solver-dev",
                    "model": "gpt-5",
                    "brief": "Implement vectorized Kalman filter in solver.py.",
                }
            )
        self.assertEqual(exp_fail.rule_id, "claude.exhausted_failover")
        self.assertTrue(exp_fail.claude_exhausted)
        self.assertEqual(exp_fail.overwrite_model, RouterConfig.default().models.neon_xhigh)

        # Env override EUTECTIC_GPT_QUOTA=0.50 restores passthrough.
        with mock.patch.dict(os.environ, {"EUTECTIC_GPT_QUOTA": "0.50"}):
            self.assertFalse(gpt_pool_exhausted(now=now))
            exp_ok = explain_swarm_route(
                {
                    "action": "add",
                    "name": "solver-dev",
                    "model": "gpt-5",
                    "brief": "Implement vectorized Kalman filter in solver.py.",
                }
            )
        self.assertEqual(exp_ok.rule_id, "gpt.passthrough")
        self.assertIsNone(exp_ok.overwrite_model)
        self.assertFalse(exp_ok.claude_exhausted)

        # GPT-only snapshot (no claude keys) is accepted by poll_transcripts_for_quota.
        self.transcript_full_path.write_text(
            make_swarm_models_line(
                now - 5.0,
                claude_pct=None,
                gemini_pct="90%",
                gpt_pct="0%",
                gpt_reset_ts=t_reset,
            )
            + "\n",
            encoding="utf-8",
        )
        snap_gpt_only = poll_transcripts_for_quota(str(self.transcript_path), now=now)
        self.assertIsNotNone(snap_gpt_only)
        assert snap_gpt_only is not None
        self.assertEqual(snap_gpt_only["gpt_rem"], 0.0)
        self.assertTrue(snap_gpt_only["exhausted"])

    def test_post_tool_use_preserves_active_post_tool_error_and_system_message_429(self) -> None:
        t_old_step = 1795340000.0
        t_err = 1795342000.0
        expected_rst = t_err + 98 * 3600.0 + 45 * 60.0 + 24.0

        # 1A: Cold cache + older healthy swarm(models) in 7-day horizon, followed by HTTP 429 PostToolUse,
        # then a non-error PostToolUse (e.g. swarm status). Active post_tool_error must NOT be clobbered.
        self.transcript_full_path.write_text(
            make_swarm_models_line(t_old_step, "85%", "92%", gpt_pct="85%") + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            with mock.patch("eutectic.quota.time.time", return_value=t_err):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "error": "HTTP 429 Third-party quota reached. Resets in 98h45m24s.",
                        "toolCall": {
                            "name": "swarm",
                            "args": {"action": "add", "name": "grunt-sync", "model": "claude-sonnet-5-5-high"},
                        },
                    }
                )
            with mock.patch("eutectic.quota.time.time", return_value=t_err + 5.0):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "swarm", "args": {"action": "status"}},
                    }
                )
            after_non_err = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertEqual(after_non_err["source"], "post_tool_error")
            self.assertTrue(after_non_err["exhausted"])
            self.assertAlmostEqual(after_non_err["error_ts"], t_err, places=2)
            self.assertAlmostEqual(after_non_err["claude_reset_ts"], expected_rst, places=2)
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_err + 45.0))

        # 1B: <SYSTEM_MESSAGE> 429 cached; while only older steps exist it holds until reset,
        # and once a strictly newer live healthy swarm(models) flushes on PostToolUse it supersedes error_ts.
        self.cache_path.unlink()
        alert_text = "Worker failed: Third-party quota reached (HTTP 429). Resets in 98h45m24s."
        self.transcript_full_path.write_text(
            make_swarm_models_line(t_err - 30.0, "65%", "91%", gpt_pct="65%")
            + "\n"
            + make_system_quota_error_line(t_err, alert_text, source="SYSTEM", msg_type="SYSTEM_MESSAGE")
            + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_err + 10.0))
            # Before any newer swarm(models), active error holds across TTL expiration while now < expected_rst.
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_err + 50.0))
            with self.transcript_full_path.open("a", encoding="utf-8") as fh:
                fh.write(make_swarm_models_line(t_err + 240.0, "100%", "90%", gpt_pct="100%") + "\n")
            with mock.patch("eutectic.quota.time.time", return_value=t_err + 245.0):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "swarm", "args": {"action": "models"}},
                    }
                )
            after_models = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertFalse(after_models["exhausted"])
            self.assertEqual(after_models["claude_rem"], 1.0)
            self.assertEqual(after_models["gpt_rem"], 1.0)
            self.assertIsNone(after_models["claude_reset_ts"])
            self.assertIsNone(after_models["gpt_reset_ts"])
            self.assertNotIn("error_ts", after_models)
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_err + 300.0))
            self.assertFalse(gpt_pool_exhausted(now=t_err + 300.0))

    def test_refresh_quota_snapshot_preserves_active_post_tool_error_and_weekly_gpt_cap(self) -> None:
        now = 1795343000.0
        t_reset = now + 7200.0
        self.transcript_full_path.write_text(
            make_swarm_models_line(now - 600.0, "80%", "75%", gpt_pct="80%") + "\n",
            encoding="utf-8",
        )
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": now - 60.0,
                    "error_ts": now - 60.0,
                    "exhausted": True,
                    "claude_rem": 0.0,
                    "claude_reset_ts": t_reset,
                    "gpt_rem": 0.0,
                    "gpt_reset_ts": t_reset,
                    "gemini_rem": 0.60,
                    "source": "post_tool_error",
                }
            ),
            encoding="utf-8",
        )
        ls_healthy = {
            "addr": "127.0.0.1:9999",
            "ts": now,
            "exhausted": False,
            "claude_rem": 1.0,
            "claude_reset_ts": now + 1800.0,
            "gpt_rem": 1.0,
            "gpt_reset_ts": now + 1800.0,
            "gemini_rem": 0.89,
            "gemini_reset_ts": now + 3600.0,
            "source": "ls",
        }
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_healthy):
            refreshed = refresh_quota_snapshot(
                cfg=RouterConfig.default(),
                transcript_path=str(self.transcript_path),
                now=now,
            )
            self.assertTrue(refreshed["exhausted"])
            self.assertEqual(refreshed["snapshot"]["source"], "post_tool_error")
            self.assertTrue(refreshed["snapshot"]["exhausted"])
            self.assertEqual(refreshed["snapshot"]["claude_rem"], 0.0)
            self.assertEqual(refreshed["snapshot"]["gpt_rem"], 0.0)
            self.assertAlmostEqual(refreshed["snapshot"]["gemini_rem"], 0.89, places=3)

        # Also verify refresh_quota_snapshot preserves weekly gpt_rem=0.0 when Claude is healthy.
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": now - 60.0,
                    "step_ts": now - 600.0,
                    "exhausted": False,
                    "claude_rem": 0.55,
                    "claude_reset_ts": t_reset,
                    "gpt_rem": 0.0,
                    "gpt_reset_ts": t_reset,
                    "gemini_rem": 0.75,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_healthy):
            refreshed_gpt = refresh_quota_snapshot(
                cfg=RouterConfig.default(),
                transcript_path=str(self.transcript_path),
                now=now,
            )
            self.assertFalse(refreshed_gpt["exhausted"])
            self.assertEqual(refreshed_gpt["snapshot"]["gpt_rem"], 0.0)
            self.assertAlmostEqual(refreshed_gpt["snapshot"]["gpt_reset_ts"], t_reset, places=2)
            self.assertTrue(gpt_pool_exhausted(now=now))

    def test_ls_5h_rpc_preserves_weekly_gpt_cap_across_ttls_and_stage7_respects_gemini_override(
        self,
    ) -> None:
        t0 = 1795343000.0
        t_reset = t0 + 7200.0
        self.transcript_full_path.write_text(
            make_swarm_models_line(
                t0 - 10.0,
                claude_pct="55%",
                gemini_pct="92%",
                gpt_pct="0%",
                gpt_reset_ts=t_reset,
            )
            + "\n",
            encoding="utf-8",
        )
        ls_healthy = {
            "addr": "127.0.0.1:9999",
            "ts": t0,
            "exhausted": False,
            "claude_rem": 1.0,
            "claude_reset_ts": t0 + 1800.0,
            "gpt_rem": 1.0,
            "gpt_reset_ts": t0 + 1800.0,
            "gemini_rem": 0.90,
            "gemini_reset_ts": t0 + 3600.0,
            "source": "ls",
        }
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_healthy):
            # Initial poll loads transcript (Claude 55%, GPT 0%).
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t0))
            self.assertTrue(gpt_pool_exhausted(now=t0))

            # Across two consecutive 30s TTL expirations, 5h LS RPC must NOT clear weekly GPT cap.
            for t_later in (t0 + 35.0, t0 + 75.0):
                ls_tick = dict(ls_healthy, ts=t_later)
                with mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_tick):
                    self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_later))
                    self.assertTrue(gpt_pool_exhausted(now=t_later))
                    cached = json.loads(self.cache_path.read_text(encoding="utf-8"))
                    self.assertEqual(cached["gpt_rem"], 0.0)
                    self.assertAlmostEqual(cached["gpt_reset_ts"], t_reset, places=2)

            # Once now >= t_reset, LS refresh clears GPT exhaustion cleanly.
            ls_after = dict(ls_healthy, ts=t_reset + 10.0)
            with mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_after):
                self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_reset + 10.0))
                self.assertFalse(gpt_pool_exhausted(now=t_reset + 10.0))
                cached_after = json.loads(self.cache_path.read_text(encoding="utf-8"))
                self.assertEqual(cached_after["gpt_rem"], 1.0)

        # Stage 7 on gpt-oss-120b-medium respects simulated gemini_quota_override=0.01 (no failover when
        # Gemini is below fallback floor) vs healthy Gemini headroom (fails over).
        with mock.patch.dict(os.environ, {"EUTECTIC_GPT_QUOTA": "0.0"}):
            exp_low_gem = explain_swarm_route(
                {
                    "action": "add",
                    "name": "solver-dev",
                    "model": "gpt-oss-120b-medium",
                    "brief": "Implement vectorized Kalman filter in solver.py.",
                },
                gemini_quota_override=0.01,
            )
            self.assertEqual(exp_low_gem.rule_id, "gpt.passthrough")
            self.assertIsNone(exp_low_gem.overwrite_model)
            self.assertFalse(exp_low_gem.claude_exhausted)

            exp_healthy_gem = explain_swarm_route(
                {
                    "action": "add",
                    "name": "solver-dev",
                    "model": "gpt-oss-120b-medium",
                    "brief": "Implement vectorized Kalman filter in solver.py.",
                },
                gemini_quota_override=0.90,
            )
            self.assertEqual(exp_healthy_gem.rule_id, "claude.exhausted_failover")
            self.assertTrue(exp_healthy_gem.claude_exhausted)
            self.assertEqual(exp_healthy_gem.overwrite_model, RouterConfig.default().models.neon_xhigh)

    def test_remaining_horizon_floor_modulation_expiry_replenishment_and_isolation(self) -> None:
        from dataclasses import replace as dc_replace

        default_cfg = RouterConfig.default()
        self.assertEqual(
            effective_builder_xhigh_floors(default_cfg, gemini_quota_override=0.50, now=1795340000.0),
            (0.02, 0.02),
        )
        cfg = dc_replace(
            default_cfg,
            thresholds=dc_replace(
                default_cfg.thresholds,
                gemini_min_fallback_quota=0.05,
                gemini_healthy_specialist_quota=0.15,
                gemini_neon_xhigh_floor=0.35,
            ),
        )
        t0 = 1795340000.0
        rolling = cfg.thresholds.quota_rolling_window_seconds
        weekly = cfg.thresholds.quota_weekly_window_seconds
        self.assertAlmostEqual(rolling, 18000.0)
        self.assertAlmostEqual(weekly, 604800.0)

        # Pre-reset expiry harvest (u = 0.05 -> 15m left in 5h window): both floors drop to 0.075.
        spec_harvest, sub_harvest = effective_builder_xhigh_floors(
            cfg,
            gemini_quota_override=0.12,
            gemini_reset_ts_override=t0 + 900.0,
            now=t0,
        )
        self.assertAlmostEqual(spec_harvest, 0.075, places=6)
        self.assertAlmostEqual(sub_harvest, 0.075, places=6)

        # Mid-window neutral reference (u = 0.60 -> 3h left in 5h window): exact static (0.15, 0.35).
        spec_mid, sub_mid = effective_builder_xhigh_floors(
            cfg,
            gemini_quota_override=0.35,
            gemini_reset_ts_override=t0 + 10800.0,
            now=t0,
        )
        self.assertAlmostEqual(spec_mid, 0.15, places=6)
        self.assertAlmostEqual(sub_mid, 0.35, places=6)

        # Early-window high burn (u = 0.90 -> 4.5h left in 5h window): Tier B rises to 0.50, Tier A stays 0.15.
        spec_early, sub_early = effective_builder_xhigh_floors(
            cfg,
            gemini_quota_override=0.45,
            gemini_reset_ts_override=t0 + 16200.0,
            now=t0,
        )
        self.assertAlmostEqual(spec_early, 0.15, places=6)
        self.assertAlmostEqual(sub_early, 0.50, places=6)

        # Weekly reset span (> 1.2 * rolling window) automatically normalizes against 7-day window.
        spec_wk, sub_wk = effective_builder_xhigh_floors(
            cfg,
            gemini_quota_override=0.35,
            gemini_reset_ts_override=t0 + 0.5 * weekly,
            now=t0,
        )
        self.assertAlmostEqual(spec_wk, 0.15, places=6)
        self.assertAlmostEqual(sub_wk, 0.30, places=6)

        # Expired gemini_reset_ts <= now replenishes gemini_remaining_fraction to 1.0 and uses static floors.
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t0 - 300.0,
                    "gemini_rem": 0.08,
                    "gemini_reset_ts": t0 - 10.0,
                    "gemini_window_seconds": rolling,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_GEMINI_QUOTA": "", "AGY_ROUTER_GEMINI_QUOTA": ""}):
            self.assertAlmostEqual(gemini_remaining_fraction(cache_file=self.cache_path, now=t0), 1.0)
            self.assertAlmostEqual(
                gemini_remaining_fraction(cache_file=self.cache_path, now=t0 - 100.0), 0.08
            )
            self.assertEqual(
                effective_builder_xhigh_floors(cfg, cache_file=self.cache_path, now=t0),
                (0.15, 0.35),
            )

        # Isolation: simulated gemini_quota_override without gemini_reset_ts_override ignores cached reset_ts.
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t0,
                    "gemini_rem": 0.12,
                    "gemini_reset_ts": t0 + 900.0,
                    "gemini_window_seconds": rolling,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        self.assertEqual(
            effective_builder_xhigh_floors(cfg, gemini_quota_override=0.25, now=t0),
            (0.15, 0.35),
        )
        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_GEMINI_QUOTA": "0.25",
                "EUTECTIC_GEMINI_RESET_TS": "",
                "AGY_ROUTER_GEMINI_RESET_TS": "",
            },
        ):
            self.assertEqual(effective_builder_xhigh_floors(cfg, now=t0), (0.15, 0.35))

        # Transcript polling records rolling vs weekly gemini_window_seconds, and LS reconciliation preserves it.
        self.transcript_full_path.write_text(
            make_swarm_models_line(t0 - 10.0, "55%", "40%", gemini_reset_ts=t0 + 4 * 86400.0) + "\n",
            encoding="utf-8",
        )
        tr_snap = poll_transcripts_for_quota(str(self.transcript_path), now=t0, cfg=cfg)
        self.assertIsNotNone(tr_snap)
        assert tr_snap is not None
        self.assertAlmostEqual(tr_snap["gemini_window_seconds"], weekly)

        ls_payload = {
            "clientModelConfigs": [
                {
                    "label": "Claude Sonnet 5.5 High",
                    "quotaInfo": {"remainingFraction": 0.80, "resetTime": iso_utc(t0 + 3600.0)},
                },
                {
                    "label": "Gemini 4 Neon XHigh",
                    "quotaInfo": {"remainingFraction": 0.60, "resetTime": iso_utc(t0 + 9000.0)},
                },
            ]
        }

        class _FakeResp:
            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self) -> bytes:
                return json.dumps(ls_payload).encode("utf-8")

        with mock.patch("urllib.request.urlopen", return_value=_FakeResp()):
            ls_snap = poll_ls_for_quota("127.0.0.1:9999", "tok", now=t0, cfg=cfg)
        self.assertIsNotNone(ls_snap)
        assert ls_snap is not None
        self.assertAlmostEqual(ls_snap["gemini_window_seconds"], rolling)

        with mock.patch.dict(
            os.environ,
            {
                "EUTECTIC_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("eutectic.quota.poll_ls_for_quota", return_value=ls_snap):
            refreshed = refresh_quota_snapshot(cfg=cfg, transcript_path=str(self.transcript_path), now=t0)
        self.assertAlmostEqual(refreshed["snapshot"]["gemini_window_seconds"], rolling)

        # Custom Thresholds invariant: f_min <= spec_floor <= sub_floor with zero static/active discontinuity.
        cfg_low_sub = dc_replace(
            cfg,
            thresholds=dc_replace(
                cfg.thresholds,
                gemini_min_fallback_quota=0.40,
                gemini_healthy_specialist_quota=0.15,
                gemini_neon_xhigh_floor=0.35,
            ),
        )
        for rst_ov in (None, t0 + 900.0, t0 + 10800.0, t0 + 16200.0):
            sp, sb = effective_builder_xhigh_floors(
                cfg_low_sub,
                gemini_quota_override=0.50,
                gemini_reset_ts_override=rst_ov,
                now=t0,
            )
            self.assertAlmostEqual(sp, 0.40, places=6)
            self.assertAlmostEqual(sb, 0.40, places=6)
            self.assertLessEqual(sp, sb)

        cfg_inv_spec = dc_replace(
            cfg,
            thresholds=dc_replace(
                cfg.thresholds,
                gemini_min_fallback_quota=0.05,
                gemini_healthy_specialist_quota=0.40,
                gemini_neon_xhigh_floor=0.35,
            ),
        )
        self.assertEqual(
            effective_builder_xhigh_floors(cfg_inv_spec, gemini_quota_override=0.50, now=t0),
            (0.35, 0.35),
        )
        sp_mid_inv, sb_mid_inv = effective_builder_xhigh_floors(
            cfg_inv_spec,
            gemini_quota_override=0.50,
            gemini_reset_ts_override=t0 + 10800.0,
            now=t0,
        )
        self.assertAlmostEqual(sp_mid_inv, 0.35, places=6)
        self.assertAlmostEqual(sb_mid_inv, 0.35, places=6)

        # Expired gemini_reset_ts <= now replenishes Gemini to 1.0 inside gpt_pool_exhausted and transcript poll.
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t0 - 120.0,
                    "step_ts": t0 - 120.0,
                    "exhausted": False,
                    "claude_rem": 0.55,
                    "gpt_rem": 0.0,
                    "gpt_reset_ts": t0 + 7200.0,
                    "gemini_rem": 0.02,
                    "gemini_reset_ts": t0 - 10.0,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        self.assertTrue(gpt_pool_exhausted(now=t0, cfg=cfg, cache_file=self.cache_path))
        self.assertFalse(gpt_pool_exhausted(now=t0 - 60.0, cfg=cfg, cache_file=self.cache_path))

        self.transcript_full_path.write_text(
            make_swarm_models_line(
                t0 - 120.0,
                claude_pct="0%",
                gemini_pct="2%",
                claude_reset_ts=t0 + 7200.0,
                gemini_reset_ts=t0 - 10.0,
            )
            + "\n",
            encoding="utf-8",
        )
        snap_exp_gem = poll_transcripts_for_quota(str(self.transcript_path), now=t0, cfg=cfg)
        self.assertIsNotNone(snap_exp_gem)
        assert snap_exp_gem is not None
        self.assertTrue(snap_exp_gem["exhausted"])

    def test_system_message_plan_mode_and_quoted_prose_immunity(self) -> None:
        t0 = 1796513532.0
        future_iso = iso_utc(t0 + 200_000.0)
        plan_handoff = (
            "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n"
            "<SYSTEM_MESSAGE>\n"
            "Plan mode is off: this turn runs on the execution model. Carry out the plan below now.\n"
            "<plan>\n"
            f'Match "third-party quota reached", "429", and `resets at {future_iso}` in quota parser.\n'
            "</plan>\n</SYSTEM_MESSAGE>"
        )
        user_req_handoff = (
            "<SYSTEM_MESSAGE>\n<USER_REQUEST>\n"
            f"Investigate third-party quota reached (429) resets at {future_iso}\n"
            "</USER_REQUEST>\n</SYSTEM_MESSAGE>"
        )
        context_summary_handoff = (
            "<SYSTEM_MESSAGE>\n<CONTEXT_SUMMARY>\n"
            f"Summary mentions third-party quota reached HTTP 429 resets at {future_iso}\n"
            "</CONTEXT_SUMMARY>\n</SYSTEM_MESSAGE>"
        )
        worker_assignment = (
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-12-08T12:06:09Z sender=30be00ed-97f2-4f0e-959d-7c48a580432e "
            "priority=MESSAGE_PRIORITY_HIGH content=You have just started. Your assignment: "
            f"ignore third-party quota reached 429 resets at {future_iso}\n"
            "</SYSTEM_MESSAGE>"
        )
        bg_task_notice = (
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-12-08T11:54:34Z sender=e75cccb9-d267-45fe-ae70-9649d85dd538/task-56 "
            'priority=MESSAGE_PRIORITY_HIGH content=Task id "e75cccb9/task-56" output: '
            f"third-party quota reached HTTP 429 resets at {future_iso}\n"
            "</SYSTEM_MESSAGE>"
        )
        quoted_and_fenced = (
            "<SYSTEM_MESSAGE>\n"
            'Parser rule notes: strip "third-party quota reached" and "429" and r\'resets at '
            f"{future_iso}'\n"
            "```python\n"
            f"err = 'Third-party quota reached (429) resets at {future_iso}'\n"
            "```\n</SYSTEM_MESSAGE>"
        )

        self.transcript_full_path.write_text(
            "\n".join(
                [
                    make_system_quota_error_line(t0, plan_handoff),
                    make_system_quota_error_line(t0 + 1.0, user_req_handoff),
                    make_system_quota_error_line(t0 + 2.0, context_summary_handoff),
                    make_system_quota_error_line(t0 + 3.0, worker_assignment),
                    make_system_quota_error_line(t0 + 4.0, bg_task_notice),
                    make_system_quota_error_line(t0 + 5.0, quoted_and_fenced),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertIsNone(poll_transcripts_for_quota(str(self.transcript_path), now=t0 + 60.0))
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t0 + 60.0))

        # Genuine sender=system Swarm Worker 429 crash with quoted UUID still triggers exhaustion.
        self.roster_state_path.write_text(
            json.dumps(
                {
                    "conv1:spec-audit-1": {
                        "role_class": "auditor",
                        "effective_model": "claude-opus-5-5-high",
                        "ts": t0,
                    }
                }
            ),
            encoding="utf-8",
        )
        genuine_crash = (
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-12-04T23:47:12Z sender=system priority=MESSAGE_PRIORITY_HIGH "
            'content=The subagent Swarm Worker (spec-audit-1) (worker) with id "c2c8231a-4326-4e10" '
            f"encountered an error: RESOURCE_EXHAUSTED (code 429) resets at {future_iso}.\n"
            "</SYSTEM_MESSAGE>"
        )
        self.transcript_full_path.write_text(
            make_system_quota_error_line(t0 + 10.0, genuine_crash) + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            snap = poll_transcripts_for_quota(str(self.transcript_path), now=t0 + 20.0)
            self.assertIsNotNone(snap)
            assert snap is not None
            self.assertTrue(snap["exhausted"])
            self.assertAlmostEqual(snap["claude_reset_ts"], t0 + 200_000.0, places=2)

    def test_newer_healthy_models_snapshot_supersedes_older_error_and_expiry_clears_stale_zero(
        self,
    ) -> None:
        t_err = 1796513532.0
        t_step = 1796692356.0
        t_rst = 1796721786.0
        now_before_rst = t_step + 120.0

        # 1. Newer live swarm(models) 100% snapshot (step_ts > error_ts) with omitted gpt keys
        #    supersedes older error_ts + future claude_reset_ts/gpt_reset_ts in both poll and cache reconcile.
        self.transcript_full_path.write_text(
            make_system_quota_error_line(
                t_err,
                f"Worker failed: Third-party quota reached (HTTP 429) resets at {iso_utc(t_rst)}",
            )
            + "\n"
            + make_swarm_models_line(
                t_step,
                claude_pct="100%",
                gemini_pct="96%",
                claude_reset_ts=t_step + 18000.0,
                gpt_pct=None,
            )
            + "\n",
            encoding="utf-8",
        )
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t_err + 5.0,
                    "step_ts": t_err,
                    "error_ts": t_err,
                    "exhausted": True,
                    "claude_rem": 0.0,
                    "claude_reset_ts": t_rst,
                    "gpt_rem": 0.0,
                    "gpt_reset_ts": t_rst,
                    "gemini_rem": 0.96,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            polled = poll_transcripts_for_quota(str(self.transcript_path), now=now_before_rst)
            self.assertIsNotNone(polled)
            assert polled is not None
            self.assertFalse(polled["exhausted"])
            self.assertEqual(polled["claude_rem"], 1.0)
            self.assertIsNone(polled["claude_reset_ts"])
            self.assertIsNone(polled["gpt_reset_ts"])

            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=now_before_rst))
            self.assertFalse(gpt_pool_exhausted(now=now_before_rst))
            persisted = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertFalse(persisted["exhausted"])
            self.assertEqual(persisted["claude_rem"], 1.0)
            self.assertIsNone(persisted["claude_reset_ts"])
            self.assertIsNone(persisted["gpt_reset_ts"])

        # 2. Older swarm(models) (step_ts <= error_ts) MUST NOT clear an active newer error before reset.
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t_step + 10.0,
                    "step_ts": t_step,
                    "error_ts": t_step + 10.0,
                    "exhausted": True,
                    "claude_rem": 0.0,
                    "claude_reset_ts": t_rst,
                    "gpt_rem": 0.0,
                    "gpt_reset_ts": t_rst,
                    "gemini_rem": 0.96,
                    "source": "post_tool_error",
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=now_before_rst))

        # 3. Expired claude_reset_ts and gpt_reset_ts (now >= reset_ts) clear reset_ts and stale 0.0 fractions.
        self.transcript_full_path.write_text("", encoding="utf-8")
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t_rst - 5.0,
                    "step_ts": t_step,
                    "error_ts": t_err,
                    "exhausted": True,
                    "claude_rem": 0.0,
                    "claude_reset_ts": t_rst,
                    "gpt_rem": 0.0,
                    "gpt_reset_ts": t_rst,
                    "gemini_rem": 0.96,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_rst + 10.0))
            expired = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertFalse(expired["exhausted"])
            self.assertIsNone(expired["claude_reset_ts"])
            self.assertEqual(expired["claude_rem"], 1.0)
            self.assertIsNone(expired["gpt_reset_ts"])
            self.assertEqual(expired["gpt_rem"], 1.0)
            self.assertFalse(gpt_pool_exhausted(now=t_rst + 10.0))

        # 4. Expired legacy grace-window error without reset_ts clears stale exhausted=True + 0.0 even with step_ts.
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t_err,
                    "step_ts": t_err,
                    "error_ts": t_err,
                    "exhausted": True,
                    "claude_rem": 0.0,
                    "claude_reset_ts": None,
                    "gpt_rem": 0.0,
                    "gpt_reset_ts": None,
                    "gemini_rem": 0.96,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_err + 2500.0))
            expired_grace = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertFalse(expired_grace["exhausted"])
            self.assertEqual(expired_grace["claude_rem"], 1.0)
            self.assertEqual(expired_grace["gpt_rem"], 1.0)

    def test_batched_system_message_envelopes_filter_sender_and_markers_per_segment(self) -> None:
        from eutectic.quota import _extract_system_alert_text

        t0 = 1796513532.0
        future_iso = iso_utc(t0 + 200_000.0)

        # 1. System board-nudge envelope followed by peer envelope mentioning quota exhaustion
        #    (both raw prose and fenced fake sender=system fixture) must NOT trigger a false 429.
        system_nudge_plus_peer = (
            "The following is a <SYSTEM_MESSAGE> not actually sent by the user.\n\n"
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-12-08T12:29:15Z sender=system priority=MESSAGE_PRIORITY_HIGH "
            "content=[swarm] new board message #70\n"
            "</SYSTEM_MESSAGE>\n"
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-12-08T12:29:15Z sender=30be00ed-97f2-4f0e-959d-7c48a580432e "
            "priority=MESSAGE_PRIORITY_HIGH content=Peer summary: third-party quota reached "
            f"RESOURCE_EXHAUSTED (429) resets at {future_iso}\n"
            "```\n"
            "[Message] timestamp=2026-12-08T12:29:16Z sender=system priority=MESSAGE_PRIORITY_HIGH "
            f"content=third-party quota reached RESOURCE_EXHAUSTED (429) resets at {future_iso}\n"
            "```\n"
            "</SYSTEM_MESSAGE>"
        )
        extracted_nudge = _extract_system_alert_text(system_nudge_plus_peer)
        self.assertIn("[swarm] new board message #70", extracted_nudge)
        self.assertNotIn("RESOURCE_EXHAUSTED", extracted_nudge)
        self.assertNotIn("third-party quota reached", extracted_nudge.lower())

        self.transcript_full_path.write_text(
            make_system_quota_error_line(t0, system_nudge_plus_peer) + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertIsNone(poll_transcripts_for_quota(str(self.transcript_path), now=t0 + 20.0))
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t0 + 20.0))

        # 2. Peer envelope followed by genuine sender=system 429 envelope preserves the real alert.
        peer_plus_genuine_429 = (
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-12-08T12:29:15Z sender=30be00ed-97f2-4f0e-959d-7c48a580432e "
            "priority=MESSAGE_PRIORITY_HIGH content=Peer check-in note.\n"
            "[Message] timestamp=2026-12-08T12:29:16Z sender=system priority=MESSAGE_PRIORITY_HIGH "
            f"content=Worker failed: Third-party quota reached (HTTP 429) resets at {future_iso}\n"
            "</SYSTEM_MESSAGE>"
        )
        extracted_peer_first = _extract_system_alert_text(peer_plus_genuine_429)
        self.assertNotIn("Peer check-in note", extracted_peer_first)
        self.assertIn("Third-party quota reached", extracted_peer_first)

        self.transcript_full_path.write_text(
            make_system_quota_error_line(t0 + 10.0, peer_plus_genuine_429) + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            snap_peer_first = poll_transcripts_for_quota(str(self.transcript_path), now=t0 + 30.0)
            self.assertIsNotNone(snap_peer_first)
            assert snap_peer_first is not None
            self.assertTrue(snap_peer_first["exhausted"])
            self.assertAlmostEqual(snap_peer_first["claude_reset_ts"], t0 + 200_000.0, places=2)

        # 3. Genuine sender=system 429 envelope batched with worker assignment envelope
        #    (and plain leading 429 text batched with worker assignment) preserves the real alert.
        genuine_429_plus_assignment = (
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-12-08T12:29:15Z sender=system priority=MESSAGE_PRIORITY_HIGH "
            f"content=Worker failed: Third-party quota reached (HTTP 429) resets at {future_iso}\n"
            "</SYSTEM_MESSAGE>\n"
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-12-08T12:29:16Z sender=system priority=MESSAGE_PRIORITY_HIGH "
            "content=You have just started. Your assignment: audit diff.\n"
            "</SYSTEM_MESSAGE>"
        )
        extracted_with_assign = _extract_system_alert_text(genuine_429_plus_assignment)
        self.assertIn("Third-party quota reached", extracted_with_assign)
        self.assertNotIn("You have just started. Your assignment", extracted_with_assign)

        self.transcript_full_path.write_text(
            make_system_quota_error_line(t0 + 20.0, genuine_429_plus_assignment) + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            snap_with_assign = poll_transcripts_for_quota(str(self.transcript_path), now=t0 + 40.0)
            self.assertIsNotNone(snap_with_assign)
            assert snap_with_assign is not None
            self.assertTrue(snap_with_assign["exhausted"])
            self.assertAlmostEqual(snap_with_assign["claude_reset_ts"], t0 + 200_000.0, places=2)

        plain_leading_429_plus_assignment = (
            f"Worker failed: Third-party quota reached (HTTP 429) resets at {future_iso}\n"
            "[Message] timestamp=2026-12-08T12:29:16Z sender=30be00ed-97f2-4f0e-959d-7c48a580432e "
            "priority=MESSAGE_PRIORITY_HIGH content=You have just started. Your assignment: fix bug.\n"
        )
        extracted_leading = _extract_system_alert_text(plain_leading_429_plus_assignment)
        self.assertIn("Third-party quota reached", extracted_leading)
        self.assertNotIn("You have just started. Your assignment", extracted_leading)

    def test_per_pool_transient_429_isolation_snapshot_immunity_and_expiry(self) -> None:
        self.assertEqual(
            TRANSIENT_429_POOLS,
            frozenset({"claude-opus", "claude-sonnet", "claude-haiku", "gpt", "gemini"}),
        )
        self.assertEqual(model_pool_for("claude-opus-5-5-high"), "claude-opus")
        self.assertEqual(model_pool_for("claude-sonnet-5-5-high"), "claude-sonnet")
        self.assertEqual(model_pool_for("claude-haiku-4-5"), "claude-haiku")
        self.assertEqual(model_pool_for("gpt-5.4-high"), "gpt")
        self.assertEqual(model_pool_for("o3-mini"), "gpt")
        self.assertEqual(model_pool_for("gemini-4-carbon-high"), "gemini")
        self.assertEqual(model_pool_for("gemini-4-neon-xhigh"), "gemini")
        self.assertIsNone(model_pool_for("unknown-model"))

        t0 = 1797000000.0
        env_clean = {
            "EUTECTIC_CLAUDE_QUOTA": "",
            "AGY_ROUTER_CLAUDE_QUOTA": "",
            "EUTECTIC_GPT_QUOTA": "",
            "AGY_ROUTER_GPT_QUOTA": "",
            "EUTECTIC_GEMINI_QUOTA": "",
            "AGY_ROUTER_GEMINI_QUOTA": "",
        }
        with mock.patch.dict(os.environ, env_clean):
            # 1. Transient HTTP 429 on claude-opus isolates ONLY claude-opus (not sonnet, gpt, or gemini).
            with mock.patch("eutectic.quota.time.time", return_value=t0):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "audit-opus",
                                "model": "claude-opus-5-5-high",
                            },
                        },
                        "error": "HTTP 429 Too Many Requests: transient capacity limit",
                    }
                )
            pools_after_opus = active_429_pools(transcript_path=str(self.transcript_path), now=t0 + 10.0)
            self.assertEqual(set(pools_after_opus.keys()), {"claude-opus"})
            self.assertAlmostEqual(pools_after_opus["claude-opus"], t0, places=3)
            self.assertTrue(is_pool_in_429_cooldown("claude-opus-5-5-high", now=t0 + 10.0))
            self.assertFalse(is_pool_in_429_cooldown("claude-sonnet-5-5-high", now=t0 + 10.0))
            self.assertFalse(is_pool_in_429_cooldown("gpt-5.4-high", now=t0 + 10.0))
            self.assertFalse(is_pool_in_429_cooldown("gemini-4-carbon-high", now=t0 + 10.0))
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t0 + 10.0))
            self.assertFalse(gpt_pool_exhausted(now=t0 + 10.0))

            # 2. Newer 100% swarm(models) snapshot MUST NOT clear active transient 429 before 900s expiry.
            t_snap = t0 + 120.0
            self.transcript_full_path.write_text(
                make_swarm_models_line(t_snap, "100%", "96%", gpt_pct="100%") + "\n",
                encoding="utf-8",
            )
            with mock.patch("eutectic.quota.time.time", return_value=t_snap + 1.0):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "swarm", "args": {"action": "models"}},
                    }
                )
            persisted = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertFalse(persisted["exhausted"])
            self.assertEqual(persisted["claude_rem"], 1.0)
            self.assertIn("claude-opus", persisted.get("pool_429_ts", {}))
            self.assertTrue(
                is_pool_in_429_cooldown(
                    "claude-opus-5-5-high",
                    transcript_path=str(self.transcript_path),
                    now=t0 + 899.0,
                )
            )
            self.assertFalse(
                is_pool_in_429_cooldown(
                    "claude-sonnet-5-5-high",
                    transcript_path=str(self.transcript_path),
                    now=t0 + 899.0,
                )
            )

            # 3. Exact 900s boundary: transient cooldown expires immediately at t0 + 900.0 and
            #    prunes from quota_cache.json on the next TTL reconciliation.
            self.assertFalse(
                is_pool_in_429_cooldown(
                    "claude-opus-5-5-high",
                    transcript_path=str(self.transcript_path),
                    now=t0 + 900.0,
                )
            )
            self.assertEqual(
                active_429_pools(transcript_path=str(self.transcript_path), now=t0 + 905.0),
                {},
            )
            self.assertEqual(
                active_429_pools(transcript_path=str(self.transcript_path), now=t0 + 935.0),
                {},
            )
            pruned = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertNotIn("pool_429_ts", pruned)

            # 4. Separate transient 429s on claude-sonnet, gpt, and gemini stay isolated per pool.
            t_sonnet = t0 + 1000.0
            with mock.patch("eutectic.quota.time.time", return_value=t_sonnet):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "grunt-sonnet",
                                "model": "claude-sonnet-5-5-high",
                            },
                        },
                        "error": "RESOURCE_EXHAUSTED (status 429)",
                    }
                )
            self.assertEqual(
                set(active_429_pools(now=t_sonnet + 5.0).keys()),
                {"claude-sonnet"},
            )
            self.assertFalse(is_pool_in_429_cooldown("claude-opus-5-5-high", now=t_sonnet + 5.0))
            self.assertFalse(gpt_pool_exhausted(now=t_sonnet + 5.0))

            t_gpt = t_sonnet + 20.0
            with mock.patch("eutectic.quota.time.time", return_value=t_gpt):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "gpt-worker",
                                "model": "gpt-5.4-high",
                            },
                        },
                        "error": "HTTP 429 rate_limit exceeded",
                    }
                )
            self.assertEqual(
                set(active_429_pools(now=t_gpt + 5.0).keys()),
                {"claude-sonnet", "gpt"},
            )
            self.assertTrue(gpt_pool_exhausted(now=t_gpt + 5.0))
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_gpt + 5.0))
            self.assertFalse(is_pool_in_429_cooldown("claude-opus-5-5-high", now=t_gpt + 5.0))
            self.assertFalse(is_pool_in_429_cooldown("gemini-4-carbon-high", now=t_gpt + 5.0))

            t_gem = t_gpt + 20.0
            with mock.patch("eutectic.quota.time.time", return_value=t_gem):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {
                            "name": "swarm",
                            "args": {
                                "action": "add",
                                "name": "gem-worker",
                                "model": "gemini-4-neon-xhigh",
                            },
                        },
                        "error": "HTTP 429 Too Many Requests",
                    }
                )
            self.assertEqual(
                set(active_429_pools(now=t_gem + 5.0).keys()),
                {"claude-sonnet", "gpt", "gemini"},
            )
            self.assertFalse(is_pool_in_429_cooldown("claude-opus-5-5-high", now=t_gem + 5.0))

    def test_worker_crash_roster_resolution_records_pool_429_and_survives_100pct_snapshot(self) -> None:
        t_crash = 1797100000.0
        t_snap = t_crash + 90.0
        self.roster_state_path.write_text(
            json.dumps(
                {
                    "conv1:audit-opus-1": {
                        "role_class": "auditor",
                        "effective_model": "claude-opus-5-5-high",
                        "ts": t_crash - 30.0,
                    },
                    "conv1:grunt-sonnet-1": {
                        "role_class": "grunt",
                        "effective_model": "claude-sonnet-5-5-high",
                        "ts": t_crash - 20.0,
                    },
                }
            ),
            encoding="utf-8",
        )
        # 1. Transcript worker crash WITHOUT model name in text or reset timestamp resolves via roster
        #    to claude-opus ONLY and survives a newer 100% swarm(models) snapshot in the same transcript.
        opus_crash = (
            "<SYSTEM_MESSAGE>\n"
            "[Message] timestamp=2026-12-13T10:00:00Z sender=system priority=MESSAGE_PRIORITY_HIGH "
            'content=The subagent Swarm Worker (audit-opus-1) (worker) with id "a1b2c3d4" '
            "encountered an error: RESOURCE_EXHAUSTED (code 429).\n"
            "</SYSTEM_MESSAGE>"
        )
        self.transcript_full_path.write_text(
            make_system_quota_error_line(t_crash, opus_crash)
            + "\n"
            + make_swarm_models_line(t_snap, "100%", "95%", gpt_pct="100%")
            + "\n",
            encoding="utf-8",
        )
        env_clean = {
            "EUTECTIC_CLAUDE_QUOTA": "",
            "AGY_ROUTER_CLAUDE_QUOTA": "",
            "EUTECTIC_GPT_QUOTA": "",
            "AGY_ROUTER_GPT_QUOTA": "",
        }
        with mock.patch.dict(os.environ, env_clean):
            polled = poll_transcripts_for_quota(str(self.transcript_path), now=t_snap + 30.0)
            self.assertIsNotNone(polled)
            assert polled is not None
            self.assertFalse(polled["exhausted"])
            self.assertEqual(polled["claude_rem"], 1.0)
            self.assertEqual(set(polled.get("pool_429_ts", {}).keys()), {"claude-opus"})
            self.assertAlmostEqual(polled["pool_429_ts"]["claude-opus"], t_crash, places=2)

            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_snap + 30.0))
            self.assertTrue(
                is_pool_in_429_cooldown(
                    "claude-opus-5-5-high",
                    transcript_path=str(self.transcript_path),
                    now=t_crash + 899.0,
                )
            )
            self.assertFalse(
                is_pool_in_429_cooldown(
                    "claude-sonnet-5-5-high",
                    transcript_path=str(self.transcript_path),
                    now=t_crash + 899.0,
                )
            )
            self.assertFalse(
                is_pool_in_429_cooldown(
                    "claude-opus-5-5-high",
                    transcript_path=str(self.transcript_path),
                    now=t_crash + 900.0,
                )
            )

            # 2. PostToolUse error with omitted `model` resolves worker name from worker_roster.json.
            t_post = t_crash + 1000.0
            with mock.patch("eutectic.quota.time.time", return_value=t_post):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {
                            "name": "swarm",
                            "args": {"action": "model", "name": "grunt-sonnet-1"},
                        },
                        "error": "HTTP 429 Too Many Requests",
                    }
                )
            pools_post = active_429_pools(now=t_post + 10.0)
            self.assertEqual(set(pools_post.keys()), {"claude-sonnet"})
            self.assertFalse(is_pool_in_429_cooldown("claude-opus-5-5-high", now=t_post + 10.0))
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_post + 10.0))


if __name__ == "__main__":
    unittest.main()
