"""Unit tests for the 5-package suite dispatch and session replay benchmark harness."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_SCRIPT = REPO_ROOT / "benchmarks" / "bench_suite_dispatch.py"


class TestBenchSuiteDispatch(unittest.TestCase):
    """Verify bench_suite_dispatch.py CLI, JSON schema, monotonicity, replay outcomes, and gates."""

    def _run_bench(
        self,
        args: list[str],
        *,
        env_overrides: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.pop("EUTECTIC_SUITE_ROOTS", None)
        env.pop("MODEL_ROUTER_SUITE_ROOTS", None)
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(
            [sys.executable, str(BENCH_SCRIPT), *args],
            capture_output=True,
            text=True,
            cwd=str(REPO_ROOT),
            env=env,
            check=False,
        )

    def test_bench_suite_dispatch_cli_json_schema_and_replay_outcomes(self) -> None:
        proc = self._run_bench(
            ["--warm-iterations", "80", "--cold-iterations", "2", "--assert-replay", "--json"]
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertNotIn("\u2014", proc.stdout)
        self.assertNotIn("\u2013", proc.stdout)

        report: dict[str, Any] = json.loads(proc.stdout)
        env_info = report["environment"]
        self.assertIn("python_version", env_info)
        self.assertIn("system", env_info)
        self.assertIn("machine", env_info)
        self.assertIn("python_executable", env_info)

        suite = report["suite"]
        self.assertEqual(
            suite["stage_order"],
            [
                "git_ledger_rotate",
                "ast_merge_gate",
                "execution_governor",
                "epistemic_hooks",
                "eutectic",
            ],
        )
        self.assertIn("eutectic", suite["loaded_stages"])

        rows_by_id = {row["id"]: row for row in report["rows"]}
        expected_ids = {
            "warm_bash_pytest",
            "warm_edit_governed_doc",
            "warm_bash_git_status",
            "warm_task_rewrite",
            "warm_single_gate",
            "warm_aggregate",
            "cold_single_gate",
            "cold_suite_dispatch",
        }
        self.assertTrue(expected_ids.issubset(rows_by_id.keys()))
        self.assertEqual(rows_by_id["warm_single_gate"]["iterations"], 80)
        self.assertEqual(rows_by_id["warm_aggregate"]["iterations"], 80)
        self.assertEqual(rows_by_id["cold_single_gate"]["iterations"], 2)
        self.assertEqual(rows_by_id["cold_suite_dispatch"]["iterations"], 2)

        for row in report["rows"]:
            p50 = float(row["p50_ms"])
            p95 = float(row["p95_ms"])
            p99 = float(row["p99_ms"])
            self.assertGreaterEqual(p50, 0.0)
            self.assertLessEqual(p50, p95)
            self.assertLessEqual(p95, p99)
            self.assertGreater(float(row["ops_per_sec"]), 0.0)
            self.assertGreaterEqual(float(row["session_100_calls_s"]), 0.0)
            self.assertEqual(row["llm_tokens"], 0)

        comp = report["comparison"]
        self.assertGreater(float(comp["speedup_cold_single_gate_vs_warm_single_gate"]), 1.0)
        self.assertGreater(float(comp["speedup_single_cli_vs_warm_inproc"]), 1.0)
        self.assertTrue(comp["monotonic_p50"])

        if suite["subprocess_chain_mode"] == "real_5_package":
            self.assertIn("cold_five_subprocess_chain", rows_by_id)
            self.assertEqual(rows_by_id["cold_five_subprocess_chain"]["iterations"], 2)
            self.assertLess(
                float(comp["warm_single_gate_p50_ms"]),
                float(comp["warm_aggregate_p50_ms"]),
            )
            self.assertLess(
                float(comp["warm_aggregate_p50_ms"]),
                float(comp["cold_single_gate_p50_ms"]),
            )
            self.assertLess(
                float(comp["cold_single_gate_p50_ms"]),
                float(comp["cold_suite_dispatch_p50_ms"]),
            )
            self.assertLess(
                float(comp["cold_suite_dispatch_p50_ms"]),
                float(comp["cold_five_subprocess_p50_ms"]),
            )
            self.assertGreater(float(comp["speedup_five_subproc_vs_warm_inproc"]), 1.0)
            self.assertGreater(float(comp["speedup_five_subproc_vs_single_cli"]), 1.0)
            self.assertGreater(
                float(comp["session_100_calls_five_subproc_s"]),
                float(comp["session_100_calls_single_cli_s"]),
            )
            self.assertGreater(float(comp["session_100_calls_saved_single_cli_s"]), 0.0)

        replay = report["replay_outcomes"]
        self.assertTrue(replay["all_assertions_passed"])
        self.assertEqual(replay["tier_rewrites"], {"opus_to_sonnet": 3, "opus_to_haiku": 2})
        self.assertEqual(replay["architect_coding_loop_redirects"], 2)
        self.assertEqual(replay["replay_summary"]["files_scanned"], 2)
        self.assertGreater(float(replay["replay_summary"]["frontier_offload_fraction"]), 0.5)

        cats_by_id = {cat["id"]: cat for cat in replay["categories"]}
        self.assertEqual(
            set(cats_by_id.keys()),
            {
                "mechanical_tier_offload",
                "cache_hysteresis_veto",
                "duplicate_unchanged_reread",
                "heavy_parent_edit_cap",
                "clean_room_self_grade_audit",
            },
        )
        for cat in replay["categories"]:
            self.assertEqual(cat["caught"], cat["expected"])
            self.assertEqual(cat["false_blocks"], 0)
            self.assertEqual(cat["llm_tokens"], 0)

        agg = replay["aggregate"]
        self.assertEqual(agg["caught"], 19)
        self.assertEqual(agg["expected"], 19)
        self.assertEqual(agg["false_blocks"], 0)
        self.assertEqual(agg["compliant_total"], 15)
        self.assertEqual(float(agg["catch_rate"]), 1.0)
        self.assertEqual(float(agg["false_block_rate"]), 0.0)

    def test_bench_suite_dispatch_single_repo_fallback_and_require_all_stages(self) -> None:
        single_env = {"EUTECTIC_SUITE_ROOTS": str(REPO_ROOT)}

        proc = self._run_bench(
            ["--warm-iterations", "20", "--cold-iterations", "1", "--assert-replay", "--json"],
            env_overrides=single_env,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        report = json.loads(proc.stdout)
        self.assertEqual(report["suite"]["subprocess_chain_mode"], "skipped_missing_siblings")
        self.assertIn("eutectic", report["suite"]["loaded_stages"])
        self.assertIsNone(report["comparison"]["cold_five_subprocess_p50_ms"])
        self.assertTrue(report["replay_outcomes"]["all_assertions_passed"])
        row_ids = [row["id"] for row in report["rows"]]
        self.assertIn("warm_single_gate", row_ids)
        self.assertIn("cold_single_gate", row_ids)
        self.assertIn("cold_suite_dispatch", row_ids)
        self.assertNotIn("cold_five_subprocess_chain", row_ids)

        proc_req = self._run_bench(
            ["--warm-iterations", "20", "--cold-iterations", "1", "--require-all-stages"],
            env_overrides=single_env,
        )
        self.assertEqual(proc_req.returncode, 1)
        self.assertIn("Missing required suite stages or hook scripts", proc_req.stderr)

    def test_bench_suite_dispatch_markdown_and_threshold_gates(self) -> None:
        single_env = {"EUTECTIC_SUITE_ROOTS": str(REPO_ROOT)}

        proc_pass = self._run_bench(
            [
                "--warm-iterations",
                "40",
                "--cold-iterations",
                "1",
                "--assert-replay",
                "--assert-p50-ms",
                "500.0",
                "--assert-p99-ms",
                "2000.0",
            ],
            env_overrides=single_env,
        )
        self.assertEqual(proc_pass.returncode, 0, msg=f"stderr:\n{proc_pass.stderr}")
        self.assertIn(
            "| Workload | Iterations | p50 (ms) | p95 (ms) | p99 (ms) | 100 Calls (s) | Throughput (ops/s) | LLM Tokens |",
            proc_pass.stdout,
        )
        self.assertIn(
            "### Multi-Agent Session Replay & Policy Outcomes (`eutectic --replay` + `decide()`)",
            proc_pass.stdout,
        )
        self.assertIn("PASS: max warm p50=", proc_pass.stdout)
        self.assertIn("PASS: max warm p99=", proc_pass.stdout)
        self.assertIn("PASS: session replay outcomes caught=19/19 (100.0%)", proc_pass.stdout)
        self.assertNotIn("\u2014", proc_pass.stdout)
        self.assertNotIn("\u2013", proc_pass.stdout)

        proc_fail = self._run_bench(
            [
                "--warm-iterations",
                "20",
                "--cold-iterations",
                "1",
                "--assert-p50-ms",
                "0.000001",
            ],
            env_overrides=single_env,
        )
        self.assertEqual(proc_fail.returncode, 1)
        self.assertIn("exceeded --assert-p50-ms", proc_fail.stderr)


if __name__ == "__main__":
    unittest.main()
