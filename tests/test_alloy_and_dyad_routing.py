"""Tests for 4-Stage Model Alloy classification, Research Dyad upgrades, exclusivity, and layered config."""
from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

from tests.helpers import RouterTestBase, swarm_payload

# isort: split
from model_router import (
    AlloyConfig,
    RouterConfig,
    decide,
    explain_swarm_route,
    is_substantive_builder_task,
    load_config,
    main,
)


class TestAlloyAndDyadRouting(RouterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.models = RouterConfig.default().models
        self.assertIs(AlloyConfig, RouterConfig)

    def test_untagged_plumbing_workers_with_modeling_terms_stay_on_grunt(self) -> None:
        summary_brief = (
            "Summarize completed Wave 3 validation covering kalman smoothing, cholesky factors, "
            "quadrature nodes, and filter.py OOS results in project notes."
        )
        for w_name in ("sync-status", "doc-sync", "registry-sync", "ledger-sync", "roadmap-sync"):
            with self.subTest(worker=w_name):
                self.assertEqual(
                    decide(swarm_payload(w_name, summary_brief, model="")),
                    {"decision": "allow", "overwrite": {"model": self.models.sonnet_high}},
                )
                with mock.patch.dict(
                    os.environ, {"MODEL_ROUTER_CLAUDE_QUOTA": "0.0", "AGY_ROUTER_CLAUDE_QUOTA": "0.0"}
                ):
                    self.assertEqual(
                        decide(swarm_payload(w_name, summary_brief, model="")),
                        {"decision": "allow", "overwrite": {"model": self.models.hydrogen_high}},
                    )

    def test_non_doc_modeling_worker_routes_to_neon_xhigh(self) -> None:
        code_brief = "Implement the kalman filter and cholesky factorization in src/sync_engine.py."
        self.assertEqual(
            decide(swarm_payload("sync-engine", code_brief, model="")),
            {"decision": "allow", "overwrite": {"model": self.models.neon_xhigh}},
        )

    def test_neon_high_upgraded_to_xhigh_for_dyad_research_and_kernel_tags(self) -> None:
        for tag in ("[neon-dyad]", "[neon-research]", "[neon-kernel]", "[dyad]"):
            with self.subTest(tag=tag):
                brief = f"@neon-xray {tag}\nRun full-repo Parquet ablation across state-space filters."
                exp = explain_swarm_route(
                    {"action": "add", "name": "neon-xray", "model": self.models.neon_high, "brief": brief}
                )
                self.assertEqual(
                    exp.to_hook_response(),
                    {"decision": "allow", "overwrite": {"model": self.models.neon_xhigh}},
                )
                self.assertEqual(exp.rule_id, "neon.dyad_or_kernel_upgrade")

        exp_plain = explain_swarm_route(
            {
                "action": "add",
                "name": "light-helper",
                "model": self.models.neon_high,
                "brief": "Add a small JSON serializer helper in utils.py.",
            }
        )
        self.assertEqual(exp_plain.to_hook_response(), {"decision": "allow"})
        self.assertEqual(exp_plain.rule_id, "neon.explicit_high")

    def test_omitted_model_with_dyad_or_neon_research_tags_routes_to_neon_xhigh(self) -> None:
        for tag in ("[dyad]", "[neon-dyad]", "[neon-research]"):
            with self.subTest(tag=tag):
                brief = f"@partner {tag}\nHarvest primary-source literature and check OOS slices."
                exp = explain_swarm_route({"action": "add", "name": "partner", "brief": brief})
                self.assertEqual(
                    exp.to_hook_response(),
                    {"decision": "allow", "overwrite": {"model": self.models.neon_xhigh}},
                )
                self.assertEqual(exp.rule_id, "neon.tag_xhigh")

    def test_carbon_dyad_citing_docs_stays_on_carbon_explicit_and_omitted(self) -> None:
        brief = (
            "@carbon-skill-theory [carbon-dyad]\n"
            "Diagnose censoring in filter.py and kernel.py; write spec to "
            "docs/reports/model_audit.md and cite DECISIONS.md and STATUS.md."
        )
        self.assertEqual(
            decide(swarm_payload("carbon-skill-theory", brief, model=self.models.carbon)),
            {"decision": "allow"},
        )
        self.assertEqual(
            decide(swarm_payload("carbon-skill-theory", brief, model="")),
            {"decision": "allow", "overwrite": {"model": self.models.carbon}},
        )

    def test_carbon_coding_loop_redirects_unless_carbon_build_escape_hatch(self) -> None:
        loop_brief = "Implement Wave 4 fixes in filter.py and kernel.py and regenerate all reports."
        self.assertEqual(
            decide(swarm_payload("carbon-core-patches", loop_brief, model=self.models.carbon)),
            {"decision": "allow", "overwrite": {"model": self.models.neon_xhigh}},
        )
        escape_brief = "@carbon-core-patches [carbon-build]\n" + loop_brief
        self.assertEqual(
            decide(swarm_payload("carbon-core-patches", escape_brief, model=self.models.carbon)),
            {"decision": "allow"},
        )

    def test_sonnet_code_build_redirects_to_neon_unless_explicit_sonnet_tag(self) -> None:
        self.assertEqual(
            decide(
                swarm_payload(
                    "feature-builder",
                    "Implement vectorized Kalman smoothing in filter.py.",
                    model=self.models.sonnet_high,
                )
            ),
            {"decision": "allow", "overwrite": {"model": self.models.neon_xhigh}},
        )
        self.assertEqual(
            decide(
                swarm_payload(
                    "feature-builder",
                    "@feature-builder [sonnet]\nImplement helper in feature.py.",
                    model=self.models.sonnet_high,
                )
            ),
            {"decision": "allow"},
        )

    def test_argon_superseded_and_opus_strict_gating(self) -> None:
        exp_argon = explain_swarm_route(
            {
                "action": "add",
                "name": "legacy-worker",
                "model": "gemini-4-argon-high",
                "brief": "Implement vectorized quadrature in kernel.py.",
            }
        )
        self.assertEqual(exp_argon.rule_id, "argon.superseded")
        self.assertEqual(exp_argon.overwrite_model, self.models.neon_xhigh)

        exp_opus_ok = explain_swarm_route(
            {
                "action": "add",
                "name": "bug-hunter",
                "model": self.models.opus,
                "brief": "Find root cause of intermittent NaN gradient in pipeline.py.",
            }
        )
        self.assertEqual(exp_opus_ok.rule_id, "opus.gated")
        self.assertEqual(exp_opus_ok.to_hook_response(), {"decision": "allow"})

        exp_opus_redir = explain_swarm_route(
            {
                "action": "add",
                "name": "feature-dev",
                "model": self.models.opus,
                "brief": "Implement new feature pipeline with standard logging.",
            }
        )
        self.assertEqual(exp_opus_redir.rule_id, "opus.redirect_to_neon")
        self.assertEqual(exp_opus_redir.overwrite_model, self.models.neon_xhigh)

    def test_carbon_neon_exclusivity_flag_and_phrase_lock_strictly_to_carbon_or_neon(self) -> None:
        exclusivity_triggers = (
            "[carbon-neon] Run 6h dyad audit.",
            "Both should be done with Carbon and Neon exclusively.",
        )
        carbon_audit_brief = "@carbon-forensic-audit [carbon]\nAdversarial audit of filter.py and STATUS.md."
        carbon_loop_brief = "Modify filter.py and implement new kernel fixes across pipeline."
        doc_grunt_brief = "Update STATUS.md and export HTML report."

        for last_in in exclusivity_triggers:
            with self.subTest(last_input=last_in):
                self.assertEqual(
                    decide(
                        swarm_payload(
                            "carbon-forensic-audit",
                            carbon_audit_brief,
                            model=self.models.carbon,
                            last_input=last_in,
                        )
                    ),
                    {"decision": "allow"},
                )
                self.assertEqual(
                    decide(
                        swarm_payload(
                            "carbon-core-patches",
                            carbon_loop_brief,
                            model=self.models.carbon,
                            last_input=last_in,
                        )
                    ),
                    {"decision": "allow", "overwrite": {"model": self.models.neon_xhigh}},
                )
                for req_model in ("", self.models.sonnet_high, self.models.hydrogen_high):
                    res = decide(
                        swarm_payload("sync-status", doc_grunt_brief, model=req_model, last_input=last_in)
                    )
                    self.assertEqual(res, {"decision": "allow", "overwrite": {"model": self.models.neon_high}})

                with mock.patch.dict(
                    os.environ, {"MODEL_ROUTER_GEMINI_QUOTA": "0.03", "AGY_ROUTER_GEMINI_QUOTA": "0.03"}
                ):
                    res_low = decide(
                        swarm_payload(
                            "sync-status",
                            doc_grunt_brief,
                            model=self.models.sonnet_high,
                            last_input=last_in,
                        )
                    )
                    self.assertEqual(
                        res_low,
                        {"decision": "allow", "overwrite": {"model": self.models.neon_high}},
                    )

                deny_sub = decide(
                    {
                        "hookEventName": "PreToolUse",
                        "modelName": "orchestrator (carbon)",
                        "lastUserInput": last_in,
                        "toolCall": {"name": "invoke_subagent", "args": {"TypeName": "research"}},
                    }
                )
                self.assertEqual(deny_sub["decision"], "deny")

    def test_gemini_low_quota_overflows_to_sonnet_or_steps_down_to_neon_high(self) -> None:
        exp_overflow = explain_swarm_route(
            {"action": "add", "name": "builder", "brief": "Implement module in solver.py."},
            claude_quota_override=0.60,
            gemini_quota_override=0.03,
        )
        self.assertEqual(exp_overflow.overwrite_model, self.models.sonnet_high)

        exp_stepdown = explain_swarm_route(
            {"action": "add", "name": "builder", "brief": "Implement module in helper.py."},
            claude_quota_override=0.60,
            gemini_quota_override=0.12,
        )
        self.assertEqual(exp_stepdown.overwrite_model, self.models.neon_high)

        exp_specialist = explain_swarm_route(
            {"action": "add", "name": "builder", "brief": "Implement cholesky quadrature solver."},
            claude_quota_override=0.60,
            gemini_quota_override=0.17,
        )
        self.assertEqual(exp_specialist.overwrite_model, self.models.neon_xhigh)

    def test_layered_config_discovery_merges_global_and_workspace_and_fails_open(self) -> None:
        repo_dir = self.tmp_dir / "demo_repo"
        nested_dir = repo_dir / "packages" / "core"
        nested_dir.mkdir(parents=True)
        (repo_dir / ".git").mkdir()
        (repo_dir / ".agents").mkdir()

        global_cfg = self.tmp_dir / "global_router.json"
        global_cfg.write_text(
            json.dumps(
                {
                    "plumbing_grunt_keywords": ["custom_release_log.md"],
                    "thresholds": {"max_inline_edits_heavy": 3},
                }
            ),
            encoding="utf-8",
        )
        workspace_alloy = repo_dir / ".agents" / "alloy.json"
        workspace_alloy.write_text(
            json.dumps({"thresholds": {"max_inline_edits_heavy": 5}}),
            encoding="utf-8",
        )
        workspace_router = repo_dir / ".agents" / "model-router.json"
        workspace_router.write_text(
            json.dumps(
                {
                    "core_code_build_keywords": ["pricing_engine.py"],
                    "carbon_code_loop_markers": ["modify pricing_engine.py"],
                    "thresholds": {"max_inline_edits_heavy": 2},
                }
            ),
            encoding="utf-8",
        )

        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CONFIG_PATH": str(global_cfg)}):
            cfg = load_config(cwd=str(nested_dir))

        self.assertIn("custom_release_log.md", cfg.plumbing_grunt_keywords)
        self.assertIn("pricing_engine.py", cfg.core_code_build_keywords)
        self.assertEqual(cfg.thresholds.max_inline_edits_heavy, 2)
        self.assertEqual(len(cfg.sources), 4)

        res = decide(
            swarm_payload(
                "carbon-worker",
                "Modify pricing_engine.py for Q4 rollout.",
                model=self.models.carbon,
                cwd=str(nested_dir),
            )
        )
        self.assertEqual(res, {"decision": "allow", "overwrite": {"model": self.models.neon_xhigh}})

        bad_cfg = self.tmp_dir / "broken.json"
        bad_cfg.write_text("{not valid json", encoding="utf-8")
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CONFIG_PATH": str(bad_cfg)}):
            fallback_cfg = load_config()
        self.assertEqual(fallback_cfg.sources, ("defaults",))

    def test_mainstream_software_engineering_keywords_route_cleanly(self) -> None:
        # Core code build keywords prevent grunt misclassification even when mentioning pytest/boilerplate.
        for kw in ("endpoint", "parser", "middleware", "serializer", "schema", "migration"):
            with self.subTest(core_keyword=kw):
                exp = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "service-worker",
                        "brief": f"Build the {kw} module, remove boilerplate, and run pytest.",
                    }
                )
                self.assertEqual(exp.overwrite_model, self.models.neon_xhigh)
                self.assertEqual(exp.rule_id, "default.alloy_classify")

        # Architect spec/research/audit keywords authorize explicit Architect without header tags.
        for kw in ("threat model", "consistency model", "architecture spec", "race condition", "deadlock"):
            with self.subTest(architect_keyword=kw):
                exp = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "systems-review",
                        "model": self.models.carbon,
                        "brief": f"Analyze the {kw} for the payment worker queue.",
                    }
                )
                self.assertEqual(exp.rule_id, "carbon.explicit_authorized")
                self.assertIsNone(exp.overwrite_model)

        # Builder XHigh keywords stay on builder_xhigh under moderate Gemini quota (0.15 <= q < 0.35).
        for kw in ("full-repo", "call-graph", "lock-free", "distributed", "benchmark sweep"):
            with self.subTest(xhigh_keyword=kw):
                exp = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "systems-worker",
                        "brief": f"Run {kw} refactoring across the transport package.",
                    },
                    claude_quota_override=0.60,
                    gemini_quota_override=0.17,
                )
                self.assertEqual(exp.overwrite_model, self.models.neon_xhigh)

    def test_builder_tag_vs_builder_upgrade_tags_on_builder_high(self) -> None:
        exp_plain_builder = explain_swarm_route(
            {
                "action": "add",
                "name": "light-builder",
                "model": self.models.neon_high,
                "brief": "@light-builder [builder]\nAdd small helper adapter in utils.py.",
            }
        )
        self.assertEqual(exp_plain_builder.rule_id, "neon.explicit_high")
        self.assertIsNone(exp_plain_builder.overwrite_model)

        for tag in ("[builder-xhigh]", "[builder-research]", "[builder-dyad]"):
            with self.subTest(tag=tag):
                exp_up = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "deep-builder",
                        "model": self.models.neon_high,
                        "brief": f"@deep-builder {tag}\nRun call-graph sweep across all modules.",
                    }
                )
                self.assertEqual(exp_up.rule_id, "neon.dyad_or_kernel_upgrade")
                self.assertEqual(exp_up.overwrite_model, self.models.neon_xhigh)

    def test_config_exclusivity_field_normalization_and_override(self) -> None:
        raw_vals: tuple[object, ...] = (
            True,
            "architect-builder-only",
            "carbon-neon",
            "architect_builder_only",
            "carbon_neon",
        )
        for idx, raw_val in enumerate(raw_vals):
            with self.subTest(exclusivity=raw_val):
                cfg_file = self.tmp_dir / f"excl_{idx}.json"
                cfg_file.write_text(json.dumps({"exclusivity": raw_val}), encoding="utf-8")
                with mock.patch.dict(os.environ, {"MODEL_ROUTER_CONFIG_PATH": str(cfg_file)}):
                    cfg = load_config()
                self.assertEqual(cfg.exclusivity, "architect-builder-only")
                self.assertEqual(cfg.config_warnings, ())

                exp_grunt = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "sync-status",
                        "model": self.models.sonnet_high,
                        "brief": "Update STATUS.md and export HTML report.",
                    },
                    cfg=cfg,
                )
                self.assertTrue(exp_grunt.carbon_neon_exclusive)
                self.assertEqual(exp_grunt.rule_id, "exclusivity.neon")
                self.assertEqual(exp_grunt.overwrite_model, self.models.neon_high)

                exp_build = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "core-builder",
                        "model": self.models.sonnet_high,
                        "brief": "Implement schema migration in src/migrations.py.",
                    },
                    cfg=cfg,
                )
                self.assertTrue(exp_build.carbon_neon_exclusive)
                self.assertEqual(exp_build.rule_id, "exclusivity.neon")
                self.assertEqual(exp_build.overwrite_model, self.models.neon_xhigh)

                exp_arch = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "arch-audit",
                        "model": self.models.carbon,
                        "brief": "@arch-audit [architect]\nAudit patch 1; do NOT call edit_file.",
                    },
                    cfg=cfg,
                )
                self.assertTrue(exp_arch.carbon_neon_exclusive)
                self.assertEqual(exp_arch.rule_id, "exclusivity.carbon")
                self.assertIsNone(exp_arch.overwrite_model)

        # Workspace config can disable global exclusivity via False / None / "" / "none" / "off" / "false".
        global_on = self.tmp_dir / "global_excl_on.json"
        global_on.write_text(json.dumps({"exclusivity": "architect-builder-only"}), encoding="utf-8")
        off_vals: tuple[object, ...] = (False, None, "", "none", "off", "false")
        for idx, off_val in enumerate(off_vals):
            with self.subTest(disable_val=off_val):
                repo = self.tmp_dir / f"repo_off_{idx}"
                (repo / ".git").mkdir(parents=True, exist_ok=True)
                (repo / ".agents").mkdir(parents=True, exist_ok=True)
                (repo / ".agents" / "model-router.json").write_text(
                    json.dumps({"exclusivity": off_val}), encoding="utf-8"
                )
                with mock.patch.dict(os.environ, {"MODEL_ROUTER_CONFIG_PATH": str(global_on)}):
                    cfg_off = load_config(cwd=str(repo))
                self.assertEqual(cfg_off.exclusivity, "")
                self.assertEqual(cfg_off.config_warnings, ())

    def test_config_warnings_surfaced_in_explain_json_and_pretty(self) -> None:
        repo = self.tmp_dir / "warn_repo"
        (repo / ".git").mkdir(parents=True)
        (repo / ".agents").mkdir(parents=True)
        (repo / ".agents" / "model-router.json").write_text(
            json.dumps(
                {
                    "preset": "nonexistent-preset",
                    "exclusivity": "strict-mode",
                    "unknown_option": 42,
                }
            ),
            encoding="utf-8",
        )
        cfg = load_config(cwd=str(repo))
        self.assertEqual(len(cfg.config_warnings), 3)
        joined = "\n".join(cfg.config_warnings)
        self.assertIn("unknown top-level key 'unknown_option'", joined)
        self.assertIn("unknown preset 'nonexistent-preset'", joined)
        self.assertIn("unknown exclusivity 'strict-mode'", joined)

        buf_json = io.StringIO()
        with redirect_stdout(buf_json):
            rc = main(["--explain", "--cwd", str(repo), "--name", "sync-status", "--brief", "Update STATUS.md"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf_json.getvalue())
        self.assertEqual(len(parsed["config_warnings"]), 3)

        buf_pretty = io.StringIO()
        with redirect_stdout(buf_pretty):
            rc_p = main(
                [
                    "--explain",
                    "--pretty",
                    "--cwd",
                    str(repo),
                    "--name",
                    "sync-status",
                    "--brief",
                    "Update STATUS.md",
                ]
            )
        self.assertEqual(rc_p, 0)
        pretty_out = buf_pretty.getvalue()
        self.assertIn("Config warnings :", pretty_out)
        self.assertIn("unknown_option", pretty_out)

    def test_git_worktree_dot_git_file_inherits_main_repo_config_as_base_layer(self) -> None:
        main_repo = self.tmp_dir / "main_repo"
        wt_gitdir = main_repo / ".git" / "worktrees" / "wt1"
        wt_gitdir.mkdir(parents=True)
        (wt_gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        (main_repo / ".agents").mkdir(parents=True)
        (main_repo / ".agents" / "model-router.json").write_text(
            json.dumps(
                {
                    "exclusivity": "architect-builder-only",
                    "core_code_build_keywords": ["main_kernel.py"],
                    "thresholds": {"max_inline_doc_edits": 12},
                }
            ),
            encoding="utf-8",
        )

        # Linked worktree with .git pointer file (commondir resolution)
        wt_dir = self.tmp_dir / "linked_wt1"
        wt_sub = wt_dir / "src" / "pkg"
        wt_sub.mkdir(parents=True)
        (wt_dir / ".git").write_text(f"gitdir: {wt_gitdir}\n", encoding="utf-8")

        cfg_inherited = load_config(cwd=str(wt_sub))
        self.assertEqual(cfg_inherited.exclusivity, "architect-builder-only")
        self.assertIn("main_kernel.py", cfg_inherited.core_code_build_keywords)
        self.assertEqual(cfg_inherited.thresholds.max_inline_doc_edits, 12)

        # Worktree's own .agents/model-router.json overrides main repo base layer while preserving unioned keywords.
        (wt_dir / ".agents").mkdir(parents=True)
        (wt_dir / ".agents" / "model-router.json").write_text(
            json.dumps(
                {
                    "exclusivity": "none",
                    "core_code_build_keywords": ["wt_kernel.py"],
                }
            ),
            encoding="utf-8",
        )
        cfg_override = load_config(cwd=str(wt_sub))
        self.assertEqual(cfg_override.exclusivity, "")
        self.assertIn("main_kernel.py", cfg_override.core_code_build_keywords)
        self.assertIn("wt_kernel.py", cfg_override.core_code_build_keywords)
        self.assertEqual(cfg_override.thresholds.max_inline_doc_edits, 12)
        self.assertEqual(len(cfg_override.sources), 3)

        # Fallback resolution without commondir (relative gitdir under .git/worktrees/<name>)
        wt_gitdir2 = main_repo / ".git" / "worktrees" / "wt2"
        wt_gitdir2.mkdir(parents=True)
        wt_dir2 = self.tmp_dir / "linked_wt2"
        wt_dir2.mkdir(parents=True)
        (wt_dir2 / ".git").write_text("gitdir: ../main_repo/.git/worktrees/wt2\n", encoding="utf-8")
        cfg_rel = load_config(cwd=str(wt_dir2))
        self.assertEqual(cfg_rel.exclusivity, "architect-builder-only")
        self.assertIn("main_kernel.py", cfg_rel.core_code_build_keywords)

    def test_prose_audit_round_cap_redirects_third_consecutive_and_builder_resets(self) -> None:
        audit_brief = "@carbon-audit [architect]\nAdversarial audit of causal spec; do NOT call edit_file."
        build_brief = "@neon-builder [builder]\nImplement vectorized Kalman filter in src/filter.py."

        # Normal mode: rounds 1 and 2 allowed on Carbon; round 3 redirected to Neon XHigh.
        conv = "conv-prose-normal"
        r1 = decide(swarm_payload("carbon-audit-1", audit_brief, model=self.models.carbon, conv_id=conv))
        r2 = decide(swarm_payload("carbon-audit-2", audit_brief, model=self.models.carbon, conv_id=conv))
        self.assertEqual(r1, {"decision": "allow"})
        self.assertEqual(r2, {"decision": "allow"})

        exp3 = explain_swarm_route(
            {"action": "add", "name": "carbon-audit-3", "model": self.models.carbon, "brief": audit_brief},
            conv_id=conv,
        )
        self.assertEqual(exp3.rule_id, "carbon.prose_audit_cap_redirect")
        self.assertEqual(exp3.overwrite_model, self.models.neon_xhigh)
        self.assertIn("max_prose_audit_rounds=2", exp3.reason)

        # Intervening Builder spawn resets the counter so next Architect audit is allowed again.
        rb = decide(swarm_payload("neon-builder", build_brief, model=self.models.neon_xhigh, conv_id=conv))
        self.assertEqual(rb, {"decision": "allow"})
        r_after = decide(swarm_payload("carbon-audit-4", audit_brief, model=self.models.carbon, conv_id=conv))
        self.assertEqual(r_after, {"decision": "allow"})

        # [carbon-neon] exclusivity mode also enforces cap at round 3 and redirects to strict Neon.
        conv_excl = "conv-prose-excl"
        last_excl = "[carbon-neon] Run dyad audit."
        self.assertEqual(
            decide(swarm_payload("carbon-a1", audit_brief, model=self.models.carbon, last_input=last_excl, conv_id=conv_excl)),
            {"decision": "allow"},
        )
        self.assertEqual(
            decide(swarm_payload("carbon-a2", audit_brief, model=self.models.carbon, last_input=last_excl, conv_id=conv_excl)),
            {"decision": "allow"},
        )
        exp_excl3 = explain_swarm_route(
            {"action": "add", "name": "carbon-a3", "model": self.models.carbon, "brief": audit_brief},
            last_input=last_excl,
            conv_id=conv_excl,
        )
        self.assertEqual(exp_excl3.rule_id, "carbon.prose_audit_cap_redirect")
        self.assertEqual(exp_excl3.overwrite_model, self.models.neon_xhigh)

        # JSON thresholds.max_prose_audit_rounds override works (cap=1 redirects on 2nd consecutive audit).
        cfg_file = self.tmp_dir / "prose_cap_1.json"
        cfg_file.write_text(json.dumps({"thresholds": {"max_prose_audit_rounds": 1}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CONFIG_PATH": str(cfg_file)}):
            cfg1 = load_config()
        self.assertEqual(cfg1.thresholds.max_prose_audit_rounds, 1)
        conv_cap1 = "conv-prose-cap1"
        self.assertEqual(
            decide(swarm_payload("carbon-c1", audit_brief, model=self.models.carbon, conv_id=conv_cap1), cfg=cfg1),
            {"decision": "allow"},
        )
        self.assertEqual(
            decide(swarm_payload("carbon-c2", audit_brief, model=self.models.carbon, conv_id=conv_cap1), cfg=cfg1),
            {"decision": "allow", "overwrite": {"model": self.models.neon_xhigh}},
        )

        # Stateless explain_swarm_route (no conv_id / transcript_path) does not trigger cap across repeated calls.
        for idx in range(4):
            exp_stateless = explain_swarm_route(
                {"action": "add", "name": f"carbon-stateless-{idx}", "model": self.models.carbon, "brief": audit_brief}
            )
            self.assertEqual(exp_stateless.rule_id, "carbon.explicit_authorized")

    def test_three_tier_75_25_builder_quota_boundaries(self) -> None:
        default_cfg = RouterConfig.default()
        self.assertAlmostEqual(default_cfg.thresholds.gemini_neon_xhigh_floor, 0.35)

        # Tier C: untagged trivial tweak at high quota (0.95) routes to builder_high.
        trivial_brief = "Rename constant MAX_RETRIES to MAX_ATTEMPTS in utils.py."
        self.assertFalse(is_substantive_builder_task("small-tweak", trivial_brief, default_cfg))
        exp_trivial = explain_swarm_route(
            {"action": "add", "name": "small-tweak", "brief": trivial_brief},
            claude_quota_override=0.60,
            gemini_quota_override=0.95,
        )
        self.assertEqual(exp_trivial.rule_id, "default.alloy_classify")
        self.assertEqual(exp_trivial.overwrite_model, self.models.neon_high)

        # Tier B: standard [builder] tag and untagged core_code_build_keywords at 0.36 -> xhigh, 0.25 -> high.
        tier_b_cases = (
            ("tagged-builder", "@tagged-builder [builder]\nUpdate config helper defaults.", "neon.tag_xhigh", "neon.tag_high_quota_saver"),
            ("service-dev", "Implement schema migration in src/db.py.", "default.alloy_classify", "default.alloy_classify"),
        )
        for name, brief, rule_hi, rule_mid in tier_b_cases:
            with self.subTest(tier_b=name):
                self.assertTrue(is_substantive_builder_task(name, brief, default_cfg))
                exp_36 = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    claude_quota_override=0.60,
                    gemini_quota_override=0.36,
                )
                self.assertEqual(exp_36.rule_id, rule_hi)
                self.assertEqual(exp_36.overwrite_model, self.models.neon_xhigh)

                exp_25 = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    claude_quota_override=0.60,
                    gemini_quota_override=0.25,
                )
                self.assertEqual(exp_25.rule_id, rule_mid)
                self.assertEqual(exp_25.overwrite_model, self.models.neon_high)

        # Tier A: [builder-xhigh], [neon-dyad], and neon_xhigh_keywords stay on xhigh at 0.25 and step down at 0.10.
        tier_a_cases = (
            ("deep-worker", "@deep-worker [builder-xhigh]\nImplement core pipeline updates."),
            ("dyad-partner", "@dyad-partner [neon-dyad]\nInspect cross-module invariants."),
            ("kernel-worker", "Implement cholesky quadrature solver in src/solver.py."),
        )
        for name, brief in tier_a_cases:
            with self.subTest(tier_a=name):
                exp_25 = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    claude_quota_override=0.60,
                    gemini_quota_override=0.25,
                )
                self.assertEqual(exp_25.overwrite_model, self.models.neon_xhigh)

                exp_10 = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    claude_quota_override=0.60,
                    gemini_quota_override=0.10,
                )
                self.assertEqual(exp_10.overwrite_model, self.models.neon_high)

        # Explicit neon_xhigh below 0.15 (>= 0.05) steps down cleanly inside Stage 5 rather than falling into Stage 8.
        exp_explicit_stepdown = explain_swarm_route(
            {
                "action": "add",
                "name": "kernel-worker",
                "model": self.models.neon_xhigh,
                "brief": "Implement cholesky quadrature solver in src/solver.py.",
            },
            claude_quota_override=0.60,
            gemini_quota_override=0.10,
        )
        self.assertEqual(exp_explicit_stepdown.rule_id, "neon.xhigh_quota_stepdown")
        self.assertEqual(exp_explicit_stepdown.overwrite_model, self.models.neon_high)

    def test_explicit_builder_high_and_neon_high_tags_route_to_neon_high(self) -> None:
        for tag in ("[builder-high]", "[neon-high]"):
            brief = f"@helper {tag}\nImplement parser in src/parser.py."
            self.assertFalse(is_substantive_builder_task("helper", brief))
            for req_model in ("", self.models.sonnet_high, self.models.neon_xhigh):
                with self.subTest(tag=tag, req_model=req_model):
                    exp = explain_swarm_route(
                        {"action": "add", "name": "helper", "model": req_model, "brief": brief},
                        claude_quota_override=0.60,
                        gemini_quota_override=0.95,
                    )
                    self.assertEqual(exp.rule_id, "neon.tag_high")
                    self.assertEqual(exp.overwrite_model, self.models.neon_high)

        # Explicit [builder-high] on plumbing text is not intercepted by Stage 3 grunt heuristics.
        exp_doc_high = explain_swarm_route(
            {
                "action": "add",
                "name": "doc-helper",
                "brief": "@doc-helper [builder-high]\nUpdate STATUS.md with release notes.",
            },
            claude_quota_override=0.60,
            gemini_quota_override=0.95,
        )
        self.assertEqual(exp_doc_high.rule_id, "neon.tag_high")
        self.assertEqual(exp_doc_high.overwrite_model, self.models.neon_high)

    def test_exclusivity_plumbing_routes_to_neon_high_while_substantive_build_respects_floor(self) -> None:
        excl_turn = "[architect-builder-only] Keep all workers strictly on Architect and Builder."

        # Explicit model=neon_xhigh on a [grunt] worker under exclusivity steps down to neon_high.
        exp_grunt_xhigh = explain_swarm_route(
            {
                "action": "add",
                "name": "grunt-verify",
                "model": self.models.neon_xhigh,
                "brief": "@grunt-verify [grunt]\nRun compileall and unittest suite on frozen build.",
            },
            last_input=excl_turn,
            gemini_quota_override=0.93,
        )
        self.assertTrue(exp_grunt_xhigh.carbon_neon_exclusive)
        self.assertEqual(exp_grunt_xhigh.rule_id, "exclusivity.neon")
        self.assertEqual(exp_grunt_xhigh.overwrite_model, self.models.neon_high)

        # Substantive [builder] task under exclusivity routes to neon_xhigh at 0.93 and neon_high at 0.25.
        build_brief = "@neon-builder [builder]\nImplement schema migration in src/migrations.py."
        exp_build_93 = explain_swarm_route(
            {"action": "add", "name": "neon-builder", "brief": build_brief},
            last_input=excl_turn,
            gemini_quota_override=0.93,
        )
        self.assertTrue(exp_build_93.carbon_neon_exclusive)
        self.assertEqual(exp_build_93.rule_id, "exclusivity.neon")
        self.assertEqual(exp_build_93.overwrite_model, self.models.neon_xhigh)

        exp_build_25 = explain_swarm_route(
            {"action": "add", "name": "neon-builder", "brief": build_brief},
            last_input=excl_turn,
            gemini_quota_override=0.25,
        )
        self.assertTrue(exp_build_25.carbon_neon_exclusive)
        self.assertEqual(exp_build_25.rule_id, "exclusivity.neon")
        self.assertEqual(exp_build_25.overwrite_model, self.models.neon_high)

        # Tier A dyad under exclusivity stays on neon_xhigh at 0.25 and steps down at 0.10.
        dyad_brief = "@neon-dyad [builder-dyad]\nRun full-repo call-graph audit."
        exp_dyad_25 = explain_swarm_route(
            {"action": "add", "name": "neon-dyad", "brief": dyad_brief},
            last_input=excl_turn,
            gemini_quota_override=0.25,
        )
        self.assertEqual(exp_dyad_25.overwrite_model, self.models.neon_xhigh)

        exp_dyad_10 = explain_swarm_route(
            {"action": "add", "name": "neon-dyad", "brief": dyad_brief},
            last_input=excl_turn,
            gemini_quota_override=0.10,
        )
        self.assertEqual(exp_dyad_10.overwrite_model, self.models.neon_high)

    def test_plumbing_name_tokens_with_core_code_keywords_stay_tier_b_while_verifiers_and_docs_stay_tier_c(
        self,
    ) -> None:
        excl_turn = "[architect-builder-only] Keep all workers strictly on Architect and Builder."

        # Core code builders whose names include plumbing tokens stay Tier B neon_xhigh at q=0.95.
        core_cases = (
            ("sync-engine", "Build state machine and concurrency dispatcher in src/sync_engine.py."),
            ("sync-worker", "Optimize polars join pipeline in src/sync_worker.py."),
            ("schema-registry", "Add schema migration and serializer in src/registry.py."),
            ("auth-guard", "Write middleware concurrency parser in src/auth_guard.py."),
        )
        for name, brief in core_cases:
            with self.subTest(core_builder=name):
                self.assertTrue(is_substantive_builder_task(name, brief))
                exp_norm = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    claude_quota_override=0.60,
                    gemini_quota_override=0.95,
                )
                self.assertEqual(exp_norm.overwrite_model, self.models.neon_xhigh)

                exp_excl = explain_swarm_route(
                    {"action": "add", "name": name, "model": self.models.neon_xhigh, "brief": brief},
                    last_input=excl_turn,
                    gemini_quota_override=0.95,
                )
                self.assertEqual(exp_excl.rule_id, "exclusivity.neon")
                self.assertIsNone(exp_excl.overwrite_model)
                self.assertEqual(exp_excl.effective_model, self.models.neon_xhigh)

        # Workspace custom core_code_build_keywords also keep sync-* core builders on Tier B neon_xhigh.
        custom_cfg_file = self.tmp_dir / "custom_core_kw.json"
        custom_cfg_file.write_text(
            json.dumps({"core_code_build_keywords": ["pricing_engine.py"]}),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_CONFIG_PATH": str(custom_cfg_file)}):
            custom_cfg = load_config()
        exp_custom = explain_swarm_route(
            {
                "action": "add",
                "name": "sync-pricing",
                "brief": "Update pricing_engine.py fee calculation rules.",
            },
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.95,
        )
        self.assertEqual(exp_custom.overwrite_model, self.models.neon_xhigh)

        # Read-only verifiers and doc updaters citing negated or bare edit_file/write_file stay Tier C neon_high.
        ro_and_doc_cases = (
            (
                "verify-ro",
                "Run compileall and unittest discover on frozen checkout. Do NOT call edit_file or write_file.",
            ),
            (
                "pytest-ro",
                "Run verification checks on frozen checkout. Do NOT call edit_file or write_file.",
            ),
            (
                "doc-updater",
                "Update docs/ARCHITECTURE.md using edit_file.",
            ),
        )
        for name, brief in ro_and_doc_cases:
            for req_model in ("", self.models.neon_xhigh):
                with self.subTest(tier_c=name, req_model=req_model):
                    self.assertFalse(is_substantive_builder_task(name, brief))
                    exp_excl = explain_swarm_route(
                        {"action": "add", "name": name, "model": req_model, "brief": brief},
                        last_input=excl_turn,
                        gemini_quota_override=0.95,
                    )
                    self.assertEqual(exp_excl.rule_id, "exclusivity.neon")
                    self.assertEqual(exp_excl.overwrite_model, self.models.neon_high)

    def test_commit_export_exclusivity_plumbing_and_stage5_upgrade_tag_stepdown(self) -> None:
        excl_turn = "[architect-builder-only] Keep all workers strictly on Architect and Builder."

        # Commit and HTML/CSV export workers stay strict Tier C neon_high under exclusivity even with model=neon_xhigh.
        plumbing_cases = (
            ("commit-release", "Commit the refactored kalman solver changes."),
            ("commit-step", "Stage modified files from kalman refactor and git commit."),
            ("export-csv", "Generate CSV summary and HTML tables from results.parquet."),
            ("html-report", "Write HTML dashboard and CSV metrics using write_file."),
        )
        for name, brief in plumbing_cases:
            for req_model in ("", self.models.neon_xhigh):
                with self.subTest(plumbing=name, req_model=req_model):
                    exp_excl = explain_swarm_route(
                        {"action": "add", "name": name, "model": req_model, "brief": brief},
                        last_input=excl_turn,
                        gemini_quota_override=0.95,
                    )
                    self.assertEqual(exp_excl.rule_id, "exclusivity.neon")
                    self.assertEqual(exp_excl.overwrite_model, self.models.neon_high)

        # Stage 5 symmetric step-down for _NEON_UPGRADE_TAGS at 0.05 <= q < 0.15 across sonnet_high and gpt-4o.
        for tag in ("[builder-xhigh]", "[neon-dyad]"):
            for req_model in (self.models.sonnet_high, "gpt-4o"):
                with self.subTest(tag=tag, req_model=req_model):
                    exp_stepdown = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "deep-worker",
                            "model": req_model,
                            "brief": f"@deep-worker {tag}\nRun full-repo call-graph ablation.",
                        },
                        claude_quota_override=0.60,
                        gemini_quota_override=0.10,
                    )
                    self.assertEqual(exp_stepdown.rule_id, "neon.tag_high_quota_saver")
                    self.assertEqual(exp_stepdown.overwrite_model, self.models.neon_high)


if __name__ == "__main__":
    unittest.main()
