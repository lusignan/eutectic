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
from model_router import (
    RouterConfig,
    claude_pool_exhausted,
    decide,
    effective_builder_xhigh_floors,
    explain_swarm_route,
    gemini_remaining_fraction,
    gpt_pool_exhausted,
    parse_iso_utc,
    parse_pct_fraction,
    parse_reset_timestamp,
    poll_ls_for_quota,
    poll_transcripts_for_quota,
    refresh_quota_snapshot,
)
from model_router.quota import candidate_full_transcripts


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

        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_step1 + 5.0))
            warm_cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(warm_cache["step_ts"], t_step1, places=3)

            with mock.patch("model_router.quota.time.time", return_value=t_post):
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

        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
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
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            with mock.patch("model_router.quota.time.time", return_value=t_post):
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
                "MODEL_ROUTER_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_healthy):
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
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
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
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            with mock.patch("model_router.quota.time.time", return_value=t_err):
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
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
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
                "MODEL_ROUTER_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_snap):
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
        with mock.patch("model_router.quota.time.time", return_value=base):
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
                "MODEL_ROUTER_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_healthy):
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
                "MODEL_ROUTER_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_exhausted):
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
                "MODEL_ROUTER_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_low_gem):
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
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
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
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_err + 15.0))
            snap = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertTrue(snap["exhausted"])
            self.assertEqual(snap["claude_rem"], 0.0)
            self.assertEqual(snap["gpt_rem"], 0.0)
            self.assertAlmostEqual(snap["claude_reset_ts"], expected_rst, places=2)
            self.assertAlmostEqual(snap["gpt_reset_ts"], expected_rst, places=2)
            self.assertAlmostEqual(snap["error_ts"], t_err, places=2)
            self.assertTrue(gpt_pool_exhausted(now=t_err + 15.0))

            # Even if a newer swarm(models) step appears healthy before expected_rst, cached error_ts holds.
            with self.transcript_full_path.open("a", encoding="utf-8") as fh:
                fh.write(make_swarm_models_line(t_err + 60.0, "100%", "90%", gpt_pct="100%") + "\n")
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_err + 120.0))

            # Once now >= expected_rst, exhaustion clears cleanly.
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=expected_rst + 5.0))
            self.assertFalse(gpt_pool_exhausted(now=expected_rst + 5.0))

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
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=now))
            self.assertTrue(gpt_pool_exhausted(now=now))
            self.assertFalse(gpt_pool_exhausted(now=t_reset + 10.0))

        # Stage 7: explicit gpt-5 fails over when gpt_pool_exhausted is True (via cache or env).
        with mock.patch("model_router.quota.time.time", return_value=now):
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

        # Env override MODEL_ROUTER_GPT_QUOTA=0.50 restores passthrough.
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_GPT_QUOTA": "0.50"}):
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
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            with mock.patch("model_router.quota.time.time", return_value=t_err):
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
            with mock.patch("model_router.quota.time.time", return_value=t_err + 5.0):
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

        # 1B: <SYSTEM_MESSAGE> 429 cached, then a newer 5h "100%" swarm(models) flushes and PostToolUse fires.
        self.cache_path.unlink()
        alert_text = "Worker failed: Third-party quota reached (HTTP 429). Resets in 98h45m24s."
        self.transcript_full_path.write_text(
            make_swarm_models_line(t_err - 30.0, "65%", "91%", gpt_pct="65%")
            + "\n"
            + make_system_quota_error_line(t_err, alert_text, source="SYSTEM", msg_type="SYSTEM_MESSAGE")
            + "\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "", "AGY_ROUTER_CLAUDE_QUOTA": ""}):
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_err + 10.0))
            with self.transcript_full_path.open("a", encoding="utf-8") as fh:
                fh.write(make_swarm_models_line(t_err + 60.0, "100%", "90%", gpt_pct="100%") + "\n")
            with mock.patch("model_router.quota.time.time", return_value=t_err + 65.0):
                decide(
                    {
                        "hookEventName": "PostToolUse",
                        "transcriptPath": str(self.transcript_path),
                        "toolCall": {"name": "swarm", "args": {"action": "models"}},
                    }
                )
            after_models = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.assertTrue(after_models["exhausted"])
            self.assertEqual(after_models["claude_rem"], 0.0)
            self.assertEqual(after_models["gpt_rem"], 0.0)
            self.assertAlmostEqual(after_models["error_ts"], t_err, places=2)
            self.assertAlmostEqual(after_models["claude_reset_ts"], expected_rst, places=2)
            self.assertTrue(claude_pool_exhausted(str(self.transcript_path), now=t_err + 120.0))
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=expected_rst + 5.0))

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
                "MODEL_ROUTER_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_healthy):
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
                "MODEL_ROUTER_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_healthy):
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
                "MODEL_ROUTER_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_healthy):
            # Initial poll loads transcript (Claude 55%, GPT 0%).
            self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t0))
            self.assertTrue(gpt_pool_exhausted(now=t0))

            # Across two consecutive 30s TTL expirations, 5h LS RPC must NOT clear weekly GPT cap.
            for t_later in (t0 + 35.0, t0 + 75.0):
                ls_tick = dict(ls_healthy, ts=t_later)
                with mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_tick):
                    self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_later))
                    self.assertTrue(gpt_pool_exhausted(now=t_later))
                    cached = json.loads(self.cache_path.read_text(encoding="utf-8"))
                    self.assertEqual(cached["gpt_rem"], 0.0)
                    self.assertAlmostEqual(cached["gpt_reset_ts"], t_reset, places=2)

            # Once now >= t_reset, LS refresh clears GPT exhaustion cleanly.
            ls_after = dict(ls_healthy, ts=t_reset + 10.0)
            with mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_after):
                self.assertFalse(claude_pool_exhausted(str(self.transcript_path), now=t_reset + 10.0))
                self.assertFalse(gpt_pool_exhausted(now=t_reset + 10.0))
                cached_after = json.loads(self.cache_path.read_text(encoding="utf-8"))
                self.assertEqual(cached_after["gpt_rem"], 1.0)

        # Stage 7 on gpt-oss-120b-medium respects simulated gemini_quota_override=0.01 (no failover when
        # Gemini is below fallback floor) vs healthy Gemini headroom (fails over).
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_GPT_QUOTA": "0.0"}):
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
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_GEMINI_QUOTA": "", "AGY_ROUTER_GEMINI_QUOTA": ""}):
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
                "MODEL_ROUTER_GEMINI_QUOTA": "0.25",
                "MODEL_ROUTER_GEMINI_RESET_TS": "",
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
                "MODEL_ROUTER_CLAUDE_QUOTA": "",
                "AGY_ROUTER_CLAUDE_QUOTA": "",
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999",
                "ANTIGRAVITY_CSRF_TOKEN": "tok",
            },
        ), mock.patch("model_router.quota.poll_ls_for_quota", return_value=ls_snap):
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


if __name__ == "__main__":
    unittest.main()
