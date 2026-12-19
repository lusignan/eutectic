"""Unit tests for Eutectic v0.4.0 cumulative intelligence, daemon transport, and CLI flags."""
from __future__ import annotations

import io
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from fractions import Fraction
from pathlib import Path
from typing import Any
from unittest import mock

from tests.helpers import SRC_DIR

# isort: split
import eutectic
import model_router
from eutectic import daemon as dm
from eutectic import economics as econ
from eutectic import store as store_mod
from eutectic.certificates import BUILTIN_PROCEDURES, ProcedureLibrary, causal_audit
from eutectic.cli import main
from eutectic.dyad import DisagreementError, ProbeSpec, seal
from eutectic.store import StoreIntegrityError

_CODEC_SRC = (
    "def normalize_tag(tag):\n    return tag.strip().lower()\n\nclass Codec:\n    def __init__(self):\n        self.buf = []\n"
    "    def _format_header(self, item):\n        return normalize_tag(item)\n    def encode_item(self, item):\n        self.buf.append(self._format_header(item))\n        return self.buf[-1]\n"
    "    def decode_item(self, raw):\n        return self.buf.pop() if self.buf else raw\n    def wrap_encode(self, item):\n        return self.encode_item(item)\n    def reset_state(self):\n        self.buf = []\n"
)


def _spawn_shim(shim: Path, sock: Path, payload_fd: int) -> tuple[float, dict[str, Any]]:
    os.lseek(payload_fd, 0, os.SEEK_SET)
    r_fd, w_fd = os.pipe()
    t0 = time.perf_counter()
    acts = [(os.POSIX_SPAWN_DUP2, payload_fd, 0), (os.POSIX_SPAWN_DUP2, w_fd, 1), (os.POSIX_SPAWN_CLOSE, r_fd), (os.POSIX_SPAWN_CLOSE, w_fd)]
    pid = os.posix_spawn(str(shim), [str(shim), str(sock)], os.environ, file_actions=acts)
    os.close(w_fd)
    chunks: list[bytes] = []
    try:
        while data := os.read(r_fd, 4096):
            chunks.append(data)
    finally:
        os.close(r_fd)
        _, status = os.waitpid(pid, 0)
    if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
        raise AssertionError(f"eutectic-shim status={status}")
    return (time.perf_counter() - t0) * 1000.0, json.loads(b"".join(chunks).decode("utf-8"))


class TestV040CumulativeIntelligence(unittest.TestCase):
    """Verify v0.4.0 store, economics, compiler, dyad, topology, transport, and CLI."""

    def test_curriculum_store_hmac_and_wave_admission(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = eutectic.CurriculumStore(root / "repo", state_dir=root / "state")
            props = [{"id": "p1", "rule": "keep"}, {"id": "p2", "rule": "drop"}]
            self.assertRaises(StoreIntegrityError, store.ingest_verified_wave, "swe", "0" * 64, [{"accepted": True}], "v1")
            seal_hex = store.seal_wave("swe", 0, props)
            self.assertRaises(StoreIntegrityError, store.seal_wave, "swe", 1, [{"id": "p3"}])
            self.assertRaises(StoreIntegrityError, store.ingest_verified_wave, "swe", "f" * 64, [{"accepted": True}, {"accepted": False}], "v1")
            rcpt = store.ingest_verified_wave("swe", seal_hex, [{"accepted": True}, {"accepted": False}], "v1")
            self.assertEqual((rcpt["admitted_count"], rcpt["rejected_count"]), (1, 1))
            self.assertEqual(store.read_snapshot()["admitted"]["swe"], [props[0]])
            self.assertRaises(StoreIntegrityError, store.ingest_verified_wave, "swe", seal_hex, [{"accepted": True}, {"accepted": False}], "v1")
            raw = json.loads(store.store_path.read_text(encoding="utf-8"))
            raw["data"]["admitted"]["swe"].append({"id": "forged"})
            store.store_path.write_text(json.dumps(raw), encoding="utf-8")
            self.assertRaises(StoreIntegrityError, store.read_snapshot)

    def test_lifecycle_ledger_exact_units_break_even_and_demotion(self) -> None:
        self.assertEqual(econ.UNITS_PER_USD, 2_000_000_000)
        usage = econ.TokenUsage(ordinary_input=100_000, cache_write=80_000, cache_read=200_000, output=10_000)
        self.assertEqual(econ.charge_units(usage, econ.SCHEDULE_A), 8_100_000_000)
        self.assertEqual(econ.break_even_uses(100, 200, 100, target_saving=0.25), 2)
        self.assertIsNone(econ.break_even_uses(100, 200, 160, target_saving=0.25))
        self.assertFalse(econ.should_demote_artifact(econ.ArtifactStats("a0", uses=2, verified_hits=0, verify_cost_units=99)))
        self.assertTrue(econ.should_demote_artifact(econ.ArtifactStats("a1", uses=3, verified_hits=1, gross_savings_units=99)))
        self.assertTrue(econ.should_demote_artifact(econ.ArtifactStats("a2", uses=3, verified_hits=3, verify_cost_units=50, gross_savings_units=40)))
        self.assertFalse(econ.should_demote_artifact(econ.ArtifactStats("a3", uses=4, verified_hits=3, verify_cost_units=10, gross_savings_units=100)))
        with tempfile.TemporaryDirectory() as td:
            ledger = eutectic.LifecycleLedger(eutectic.CurriculumStore(Path(td) / "repo", state_dir=Path(td) / "state"))
            ledger.record("acquisition", units=1_000_000_000, task_id="t0")
            ledger.record("serving", usage, econ.SCHEDULE_A, task_id="t1")
            ledger.record("verification", units=900_000_000, task_id="t1")
            s = ledger.summary(baseline_units=20_000_000_000)
            self.assertEqual((s["acquisition_cost_units"], s["marginal_cost_units"], s["total_cost_units"]), (1_000_000_000, 9_000_000_000, 10_000_000_000))
            self.assertAlmostEqual(ledger.net_savings_fraction(20_000_000_000), 0.5, places=6)

    def test_context_compiler_closure_loo_cv_and_focus_memory(self) -> None:
        files = {"pkg/codec.py": _CODEC_SRC, "pkg/other.py": "def noop():\n    return 1\n"}
        compiler = eutectic.ContextCompiler()
        pkt = compiler.compile_packet("Fix encode_item header encoding in codec.py", files)
        by_sym = {b.symbol: idx for idx, b in enumerate(compiler.extract_blocks(files))}
        for sym in ("Codec.encode_item", "Codec.decode_item", "Codec._format_header", "normalize_tag"):
            self.assertIn(by_sym[sym], pkt["closure_scores"])
        exs = [
            {"issue_text": "Fix encode_item in codec.py", "files": files, "edit_sites": [{"path": "pkg/codec.py", "symbol": "Codec.decode_item"}]},
            {"issue_text": "Fix _format_header in codec.py", "files": files, "edit_sites": [{"path": "pkg/codec.py", "symbol": "normalize_tag"}]},
        ]
        with tempfile.TemporaryDirectory() as td:
            store = eutectic.CurriculumStore(Path(td) / "repo", state_dir=Path(td) / "state")
            cv = compiler.fit_leave_one_out(exs, store=store)
            self.assertTrue(cv["persisted"] and cv["loo_recall"] >= 1.0)
            mem = eutectic.StructuralObligationMemory()
            sigs = mem.detect_ast_signatures(files, ["Codec.encode_item"])
            self.assertTrue({"conjugate_state_pair", "delegating_wrapper"}.issubset(set(sigs)))
            first = mem.project_focus(store, "sess-1", "pkg/codec.py", sigs)
            second = mem.project_focus(store, "sess-1", "pkg/codec.py", sigs)
            self.assertTrue(first["emitted"] and not first["deduplicated"] and first["estimated_tokens"] <= 240)
            self.assertTrue(not second["emitted"] and second["deduplicated"] and second["text"] == "")

    def test_disagreement_resolver_blinded_commit_and_settlement(self) -> None:
        probes = (ProbeSpec("over", 45.0, "difference"), ProbeSpec("mid", 12.0, "balance"), ProbeSpec("fast", 2.5, "difference"))
        with tempfile.TemporaryDirectory() as td:
            res = eutectic.DisagreementResolver(store=eutectic.CurriculumStore(Path(td) / "r", state_dir=Path(td) / "s"), probes=probes)
            pc, pg = {"mechanism": "drift", "predictions": {"fast": 1, "mid": 1, "over": 1}}, {"mechanism": "leak", "predictions": {"fast": -1, "mid": -1, "over": -1}}
            res.commit("c1", "claude", seal("c1", "claude", pc, "nc"))
            self.assertRaises(DisagreementError, res.reveal, "c1", "claude", pc, "nc")
            res.commit("c1", "gemini", seal("c1", "gemini", pg, "ng"))
            self.assertRaises(DisagreementError, res.reveal, "c1", "claude", pc, "bad-nonce")
            res.reveal("c1", "claude", pc, "nc")
            res.reveal("c1", "gemini", pg, "ng")
            self.assertEqual(res.select_probe("c1").probe_id, "fast")
            rcpt = res.settle("c1", {"treated": [6.0, 8.0], "control": [1.0, 2.0]})
            self.assertEqual((rcpt.winning_family, rcpt.probe_id, rcpt.turns), ("claude", "fast", 1))
            self.assertRaises(DisagreementError, res.settle, "c1", {"treated": [6.0, 8.0], "control": [1.0, 2.0]})

    def test_obligations_topology_exports_and_role_outcome(self) -> None:
        self.assertEqual((eutectic.__version__, model_router.__version__), ("0.4.3", "0.4.3"))
        self.assertEqual(model_router.__all__, eutectic.__all__)
        for sym in ("CurriculumStore", "LifecycleLedger", "ContextCompiler", "StructuralObligationMemory", "DisagreementResolver", "ProcedureLibrary", "detect_structural_obligations", "evaluate_elastic_topology", "record_role_outcome", "FramedSuiteDaemon", "compile_shim", "ensure_daemon", "TRANSIENT_429_POOLS", "active_429_pools", "is_pool_in_429_cooldown", "model_pool_for"):
            self.assertIs(getattr(eutectic, sym), getattr(model_router, sym), msg=sym)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "codec.py").write_text(_CODEC_SRC, encoding="utf-8")
            joined = "\n".join(eutectic.detect_structural_obligations(root, ["codec.py"], {"codec.py": ["Codec.encode_item"]}))
            for phrase in ("delegating wrapper", "conjugate sibling", "shared state mutation"):
                self.assertIn(phrase, joined)
            solo = eutectic.evaluate_elastic_topology({"a.py": "def leaf(x):\n    return x + 1\n"}, ["leaf"], 0)
            branch = eutectic.evaluate_elastic_topology({"a.py": _CODEC_SRC, "b.py": "def f(c):\n    return c.encode_item('x')\n"}, ["Codec.encode_item"], 2)
            self.assertEqual((solo["topology"], branch["topology"]), ("solo_fast_path", "probe_branch"))
            store = eutectic.CurriculumStore(root, state_dir=root / "state")
            eutectic.record_role_outcome(store, "builder_xhigh", "gemini-4-neon-xhigh", True, 500)
            rec = eutectic.record_role_outcome(store, "builder_xhigh", "gemini-4-neon-xhigh", False, 300)
            self.assertEqual((rec["attempts"], rec["resolved"], rec["resolve_rate"], rec["cost_per_resolved_units"]), (2, 1, 0.5, 800.0))

    @unittest.skipIf(
        os.name != "posix" or not hasattr(socket, "AF_UNIX") or not hasattr(os, "posix_spawn"),
        "POSIX AF_UNIX required",
    )
    def test_daemon_shim_latency_across_harnesses(self) -> None:
        with tempfile.TemporaryDirectory(prefix="eut_") as td:
            root, sock = Path(td), Path(td) / "r" / "s.sock"
            shim = dm.compile_shim(root / "eutectic-shim")
            if shim is None:
                self.skipTest("C compiler unavailable for eutectic-shim")
            self.assertEqual(dm.send_framed_request(sock, {"a": 1})["decision"], "deny")
            proc = subprocess.Popen([sys.executable, "-m", "eutectic.daemon", str(sock)], env={**os.environ, "PYTHONPATH": str(SRC_DIR)}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(150):
                    if dm.is_daemon_running(sock):
                        break
                    time.sleep(0.02)
                self.assertTrue(dm.is_daemon_running(sock))
                sample_file = str(root / "a.py")
                cases: tuple[tuple[str, dict[str, Any], dict[str, Any]], ...] = (
                    ("Claude Code", {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": sample_file}, "cwd": "/nonexistent_eut_bench"}, {}),
                    ("Google Antigravity", {"hookEventName": "PreToolUse", "modelName": "orchestrator (carbon)", "cwd": "/nonexistent_eut_bench", "toolCall": {"name": "swarm_wait", "args": {"since": 0}}}, {"decision": "allow"}),
                    ("Gemini CLI", {"hook_event_name": "BeforeTool", "tool_name": "read_file", "tool_input": {"file_path": sample_file}, "cwd": "/nonexistent_eut_bench"}, {}),
                )
                load_1m = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
                max_p50_ms = 15.0 if (os.environ.get("CI") or load_1m >= 4.0) else 5.0
                for label, payload, expected in cases:
                    pf = root / f"{label.lower().replace(' ', '_')}.json"
                    pf.write_bytes(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
                    fd = os.open(pf, os.O_RDONLY)
                    try:
                        for _ in range(8):
                            _spawn_shim(shim, sock, fd)
                        samples: list[float] = []
                        for _ in range(25):
                            ms, resp = _spawn_shim(shim, sock, fd)
                            self.assertEqual(resp, expected, msg=label)
                            samples.append(ms)
                    finally:
                        os.close(fd)
                    self.assertLess(
                        statistics.median(samples),
                        max_p50_ms,
                        msg=f"{label} p50={statistics.median(samples):.3f}ms (limit={max_p50_ms:.1f}ms)",
                    )
                self.assertTrue(dm.shutdown_daemon(sock))
            finally:
                proc.terminate()
                proc.wait(timeout=5)
            self.assertIsNotNone(dm.ensure_daemon(root / "r2" / "s.sock", handler=lambda p: {"ok": p.get("k")}))
            self.assertEqual(dm.send_framed_request(root / "r2" / "s.sock", {"k": 7}), {"ok": 7})
            self.assertTrue(dm.shutdown_daemon(root / "r2" / "s.sock"))

    def test_non_posix_fallbacks_without_fcntl_or_af_unix(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with mock.patch.object(store_mod, "fcntl", None):
                store = eutectic.CurriculumStore(root / "repo", state_dir=root / "state")
                seal_hex = store.seal_wave("win", 0, [{"id": "p1"}])
                rcpt = store.ingest_verified_wave("win", seal_hex, [{"accepted": True}], "v1")
                self.assertEqual(rcpt["admitted_count"], 1)
                self.assertEqual(store.read_snapshot()["admitted"]["win"], [{"id": "p1"}])
            sock = root / "r" / "s.sock"
            with mock.patch.object(dm, "_unix_address_family", return_value=None):
                self.assertIsNone(dm.compile_shim(root / "eutectic-shim"))
                self.assertIsNone(dm.ensure_daemon(sock))
                self.assertFalse(dm.is_daemon_running(sock))
                self.assertFalse(dm.shutdown_daemon(sock))
                self.assertEqual(dm.send_framed_request(sock, {"a": 1})["decision"], "deny")
                self.assertRaises(OSError, dm.FramedSuiteDaemon, sock)

    def test_cli_flags_and_procedure_library(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, repo = Path(td), Path(td) / "repo"
            repo.mkdir()
            (repo / "codec.py").write_text(_CODEC_SRC, encoding="utf-8")
            dyad_file = root / "dyad.json"
            dyad_file.write_text(json.dumps({"case_id": "cli-1", "probes": [{"probe_id": "p1", "cost_seconds": 1.5, "contrast": "difference"}], "proposals": {"claude": {"mechanism": "m1", "predictions": {"p1": 1}}, "gemini": {"mechanism": "m2", "predictions": {"p1": -1}}}, "measurements": {"treated": [5.0], "control": [1.0]}}), encoding="utf-8")
            store = eutectic.CurriculumStore(repo, state_dir=root / "state")
            eutectic.LifecycleLedger(store).record("serving", units=2_000_000_000)
            for args, key in ((["--compile-packet", str(repo), "--issue", "Fix encode_item", "--json"], "packet_text"), (["--resolve-dyad", str(dyad_file), "--json"], "winning_family"), (["--lifecycle-ledger", str(store.state_dir), "--json"], "total_cost_units"), (["--procedures", "--cwd", str(repo), "--json"], "procedures")):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(main(args), 0, msg=str(args))
                self.assertIn(key, json.loads(buf.getvalue()))
            lib = ProcedureLibrary()
            self.assertEqual((len(BUILTIN_PROCEDURES), len(lib.list_procedures(store=store))), (3, 3))
            r_p2, r_p2_e = lib.try_execute("number_theory", "modular_roots", {"a": 1, "n": 2, "m": 8}, store=store, baseline_units=100), lib.try_execute("number_theory", "modular_roots", {"a": 5, "n": 2, "m": 8}, store=store)
            r_hensel, r_zero, r_abs = lib.try_execute("number_theory", "modular_roots", {"a": 1, "n": 3, "m": 27}, store=store), lib.try_execute("number_theory", "modular_roots", {"a": 0, "n": 2, "m": 16}, store=store), lib.try_execute("number_theory", "modular_roots", {"a": 1, "n": 2, "m": 1000003 * 1000033}, store=store)
            self.assertEqual((r_p2.verified, r_p2.result, r_p2.net_savings_units, r_p2_e.result, r_hensel.result, r_zero.result, r_abs.reason), (True, (1, 3, 5, 7), 100, (), (1, 10, 19), (0, 4, 8, 12), "abstained"))
            r_af, r_afs, r_afe = lib.try_execute("arithmetic", "affine_floor", {"scale": 1000, "slope": 1000, "bias": 12, "lo": 1, "hi": 10**9}, store=store), lib.try_execute("arithmetic", "affine_floor", {"scale": 7, "samples": [(-5, -8), (0, 0), (4, 6)]}, store=store), lib.try_execute("arithmetic", "affine_floor", {"scale": 5, "samples": [(0, 1)]}, store=store)
            self.assertTrue(r_af.verified and r_af.result == (1000,) and r_afs.verified and r_afs.result == (11,) and r_afe.verified and r_afe.result == ())
            r_pb, r_pq = lib.try_execute("algebra", "poly_basis", {"basis": [[5, 2, 4], [1, 3, 6], [9, 0, 0]], "samples": [(0, 3), (1, 12)]}, store=store), lib.try_execute("algebra", "poly_basis", {"basis": [[0, 1, 2], [0, 0, 0, 1]], "samples": [(0, 1), (1, 5)], "candidates": ["0", "1", "-1", "2"]}, store=store)
            r_pi, r_pf = lib.try_execute("algebra", "poly_basis", {"basis": [[0, 1, 2]], "samples": [(0, 1), (1, 4), (2, 100)]}, store=store), lib.try_execute("algebra", "poly_basis", {"basis": [[0, 1, 2]], "degree": 2, "samples": [(0, 1), (1, 4), (2, 100)]}, store=store)
            self.assertTrue(r_pb.verified and r_pb.result["coefficients"] == (Fraction(3), Fraction(3), Fraction(6)) and r_pq.verified and r_pq.result["query"] in (Fraction(-1), Fraction(2)) and r_pi.result == {"status": "inconsistent"} and r_pf.result["status"] == "solved")
            lib.register("math", "double", lambda p: int(p["x"]) * 2, lambda p, r: r == int(p["x"]) * 2)
            ok = lib.try_execute("math", "double", {"x": 21}, store=store, baseline_units=100)
            self.assertTrue(ok.executed and ok.verified and ok.result == 42 and ok.hit and ok.value == 42)
            lib.register("custom", "bad", lambda _: 0, lambda _, __: False)
            for _ in range(3):
                lib.try_execute("custom", "bad", {}, store=store, baseline_units=10)
            demoted = lib.try_execute("custom", "bad", {}, store=store, baseline_units=10)
            self.assertTrue(demoted.retired and not demoted.executed and demoted.abstained and demoted.reason == "retired")
            self.assertEqual((causal_audit(True, False)["classification"], causal_audit(True, True)["spurious"], causal_audit(False, True)["classification"], causal_audit(False, False)["classification"], causal_audit(True, False, "timeout")["classification"]), ("causal_dependency", True, "regression", "ineffective", "inconclusive"))

    def test_disagreement_resolver_blinded_consensus_vs_null_baseline(self) -> None:
        probes = (
            ProbeSpec("slow", 20.0, "difference", threshold=1.0),
            ProbeSpec("fast", 2.0, "difference", threshold=1.0),
        )
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = eutectic.CurriculumStore(root / "repo", state_dir=root / "state")

            # 1. Default mode (allow_consensus=False, no null_baseline) still rejects same-sign consensus.
            strict_res = eutectic.DisagreementResolver(store=store, probes=probes)
            same_c = {"mechanism": "cache_skew", "predictions": {"fast": 1, "slow": 1}}
            same_g = {"mechanism": "cache_skew", "predictions": {"fast": 1, "slow": 1}}
            strict_res.commit("strict-1", "claude", seal("strict-1", "claude", same_c, "nc"))
            strict_res.commit("strict-1", "gemini", seal("strict-1", "gemini", same_g, "ng"))
            strict_res.reveal("strict-1", "claude", same_c, "nc")
            self.assertRaises(DisagreementError, strict_res.reveal, "strict-1", "gemini", same_g, "ng")

            # 2. Explicit null_baseline (sign=-1): confirming consensus emits winning_family="consensus".
            res = eutectic.DisagreementResolver(store=store, probes=probes)
            res.register_null_baseline("cons-win", {"mechanism": "baseline_decay", "sign": -1})
            res.commit("cons-win", "claude", seal("cons-win", "claude", same_c, "nc"))
            res.commit("cons-win", "gemini", seal("cons-win", "gemini", same_g, "ng"))
            res.reveal("cons-win", "claude", same_c, "nc")
            rev_g = res.reveal("cons-win", "gemini", same_g, "ng")
            self.assertTrue(rev_g["both_revealed"])
            self.assertEqual(rev_g["consensus_probes"], ["fast", "slow"])
            self.assertEqual(res.select_probe("cons-win").probe_id, "fast")
            rcpt_win = res.settle("cons-win", {"treated": [8.0, 9.0], "control": [1.0, 2.0]})
            self.assertEqual(
                (rcpt_win.winning_family, rcpt_win.winning_mechanism, rcpt_win.observed_sign, rcpt_win.turns),
                ("consensus", "cache_skew", 1, 1),
            )
            self.assertRaises(
                DisagreementError,
                res.settle,
                "cons-win",
                {"treated": [8.0, 9.0], "control": [1.0, 2.0]},
            )

            # 3. Explicit null_baseline (sign=-1): falsified consensus emits winning_family="null_baseline".
            nb_opp = {"mechanism": "baseline_decay", "sign": -1}
            res.commit("cons-loss", "claude", seal("cons-loss", "claude", same_c, "nc"))
            res.commit("cons-loss", "gemini", seal("cons-loss", "gemini", same_g, "ng"))
            res.reveal("cons-loss", "claude", same_c, "nc", null_baseline=nb_opp)
            res.reveal("cons-loss", "gemini", same_g, "ng", null_baseline=nb_opp)
            rcpt_loss = res.settle("cons-loss", {"treated": [1.0, 2.0], "control": [7.0, 8.0]})
            self.assertEqual(
                (rcpt_loss.winning_family, rcpt_loss.winning_mechanism, rcpt_loss.observed_sign),
                ("null_baseline", "baseline_decay", -1),
            )

            # 4. Zero-sign null baseline (sign=0): measurement within threshold confirms null_baseline (obs=0).
            nb_zero = {"mechanism": "no_effect_null", "predictions": {"fast": "0"}}
            diff_g = {"mechanism": "queue_backpressure", "predictions": {"fast": 1}}
            res.commit("zero-null", "claude", seal("zero-null", "claude", same_c, "nc"))
            res.commit("zero-null", "gemini", seal("zero-null", "gemini", diff_g, "ng"))
            res.reveal("zero-null", "claude", same_c, "nc", null_baseline=nb_zero)
            res.reveal("zero-null", "gemini", diff_g, "ng", null_baseline=nb_zero)
            rcpt_zero = res.settle("zero-null", {"treated": [5.2, 5.0], "control": [5.0, 4.9]})
            self.assertEqual(
                (rcpt_zero.winning_family, rcpt_zero.winning_mechanism, rcpt_zero.observed_sign),
                ("null_baseline", "no_effect_null", 0),
            )

            # 5. Distinct mechanisms agreeing on sign under allow_consensus=True (implicit opposite null).
            cons_res = eutectic.DisagreementResolver(store=store, probes=probes, allow_consensus=True)
            cons_res.commit("implicit-win", "claude", seal("implicit-win", "claude", same_c, "nc"))
            cons_res.commit("implicit-win", "gemini", seal("implicit-win", "gemini", diff_g, "ng"))
            cons_res.reveal("implicit-win", "claude", same_c, "nc")
            cons_res.reveal("implicit-win", "gemini", diff_g, "ng")
            rcpt_imp_win = cons_res.settle("implicit-win", {"treated": [9.0], "control": [2.0]})
            self.assertEqual(
                (rcpt_imp_win.winning_family, rcpt_imp_win.winning_mechanism),
                ("consensus", "cache_skew / queue_backpressure"),
            )

            cons_res.commit("implicit-null", "claude", seal("implicit-null", "claude", same_c, "nc"))
            cons_res.commit("implicit-null", "gemini", seal("implicit-null", "gemini", same_g, "ng"))
            cons_res.reveal("implicit-null", "claude", same_c, "nc")
            cons_res.reveal("implicit-null", "gemini", same_g, "ng")
            rcpt_imp_null = cons_res.settle("implicit-null", {"treated": [1.0], "control": [8.0]})
            self.assertEqual(
                (rcpt_imp_null.winning_family, rcpt_imp_null.winning_mechanism),
                ("null_baseline", "null_baseline"),
            )

            # 6. Null baseline with the SAME sign as consensus does not oppose it and must be rejected.
            nb_same = {"mechanism": "non_opposing_null", "sign": 1}
            res.commit("bad-null", "claude", seal("bad-null", "claude", same_c, "nc"))
            res.commit("bad-null", "gemini", seal("bad-null", "gemini", same_g, "ng"))
            res.reveal("bad-null", "claude", same_c, "nc", null_baseline=nb_same)
            self.assertRaises(
                DisagreementError,
                res.reveal,
                "bad-null",
                "gemini",
                same_g,
                "ng",
                null_baseline=nb_same,
            )

            locked = store.read_snapshot()["dyad"]["locked_specs"]
            self.assertEqual(
                set(locked.keys()),
                {"cons-win", "cons-loss", "zero-null", "implicit-win", "implicit-null"},
            )

    def test_resolve_dyad_cli_single_consensus_and_multi_case_batch_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            state_dir = root / "state"

            # 1. Single-case consensus JSON via --resolve-dyad --json.
            single_file = root / "single_consensus.json"
            single_file.write_text(
                json.dumps(
                    {
                        "case_id": "cli-cons-1",
                        "workspace": str(repo),
                        "store_dir": str(state_dir),
                        "probes": [{"probe_id": "p1", "cost_seconds": 1.5, "contrast": "difference", "threshold": 0.5}],
                        "null_baseline": {"mechanism": "null_flat", "sign": 0},
                        "proposals": {
                            "claude": {"mechanism": "shared_mech", "predictions": {"p1": 1}},
                            "gemini": {"mechanism": "shared_mech", "predictions": {"p1": 1}},
                        },
                        "measurements": {"treated": [6.0, 7.0], "control": [1.0, 2.0]},
                    }
                ),
                encoding="utf-8",
            )
            buf_single = io.StringIO()
            with redirect_stdout(buf_single):
                self.assertEqual(main(["--resolve-dyad", str(single_file), "--json"]), 0)
            single_out = json.loads(buf_single.getvalue())
            self.assertEqual(single_out["case_id"], "cli-cons-1")
            self.assertEqual(single_out["winning_family"], "consensus")
            self.assertEqual(single_out["winning_mechanism"], "shared_mech")

            # 2. Multi-case {"cases": [...]} batch mode sharing store_dir and default probes.
            batch_file = root / "batch_dyad.json"
            batch_file.write_text(
                json.dumps(
                    {
                        "workspace": str(repo),
                        "store_dir": str(state_dir),
                        "probes": [
                            {"probe_id": "fast", "cost_seconds": 2.0, "contrast": "difference", "threshold": 0.5},
                            {"probe_id": "slow", "cost_seconds": 15.0, "contrast": "difference", "threshold": 0.5},
                        ],
                        "cases": [
                            {
                                "case_id": "batch-opp",
                                "proposals": {
                                    "claude": {"mechanism": "m_claude", "predictions": {"fast": 1}},
                                    "gemini": {"mechanism": "m_gemini", "predictions": {"fast": -1}},
                                },
                                "measurements": {"treated": [8.0], "control": [2.0]},
                            },
                            {
                                "case_id": "batch-cons-win",
                                "allow_consensus": True,
                                "proposals": {
                                    "claude": {"mechanism": "shared_signal", "predictions": {"fast": 1}},
                                    "gemini": {"mechanism": "shared_signal", "predictions": {"fast": 1}},
                                },
                                "measurements": {"treated": [9.0], "control": [1.0]},
                            },
                            {
                                "case_id": "batch-null-win",
                                "null_baseline": {"mechanism": "zero_effect", "sign": 0},
                                "proposals": {
                                    "claude": {"mechanism": "signal_a", "predictions": {"fast": 1}},
                                    "gemini": {"mechanism": "signal_b", "predictions": {"fast": 1}},
                                },
                                "measurements": {"treated": [3.1], "control": [3.0]},
                            },
                            {
                                "case_id": "batch-select-only",
                                "null_baseline": {"mechanism": "opp_null", "sign": -1},
                                "proposals": {
                                    "claude": {"mechanism": "sig", "predictions": {"fast": 1, "slow": 1}},
                                    "gemini": {"mechanism": "sig", "predictions": {"fast": 1, "slow": 1}},
                                },
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            buf_batch = io.StringIO()
            with redirect_stdout(buf_batch):
                self.assertEqual(main(["--resolve-dyad", str(batch_file), "--json"]), 0)
            batch_out = json.loads(buf_batch.getvalue())
            self.assertEqual(batch_out["count"], 4)
            self.assertEqual(len(batch_out["cases"]), 4)
            self.assertEqual(batch_out["cases"][0]["winning_family"], "claude")
            self.assertEqual(batch_out["cases"][1]["winning_family"], "consensus")
            self.assertEqual(batch_out["cases"][2]["winning_family"], "null_baseline")
            self.assertEqual(batch_out["cases"][2]["winning_mechanism"], "zero_effect")
            self.assertEqual(batch_out["cases"][3]["case_id"], "batch-select-only")
            self.assertEqual(batch_out["cases"][3]["selected_probe"]["probe_id"], "fast")

            # Verify shared CurriculumStore persisted all settled cases from both single and batch invocations.
            store = eutectic.CurriculumStore(repo, state_dir=state_dir)
            locked_specs = store.read_snapshot()["dyad"]["locked_specs"]
            self.assertEqual(
                set(locked_specs.keys()),
                {"cli-cons-1", "batch-opp", "batch-cons-win", "batch-null-win"},
            )

            # 3. Human-readable (non-JSON) batch output and invalid empty cases guard.
            batch_text_file = root / "batch_text.json"
            batch_text_file.write_text(
                json.dumps(
                    {
                        "probes": [{"probe_id": "p1", "cost_seconds": 1.0, "contrast": "difference"}],
                        "allow_consensus": True,
                        "cases": [
                            {
                                "case_id": "txt-1",
                                "proposals": {
                                    "claude": {"mechanism": "m", "predictions": {"p1": 1}},
                                    "gemini": {"mechanism": "m", "predictions": {"p1": 1}},
                                },
                                "measurements": {"treated": [5.0], "control": [1.0]},
                            },
                            {
                                "case_id": "txt-2",
                                "proposals": {
                                    "claude": {"mechanism": "m", "predictions": {"p1": 1}},
                                    "gemini": {"mechanism": "m", "predictions": {"p1": 1}},
                                },
                                "measurements": {"treated": [1.0], "control": [5.0]},
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            buf_text = io.StringIO()
            with redirect_stdout(buf_text):
                self.assertEqual(main(["--resolve-dyad", str(batch_text_file)]), 0)
            lines = [ln for ln in buf_text.getvalue().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 2)
            self.assertIn("winner=consensus", lines[0])
            self.assertIn("winner=null_baseline", lines[1])

            empty_cases_file = root / "empty_cases.json"
            empty_cases_file.write_text(json.dumps({"cases": []}), encoding="utf-8")
            with mock.patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(main(["--resolve-dyad", str(empty_cases_file)]), 2)


if __name__ == "__main__":
    unittest.main()
