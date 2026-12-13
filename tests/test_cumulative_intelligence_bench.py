"""Unit tests for benchmarks/bench_cumulative_intelligence.py (13 deterministic checks)."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
BENCH_SCRIPT = REPO_ROOT / "benchmarks" / "bench_cumulative_intelligence.py"
_HOME_PATH_RE = re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+/", re.IGNORECASE)


def _load_bench_module() -> Any:
    mod_name = "_eutectic_test_bench_cumulative_intelligence"
    existing = sys.modules.get(mod_name)
    if existing is not None:
        return existing
    if str(SRC_DIR) not in sys.path:
        sys.path.insert(0, str(SRC_DIR))
    spec = importlib.util.spec_from_file_location(mod_name, BENCH_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load benchmark module from {BENCH_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


class TestCumulativeIntelligenceBench(unittest.TestCase):
    """Verify bench_cumulative_intelligence.py CLI, JSON schema, and all 6 subsystem suites."""

    bench: Any

    @classmethod
    def setUpClass(cls) -> None:
        cls.bench = _load_bench_module()

    def _run_cli(
        self,
        args: list[str],
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        src_str = str(SRC_DIR)
        existing_pp = env.get("PYTHONPATH", "").strip()
        if existing_pp:
            parts = [p for p in existing_pp.split(os.pathsep) if p and p != src_str]
            env["PYTHONPATH"] = os.pathsep.join([src_str, *parts])
        else:
            env["PYTHONPATH"] = src_str
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, str(BENCH_SCRIPT), *args],
            capture_output=True,
            text=True,
            cwd=str(REPO_ROOT),
            env=env,
            check=False,
        )

    def test_cli_json_output_schema_and_hygiene(self) -> None:
        proc = self._run_cli(
            [
                "--shim-iterations",
                "12",
                "--warm-iterations",
                "30",
                "--cold-iterations",
                "2",
                "--topology-iterations",
                "60",
                "--json",
                "--assert-all",
            ]
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertNotIn("\u2014", proc.stdout)
        self.assertNotIn("\u2013", proc.stdout)
        self.assertIsNone(_HOME_PATH_RE.search(proc.stdout))

        report: dict[str, Any] = json.loads(proc.stdout)
        self.assertEqual(report["schema_version"], "eutectic-cumulative-intelligence-bench-v1")
        self.assertEqual(report["llm_tokens"], 0)
        self.assertTrue(report["all_assertions_passed"])
        for key in (
            "environment",
            "daemon_transport",
            "cross_wave_learning",
            "ast_context_compiler",
            "dyad_disagreement_resolver",
            "certified_procedures",
            "elastic_topology",
            "assertions",
        ):
            self.assertIn(key, report)
        self.assertTrue(all(bool(v) for v in report["assertions"].values()))
        self.assertGreaterEqual(int(report["daemon_transport"]["stage_count"]), 1)
        self.assertIn("eutectic", report["daemon_transport"]["loaded_stages"])

    def test_cli_markdown_output_and_assert_all_flag(self) -> None:
        proc = self._run_cli(
            [
                "--shim-iterations",
                "6",
                "--warm-iterations",
                "20",
                "--cold-iterations",
                "1",
                "--topology-iterations",
                "40",
                "--assert-all",
            ]
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertNotIn("\u2014", proc.stdout)
        self.assertNotIn("\u2013", proc.stdout)
        self.assertIsNone(_HOME_PATH_RE.search(proc.stdout))
        for heading in (
            "### 1. C-Shim + FramedSuiteDaemon 5-Stage Hook Transport",
            "### 2. Cross-Wave Learning, HMAC Wave Sealing & Exact Fraction Amortization",
            "### 3. 2-Hop AST ContextCompiler vs Lexical BM25 & Structural Obligation Focus",
            "### 4. Blinded 1-Probe (<30s) DisagreementResolver",
            "### 5. Certified Domain Procedures & Counterfactual causal_audit()",
            "### 6. Elastic Topology Gating (`evaluate_elastic_topology`)",
        ):
            self.assertIn(heading, proc.stdout)
        self.assertIn("All assertions passed: True (LLM tokens: 0)", proc.stdout)

    def test_c_shim_daemon_roundtrip_speedup_and_fail_closed(self) -> None:
        created_sock_dirs: list[Path] = []
        orig_make_sock_dir = self.bench._make_short_socket_dir

        def _capture_sock_dir() -> Path:
            sock_dir: Path = orig_make_sock_dir()
            created_sock_dirs.append(sock_dir)
            return sock_dir

        with tempfile.TemporaryDirectory(prefix="eut_long_tmpdir_") as base_td:
            long_tmp = Path(base_td) / ("nested_worktree_tmpdir_" * 4)
            long_tmp.mkdir(parents=True, exist_ok=True)
            env_patch = {"TMPDIR": str(long_tmp)} if os.name == "posix" else {}
            with mock.patch.dict(os.environ, env_patch), mock.patch.object(
                self.bench, "_make_short_socket_dir", side_effect=_capture_sock_dir
            ):
                res: dict[str, Any] = self.bench.benchmark_daemon_transport(
                    shim_iterations=15,
                    warm_iterations=30,
                    cold_iterations=2,
                )

        self.assertEqual(res["llm_tokens"], 0)
        self.assertGreaterEqual(int(res["stage_count"]), 1)
        self.assertIn("eutectic", res["loaded_stages"])
        self.assertTrue(res["cold_fallback_verified"])

        warm = res["warm_sdk"]
        cold = res["cold_suite_dispatch"]
        self.assertLessEqual(warm["p50_ms"], warm["p95_ms"])
        self.assertLessEqual(warm["p95_ms"], warm["p99_ms"])
        self.assertLessEqual(cold["p50_ms"], cold["p95_ms"])
        self.assertLessEqual(cold["p95_ms"], cold["p99_ms"])

        if res["shim_available"]:
            self.assertEqual(len(created_sock_dirs), 1)
            sock_dir = created_sock_dirs[0]
            self.assertLess(len(str(sock_dir / "s.sock").encode("utf-8")), 104)
            self.assertFalse(sock_dir.exists())
            shim = res["c_shim_daemon"]
            self.assertIsNotNone(shim)
            self.assertEqual(shim["iterations"], 15)
            self.assertLessEqual(shim["p50_ms"], shim["p95_ms"])
            self.assertLessEqual(shim["p95_ms"], shim["p99_ms"])
            self.assertLess(shim["p50_ms"], cold["p50_ms"])
            self.assertGreater(float(res["shim_vs_cold_speedup_x"]), 1.0)
            self.assertGreater(float(shim["session_100_calls_s"]), 0.0)
            self.assertEqual(
                list(res["c_shim_by_harness"].keys()),
                ["claude_code", "google_antigravity", "gemini_cli"],
            )
            self.assertTrue(res["daemon_shutdown_clean"])
            self.assertTrue(res["post_shutdown_fail_closed"])

    def test_c_shim_fallback_when_compiler_unavailable(self) -> None:
        with mock.patch.object(self.bench, "compile_shim", return_value=None):
            res: dict[str, Any] = self.bench.benchmark_daemon_transport(
                shim_iterations=6,
                warm_iterations=15,
                cold_iterations=1,
            )
        self.assertFalse(res["shim_available"])
        self.assertIsNone(res["c_shim_daemon"])
        self.assertIsNone(res["shim_vs_cold_speedup_x"])
        self.assertGreaterEqual(int(res["stage_count"]), 1)
        self.assertTrue(res["cold_fallback_verified"])
        self.assertGreater(float(res["warm_sdk"]["ops_per_sec"]), 0.0)
        self.assertGreater(float(res["cold_suite_dispatch"]["p50_ms"]), 0.0)

        # Standalone single-stage checkout passes by default and fails only with require_all_stages=True.
        api = self.bench._load_suite_api()
        eutectic_only = {"eutectic": api.load_stage_handlers(stages=api.stages)["eutectic"]}
        standalone_api = self.bench._SuiteAPI(
            stages=api.stages,
            load_stage_handlers=lambda *a, **kw: dict(eutectic_only),
            dispatch_payload=api.dispatch_payload,
        )
        with mock.patch.dict(
            os.environ, {"EUTECTIC_SUITE_ROOTS": str(SRC_DIR)}
        ), mock.patch.object(
            self.bench, "_load_suite_api", return_value=standalone_api
        ), mock.patch.object(self.bench, "compile_shim", return_value=None):
            standalone_res: dict[str, Any] = self.bench.benchmark_daemon_transport(
                shim_iterations=3,
                warm_iterations=6,
                cold_iterations=1,
                require_all_stages=False,
            )
            self.assertEqual(standalone_res["loaded_stages"], ["eutectic"])
            self.assertEqual(standalone_res["stage_count"], 1)
            self.assertTrue(standalone_res["cold_fallback_verified"])
            with self.assertRaises(RuntimeError):
                self.bench.benchmark_daemon_transport(
                    shim_iterations=3,
                    warm_iterations=6,
                    cold_iterations=1,
                    require_all_stages=True,
                )

    def test_cross_wave_learning_accuracy_lift_and_hmac_sealing(self) -> None:
        res: dict[str, Any] = self.bench.benchmark_cross_wave_learning()
        self.assertEqual(res["llm_tokens"], 0)
        self.assertEqual(res["total_fresh_tasks"], 36)
        self.assertEqual(res["unique_task_fingerprints"], 36)
        self.assertEqual(res["wave_seals_count"], 3)
        self.assertTrue(res["replay_rejected"])
        self.assertTrue(res["tamper_detected"])

        w0, w1, w2 = res["waves"]
        self.assertEqual((w0["wave"], w1["wave"], w2["wave"]), (0, 1, 2))
        self.assertGreater(float(w1["learned_accuracy"]), float(w0["baseline_accuracy"]))
        self.assertGreater(float(w2["learned_accuracy"]), float(w0["baseline_accuracy"]))
        self.assertEqual(float(w1["learned_accuracy"]), 1.0)
        self.assertEqual(float(w2["learned_accuracy"]), 1.0)
        self.assertEqual((w0["admitted_count"], w0["rejected_count"]), (3, 2))

    def test_exact_fraction_amortization_dual_schedules_and_break_even(self) -> None:
        res: dict[str, Any] = self.bench.benchmark_cross_wave_learning()
        self.assertTrue(res["schedule_a_to_b_exact_ratio_3x"])
        econ_a = res["economics"]["A"]
        econ_b = res["economics"]["B"]
        self.assertEqual((econ_a["input_per_million_usd"], econ_a["output_per_million_usd"]), (15.0, 75.0))
        self.assertEqual((econ_b["input_per_million_usd"], econ_b["output_per_million_usd"]), (5.0, 25.0))
        self.assertEqual(econ_a["units_per_usd"], 2_000_000_000)
        self.assertGreater(float(econ_a["marginal_per_task_cost_reduction_pct"]), 50.0)
        self.assertEqual(
            econ_a["marginal_per_task_cost_reduction_pct"],
            econ_b["marginal_per_task_cost_reduction_pct"],
        )
        self.assertEqual(econ_a["break_even_uses_0pct"], econ_b["break_even_uses_0pct"])
        self.assertEqual(econ_a["break_even_uses_25pct"], econ_b["break_even_uses_25pct"])
        self.assertEqual(econ_a["break_even_uses_50pct"], econ_b["break_even_uses_50pct"])
        self.assertGreaterEqual(int(econ_a["break_even_uses_0pct"]), 1)
        self.assertLessEqual(int(econ_a["break_even_uses_0pct"]), int(econ_a["break_even_uses_25pct"]))
        self.assertLessEqual(int(econ_a["break_even_uses_25pct"]), int(econ_a["break_even_uses_50pct"]))

    def test_artifact_auto_demotion_and_short_circuit(self) -> None:
        res: dict[str, Any] = self.bench.benchmark_cross_wave_learning()
        dem = res["demotion"]
        self.assertTrue(dem["low_precision_demoted"])
        self.assertTrue(dem["negative_roi_demoted"])
        self.assertTrue(dem["healthy_retained"])
        self.assertTrue(dem["low_precision_short_circuited"])
        self.assertTrue(dem["negative_roi_short_circuited"])

    def test_ast_context_compiler_beats_lexical_bm25_on_twenty_tasks(self) -> None:
        res: dict[str, Any] = self.bench.benchmark_ast_context_compiler()
        self.assertEqual(res["llm_tokens"], 0)
        self.assertEqual(res["task_count"], 20)
        self.assertEqual(res["ast_full_hit_count"], 20)
        self.assertEqual(float(res["ast_full_hit_pct"]), 100.0)
        self.assertGreater(int(res["ast_full_hit_count"]), int(res["bm25_full_hit_count"]))
        self.assertGreater(float(res["ast_site_recall_pct"]), float(res["bm25_site_recall_pct"]))
        self.assertGreater(float(res["full_hit_lift_pp"]), 0.0)
        self.assertGreater(float(res["token_compression_ratio"]), 2.0)
        self.assertGreater(float(res["tokens_pruned_pct"]), 50.0)

    def test_structural_obligation_focus_budget_and_deduplication(self) -> None:
        res: dict[str, Any] = self.bench.benchmark_ast_context_compiler()
        fm = res["focus_memory"]
        self.assertEqual(fm["tasks_emitted_first_turn"], 20)
        self.assertEqual(fm["tasks_deduplicated_repeat_turn"], 20)
        self.assertEqual(float(fm["dedup_suppression_rate"]), 1.0)
        self.assertLessEqual(int(fm["max_focus_tokens"]), 240)
        self.assertGreater(int(fm["max_focus_tokens"]), 0)
        self.assertTrue(fm["within_240_token_cap"])
        self.assertEqual(
            set(fm["signatures_exercised"]),
            {
                "conjugate_state_pair",
                "delegating_wrapper",
                "mro_contract_override",
                "multi_edge_relation",
            },
        )

    def test_dyad_disagreement_resolver_ten_cases_four_contrasts(self) -> None:
        res: dict[str, Any] = self.bench.benchmark_dyad_resolver()
        self.assertEqual(res["llm_tokens"], 0)
        self.assertEqual(res["total_cases"], 10)
        self.assertEqual(res["settled_in_1_probe"], 10)
        self.assertEqual(float(res["settlement_rate_pct"]), 100.0)
        self.assertTrue(res["all_4_contrasts_covered"])
        self.assertEqual(
            res["contrast_modes_covered"],
            ["balance", "concentration", "difference", "paired_median"],
        )
        self.assertLess(float(res["max_probe_cost_seconds"]), 30.0)
        self.assertLess(float(res["elapsed_s"]), 30.0)
        self.assertTrue(res["under_30s_budget"])
        self.assertEqual(res["premature_reveals_blocked"], 10)
        self.assertEqual(res["duplicate_settlements_blocked"], 10)
        self.assertEqual(res["over_budget_probes_skipped"], 10)

    def test_certified_procedures_all_three_families_and_abstention(self) -> None:
        res: dict[str, Any] = self.bench.benchmark_certified_procedures()
        self.assertEqual(res["llm_tokens"], 0)
        self.assertEqual(res["procedures_passed"], res["procedures_total"])
        self.assertEqual(float(res["procedure_verification_pct"]), 100.0)
        for fam in ("modular_roots", "affine_floor", "poly_basis"):
            self.assertIn(fam, res["procedures"])
            self.assertEqual(res["procedures"][fam]["passed"], res["procedures"][fam]["total"])
            self.assertGreater(res["procedures"][fam]["total"], 0)
        self.assertTrue(res["clean_abstention_verified"])
        self.assertEqual(res["corrupt_solver_rejected_count"], 3)
        self.assertTrue(res["corrupt_solver_auto_retired"])

    def test_counterfactual_causal_audit_spurious_rejection(self) -> None:
        res: dict[str, Any] = self.bench.benchmark_certified_procedures()
        audit = res["causal_audit"]
        self.assertEqual(audit["classifications_exact"], audit["total_cases"])
        self.assertEqual(audit["causal_admitted"], audit["causal_total"])
        self.assertEqual(audit["spurious_rejected"], audit["spurious_total"])
        self.assertEqual(float(audit["spurious_rejection_rate_pct"]), 100.0)
        self.assertEqual(audit["non_causal_admitted"], 0)

    def test_elastic_topology_gate_latency_and_coordination_savings(self) -> None:
        res: dict[str, Any] = self.bench.benchmark_elastic_topology(iterations=200)
        self.assertEqual(res["llm_tokens"], 0)
        self.assertEqual(res["local_solo_correct"], res["local_solo_total"])
        self.assertEqual(res["coupled_branch_correct"], res["coupled_branch_total"])
        self.assertEqual(float(res["classification_accuracy_pct"]), 100.0)
        lat = res["latency"]
        self.assertLess(float(lat["p50_ms"]), 1.0)
        self.assertLessEqual(float(lat["p50_ms"]), float(lat["p95_ms"]))
        self.assertLessEqual(float(lat["p95_ms"]), float(lat["p99_ms"]))
        self.assertTrue(res["under_1ms_p50"])
        self.assertEqual(float(res["coordination_spawns_avoided_pct"]), 50.0)
        self.assertGreater(float(res["economics"]["A"]["coordination_saved_usd"]), 0.0)
        self.assertEqual(
            res["economics"]["A"]["coordination_saved_units"],
            3 * res["economics"]["B"]["coordination_saved_units"],
        )


if __name__ == "__main__":
    unittest.main()
