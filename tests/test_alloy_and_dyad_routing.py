"""Tests for 4-Stage Model Alloy classification, Research Dyad upgrades, exclusivity, and layered config."""
from __future__ import annotations

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from dataclasses import fields as dc_fields
from dataclasses import replace as dc_replace
from unittest import mock

from tests.helpers import RouterTestBase, swarm_payload

# isort: split
from eutectic import (
    AlloyConfig,
    RouterConfig,
    decide,
    explain_swarm_route,
    is_substantive_builder_task,
    load_config,
    main,
    opus_authorized,
)


class TestAlloyAndDyadRouting(RouterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.models = RouterConfig.default().models
        self.assertIs(AlloyConfig, RouterConfig)

    def _custom_floor_cfg(self, preset: str = "antigravity") -> RouterConfig:
        base = RouterConfig.default(preset)
        return dc_replace(
            base,
            thresholds=dc_replace(
                base.thresholds,
                gemini_min_fallback_quota=0.05,
                gemini_healthy_specialist_quota=0.15,
                gemini_neon_xhigh_floor=0.35,
            ),
        )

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
                    os.environ, {"EUTECTIC_CLAUDE_QUOTA": "0.0"}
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
                    if req_model == self.models.neon_high:
                        self.assertEqual(res, {"decision": "allow"})
                    else:
                        self.assertEqual(res, {"decision": "allow", "overwrite": {"model": self.models.neon_high}})

                with mock.patch.dict(
                    os.environ, {"EUTECTIC_GEMINI_QUOTA": "0.03"}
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
        # Default 0.02 floors: < 0.02 overflows to sonnet, >= 0.02 stays on neon_xhigh.
        exp_def_overflow = explain_swarm_route(
            {"action": "add", "name": "builder", "brief": "Implement module in solver.py."},
            claude_quota_override=0.60,
            gemini_quota_override=0.01,
        )
        self.assertEqual(exp_def_overflow.overwrite_model, self.models.sonnet_high)

        exp_def_stay = explain_swarm_route(
            {"action": "add", "name": "builder", "brief": "Implement module in helper.py."},
            claude_quota_override=0.60,
            gemini_quota_override=0.05,
        )
        self.assertEqual(exp_def_stay.overwrite_model, self.models.neon_xhigh)

        # Custom conservative floors (0.05 / 0.15 / 0.35) preserve overflow and 3-tier step-down.
        custom_cfg = self._custom_floor_cfg()
        exp_overflow = explain_swarm_route(
            {"action": "add", "name": "builder", "brief": "Implement module in solver.py."},
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.03,
        )
        self.assertEqual(exp_overflow.overwrite_model, self.models.sonnet_high)

        exp_stepdown = explain_swarm_route(
            {"action": "add", "name": "builder", "brief": "Implement module in helper.py."},
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.12,
        )
        self.assertEqual(exp_stepdown.overwrite_model, self.models.neon_high)

        exp_specialist = explain_swarm_route(
            {"action": "add", "name": "builder", "brief": "Implement cholesky quadrature solver."},
            cfg=custom_cfg,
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
                    "core_code_build_keywords": ["legacy_engine.py"],
                    "thresholds": {"max_inline_edits_heavy": 4},
                }
            ),
            encoding="utf-8",
        )
        workspace_eutectic = repo_dir / ".agents" / "eutectic.json"
        workspace_eutectic.write_text(
            json.dumps(
                {
                    "core_code_build_keywords": ["pricing_engine.py"],
                    "carbon_code_loop_markers": ["modify pricing_engine.py"],
                    "thresholds": {"max_inline_edits_heavy": 2},
                }
            ),
            encoding="utf-8",
        )

        with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(global_cfg)}):
            cfg = load_config(cwd=str(nested_dir))

        self.assertIn("custom_release_log.md", cfg.plumbing_grunt_keywords)
        self.assertIn("legacy_engine.py", cfg.core_code_build_keywords)
        self.assertIn("pricing_engine.py", cfg.core_code_build_keywords)
        self.assertEqual(cfg.thresholds.max_inline_edits_heavy, 2)
        self.assertEqual(len(cfg.sources), 5)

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
        with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(bad_cfg)}):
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
                with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(cfg_file)}):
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
                (repo / ".agents" / "eutectic.json").write_text(
                    json.dumps({"exclusivity": off_val}), encoding="utf-8"
                )
                with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(global_on)}):
                    cfg_off = load_config(cwd=str(repo))
                self.assertEqual(cfg_off.exclusivity, "")
                self.assertEqual(cfg_off.config_warnings, ())

    def test_config_warnings_surfaced_in_explain_json_and_pretty(self) -> None:
        repo = self.tmp_dir / "warn_repo"
        (repo / ".git").mkdir(parents=True)
        (repo / ".agents").mkdir(parents=True)
        (repo / ".agents" / "eutectic.json").write_text(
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
        (main_repo / ".agents" / "eutectic.json").write_text(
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

        # Worktree's own .agents/eutectic.json overrides main repo base layer while preserving unioned keywords.
        (wt_dir / ".agents").mkdir(parents=True)
        (wt_dir / ".agents" / "eutectic.json").write_text(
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

        # Healthy normal mode (antigravity & multi-provider): rounds 1-2 allowed on Architect,
        # rounds 3-4 overflow to Forensic (non-Builder does not reset counter), and an intervening
        # Builder spawn resets count=0 so Architect is allowed again.
        for preset in ("antigravity", "multi-provider"):
            with self.subTest(healthy_preset=preset):
                cfg = RouterConfig.default(preset)
                conv = f"conv-prose-healthy-{preset}"
                r1 = decide(
                    swarm_payload("arch-audit-1", audit_brief, model=cfg.models.architect, conv_id=conv),
                    cfg=cfg,
                )
                r2 = decide(
                    swarm_payload("arch-audit-2", audit_brief, model=cfg.models.architect, conv_id=conv),
                    cfg=cfg,
                )
                self.assertEqual(r1, {"decision": "allow"})
                self.assertEqual(r2, {"decision": "allow"})

                exp3 = explain_swarm_route(
                    {"action": "add", "name": "arch-audit-3", "model": cfg.models.architect, "brief": audit_brief},
                    cfg=cfg,
                    conv_id=conv,
                )
                self.assertEqual(exp3.rule_id, "carbon.prose_audit_cap_redirect")
                self.assertEqual(exp3.overwrite_model, cfg.models.forensic)
                self.assertEqual(exp3.effective_model, cfg.models.forensic)
                self.assertIn("max_prose_audit_rounds=2", exp3.reason)

                # Round 4 stays on Forensic (non-Builder overflow does not reset the counter).
                exp4 = explain_swarm_route(
                    {"action": "add", "name": "arch-audit-4", "model": cfg.models.architect, "brief": audit_brief},
                    cfg=cfg,
                    conv_id=conv,
                )
                self.assertEqual(exp4.rule_id, "carbon.prose_audit_cap_redirect")
                self.assertEqual(exp4.overwrite_model, cfg.models.forensic)
                self.assertEqual(exp4.effective_model, cfg.models.forensic)

                # Intervening Builder spawn resets the counter so next Architect audit is allowed again.
                rb = decide(
                    swarm_payload("builder-impl", build_brief, model=cfg.models.builder_xhigh, conv_id=conv),
                    cfg=cfg,
                )
                self.assertEqual(rb, {"decision": "allow"})
                r_after = decide(
                    swarm_payload("arch-audit-5", audit_brief, model=cfg.models.architect, conv_id=conv),
                    cfg=cfg,
                )
                self.assertEqual(r_after, {"decision": "allow"})

        # Exhausted third-party mode (claude_quota_override=0.0): round 3 redirects to Builder XHigh.
        conv_exh = "conv-prose-exhausted"
        for idx in (1, 2):
            exp_ok = explain_swarm_route(
                {"action": "add", "name": f"carbon-ex-{idx}", "model": self.models.carbon, "brief": audit_brief},
                claude_quota_override=0.0,
                conv_id=conv_exh,
            )
            self.assertEqual(exp_ok.rule_id, "carbon.explicit_authorized")
        exp_exh3 = explain_swarm_route(
            {"action": "add", "name": "carbon-ex-3", "model": self.models.carbon, "brief": audit_brief},
            claude_quota_override=0.0,
            conv_id=conv_exh,
        )
        self.assertEqual(exp_exh3.rule_id, "carbon.prose_audit_cap_redirect")
        self.assertEqual(exp_exh3.overwrite_model, self.models.neon_xhigh)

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

        # claude-code preset (architect == forensic == "opus"): round 3 redirects to Builder ("sonnet").
        cc_cfg = RouterConfig.default("claude-code")
        conv_cc = "conv-prose-claude-code"
        for idx in (1, 2):
            exp_cc_ok = explain_swarm_route(
                {"action": "add", "name": f"cc-audit-{idx}", "model": "opus", "brief": audit_brief},
                cfg=cc_cfg,
                conv_id=conv_cc,
            )
            self.assertEqual(exp_cc_ok.rule_id, "carbon.explicit_authorized")
        exp_cc3 = explain_swarm_route(
            {"action": "add", "name": "cc-audit-3", "model": "opus", "brief": audit_brief},
            cfg=cc_cfg,
            conv_id=conv_cc,
        )
        self.assertEqual(exp_cc3.rule_id, "carbon.prose_audit_cap_redirect")
        self.assertEqual(exp_cc3.overwrite_model, "sonnet")

        # JSON thresholds.max_prose_audit_rounds override works (cap=1 redirects on 2nd consecutive audit).
        cfg_file = self.tmp_dir / "prose_cap_1.json"
        cfg_file.write_text(json.dumps({"thresholds": {"max_prose_audit_rounds": 1}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(cfg_file)}):
            cfg1 = load_config()
        self.assertEqual(cfg1.thresholds.max_prose_audit_rounds, 1)
        conv_cap1 = "conv-prose-cap1"
        self.assertEqual(
            decide(swarm_payload("carbon-c1", audit_brief, model=self.models.carbon, conv_id=conv_cap1), cfg=cfg1),
            {"decision": "allow"},
        )
        self.assertEqual(
            decide(swarm_payload("carbon-c2", audit_brief, model=self.models.carbon, conv_id=conv_cap1), cfg=cfg1),
            {"decision": "allow", "overwrite": {"model": self.models.forensic}},
        )

        # Stateless explain_swarm_route (no conv_id / transcript_path) does not trigger cap across repeated calls.
        for idx in range(4):
            exp_stateless = explain_swarm_route(
                {"action": "add", "name": f"carbon-stateless-{idx}", "model": self.models.carbon, "brief": audit_brief}
            )
            self.assertEqual(exp_stateless.rule_id, "carbon.explicit_authorized")

    def test_three_tier_builder_quota_boundaries(self) -> None:
        default_cfg = RouterConfig.default()
        self.assertAlmostEqual(default_cfg.thresholds.gemini_min_fallback_quota, 0.02)
        self.assertAlmostEqual(default_cfg.thresholds.gemini_healthy_specialist_quota, 0.02)
        self.assertAlmostEqual(default_cfg.thresholds.gemini_neon_xhigh_floor, 0.02)
        custom_cfg = self._custom_floor_cfg()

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

        # Default 0.02 floors keep substantive Tier B builds on builder_xhigh down to 0.02.
        exp_def_b = explain_swarm_route(
            {"action": "add", "name": "service-dev", "brief": "Implement schema migration in src/db.py."},
            claude_quota_override=0.60,
            gemini_quota_override=0.05,
        )
        self.assertEqual(exp_def_b.overwrite_model, self.models.neon_xhigh)

        # Tier B with custom floors (0.05/0.15/0.35): 0.36 -> xhigh, 0.25 -> high.
        tier_b_cases = (
            ("tagged-builder", "@tagged-builder [builder]\nUpdate config helper defaults.", "neon.tag_xhigh", "neon.tag_high_quota_saver"),
            ("service-dev", "Implement schema migration in src/db.py.", "default.alloy_classify", "default.alloy_classify"),
        )
        for name, brief, rule_hi, rule_mid in tier_b_cases:
            with self.subTest(tier_b=name):
                self.assertTrue(is_substantive_builder_task(name, brief, custom_cfg))
                exp_36 = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    cfg=custom_cfg,
                    claude_quota_override=0.60,
                    gemini_quota_override=0.36,
                )
                self.assertEqual(exp_36.rule_id, rule_hi)
                self.assertEqual(exp_36.overwrite_model, self.models.neon_xhigh)

                exp_25 = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    cfg=custom_cfg,
                    claude_quota_override=0.60,
                    gemini_quota_override=0.25,
                )
                self.assertEqual(exp_25.rule_id, rule_mid)
                self.assertEqual(exp_25.overwrite_model, self.models.neon_high)

        # Tier A with custom floors: stay on xhigh at 0.25 and step down at 0.10.
        tier_a_cases = (
            ("deep-worker", "@deep-worker [builder-xhigh]\nImplement core pipeline updates."),
            ("dyad-partner", "@dyad-partner [neon-dyad]\nInspect cross-module invariants."),
            ("kernel-worker", "Implement cholesky quadrature solver in src/solver.py."),
        )
        for name, brief in tier_a_cases:
            with self.subTest(tier_a=name):
                exp_25 = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    cfg=custom_cfg,
                    claude_quota_override=0.60,
                    gemini_quota_override=0.25,
                )
                self.assertEqual(exp_25.overwrite_model, self.models.neon_xhigh)

                exp_10 = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    cfg=custom_cfg,
                    claude_quota_override=0.60,
                    gemini_quota_override=0.10,
                )
                self.assertEqual(exp_10.overwrite_model, self.models.neon_high)

        # Explicit neon_xhigh below 0.15 (>= 0.05) steps down cleanly inside Stage 5 under custom floors.
        exp_explicit_stepdown = explain_swarm_route(
            {
                "action": "add",
                "name": "kernel-worker",
                "model": self.models.neon_xhigh,
                "brief": "Implement cholesky quadrature solver in src/solver.py.",
            },
            cfg=custom_cfg,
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

        # Substantive [builder] task under exclusivity routes to neon_xhigh at 0.93 and neon_high at 0.25 (custom floors).
        custom_cfg = self._custom_floor_cfg()
        build_brief = "@neon-builder [builder]\nImplement schema migration in src/migrations.py."
        exp_build_93 = explain_swarm_route(
            {"action": "add", "name": "neon-builder", "brief": build_brief},
            last_input=excl_turn,
            cfg=custom_cfg,
            gemini_quota_override=0.93,
        )
        self.assertTrue(exp_build_93.carbon_neon_exclusive)
        self.assertEqual(exp_build_93.rule_id, "exclusivity.neon")
        self.assertEqual(exp_build_93.overwrite_model, self.models.neon_xhigh)

        exp_build_25 = explain_swarm_route(
            {"action": "add", "name": "neon-builder", "brief": build_brief},
            last_input=excl_turn,
            cfg=custom_cfg,
            gemini_quota_override=0.25,
        )
        self.assertTrue(exp_build_25.carbon_neon_exclusive)
        self.assertEqual(exp_build_25.rule_id, "exclusivity.neon")
        self.assertEqual(exp_build_25.overwrite_model, self.models.neon_high)

        # Tier A dyad under exclusivity stays on neon_xhigh at 0.25 and steps down at 0.10 (custom floors).
        dyad_brief = "@neon-dyad [builder-dyad]\nRun full-repo call-graph audit."
        exp_dyad_25 = explain_swarm_route(
            {"action": "add", "name": "neon-dyad", "brief": dyad_brief},
            last_input=excl_turn,
            cfg=custom_cfg,
            gemini_quota_override=0.25,
        )
        self.assertEqual(exp_dyad_25.overwrite_model, self.models.neon_xhigh)

        exp_dyad_10 = explain_swarm_route(
            {"action": "add", "name": "neon-dyad", "brief": dyad_brief},
            last_input=excl_turn,
            cfg=custom_cfg,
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
        with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(custom_cfg_file)}):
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

        # Stage 5 symmetric step-down for _NEON_UPGRADE_TAGS at 0.05 <= q < 0.15 under custom floors.
        custom_cfg = self._custom_floor_cfg()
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
                        cfg=custom_cfg,
                        claude_quota_override=0.60,
                        gemini_quota_override=0.10,
                    )
                    self.assertEqual(exp_stepdown.rule_id, "neon.tag_high_quota_saver")
                    self.assertEqual(exp_stepdown.overwrite_model, self.models.neon_high)

    def test_exhausted_third_party_auditors_failover_to_architect_while_coders_failover_to_builder(
        self,
    ) -> None:
        forensic_audit_brief = (
            "@fable-audit [forensic]\n"
            "Perform adversarial gate audit of calibration residuals; do NOT call edit_file."
        )
        gpt_audit_brief = (
            "Gate audit of posterior tail invariants and subgroup residuals; do NOT call edit_file."
        )
        root_cause_brief = (
            "@bug-hunter [forensic]\n"
            "Find root cause of intermittent NaN gradient in pipeline.py."
        )
        coding_brief = "Implement vectorized Kalman filter in src/solver.py."

        for preset in ("antigravity", "multi-provider"):
            with self.subTest(preset=preset):
                cfg = RouterConfig.default(preset)

                # Exhausted @fable-audit [forensic] (model=forensic/opus) fails over to Architect.
                exp_fable = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "fable-audit",
                        "model": cfg.models.forensic,
                        "brief": forensic_audit_brief,
                    },
                    cfg=cfg,
                    claude_quota_override=0.0,
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp_fable.rule_id, "claude.exhausted_failover")
                self.assertTrue(exp_fable.claude_exhausted)
                self.assertEqual(exp_fable.overwrite_model, cfg.models.architect)

                # Omitted-model [forensic] root-cause worker fails over to Architect when exhausted.
                exp_omitted = explain_swarm_route(
                    {"action": "add", "name": "bug-hunter", "model": "", "brief": root_cause_brief},
                    cfg=cfg,
                    claude_quota_override=0.0,
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp_omitted.rule_id, "claude.exhausted_failover")
                self.assertTrue(exp_omitted.claude_exhausted)
                self.assertEqual(exp_omitted.overwrite_model, cfg.models.architect)

                # Exhausted @astra-audit (model=gpt-oss-120b-medium, gate audit prose) fails over to Architect
                # via both Stage 6 (claude_quota=0.0) and Stage 7 (EUTECTIC_GPT_QUOTA=0.0).
                exp_astra_s6 = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "astra-audit",
                        "model": "gpt-oss-120b-medium",
                        "brief": gpt_audit_brief,
                    },
                    cfg=cfg,
                    claude_quota_override=0.0,
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp_astra_s6.rule_id, "claude.exhausted_failover")
                self.assertEqual(exp_astra_s6.overwrite_model, cfg.models.architect)

                with mock.patch.dict(os.environ, {"EUTECTIC_GPT_QUOTA": "0.0"}):
                    exp_astra_s7 = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "astra-audit",
                            "model": "gpt-oss-120b-medium",
                            "brief": gpt_audit_brief,
                        },
                        cfg=cfg,
                        gemini_quota_override=0.90,
                    )
                    self.assertEqual(exp_astra_s7.rule_id, "claude.exhausted_failover")
                    self.assertEqual(exp_astra_s7.overwrite_model, cfg.models.architect)

                    # Coding solver-dev still fails over to Builder XHigh (Stage 6 & Stage 7).
                    exp_code_gpt = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "solver-dev",
                            "model": "gpt-oss-120b-medium",
                            "brief": coding_brief,
                        },
                        cfg=cfg,
                        gemini_quota_override=0.90,
                    )
                    self.assertEqual(exp_code_gpt.rule_id, "claude.exhausted_failover")
                    self.assertEqual(exp_code_gpt.overwrite_model, cfg.models.builder_xhigh)

                exp_code_opus = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "solver-dev",
                        "model": cfg.models.forensic,
                        "brief": coding_brief,
                    },
                    cfg=cfg,
                    claude_quota_override=0.0,
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp_code_opus.rule_id, "claude.exhausted_failover")
                self.assertEqual(exp_code_opus.overwrite_model, cfg.models.builder_xhigh)

                # 3rd consecutive exhausted @astra-audit is capped via max_prose_audit_rounds -> Builder XHigh.
                conv_gpt = f"conv-astra-gpt-{preset}"
                with mock.patch.dict(os.environ, {"EUTECTIC_GPT_QUOTA": "0.0"}):
                    for idx in (1, 2):
                        exp_r = explain_swarm_route(
                            {
                                "action": "add",
                                "name": f"astra-audit-{idx}",
                                "model": "gpt-oss-120b-medium",
                                "brief": gpt_audit_brief,
                            },
                            cfg=cfg,
                            gemini_quota_override=0.90,
                            conv_id=conv_gpt,
                        )
                        self.assertEqual(exp_r.rule_id, "claude.exhausted_failover")
                        self.assertEqual(exp_r.overwrite_model, cfg.models.architect)

                    exp_r3 = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "astra-audit-3",
                            "model": "gpt-oss-120b-medium",
                            "brief": gpt_audit_brief,
                        },
                        cfg=cfg,
                        gemini_quota_override=0.90,
                        conv_id=conv_gpt,
                    )
                    self.assertEqual(exp_r3.rule_id, "carbon.prose_audit_cap_redirect")
                    self.assertEqual(exp_r3.overwrite_model, cfg.models.builder_xhigh)

        # Low Gemini headroom prevents exhausted forensic failover from burning scarce Architect quota
        # (< 0.02 on default floors, < 0.15 on custom floors).
        exp_low_gem_def = explain_swarm_route(
            {
                "action": "add",
                "name": "fable-audit",
                "model": self.models.opus,
                "brief": forensic_audit_brief,
            },
            claude_quota_override=0.0,
            gemini_quota_override=0.01,
        )
        self.assertEqual(exp_low_gem_def.rule_id, "claude.exhausted_failover")
        self.assertEqual(exp_low_gem_def.overwrite_model, self.models.neon_high)

        exp_low_gem = explain_swarm_route(
            {
                "action": "add",
                "name": "fable-audit",
                "model": self.models.opus,
                "brief": forensic_audit_brief,
            },
            cfg=self._custom_floor_cfg(),
            claude_quota_override=0.0,
            gemini_quota_override=0.10,
        )
        self.assertEqual(exp_low_gem.rule_id, "claude.exhausted_failover")
        self.assertEqual(exp_low_gem.overwrite_model, self.models.neon_high)

    def test_cross_audit_and_triad_audit_routing_across_regimes(self) -> None:
        excl_turn = "[architect-builder-only] Lock workers strictly to Architect and Builder."

        for tag in ("[cross-audit]", "[triad-audit]"):
            audit_brief = f"@reviewer {tag}\nAudit diff and calibration invariants; do NOT call edit_file."
            loop_brief = f"@patch-builder {tag}\nApply patch 2 and call edit_file on src/filter.py."

            for preset in ("antigravity", "multi-provider"):
                cfg = RouterConfig.default(preset)
                with self.subTest(tag=tag, preset=preset):
                    # Healthy mode: omitted or Architect model routes to Forensic; explicit Forensic passes through.
                    exp_omitted = explain_swarm_route(
                        {"action": "add", "name": "reviewer", "model": "", "brief": audit_brief},
                        cfg=cfg,
                        claude_quota_override=0.60,
                        gemini_quota_override=0.90,
                    )
                    self.assertEqual(exp_omitted.rule_id, "cross_audit.forensic")
                    self.assertEqual(exp_omitted.overwrite_model, cfg.models.forensic)
                    self.assertEqual(exp_omitted.effective_model, cfg.models.forensic)
                    self.assertFalse(exp_omitted.claude_exhausted)

                    exp_from_arch = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "reviewer",
                            "model": cfg.models.architect,
                            "brief": audit_brief,
                        },
                        cfg=cfg,
                        claude_quota_override=0.60,
                        gemini_quota_override=0.90,
                    )
                    self.assertEqual(exp_from_arch.rule_id, "cross_audit.forensic")
                    self.assertEqual(exp_from_arch.overwrite_model, cfg.models.forensic)

                    exp_explicit_forensic = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "reviewer",
                            "model": cfg.models.forensic,
                            "brief": audit_brief,
                        },
                        cfg=cfg,
                        claude_quota_override=0.60,
                        gemini_quota_override=0.90,
                    )
                    self.assertEqual(exp_explicit_forensic.rule_id, "cross_audit.forensic")
                    self.assertIsNone(exp_explicit_forensic.overwrite_model)
                    self.assertEqual(exp_explicit_forensic.effective_model, cfg.models.forensic)

                    # Exhausted mode: falls back to Architect dyad reviewer across parallel Stage 4 audits
                    # without incrementing prose_audit_rounds or overflowing to Builder (Builder != Auditor).
                    conv_cross = f"conv-cross-{tag}-{preset}"
                    exp_ex1 = explain_swarm_route(
                        {"action": "add", "name": "reviewer-1", "model": "", "brief": audit_brief},
                        cfg=cfg,
                        claude_quota_override=0.0,
                        gemini_quota_override=0.90,
                        conv_id=conv_cross,
                    )
                    self.assertEqual(exp_ex1.rule_id, "cross_audit.dyad_fallback")
                    self.assertTrue(exp_ex1.claude_exhausted)
                    self.assertEqual(exp_ex1.overwrite_model, cfg.models.architect)

                    exp_ex2 = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "reviewer-2",
                            "model": cfg.models.architect,
                            "brief": audit_brief,
                        },
                        cfg=cfg,
                        claude_quota_override=0.0,
                        gemini_quota_override=0.90,
                        conv_id=conv_cross,
                    )
                    self.assertEqual(exp_ex2.rule_id, "cross_audit.dyad_fallback")
                    self.assertIsNone(exp_ex2.overwrite_model)
                    self.assertEqual(exp_ex2.effective_model, cfg.models.architect)

                    exp_ex3 = explain_swarm_route(
                        {"action": "add", "name": "reviewer-3", "model": "", "brief": audit_brief},
                        cfg=cfg,
                        claude_quota_override=0.0,
                        gemini_quota_override=0.90,
                        conv_id=conv_cross,
                    )
                    self.assertEqual(exp_ex3.rule_id, "cross_audit.dyad_fallback")
                    self.assertEqual(exp_ex3.overwrite_model, cfg.models.architect)
                    self.assertEqual(exp_ex3.effective_model, cfg.models.architect)
                    self.assertNotIn(
                        exp_ex3.effective_model,
                        {cfg.models.builder_xhigh, cfg.models.builder_high},
                    )

                    # [architect-builder-only] exclusivity locks [cross-audit]/[triad-audit] to Architect.
                    exp_excl = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "reviewer",
                            "model": cfg.models.forensic,
                            "brief": audit_brief,
                        },
                        last_input=excl_turn,
                        cfg=cfg,
                        gemini_quota_override=0.90,
                    )
                    self.assertTrue(exp_excl.carbon_neon_exclusive)
                    self.assertEqual(exp_excl.rule_id, "exclusivity.carbon")
                    self.assertEqual(exp_excl.overwrite_model, cfg.models.architect)

                    # Coding loop on [cross-audit]/[triad-audit] redirects to Builder.
                    exp_loop = explain_swarm_route(
                        {"action": "add", "name": "patch-builder", "model": "", "brief": loop_brief},
                        cfg=cfg,
                        claude_quota_override=0.60,
                        gemini_quota_override=0.90,
                    )
                    self.assertEqual(exp_loop.rule_id, "carbon.coding_loop_redirect")
                    self.assertEqual(exp_loop.overwrite_model, cfg.models.builder_xhigh)

                    exp_loop_same = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "patch-builder",
                            "model": cfg.models.builder_xhigh,
                            "brief": loop_brief,
                        },
                        cfg=cfg,
                        claude_quota_override=0.60,
                        gemini_quota_override=0.90,
                    )
                    self.assertEqual(exp_loop_same.rule_id, "carbon.coding_loop_redirect")
                    self.assertIsNone(exp_loop_same.overwrite_model)
                    self.assertEqual(exp_loop_same.effective_model, cfg.models.builder_xhigh)

    def test_forensic_coding_loops_and_plumbing_redirect_to_builder_across_stages(self) -> None:
        coding_cases = (
            ("patch-builder", "@patch-builder [forensic]\nApply patch 2 and call edit_file on src/filter.py."),
            ("patch-builder", "@patch-builder [opus]\nApply patch 2 and call edit_file on src/filter.py."),
            ("patch-builder", "Find root cause and apply patch 2 via edit_file on src/filter.py."),
        )
        plumbing_cases = (
            ("sync-status", "@sync-status [forensic]\nUpdate STATUS.md with calibration summary."),
            ("sync-status", "@sync-status [opus]\nUpdate STATUS.md with calibration summary."),
            ("helper", "Run pytest and compileall to check root cause."),
        )

        for preset in ("antigravity", "multi-provider", "claude-code"):
            cfg = RouterConfig.default(preset)
            for name, brief in coding_cases:
                self.assertFalse(opus_authorized(name, brief, cfg))
                for claude_q in (0.60, 0.0):
                    for stage, req_model in (
                        ("stage2-argon", "gemini-4-argon-high"),
                        ("stage4or7-forensic", cfg.models.forensic),
                        ("stage8-omitted", ""),
                    ):
                        with self.subTest(preset=preset, name=name, stage=stage, claude_q=claude_q):
                            exp = explain_swarm_route(
                                {"action": "add", "name": name, "model": req_model, "brief": brief},
                                cfg=cfg,
                                claude_quota_override=claude_q,
                                gemini_quota_override=0.90,
                            )
                            self.assertEqual(exp.effective_model, cfg.models.builder_xhigh)
                            self.assertNotEqual(exp.rule_id, "opus.gated")

            for name, brief in plumbing_cases:
                self.assertFalse(opus_authorized(name, brief, cfg))
                for claude_q in (0.60, 0.0):
                    for req_model in ("gemini-4-argon-high", cfg.models.forensic, ""):
                        with self.subTest(
                            preset=preset, plumbing=name, req_model=req_model, claude_q=claude_q
                        ):
                            exp = explain_swarm_route(
                                {"action": "add", "name": name, "model": req_model, "brief": brief},
                                cfg=cfg,
                                claude_quota_override=claude_q,
                                gemini_quota_override=0.90,
                            )
                            self.assertNotEqual(exp.rule_id, "opus.gated")
                            self.assertNotEqual(exp.effective_model, cfg.models.forensic)
                            self.assertNotEqual(exp.effective_model, cfg.models.architect)

    def test_claude_code_prose_audit_cap_forensic_cross_audit_grunt_no_reset_and_dyad_overwrite(
        self,
    ) -> None:
        cc_cfg = RouterConfig.default("claude-code")
        cross_brief = "@reviewer [cross-audit]\nAudit diff and calibration invariants; do NOT call edit_file."
        forensic_tag_brief = "@bug-hunter [forensic]\nFind root cause of intermittent NaN gradient in pipeline.py."
        short_rc_brief = "Find root cause of intermittent NaN gradient in pipeline.py."
        grunt_brief = "@grunt-verify [grunt]\nRun compileall and unittest suite on frozen checkout."
        untagged_grunt_brief = "Run pytest and compileall on frozen checkout."
        builder_brief = "@core-builder [builder]\nImplement schema parser in src/parser.py."

        # 1. claude-code [cross-audit]: parallel Stage 4 cross-audits stay on opus and never
        # overflow to sonnet (preserving Builder != Auditor asymmetry).
        conv_cross = "conv-cc-cross-cap"
        for idx in (1, 2):
            exp_ok = explain_swarm_route(
                {"action": "add", "name": f"reviewer-{idx}", "model": "", "brief": cross_brief},
                cfg=cc_cfg,
                claude_quota_override=0.60,
                conv_id=conv_cross,
            )
            self.assertEqual(exp_ok.rule_id, "cross_audit.forensic")
            self.assertEqual(exp_ok.effective_model, "opus")

        exp_grunt = explain_swarm_route(
            {"action": "add", "name": "grunt-verify", "model": "sonnet", "brief": grunt_brief},
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_cross,
        )
        self.assertEqual(exp_grunt.rule_id, "grunt.explicit_tag")
        self.assertEqual(exp_grunt.effective_model, "sonnet")

        exp_cross3 = explain_swarm_route(
            {"action": "add", "name": "reviewer-3", "model": "opus", "brief": cross_brief},
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_cross,
        )
        self.assertEqual(exp_cross3.rule_id, "cross_audit.forensic")
        self.assertIsNone(exp_cross3.overwrite_model)
        self.assertEqual(exp_cross3.effective_model, "opus")

        exp_build = explain_swarm_route(
            {"action": "add", "name": "core-builder", "model": "sonnet", "brief": builder_brief},
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_cross,
        )
        self.assertEqual(exp_build.effective_model, "sonnet")
        exp_after = explain_swarm_route(
            {"action": "add", "name": "reviewer-4", "model": "", "brief": cross_brief},
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_cross,
        )
        self.assertEqual(exp_after.rule_id, "cross_audit.forensic")
        self.assertEqual(exp_after.effective_model, "opus")

        # 2. claude-code Stage 8 [forensic] + Stage 4 opus.gated: untagged grunt does NOT reset;
        # round 3 (model="opus") and round 4 (model="", [forensic]) both redirect to sonnet.
        conv_forensic = "conv-cc-forensic-cap"
        exp_f1 = explain_swarm_route(
            {"action": "add", "name": "bug-hunter-1", "model": "", "brief": forensic_tag_brief},
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_forensic,
        )
        self.assertEqual(exp_f1.rule_id, "default.alloy_classify")
        self.assertEqual(exp_f1.overwrite_model, "opus")

        exp_f2 = explain_swarm_route(
            {"action": "add", "name": "bug-hunter-2", "model": "opus", "brief": short_rc_brief},
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_forensic,
        )
        self.assertEqual(exp_f2.rule_id, "opus.gated")
        self.assertIsNone(exp_f2.overwrite_model)
        self.assertEqual(exp_f2.effective_model, "opus")

        exp_grunt_heur = explain_swarm_route(
            {"action": "add", "name": "test-runner", "model": "sonnet", "brief": untagged_grunt_brief},
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_forensic,
        )
        self.assertEqual(exp_grunt_heur.rule_id, "grunt.heuristic")
        self.assertEqual(exp_grunt_heur.effective_model, "sonnet")

        exp_f3 = explain_swarm_route(
            {"action": "add", "name": "bug-hunter-3", "model": "opus", "brief": short_rc_brief},
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_forensic,
        )
        self.assertEqual(exp_f3.rule_id, "carbon.prose_audit_cap_redirect")
        self.assertEqual(exp_f3.overwrite_model, "sonnet")

        exp_f4 = explain_swarm_route(
            {"action": "add", "name": "bug-hunter-4", "model": "", "brief": forensic_tag_brief},
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_forensic,
        )
        self.assertEqual(exp_f4.rule_id, "carbon.prose_audit_cap_redirect")
        self.assertEqual(exp_f4.overwrite_model, "sonnet")

        # Exhausted claude-code short root-cause request on opus does not bypass via opus.gated.
        exp_cc_exh = explain_swarm_route(
            {"action": "add", "name": "bug-hunter", "model": "opus", "brief": short_rc_brief},
            cfg=cc_cfg,
            claude_quota_override=0.0,
        )
        self.assertNotEqual(exp_cc_exh.rule_id, "opus.gated")
        self.assertEqual(exp_cc_exh.overwrite_model, "sonnet")

        # 3. cross_audit.dyad_fallback with preset="multi-provider" and req_model="gemini-4-carbon-high"
        # must emit overwrite_model="o3" (not None via Antigravity carbon_aliases).
        mp_cfg = RouterConfig.default("multi-provider")
        for legacy_req in ("gemini-4-carbon-high", "orchestrator (carbon)"):
            with self.subTest(legacy_req=legacy_req):
                exp_mp = explain_swarm_route(
                    {"action": "add", "name": "reviewer", "model": legacy_req, "brief": cross_brief},
                    cfg=mp_cfg,
                    claude_quota_override=0.0,
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp_mp.rule_id, "cross_audit.dyad_fallback")
                self.assertEqual(exp_mp.overwrite_model, "o3")
                self.assertEqual(exp_mp.effective_model, "o3")

    def test_remaining_horizon_hazard_routing_unlocks_expiry_harvest_and_throttles_early_burn(self) -> None:
        t0 = 1795340000.0
        custom_cfg = self._custom_floor_cfg()
        tier_a_brief = "@kernel-dev [builder-xhigh]\nImplement vectorized kalman solver in src/solver.py."
        tier_b_brief = "@service-dev [builder]\nImplement schema migration in src/db.py."
        tier_b_untagged = "Implement schema migration in src/db.py."

        # Pre-reset expiry harvest (u = 0.05 -> 15 min left in 5h window, gemini_rem = 0.12):
        # both Tier A and Tier B unlock builder_xhigh (floors drop to 0.075).
        for name, brief in (
            ("kernel-dev", tier_a_brief),
            ("service-dev", tier_b_brief),
            ("db-dev", tier_b_untagged),
        ):
            with self.subTest(regime="expiry_harvest", worker=name):
                exp = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    cfg=custom_cfg,
                    claude_quota_override=0.60,
                    gemini_quota_override=0.12,
                    gemini_reset_ts_override=t0 + 900.0,
                    now=t0,
                )
                self.assertEqual(exp.overwrite_model, self.models.neon_xhigh)

        # Early-window high burn (u = 0.90 -> 4.5h left in 5h window, gemini_rem = 0.45):
        # Tier B steps down to builder_high (0.45 < 0.50), while Tier A stays on builder_xhigh (0.45 >= 0.15).
        exp_early_a = explain_swarm_route(
            {"action": "add", "name": "kernel-dev", "brief": tier_a_brief},
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.45,
            gemini_reset_ts_override=t0 + 16200.0,
            now=t0,
        )
        self.assertEqual(exp_early_a.overwrite_model, self.models.neon_xhigh)

        for name, brief in (("service-dev", tier_b_brief), ("db-dev", tier_b_untagged)):
            with self.subTest(regime="early_burn", worker=name):
                exp_early_b = explain_swarm_route(
                    {"action": "add", "name": name, "brief": brief},
                    cfg=custom_cfg,
                    claude_quota_override=0.60,
                    gemini_quota_override=0.45,
                    gemini_reset_ts_override=t0 + 16200.0,
                    now=t0,
                )
                self.assertEqual(exp_early_b.overwrite_model, self.models.neon_high)

        # Mid-window neutral reference (u = 0.60 -> 3h left): exact 0.35 Tier B boundary.
        exp_mid_above = explain_swarm_route(
            {"action": "add", "name": "service-dev", "brief": tier_b_brief},
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.36,
            gemini_reset_ts_override=t0 + 10800.0,
            now=t0,
        )
        self.assertEqual(exp_mid_above.overwrite_model, self.models.neon_xhigh)
        exp_mid_below = explain_swarm_route(
            {"action": "add", "name": "service-dev", "brief": tier_b_brief},
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.34,
            gemini_reset_ts_override=t0 + 10800.0,
            now=t0,
        )
        self.assertEqual(exp_mid_below.overwrite_model, self.models.neon_high)

        # Isolation: gemini_quota_override=0.25 without gemini_reset_ts_override ignores cached reset_ts.
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t0,
                    "gemini_rem": 0.12,
                    "gemini_reset_ts": t0 + 900.0,
                    "gemini_window_seconds": 18000.0,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        exp_isolated = explain_swarm_route(
            {"action": "add", "name": "service-dev", "brief": tier_b_brief},
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.25,
            now=t0,
        )
        self.assertEqual(exp_isolated.overwrite_model, self.models.neon_high)

        # Expired cached gemini_reset_ts <= now replenishes gemini_rem to 1.0 when no override is set.
        self.cache_path.write_text(
            json.dumps(
                {
                    "ts": t0 - 600.0,
                    "gemini_rem": 0.08,
                    "gemini_reset_ts": t0 - 30.0,
                    "gemini_window_seconds": 18000.0,
                    "source": "transcript",
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"EUTECTIC_GEMINI_QUOTA": ""}):
            exp_replenished = explain_swarm_route(
                {"action": "add", "name": "service-dev", "brief": tier_b_brief},
                claude_quota_override=0.60,
                now=t0,
            )
        self.assertEqual(exp_replenished.overwrite_model, self.models.neon_xhigh)
        self.assertAlmostEqual(exp_replenished.gemini_quota, 1.0)

    def test_clean_room_audit_fork_and_rationale_guards(self) -> None:
        conv = "conv-clean-room"

        # 1. Fork inheritance denied on [cross-audit], [triad-audit], and [architect] diff-audit workers.
        fork_cases = (
            ("cross-reviewer", "[cross-audit]", "", "neon-builder"),
            ("triad-reviewer", "[triad-audit]", self.models.opus, "coordinator"),
            ("arch-auditor", "[architect]", self.models.carbon, "neon-builder"),
        )
        for name, tag, req_model, fork_src in fork_cases:
            with self.subTest(fork_case=name):
                brief = f"@{name} {tag}\nAudit git diff of src/parser.py against spec.md; do NOT call edit_file."
                exp = explain_swarm_route(
                    {
                        "action": "add",
                        "name": name,
                        "model": req_model,
                        "brief": brief,
                        "fork": fork_src,
                    },
                    conv_id=conv,
                )
                self.assertEqual(exp.decision, "deny")
                self.assertEqual(exp.rule_id, "audit.clean_room_fork_denied")
                self.assertEqual(exp.to_hook_response()["decision"], "deny")
                self.assertIn(fork_src, exp.reason)

                # [allow-fork] in header or turn input overrides cleanly.
                exp_hdr_ok = explain_swarm_route(
                    {
                        "action": "add",
                        "name": name,
                        "model": req_model,
                        "brief": f"@{name} {tag} [allow-fork]\nAudit git diff of src/parser.py.",
                        "fork": fork_src,
                    }
                )
                self.assertEqual(exp_hdr_ok.decision, "allow")

                exp_turn_ok = explain_swarm_route(
                    {
                        "action": "add",
                        "name": name,
                        "model": req_model,
                        "brief": brief,
                        "fork": fork_src,
                    },
                    last_input="[allow-fork] deliberate context continuation",
                )
                self.assertEqual(exp_turn_ok.decision, "allow")

                exp_bypass = explain_swarm_route(
                    {
                        "action": "add",
                        "name": name,
                        "model": req_model,
                        "brief": brief,
                        "fork": fork_src,
                    },
                    last_input="[bypass-eutectic] direct override",
                )
                self.assertEqual(exp_bypass.decision, "allow")

        # Denied calls must not mutate prose_audit_rounds.json or worker_roster.json.
        self.assertFalse(self.prose_rounds_path.exists())
        self.assertFalse(self.roster_state_path.exists())

        # [architect-dyad] and [builder] with fork are allowed.
        exp_dyad_fork = explain_swarm_route(
            {
                "action": "add",
                "name": "arch-dyad",
                "model": self.models.carbon,
                "brief": "@arch-dyad [architect-dyad]\nReview residuals and lock spec.",
                "fork": "coordinator",
            }
        )
        self.assertEqual(exp_dyad_fork.decision, "allow")
        self.assertEqual(exp_dyad_fork.rule_id, "carbon.explicit_authorized")

        exp_builder_fork = explain_swarm_route(
            {
                "action": "add",
                "name": "neon-builder",
                "model": self.models.neon_xhigh,
                "brief": "@neon-builder [builder]\nImplement parser.py changes.",
                "fork": "coordinator",
            }
        )
        self.assertEqual(exp_builder_fork.decision, "allow")

        # 2. Embedded Builder rationale/summary denied on audit briefs, allowed in code spans & dyads & [allow-rationale].
        rationale_payloads = (
            "@reviewer [cross-audit]\nAudit git diff of src/parser.py.\nBuilder rationale: I changed foo for speed.",
            "@arch-audit [architect]\nAudit git diff of src/parser.py.\n## Author's Summary:\nRefactored parser.",
            "@arch-audit [architect]\nReview git diff of src/parser.py.\n**Implementer's explanation**: Kept legacy fallback.",
        )
        for idx, bad_brief in enumerate(rationale_payloads):
            with self.subTest(rationale_case=idx):
                exp_rat = explain_swarm_route(
                    {
                        "action": "add",
                        "name": f"auditor-{idx}",
                        "model": self.models.carbon,
                        "brief": bad_brief,
                    },
                    conv_id=conv,
                )
                self.assertEqual(exp_rat.decision, "deny")
                self.assertEqual(exp_rat.rule_id, "audit.clean_room_rationale_denied")

                exp_allow_rat = explain_swarm_route(
                    {
                        "action": "add",
                        "name": f"auditor-{idx}",
                        "model": self.models.carbon,
                        "brief": bad_brief,
                    },
                    last_input="[allow-rationale] compare author notes",
                )
                self.assertEqual(exp_allow_rat.decision, "allow")

        # Backticked / fenced examples and [architect-dyad] briefs do not false-positive.
        backtick_brief = (
            "@reviewer [cross-audit]\nAudit git diff of src/alloy.py; ensure regex blocks "
            "`Builder rationale:` and:\n```markdown\n## Author's Summary:\nExample only.\n```\n"
        )
        exp_code_span = explain_swarm_route(
            {"action": "add", "name": "reviewer", "model": self.models.opus, "brief": backtick_brief}
        )
        self.assertEqual(exp_code_span.decision, "allow")
        self.assertEqual(exp_code_span.rule_id, "cross_audit.forensic")

        dyad_rationale_brief = (
            "@arch-dyad [architect-dyad]\nReview hypothesis.\nBuilder rationale: empirical sweep showed drift."
        )
        exp_dyad_rat = explain_swarm_route(
            {"action": "add", "name": "arch-dyad", "model": self.models.carbon, "brief": dyad_rationale_brief}
        )
        self.assertEqual(exp_dyad_rat.decision, "allow")

        # 3. Architect display/orchestrator aliases and audit headers mentioning [builder] are still guarded.
        for alias_model in ("Gemini 4 Carbon (High)", "Orchestrator (Carbon)", "gemini-pro-orchestrator"):
            for last_in in ("", "[carbon-neon] Lock to Carbon and Neon."):
                with self.subTest(alias_model=alias_model, exclusive=bool(last_in)):
                    exp_alias_fork = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "diff-auditor",
                            "model": alias_model,
                            "brief": "Audit git diff of src/parser.py against spec.md; do NOT call edit_file.",
                            "fork": "neon-builder",
                        },
                        last_input=last_in,
                    )
                    self.assertEqual(exp_alias_fork.decision, "deny")
                    self.assertEqual(exp_alias_fork.rule_id, "audit.clean_room_fork_denied")

                    exp_alias_rat = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "diff-auditor",
                            "model": alias_model,
                            "brief": (
                                "Audit git diff of src/parser.py.\n"
                                "Builder rationale: skipped guard for performance."
                            ),
                        },
                        last_input=last_in,
                    )
                    self.assertEqual(exp_alias_rat.decision, "deny")
                    self.assertEqual(exp_alias_rat.rule_id, "audit.clean_room_rationale_denied")

        # Explicit [cross-audit] / [architect] header referencing unbackticked [builder]/[neon] still enforces clean-room.
        for audit_tag, b_tag in (("[cross-audit]", "[builder]"), ("[architect]", "[neon-high]")):
            with self.subTest(audit_tag=audit_tag, b_tag=b_tag):
                mixed_brief = (
                    f"@auditor {audit_tag}\n"
                    f"Audit git diff produced by {b_tag} worker; do NOT call edit_file.\n"
                    "Builder rationale: left TODO in edge case."
                )
                exp_mixed_fork = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "auditor",
                        "model": self.models.carbon,
                        "brief": mixed_brief,
                        "fork": "neon-builder",
                    }
                )
                self.assertEqual(exp_mixed_fork.decision, "deny")
                self.assertEqual(exp_mixed_fork.rule_id, "audit.clean_room_fork_denied")

                exp_mixed_rat = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "auditor",
                        "model": self.models.carbon,
                        "brief": mixed_brief,
                    }
                )
                self.assertEqual(exp_mixed_rat.decision, "deny")
                self.assertEqual(exp_mixed_rat.rule_id, "audit.clean_room_rationale_denied")

    def test_stateful_worker_model_switch_escalation_stepdown_anti_self_grade_and_sharding(self) -> None:
        conv = "conv-trajectory-model"
        custom_cfg = self._custom_floor_cfg()

        # 1. Mid-flight escalation: backend-dev added at Tier B, then switched to builder_xhigh at q=0.22.
        exp_add_b = explain_swarm_route(
            {
                "action": "add",
                "name": "backend-dev",
                "brief": "@backend-dev [builder]\nImplement parser.py endpoint handler.",
            },
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.22,
            conv_id=conv,
        )
        self.assertEqual(exp_add_b.overwrite_model, self.models.neon_high)

        exp_esc = explain_swarm_route(
            {"action": "model", "name": "backend-dev", "model": self.models.neon_xhigh},
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.22,
            conv_id=conv,
        )
        self.assertEqual(exp_esc.decision, "allow")
        self.assertEqual(exp_esc.rule_id, "swarm.model_escalation")
        self.assertIsNone(exp_esc.overwrite_model)
        self.assertEqual(exp_esc.effective_model, self.models.neon_xhigh)

        roster = json.loads(self.roster_state_path.read_text(encoding="utf-8"))
        self.assertEqual(roster[f"{conv}:backend-dev"]["role_class"], "tier_b")
        self.assertEqual(roster[f"{conv}:backend-dev"]["effective_model"], self.models.neon_xhigh)

        # Escalation under low specialist headroom (0.10 < 0.15) steps down to builder_high; < 0.05 overflows to grunt_high.
        exp_esc_low = explain_swarm_route(
            {"action": "model", "name": "backend-dev", "model": self.models.neon_xhigh},
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.10,
            conv_id=conv,
        )
        self.assertEqual(exp_esc_low.rule_id, "neon.xhigh_quota_stepdown")
        self.assertEqual(exp_esc_low.overwrite_model, self.models.neon_high)

        exp_esc_empty = explain_swarm_route(
            {"action": "model", "name": "backend-dev", "model": self.models.neon_xhigh},
            cfg=custom_cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.02,
            conv_id=conv,
        )
        self.assertEqual(exp_esc_empty.rule_id, "neon.xhigh_quota_stepdown")
        self.assertEqual(exp_esc_empty.overwrite_model, self.models.sonnet_high)

        # 2. Post-convergence step-down: Tier A kernel-dev switches to neon_high or grunt_low cleanly.
        exp_add_k = explain_swarm_route(
            {
                "action": "add",
                "name": "kernel-dev",
                "brief": "@kernel-dev [builder-xhigh]\nImplement kalman.py state-space filter.",
            },
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_add_k.overwrite_model, self.models.neon_xhigh)

        exp_down_high = explain_swarm_route(
            {"action": "model", "name": "kernel-dev", "model": self.models.neon_high},
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_down_high.decision, "allow")
        self.assertEqual(exp_down_high.rule_id, "swarm.model_stepdown")
        self.assertIsNone(exp_down_high.overwrite_model)
        self.assertEqual(exp_down_high.effective_model, self.models.neon_high)

        exp_down_grunt = explain_swarm_route(
            {"action": "model", "name": "kernel-dev", "model": self.models.sonnet_low},
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_down_grunt.rule_id, "swarm.model_stepdown")
        self.assertIsNone(exp_down_grunt.overwrite_model)
        self.assertEqual(exp_down_grunt.effective_model, self.models.sonnet_low)

        exp_down_grunt_exh = explain_swarm_route(
            {"action": "model", "name": "kernel-dev", "model": self.models.sonnet_low},
            claude_quota_override=0.0,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_down_grunt_exh.rule_id, "swarm.model_stepdown")
        self.assertEqual(exp_down_grunt_exh.overwrite_model, self.models.hydrogen_low)
        self.assertEqual(exp_down_grunt_exh.effective_model, self.models.hydrogen_low)

        # Under [architect-builder-only] exclusivity, switching to sonnet_low must NOT leak to Grunt.
        exp_down_excl = explain_swarm_route(
            {"action": "model", "name": "kernel-dev", "model": self.models.sonnet_low},
            last_input="[architect-builder-only] Keep strictly on Architect and Builder.",
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_down_excl.rule_id, "exclusivity.neon")
        self.assertEqual(exp_down_excl.overwrite_model, self.models.neon_xhigh)

        # 3. Anti-self-grading: in-place Builder -> Auditor switch is denied across aliases & indirect routes.
        for bad_auditor_model in (
            self.models.carbon,
            self.models.opus,
            "Orchestrator (Carbon)",
            "Gemini 4 Carbon (High)",
            "gemini-pro-orchestrator",
        ):
            with self.subTest(self_grade_model=bad_auditor_model):
                exp_sg = explain_swarm_route(
                    {"action": "model", "name": "backend-dev", "model": bad_auditor_model},
                    claude_quota_override=0.60,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp_sg.decision, "deny")
                self.assertEqual(exp_sg.rule_id, "audit.model_switch_self_grade_denied")
                self.assertEqual(exp_sg.to_hook_response()["decision"], "deny")

        # Indirect Builder -> Auditor switch via omitted model or superseded argon + audit brief is also denied.
        for indirect_req, indirect_brief in (
            ("", "@backend-dev [cross-audit]\nAudit git diff of src/parser.py; do NOT call edit_file."),
            ("gemini-4-argon-high", "@backend-dev [architect]\nAudit git diff of src/parser.py; do NOT call edit_file."),
        ):
            with self.subTest(indirect_req=indirect_req):
                exp_sg_ind = explain_swarm_route(
                    {
                        "action": "model",
                        "name": "backend-dev",
                        "model": indirect_req,
                        "brief": indirect_brief,
                    },
                    claude_quota_override=0.60,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp_sg_ind.decision, "deny")
                self.assertEqual(exp_sg_ind.rule_id, "audit.model_switch_self_grade_denied")

        # 4. Switching an Auditor worker between architect and forensic works and fails over cleanly.
        exp_add_aud = explain_swarm_route(
            {
                "action": "add",
                "name": "code-auditor",
                "model": self.models.carbon,
                "brief": "@code-auditor [architect]\nAudit git diff of src/parser.py; do NOT call edit_file.",
            },
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_add_aud.decision, "allow")
        self.assertEqual(exp_add_aud.rule_id, "carbon.explicit_authorized")

        exp_aud_to_for = explain_swarm_route(
            {"action": "model", "name": "code-auditor", "model": self.models.opus},
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_aud_to_for.decision, "allow")
        self.assertEqual(exp_aud_to_for.rule_id, "cross_audit.forensic")
        self.assertIsNone(exp_aud_to_for.overwrite_model)
        self.assertEqual(exp_aud_to_for.effective_model, self.models.opus)

        exp_aud_for_exh = explain_swarm_route(
            {"action": "model", "name": "code-auditor", "model": self.models.opus},
            claude_quota_override=0.0,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_aud_for_exh.decision, "allow")
        self.assertEqual(exp_aud_for_exh.rule_id, "cross_audit.dyad_fallback")
        self.assertEqual(exp_aud_for_exh.overwrite_model, self.models.carbon)
        self.assertEqual(exp_aud_for_exh.effective_model, self.models.carbon)

        exp_aud_for_excl = explain_swarm_route(
            {"action": "model", "name": "code-auditor", "model": self.models.opus},
            last_input="[carbon-neon] Lock strictly to Carbon and Neon.",
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_aud_for_excl.decision, "allow")
        self.assertEqual(exp_aud_for_excl.rule_id, "exclusivity.carbon")
        self.assertEqual(exp_aud_for_excl.overwrite_model, self.models.carbon)

        exp_aud_back = explain_swarm_route(
            {"action": "model", "name": "code-auditor", "model": self.models.carbon},
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_aud_back.decision, "allow")
        self.assertEqual(exp_aud_back.rule_id, "carbon.explicit_authorized")
        self.assertIsNone(exp_aud_back.overwrite_model)

        # 5. Sharded tasks=["a.py", "b.py"] and n=2 record numbered worker roster entries.
        explain_swarm_route(
            {
                "action": "add",
                "name": "worker",
                "brief": "@worker [builder]\nImplement shard modules.",
                "tasks": ["a.py", "b.py"],
            },
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        explain_swarm_route(
            {
                "action": "add",
                "name": "batch",
                "brief": "@batch [builder-high]\nUpdate helper module.",
                "n": 2,
            },
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        roster_after = json.loads(self.roster_state_path.read_text(encoding="utf-8"))
        self.assertIn(f"{conv}:worker-1", roster_after)
        self.assertIn(f"{conv}:worker-2", roster_after)
        self.assertEqual(roster_after[f"{conv}:worker-2"]["role_class"], "tier_b")
        self.assertIn(f"{conv}:batch-1", roster_after)
        self.assertIn(f"{conv}:batch-2", roster_after)

        # Anti-self-grading applies to sharded worker-2 as well.
        exp_shard_sg = explain_swarm_route(
            {"action": "model", "name": "worker-2", "model": self.models.carbon},
            conv_id=conv,
        )
        self.assertEqual(exp_shard_sg.decision, "deny")
        self.assertEqual(exp_shard_sg.rule_id, "audit.model_switch_self_grade_denied")

    def test_cross_audit_builder_asymmetry_and_prose_audit_round_isolation(self) -> None:
        cfg = RouterConfig.default("antigravity")
        conv = "conv-stage4-parallel-audits"
        cross_brief = "@diff-audit [cross-audit]\nAudit git diff for semantic regressions; do NOT call edit_file."
        arch_prose_brief = "@carbon-audit [architect]\nAdversarial audit of calibration invariants; do NOT call edit_file."
        arch_diff_brief = "@diff-review [architect]\nAudit git diff of src/query.py; do NOT call edit_file."
        builder_models = {cfg.models.builder_xhigh, cfg.models.builder_high}

        # 1. Three consecutive parallel [cross-audit] dispatches under claude_exhausted=True stay on
        #    Architect (cross_audit.dyad_fallback), never overflow to Builder, and do NOT increment prose_audit_rounds.
        for idx in (1, 2, 3):
            exp = explain_swarm_route(
                {
                    "action": "add",
                    "name": f"diff-audit-{idx}",
                    "model": cfg.models.forensic,
                    "brief": cross_brief,
                },
                cfg=cfg,
                claude_quota_override=0.0,
                gemini_quota_override=0.90,
                conv_id=conv,
            )
            self.assertEqual(exp.rule_id, "cross_audit.dyad_fallback")
            self.assertEqual(exp.effective_model, cfg.models.architect)
            self.assertEqual(exp.overwrite_model, cfg.models.architect)
            self.assertNotIn(exp.effective_model, builder_models)

        prose_state = (
            json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
            if self.prose_rounds_path.exists()
            else {}
        )
        self.assertEqual(prose_state.get(conv, {}).get("count", 0), 0)

        # 2. Even after 2 pre-build [architect] prose rounds saturate max_prose_audit_rounds=2,
        #    [cross-audit], [triad-audit], and Stage 4 [architect] git diff audits MUST NEVER overflow to Builder.
        for idx in (1, 2):
            exp_p = explain_swarm_route(
                {
                    "action": "add",
                    "name": f"carbon-audit-{idx}",
                    "model": cfg.models.architect,
                    "brief": arch_prose_brief,
                },
                cfg=cfg,
                claude_quota_override=0.0,
                gemini_quota_override=0.90,
                conv_id=conv,
            )
            self.assertEqual(exp_p.rule_id, "carbon.explicit_authorized")

        prose_after_arch = json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
        self.assertEqual(prose_after_arch[conv]["count"], 2)

        for tag in ("[cross-audit]", "[triad-audit]"):
            for gem_q in (0.90, 0.01):
                exp_ca = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "post-build-audit",
                        "model": cfg.models.forensic,
                        "brief": f"@post-build-audit {tag}\nAudit git diff; do NOT call edit_file.",
                    },
                    cfg=cfg,
                    claude_quota_override=0.0,
                    gemini_quota_override=gem_q,
                    conv_id=conv,
                )
                self.assertEqual(exp_ca.rule_id, "cross_audit.dyad_fallback")
                self.assertEqual(exp_ca.effective_model, cfg.models.architect)
                self.assertNotIn(exp_ca.effective_model, builder_models)

            exp_excl = explain_swarm_route(
                {
                    "action": "add",
                    "name": "post-build-excl",
                    "model": cfg.models.forensic,
                    "brief": f"@post-build-excl {tag}\nAudit git diff; do NOT call edit_file.",
                },
                last_input="[carbon-neon] Lock stack.",
                cfg=cfg,
                claude_quota_override=0.0,
                gemini_quota_override=0.90,
                conv_id=conv,
            )
            self.assertEqual(exp_excl.rule_id, "exclusivity.carbon")
            self.assertEqual(exp_excl.effective_model, cfg.models.architect)
            self.assertNotIn(exp_excl.effective_model, builder_models)

        # Stage 4 [architect] git diff audit under exhausted forensic also preserves Builder != Auditor.
        exp_arch_diff = explain_swarm_route(
            {
                "action": "add",
                "name": "diff-review",
                "model": cfg.models.architect,
                "brief": arch_diff_brief,
            },
            cfg=cfg,
            claude_quota_override=0.0,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_arch_diff.rule_id, "carbon.explicit_authorized")
        self.assertEqual(exp_arch_diff.effective_model, cfg.models.architect)
        self.assertNotIn(exp_arch_diff.effective_model, builder_models)

        # Healthy pre-build [architect] prose loop still overflows to Forensic (preserving Builder != Auditor).
        exp_arch_healthy_cap = explain_swarm_route(
            {
                "action": "add",
                "name": "carbon-audit-3",
                "model": cfg.models.architect,
                "brief": arch_prose_brief,
            },
            cfg=cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_arch_healthy_cap.rule_id, "carbon.prose_audit_cap_redirect")
        self.assertEqual(exp_arch_healthy_cap.effective_model, cfg.models.forensic)

    def test_untagged_stage4_diff_audit_preserves_architect_at_prose_cap(self) -> None:
        cfg = RouterConfig.default("antigravity")
        conv = "conv-untagged-stage4-diff-cap"
        arch_prose_brief = "@carbon-audit [architect]\nAdversarial audit of calibration invariants; do NOT call edit_file."
        untagged_diff_brief = (
            "Stage 4 clean-room read-only audit of the bug fixes (git diff -- src/ tests/). "
            "Do NOT edit files or run mutating commands."
        )
        builder_models = {cfg.models.builder_xhigh, cfg.models.builder_high}

        # Saturate consecutive_prose_rounds=2 with pre-build Architect prose audits.
        for idx in (1, 2):
            exp_pre = explain_swarm_route(
                {
                    "action": "add",
                    "name": f"prose-audit-{idx}",
                    "model": cfg.models.architect,
                    "brief": arch_prose_brief,
                },
                cfg=cfg,
                claude_quota_override=0.0,
                gemini_quota_override=0.90,
                conv_id=conv,
            )
            self.assertEqual(exp_pre.rule_id, "carbon.explicit_authorized")

        prose_state = json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
        self.assertEqual(prose_state[conv]["count"], 2)

        # Untagged Stage 4 diff audit requesting Architect stays on Architect (NEVER Builder XHigh)
        # under exhausted Claude, healthy Claude, and [carbon-neon] exclusivity.
        for label, claude_q, last_in, expected_rule in (
            ("exhausted", 0.0, "", "carbon.explicit_authorized"),
            ("healthy", 0.60, "", "carbon.explicit_authorized"),
            ("exclusivity", 0.0, "[carbon-neon] Lock stack.", "exclusivity.carbon"),
        ):
            with self.subTest(regime=label):
                exp = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "audit-diff",
                        "model": cfg.models.architect,
                        "brief": untagged_diff_brief,
                    },
                    last_input=last_in,
                    cfg=cfg,
                    claude_quota_override=claude_q,
                    gemini_quota_override=0.90,
                    conv_id=conv,
                )
                self.assertEqual(exp.rule_id, expected_rule)
                self.assertEqual(exp.effective_model, cfg.models.architect)
                self.assertIsNone(exp.overwrite_model)
                self.assertNotIn(exp.effective_model, builder_models)

        # Untagged Stage 4 diff audit requesting Forensic (Opus) with claude_exhausted=True
        # fails over to Architect (gemini-4-carbon-high), NEVER Builder XHigh.
        exp_opus_exh = explain_swarm_route(
            {
                "action": "add",
                "name": "audit-diff-opus",
                "model": cfg.models.forensic,
                "brief": untagged_diff_brief,
            },
            cfg=cfg,
            claude_quota_override=0.0,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_opus_exh.rule_id, "claude.exhausted_failover")
        self.assertEqual(exp_opus_exh.effective_model, cfg.models.architect)
        self.assertEqual(exp_opus_exh.overwrite_model, cfg.models.architect)
        self.assertNotIn(exp_opus_exh.effective_model, builder_models)

        # claude-code preset (architect == forensic == "opus"): untagged Stage 4 diff audits on opus
        # at prose_rounds=2 stay on opus (NEVER overflowing to sonnet Builder), both via
        # carbon.explicit_authorized and via opus.gated (root-cause diff audit).
        cc_cfg = RouterConfig.default("claude-code")
        conv_cc = "conv-cc-untagged-stage4-diff-cap"
        for idx in (1, 2):
            explain_swarm_route(
                {
                    "action": "add",
                    "name": f"cc-prose-{idx}",
                    "model": "opus",
                    "brief": arch_prose_brief,
                },
                cfg=cc_cfg,
                claude_quota_override=0.60,
                conv_id=conv_cc,
            )
        exp_cc_diff = explain_swarm_route(
            {
                "action": "add",
                "name": "cc-diff-audit",
                "model": "opus",
                "brief": untagged_diff_brief,
            },
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_cc,
        )
        self.assertEqual(exp_cc_diff.rule_id, "carbon.explicit_authorized")
        self.assertEqual(exp_cc_diff.effective_model, "opus")
        self.assertIsNone(exp_cc_diff.overwrite_model)

        exp_cc_rc_diff = explain_swarm_route(
            {
                "action": "add",
                "name": "cc-rc-diff-audit",
                "model": "opus",
                "brief": "Stage 4 clean-room root cause audit of git diff -- src/ tests/. Do NOT edit files.",
            },
            cfg=cc_cfg,
            claude_quota_override=0.60,
            conv_id=conv_cc,
        )
        self.assertEqual(exp_cc_rc_diff.rule_id, "opus.gated")
        self.assertEqual(exp_cc_rc_diff.effective_model, "opus")
        self.assertIsNone(exp_cc_rc_diff.overwrite_model)

    def test_post_build_clean_room_audits_without_literal_git_diff_stay_on_architect(self) -> None:
        cfg = RouterConfig.default("antigravity")
        conv = "conv-stage4-broad-clean-room-cap"
        arch_prose_brief = "@carbon-audit [architect]\nAdversarial audit of calibration invariants; do NOT call edit_file."
        builder_models = {cfg.models.builder_xhigh, cfg.models.builder_high}

        # Saturate consecutive_prose_rounds=2 with pre-build Architect prose audits.
        for idx in (1, 2):
            exp_pre = explain_swarm_route(
                {
                    "action": "add",
                    "name": f"prose-pre-{idx}",
                    "model": cfg.models.architect,
                    "brief": arch_prose_brief,
                },
                cfg=cfg,
                claude_quota_override=0.0,
                gemini_quota_override=0.90,
                conv_id=conv,
            )
            self.assertEqual(exp_pre.rule_id, "carbon.explicit_authorized")

        prose_state = json.loads(self.prose_rounds_path.read_text(encoding="utf-8"))
        self.assertEqual(prose_state[conv]["count"], 2)

        stage4_briefs = (
            "Stage 4 clean-room diff audit of src/eutectic/. Do NOT edit files.",
            "Clean-room Stage 4 re-verification of the fixes in src/eutectic/quota.py. Do NOT edit files.",
            "Stage 4 clean-room audit of the uncommitted changes in src/.",
            "Clean-room audit of the implementation in X after build",
        )
        regimes = (
            ("architect_exhausted", cfg.models.architect, 0.0, "", "carbon.explicit_authorized", None),
            ("architect_excl_healthy", cfg.models.architect, 0.60, "[carbon-neon] Lock stack.", "exclusivity.carbon", None),
            ("architect_excl_exhausted", cfg.models.architect, 0.0, "[carbon-neon] Lock stack.", "exclusivity.carbon", None),
            ("forensic_exhausted", cfg.models.forensic, 0.0, "", "claude.exhausted_failover", cfg.models.architect),
            ("forensic_excl_healthy", cfg.models.forensic, 0.60, "[carbon-neon] Lock stack.", "exclusivity.carbon", cfg.models.architect),
            ("forensic_excl_exhausted", cfg.models.forensic, 0.0, "[carbon-neon] Lock stack.", "exclusivity.carbon", cfg.models.architect),
        )
        for brief in stage4_briefs:
            for label, req_model, claude_q, last_in, expected_rule, expected_ow in regimes:
                with self.subTest(regime=label, brief=brief):
                    exp = explain_swarm_route(
                        {
                            "action": "add",
                            "name": "audit-eutectic-fixes-2",
                            "model": req_model,
                            "brief": brief,
                        },
                        last_input=last_in,
                        cfg=cfg,
                        claude_quota_override=claude_q,
                        gemini_quota_override=0.90,
                        conv_id=conv,
                    )
                    self.assertEqual(exp.rule_id, expected_rule)
                    self.assertEqual(exp.effective_model, cfg.models.architect)
                    self.assertEqual(exp.overwrite_model, expected_ow)
                    self.assertNotIn(exp.effective_model, builder_models)

        # Tagged [forensic] clean-room audit with omitted model under [carbon-neon] also routes to Architect.
        exp_tag_excl = explain_swarm_route(
            {
                "action": "add",
                "name": "audit-forensic-tag",
                "model": "",
                "brief": "@audit-forensic-tag [forensic]\nStage 4 clean-room diff audit of src/eutectic/. Do NOT edit files.",
            },
            last_input="[carbon-neon] Lock stack.",
            cfg=cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_tag_excl.rule_id, "exclusivity.carbon")
        self.assertEqual(exp_tag_excl.effective_model, cfg.models.architect)
        self.assertEqual(exp_tag_excl.overwrite_model, cfg.models.architect)

        # Non-audit coding task requesting Forensic (Opus) under [carbon-neon] still routes to Builder XHigh.
        exp_code_excl = explain_swarm_route(
            {
                "action": "add",
                "name": "feature-dev",
                "model": cfg.models.forensic,
                "brief": "Implement schema migration and concurrency dispatcher in src/db.py.",
            },
            last_input="[carbon-neon] Lock stack.",
            cfg=cfg,
            claude_quota_override=0.60,
            gemini_quota_override=0.90,
            conv_id=conv,
        )
        self.assertEqual(exp_code_excl.rule_id, "exclusivity.neon")
        self.assertEqual(exp_code_excl.effective_model, cfg.models.builder_xhigh)

    def test_thresholds_complete_merge_override_roundtrip_and_429_cooldown_aliasing(self) -> None:
        from eutectic.config import (
            _BOOL_THRESHOLD_FIELDS,
            _FLOAT_THRESHOLD_FIELDS,
            _INT_THRESHOLD_FIELDS,
            Thresholds,
            _merge_override,
        )

        dc_field_names = {f.name for f in dc_fields(Thresholds)}
        self.assertEqual(
            _INT_THRESHOLD_FIELDS | _FLOAT_THRESHOLD_FIELDS | _BOOL_THRESHOLD_FIELDS, dc_field_names
        )
        self.assertEqual(_INT_THRESHOLD_FIELDS & _FLOAT_THRESHOLD_FIELDS, frozenset())
        self.assertEqual(_BOOL_THRESHOLD_FIELDS & (_INT_THRESHOLD_FIELDS | _FLOAT_THRESHOLD_FIELDS), frozenset())

        base = RouterConfig.default("antigravity")
        self.assertEqual(base.thresholds.capacity_429_cooldown_seconds, 180.0)
        self.assertEqual(base.thresholds.transient_429_cooldown_seconds, 900.0)
        self.assertEqual(base.thresholds.max_worker_context_delta_tokens, 180_000)
        self.assertEqual(base.thresholds.hard_max_worker_context_delta_tokens, 300_000)
        self.assertEqual(base.thresholds.hard_max_worker_context_tokens, 400_000)

        # Every Thresholds field must survive _merge_override cleanly with zero dropped fields.
        raw_all: dict[str, bool | int | float] = {}
        for idx, f in enumerate(dc_fields(Thresholds), start=1):
            cur_val = getattr(base.thresholds, f.name)
            if f.name in _BOOL_THRESHOLD_FIELDS:
                raw_all[f.name] = not bool(cur_val)
            elif f.name in _INT_THRESHOLD_FIELDS:
                raw_all[f.name] = int(cur_val) + idx * 7 + 1
            else:
                raw_all[f.name] = round(float(cur_val) + idx * 0.25 + 0.125, 4)
        merged_all = _merge_override(base, {"thresholds": raw_all}, "test-all")
        for f_name, expected in raw_all.items():
            actual = getattr(merged_all.thresholds, f_name)
            if isinstance(expected, float):
                self.assertAlmostEqual(actual, expected, places=6, msg=f_name)
            else:
                self.assertEqual(actual, expected, msg=f_name)

        # Bidirectional aliasing between transient_429_cooldown_seconds and capacity_429_cooldown_seconds.
        only_transient = _merge_override(
            base,
            {"thresholds": {"transient_429_cooldown_seconds": 1200.0}},
            "test-transient-only",
        )
        self.assertEqual(only_transient.thresholds.transient_429_cooldown_seconds, 1200.0)
        self.assertEqual(only_transient.thresholds.capacity_429_cooldown_seconds, 1200.0)

        only_capacity = _merge_override(
            base,
            {"thresholds": {"capacity_429_cooldown_seconds": 450.0}},
            "test-capacity-only",
        )
        self.assertEqual(only_capacity.thresholds.capacity_429_cooldown_seconds, 450.0)
        self.assertEqual(only_capacity.thresholds.transient_429_cooldown_seconds, 450.0)

        both_explicit = _merge_override(
            base,
            {
                "thresholds": {
                    "capacity_429_cooldown_seconds": 240.0,
                    "transient_429_cooldown_seconds": 720.0,
                }
            },
            "test-both",
        )
        self.assertEqual(both_explicit.thresholds.capacity_429_cooldown_seconds, 240.0)
        self.assertEqual(both_explicit.thresholds.transient_429_cooldown_seconds, 720.0)

    def test_automatic_opus_sonnet_architect_429_cascade_without_manual_flags(self) -> None:
        cfg = RouterConfig.default("antigravity")
        t0 = 1797200000.0
        conv = "conv-auto-429-cascade"

        def _write_pool_cache(pools: dict[str, float]) -> None:
            snap: dict[str, object] = {
                "ts": t0 + 10.0,
                "step_ts": t0,
                "exhausted": False,
                "claude_rem": 1.0,
                "claude_reset_ts": None,
                "gpt_rem": 1.0,
                "gpt_reset_ts": None,
                "gemini_rem": 0.95,
                "source": "transcript",
            }
            if pools:
                snap["pool_429_ts"] = pools
            self.cache_path.write_text(json.dumps(snap), encoding="utf-8")

        cases = (
            (
                "cross_audit_omitted",
                "audit-cross",
                "",
                "@audit-cross [cross-audit]\nClean-room Stage 4 audit of git diff -- src/ tests/. Do NOT edit files.",
            ),
            (
                "triad_audit_omitted",
                "audit-triad",
                "",
                "@audit-triad [triad-audit]\nClean-room Stage 4 triad audit of git diff -- src/. Do NOT edit files.",
            ),
            (
                "forensic_omitted",
                "audit-forensic",
                "",
                "@audit-forensic [forensic]\nRoot cause audit of race condition in quota.py. Do NOT edit files.",
            ),
            (
                "forensic_explicit_opus",
                "audit-forensic-explicit",
                cfg.models.forensic,
                "@audit-forensic-explicit [forensic]\nRoot cause audit of race condition in quota.py. Do NOT edit files.",
            ),
        )

        # 1. Healthy cache: all four route to claude-opus-5-5-high.
        _write_pool_cache({})
        for label, w_name, req_model, brief in cases:
            with self.subTest(phase="healthy", case=label):
                exp = explain_swarm_route(
                    {"action": "add", "name": w_name, "model": req_model, "brief": brief},
                    cfg=cfg,
                    claude_quota_override=1.0,
                    gemini_quota_override=0.95,
                    now=t0 + 20.0,
                )
                self.assertEqual(exp.effective_model, cfg.models.forensic)

        # 2. Only claude-opus in transient 429 cooldown (NO manual flags): cascades to claude-sonnet-5-5-high.
        _write_pool_cache({"claude-opus": t0})
        for label, w_name, req_model, brief in cases:
            with self.subTest(phase="opus_429", case=label):
                exp = explain_swarm_route(
                    {"action": "add", "name": w_name, "model": req_model, "brief": brief},
                    cfg=cfg,
                    claude_quota_override=1.0,
                    gemini_quota_override=0.95,
                    now=t0 + 20.0,
                )
                self.assertEqual(exp.rule_id, "cross_audit.sonnet_fallback")
                self.assertEqual(exp.effective_model, cfg.models.grunt_high)
                self.assertEqual(exp.overwrite_model, cfg.models.grunt_high)

        # 3. Both claude-opus and claude-sonnet in 429 cooldown (NO manual flags): cascades to gemini-4-carbon-high.
        _write_pool_cache({"claude-opus": t0, "claude-sonnet": t0})
        for label, w_name, req_model, brief in cases:
            with self.subTest(phase="opus_and_sonnet_429", case=label):
                exp = explain_swarm_route(
                    {"action": "add", "name": w_name, "model": req_model, "brief": brief},
                    cfg=cfg,
                    claude_quota_override=1.0,
                    gemini_quota_override=0.95,
                    now=t0 + 20.0,
                )
                self.assertEqual(exp.rule_id, "cross_audit.dyad_fallback")
                self.assertEqual(exp.effective_model, cfg.models.architect)
                self.assertEqual(exp.overwrite_model, cfg.models.architect)

        # 4. Stored Auditor action="model" switch to Opus follows the exact same automatic cascade.
        _write_pool_cache({})
        explain_swarm_route(
            {
                "action": "add",
                "name": "stored-auditor",
                "model": cfg.models.architect,
                "brief": "@stored-auditor [architect]\nClean-room Stage 4 audit of git diff -- src/. Do NOT edit files.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            conv_id=conv,
            now=t0 + 5.0,
        )
        _write_pool_cache({"claude-opus": t0})
        exp_sw_sonnet = explain_swarm_route(
            {"action": "model", "name": "stored-auditor", "model": cfg.models.forensic},
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            conv_id=conv,
            now=t0 + 25.0,
        )
        self.assertEqual(exp_sw_sonnet.rule_id, "cross_audit.sonnet_fallback")
        self.assertEqual(exp_sw_sonnet.effective_model, cfg.models.grunt_high)

        _write_pool_cache({"claude-opus": t0, "claude-sonnet": t0})
        exp_sw_arch = explain_swarm_route(
            {"action": "model", "name": "stored-auditor", "model": cfg.models.forensic},
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            conv_id=conv,
            now=t0 + 30.0,
        )
        self.assertEqual(exp_sw_arch.rule_id, "cross_audit.dyad_fallback")
        self.assertEqual(exp_sw_arch.effective_model, cfg.models.architect)

        # 5. After 900s cooldown expiry, [cross-audit] automatically returns to claude-opus-5-5-high.
        exp_recovered = explain_swarm_route(
            {
                "action": "add",
                "name": "audit-recovered",
                "model": "",
                "brief": "@audit-recovered [cross-audit]\nClean-room Stage 4 audit of git diff -- src/. Do NOT edit files.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            now=t0 + 901.0,
        )
        self.assertEqual(exp_recovered.rule_id, "cross_audit.forensic")
        self.assertEqual(exp_recovered.effective_model, cfg.models.forensic)

    def test_per_pool_429_failover_on_grunt_and_isolation_across_pools(self) -> None:
        cfg = RouterConfig.default("antigravity")
        t0 = 1797300000.0

        def _write_pool_cache(pools: dict[str, float]) -> None:
            self.cache_path.write_text(
                json.dumps(
                    {
                        "ts": t0 + 5.0,
                        "step_ts": t0,
                        "exhausted": False,
                        "claude_rem": 1.0,
                        "claude_reset_ts": None,
                        "gpt_rem": 1.0,
                        "gpt_reset_ts": None,
                        "gemini_rem": 0.95,
                        "pool_429_ts": pools,
                        "source": "transcript",
                    }
                ),
                encoding="utf-8",
            )

        # 1. Only claude-opus in 429 cooldown: [grunt], [grunt-low], and untagged grunt stay on Sonnet.
        _write_pool_cache({"claude-opus": t0})
        exp_g_iso = explain_swarm_route(
            {
                "action": "add",
                "name": "run-tests",
                "model": "",
                "brief": "@run-tests [grunt]\nRun unittest suite and report summary.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            now=t0 + 15.0,
        )
        self.assertEqual(exp_g_iso.rule_id, "grunt.explicit_tag")
        self.assertEqual(exp_g_iso.effective_model, cfg.models.grunt_high)

        exp_glow_iso = explain_swarm_route(
            {
                "action": "add",
                "name": "commit-sync",
                "model": "",
                "brief": "@commit-sync [grunt-low]\nUpdate changelog formatting.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            now=t0 + 15.0,
        )
        self.assertEqual(exp_glow_iso.rule_id, "grunt.explicit_tag")
        self.assertEqual(exp_glow_iso.effective_model, cfg.models.grunt_low)

        exp_heur_iso = explain_swarm_route(
            {
                "action": "add",
                "name": "sync-status",
                "model": "",
                "brief": "Summarize completed validation run in project notes.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            now=t0 + 15.0,
        )
        self.assertEqual(exp_heur_iso.rule_id, "grunt.heuristic")
        self.assertEqual(exp_heur_iso.effective_model, cfg.models.grunt_high)

        # 2. claude-sonnet in 429 cooldown: [grunt], [grunt-low], untagged grunt, and explicit Sonnet fail over.
        _write_pool_cache({"claude-sonnet": t0})
        exp_g_fo = explain_swarm_route(
            {
                "action": "add",
                "name": "run-tests",
                "model": cfg.models.grunt_high,
                "brief": "@run-tests [grunt]\nRun unittest suite and report summary.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            now=t0 + 15.0,
        )
        self.assertEqual(exp_g_fo.rule_id, "grunt.explicit_tag")
        self.assertEqual(exp_g_fo.effective_model, cfg.models.failover_grunt_high)
        self.assertEqual(exp_g_fo.overwrite_model, cfg.models.failover_grunt_high)
        self.assertIn("429 cooldown", exp_g_fo.reason)

        exp_glow_fo = explain_swarm_route(
            {
                "action": "add",
                "name": "commit-sync",
                "model": "",
                "brief": "@commit-sync [grunt-low]\nUpdate changelog formatting.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            now=t0 + 15.0,
        )
        self.assertEqual(exp_glow_fo.rule_id, "grunt.explicit_tag")
        self.assertEqual(exp_glow_fo.effective_model, cfg.models.failover_grunt_low)
        self.assertEqual(exp_glow_fo.overwrite_model, cfg.models.failover_grunt_low)

        exp_heur_fo = explain_swarm_route(
            {
                "action": "add",
                "name": "sync-status",
                "model": "",
                "brief": "Summarize completed validation run in project notes.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            now=t0 + 15.0,
        )
        self.assertEqual(exp_heur_fo.rule_id, "grunt.heuristic")
        self.assertEqual(exp_heur_fo.effective_model, cfg.models.failover_grunt_high)
        self.assertEqual(exp_heur_fo.overwrite_model, cfg.models.failover_grunt_high)

        exp_explicit_sonnet_fo = explain_swarm_route(
            {
                "action": "add",
                "name": "sonnet-override",
                "model": cfg.models.grunt_high,
                "brief": "@sonnet-override [sonnet]\nImplement helper module in src/util.py.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            now=t0 + 15.0,
        )
        self.assertEqual(exp_explicit_sonnet_fo.rule_id, "claude.exhausted_failover")
        self.assertEqual(exp_explicit_sonnet_fo.effective_model, cfg.models.builder_xhigh)

        # 3. gpt in 429 cooldown fails over explicit GPT while leaving [grunt] on Sonnet.
        _write_pool_cache({"gpt": t0})
        exp_gpt_fo = explain_swarm_route(
            {
                "action": "add",
                "name": "gpt-impl",
                "model": "gpt-5.4-high",
                "brief": "Implement concurrency dispatcher in src/worker.py.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            now=t0 + 15.0,
        )
        self.assertEqual(exp_gpt_fo.rule_id, "claude.exhausted_failover")
        self.assertEqual(exp_gpt_fo.effective_model, cfg.models.builder_xhigh)

        exp_g_with_gpt_429 = explain_swarm_route(
            {
                "action": "add",
                "name": "run-tests-2",
                "model": "",
                "brief": "@run-tests-2 [grunt]\nRun unittest suite and report summary.",
            },
            cfg=cfg,
            claude_quota_override=1.0,
            gemini_quota_override=0.95,
            now=t0 + 15.0,
        )
        self.assertEqual(exp_g_with_gpt_429.effective_model, cfg.models.grunt_high)


if __name__ == "__main__":
    unittest.main()
