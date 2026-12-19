"""Unit tests for Gemini Helium tiers, Hydrogen supersession, and AI-credits quota overage."""
from __future__ import annotations

import json
import os
import unittest
from dataclasses import fields as dc_fields
from dataclasses import replace as dc_replace
from unittest import mock

from tests.helpers import RouterTestBase, iso_utc, make_swarm_models_line

# isort: split
from eutectic import (
    MODEL_EFFICIENCY_PROFILES,
    RouterConfig,
    claude_pool_exhausted,
    effective_task_cost_usd,
    explain_swarm_route,
    extract_audit_family_override,
    extract_worker_tags,
    is_parent_executor,
    load_config,
    model_family,
    poll_transcripts_for_quota,
)
from eutectic.config import Thresholds, get_model_efficiency_profile
from eutectic.quota import ai_credits_overage_respected, detect_ai_credits_active

_HELIUM_TIERS = ("low", "medium", "high", "xhigh")
_CREDITS_NOTE = "AI credits are on: the pool keeps running on credits, do not switch models for quota."
_IMPLEMENT_BRIEF = "@core-b [builder-xhigh]\nImplement parser in src/parser.py."
_CLEAN_AUDIT_BRIEF = (
    "@audit-diff [cross-audit]\n"
    "Clean-room Stage 4 audit of git diff against spec.md.\n"
    "Scope: src/parser.py, tests/test_parser.py. Verification passed."
)


def _legacy_hydrogen_cfg() -> RouterConfig:
    """Return an Antigravity pool that pins the legacy Neon/Hydrogen IDs (no Helium slot)."""
    base = RouterConfig.default()
    return dc_replace(
        base,
        models=dc_replace(
            base.models,
            neon_high="gemini-4-neon-high",
            hydrogen_high="gemini-4-hydrogen-high",
            hydrogen_low="gemini-4-hydrogen-low",
            failover_builder_high="gemini-4-neon-high",
        ),
    )


class TestHeliumEfficiencyProfiles(unittest.TestCase):
    def test_every_helium_tier_has_a_profile_with_nonzero_effective_cost(self) -> None:
        for tier in _HELIUM_TIERS:
            model_id = f"gemini-helium-{tier}"
            with self.subTest(model=model_id):
                self.assertIn(model_id, MODEL_EFFICIENCY_PROFILES)
                profile = MODEL_EFFICIENCY_PROFILES[model_id]
                self.assertEqual(profile.model_id, model_id)
                self.assertGreater(profile.input_usd_per_mtok, 0.0)
                self.assertGreater(profile.output_usd_per_mtok, 0.0)
                self.assertGreater(effective_task_cost_usd(model_id), 0.0)
                self.assertEqual(model_family(model_id), "gemini")

    def test_helium_cost_is_monotonic_in_reasoning_tier(self) -> None:
        costs = [effective_task_cost_usd(f"gemini-helium-{tier}") for tier in _HELIUM_TIERS]
        self.assertEqual(costs, sorted(costs))
        self.assertEqual(len(set(costs)), len(costs))

    def test_display_aliases_resolve_to_canonical_helium_profiles(self) -> None:
        for tier in _HELIUM_TIERS:
            canonical = f"gemini-helium-{tier}"
            for alias in (f"Gemini Helium ({tier})", f"gemini helium ({tier.upper()})"):
                with self.subTest(alias=alias):
                    prof = get_model_efficiency_profile(alias)
                    self.assertIsNotNone(prof)
                    assert prof is not None
                    self.assertEqual(prof.model_id, canonical)
                    self.assertEqual(effective_task_cost_usd(alias), effective_task_cost_usd(canonical))

    def test_default_antigravity_pool_uses_helium_for_light_and_failover_slots(self) -> None:
        models = RouterConfig.default("antigravity").models
        self.assertEqual(models.builder_high, "gemini-helium-high")
        self.assertEqual(models.failover_grunt_high, "gemini-helium-high")
        self.assertEqual(models.failover_grunt_low, "gemini-helium-low")
        self.assertEqual(models.builder_xhigh, "gemini-4-neon-xhigh")
        cost = RouterConfig.default("cost-optimal").models
        self.assertEqual(cost.failover_builder_xhigh, "gemini-helium-xhigh")
        self.assertEqual(cost.builder_xhigh, "claude-sonnet-5-5-high")


class TestHydrogenSuperseded(RouterTestBase):
    def _add(self, model: str, cfg: RouterConfig | None = None) -> object:
        return explain_swarm_route(
            {"action": "add", "name": "core-b", "model": model, "brief": _IMPLEMENT_BRIEF},
            cfg=cfg,
            gemini_quota_override=0.90,
        )

    def test_legacy_hydrogen_ids_rewrite_to_matching_helium_tier_when_pool_uses_helium(self) -> None:
        cases = (
            ("gemini-4-hydrogen-high", "gemini-helium-high"),
            ("gemini-4-hydrogen-low", "gemini-helium-low"),
            ("Gemini 4 Hydrogen (Low)", "gemini-helium-low"),
            ("gemini-4-hydrogen-xhigh", "gemini-helium-xhigh"),
            ("Gemini 4 Hydrogen (XHigh)", "gemini-helium-xhigh"),
        )
        for legacy, successor in cases:
            with self.subTest(requested=legacy):
                exp = explain_swarm_route(
                    {"action": "add", "name": "core-b", "model": legacy, "brief": _IMPLEMENT_BRIEF},
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp.decision, "allow")
                self.assertEqual(exp.rule_id, "hydrogen.superseded")
                self.assertEqual(exp.overwrite_model, successor)
                self.assertEqual(exp.effective_model, successor)

    def test_hydrogen_rewrite_also_applies_to_model_switch_actions(self) -> None:
        exp = explain_swarm_route(
            {"action": "model", "name": "zz", "model": "gemini-4-hydrogen-xhigh"},
            gemini_quota_override=0.90,
        )
        self.assertEqual(exp.rule_id, "hydrogen.superseded")
        self.assertEqual(exp.effective_model, "gemini-helium-xhigh")

    def test_helium_xhigh_is_native_and_never_rewritten_by_hydrogen_supersession(self) -> None:
        for action in ("add", "model"):
            with self.subTest(action=action):
                args = {"action": action, "name": "core-b", "model": "gemini-helium-xhigh"}
                if action == "add":
                    args["brief"] = _IMPLEMENT_BRIEF
                exp = explain_swarm_route(args, gemini_quota_override=0.90)
                self.assertNotEqual(exp.rule_id, "hydrogen.superseded")
                self.assertNotIn("hydrogen", exp.effective_model.lower())

        # Under an exhausted Claude pool the explicit Helium XHigh failover tier is preserved verbatim.
        cost_cfg = RouterConfig.default("cost-optimal")
        exp_cost = explain_swarm_route(
            {"action": "add", "name": "core-b", "model": "gemini-helium-xhigh", "brief": _IMPLEMENT_BRIEF},
            cfg=cost_cfg,
            claude_quota_override=0.0,
            gemini_quota_override=0.90,
        )
        self.assertEqual(exp_cost.rule_id, "builder.claude_failover_xhigh")
        self.assertIsNone(exp_cost.overwrite_model)
        self.assertEqual(exp_cost.effective_model, "gemini-helium-xhigh")

    def test_custom_pool_with_legacy_hydrogen_ids_keeps_backward_compatible_behavior(self) -> None:
        legacy = _legacy_hydrogen_cfg()
        for h_model in ("gemini-4-hydrogen-xhigh", "Gemini 4 Hydrogen (XHigh)"):
            with self.subTest(requested=h_model):
                exp = explain_swarm_route(
                    {"action": "add", "name": "core-b", "model": h_model, "brief": _IMPLEMENT_BRIEF},
                    cfg=legacy,
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp.rule_id, "hydrogen.xhigh_pareto_rewrite")
                self.assertEqual(exp.effective_model, legacy.models.builder_xhigh)
        self.assertEqual(legacy.models.failover_grunt_high, "gemini-4-hydrogen-high")
        self.assertEqual(legacy.models.failover_grunt_low, "gemini-4-hydrogen-low")

        exp_high = explain_swarm_route(
            {"action": "model", "name": "zz", "model": "gemini-4-hydrogen-high"},
            cfg=legacy,
            claude_quota_override=0.0,
            gemini_quota_override=0.90,
        )
        self.assertNotEqual(exp_high.rule_id, "hydrogen.superseded")
        self.assertNotIn("helium", exp_high.effective_model.lower())

    def test_exhausted_claude_allows_explicit_helium_failover_tier_for_model_switches(self) -> None:
        cost_cfg = RouterConfig.default("cost-optimal")
        for target in ("gemini-helium-high", "gemini-helium-low", "Gemini Helium (Low)"):
            with self.subTest(target=target):
                exp = explain_swarm_route(
                    {"action": "model", "name": "zz", "model": target},
                    cfg=cost_cfg,
                    claude_quota_override=0.0,
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp.decision, "allow")
                self.assertTrue(exp.claude_exhausted)
                self.assertEqual(exp.effective_model.lower(), target.lower())
                self.assertEqual(model_family(exp.effective_model), "gemini")


class TestHeliumCacheHysteresis(RouterTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.warm_tr = self.tmp_dir / "warm_worker.jsonl"
        self.warm_tr.write_text("x" * 70_000, encoding="utf-8")
        self.cold_tr = self.tmp_dir / "cold_worker.jsonl"
        self.cold_tr.write_text("x" * 8_000, encoding="utf-8")

    def _switch(self, conv: str, target: str, tr: object, cfg: RouterConfig, **kw: float) -> object:
        return explain_swarm_route(
            {"action": "model", "name": "core-b", "model": target},
            transcript_path=str(tr),
            conv_id=conv,
            cfg=cfg,
            gemini_quota_override=0.80,
            **kw,
        )

    def test_warm_neon_high_to_helium_high_is_vetoed_and_cold_or_stepdown_flag_allows(self) -> None:
        legacy = _legacy_hydrogen_cfg()
        seed = explain_swarm_route(
            {
                "action": "add",
                "name": "core-b",
                "model": "",
                "brief": "@core-b [neon-high]\nTweak docstring in src/parser.py.",
            },
            conv_id="conv-neon-high",
            cfg=legacy,
            gemini_quota_override=0.80,
        )
        self.assertEqual(seed.effective_model, "gemini-4-neon-high")

        veto = self._switch("conv-neon-high", "gemini-helium-high", self.warm_tr, legacy)
        self.assertEqual(veto.decision, "deny")  # type: ignore[attr-defined]
        self.assertEqual(veto.rule_id, "swarm.cache_hysteresis_veto")  # type: ignore[attr-defined]
        self.assertIn("[allow-stepdown]", veto.reason)  # type: ignore[attr-defined]

        override = explain_swarm_route(
            {"action": "model", "name": "core-b", "model": "gemini-helium-high"},
            last_input="[allow-stepdown] explicit stepdown",
            transcript_path=str(self.warm_tr),
            conv_id="conv-neon-high",
            cfg=legacy,
            gemini_quota_override=0.80,
        )
        self.assertEqual(override.decision, "allow")
        self.assertEqual(override.rule_id, "swarm.model_stepdown")

    def test_cold_neon_high_to_helium_high_stepdown_is_allowed(self) -> None:
        legacy = _legacy_hydrogen_cfg()
        explain_swarm_route(
            {"action": "add", "name": "core-b", "model": "", "brief": "@core-b [neon-high]\nTweak docstring."},
            conv_id="conv-cold",
            cfg=legacy,
            gemini_quota_override=0.80,
        )
        exp = self._switch("conv-cold", "gemini-helium-high", self.cold_tr, legacy)
        self.assertEqual(exp.decision, "allow")  # type: ignore[attr-defined]
        self.assertEqual(exp.rule_id, "swarm.model_stepdown")  # type: ignore[attr-defined]

    def test_warm_helium_xhigh_to_helium_low_is_vetoed_and_cold_is_allowed(self) -> None:
        cost_cfg = RouterConfig.default("cost-optimal")
        seed = explain_swarm_route(
            {"action": "add", "name": "core-b", "model": "", "brief": _IMPLEMENT_BRIEF},
            conv_id="conv-helium",
            cfg=cost_cfg,
            claude_quota_override=0.0,
            gemini_quota_override=0.80,
        )
        self.assertEqual(seed.effective_model, "gemini-helium-xhigh")

        veto = self._switch("conv-helium", "gemini-helium-low", self.warm_tr, cost_cfg, claude_quota_override=0.0)
        self.assertEqual(veto.decision, "deny")  # type: ignore[attr-defined]
        self.assertEqual(veto.rule_id, "swarm.cache_hysteresis_veto")  # type: ignore[attr-defined]

        cold = self._switch("conv-helium", "gemini-helium-low", self.cold_tr, cost_cfg, claude_quota_override=0.0)
        self.assertEqual(cold.decision, "allow")  # type: ignore[attr-defined]
        self.assertEqual(cold.rule_id, "swarm.model_stepdown")  # type: ignore[attr-defined]


class TestAiCreditsQuotaOverage(RouterTestBase):
    def setUp(self) -> None:
        super().setUp()
        # Remove the hermetic env quota override so cache and transcript state is authoritative.
        patcher = mock.patch.dict(os.environ, {"EUTECTIC_CLAUDE_QUOTA": "", "EUTECTIC_GEMINI_QUOTA": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = 1_800_000_000.0

    def _write_cache(self, **extra: object) -> None:
        snap: dict[str, object] = {
            "ts": self.now,
            "step_ts": self.now - 5.0,
            "exhausted": True,
            "claude_rem": 0.0,
            "claude_reset_ts": self.now + 3600.0,
            "gemini_rem": 0.0,
            "source": "transcript",
        }
        snap.update(extra)
        self.cache_path.write_text(json.dumps(snap), encoding="utf-8")

    def test_quota_note_markers_are_detected_case_and_whitespace_insensitively(self) -> None:
        self.assertTrue(detect_ai_credits_active(_CREDITS_NOTE))
        self.assertTrue(detect_ai_credits_active("AI  Credits\nare ON for this account"))
        self.assertTrue(detect_ai_credits_active("Usage keeps running on credits."))
        self.assertFalse(detect_ai_credits_active("Quota resets in 2h."))
        self.assertFalse(detect_ai_credits_active(""))
        self.assertFalse(detect_ai_credits_active(None))
        self.assertFalse(detect_ai_credits_active(42))

    def test_swarm_models_quota_note_populates_ai_credits_active_snapshot_flag(self) -> None:
        for note, expected in ((_CREDITS_NOTE, True), ("Quota resets in 2h.", False), (None, False)):
            with self.subTest(note=note):
                tr = self.tmp_dir / f"tr_{expected}_{note is None}.jsonl"
                tr.write_text(
                    make_swarm_models_line(self.now, "0%", "0%", quota_note=note) + "\n",
                    encoding="utf-8",
                )
                snap = poll_transcripts_for_quota(
                    str(tr), now=self.now + 5.0, cache_file=self.tmp_dir / f"c_{expected}_{note is None}.json"
                )
                self.assertIsNotNone(snap)
                assert snap is not None
                self.assertIs(snap["ai_credits_active"], expected)
                self.assertAlmostEqual(snap["gemini_rem"], 0.0, places=4)

    def test_active_credits_suppress_percentage_exhaustion_failover(self) -> None:
        cfg = RouterConfig.default()
        self.assertTrue(cfg.thresholds.respect_ai_credits_overage)
        self._write_cache(ai_credits_active=True)
        self.assertFalse(
            claude_pool_exhausted(now=self.now + 1.0, cfg=cfg, cache_file=self.cache_path)
        )
        self.assertFalse(
            claude_pool_exhausted(now=self.now + 1.0, cfg=cfg, claude_quota_override=0.0, ai_credits_active=True)
        )

        # Explicit swarm routing keeps the Claude pool instead of failing over at 0% quota.
        exp = explain_swarm_route(
            {"action": "add", "name": "commit-grunt", "model": "claude-sonnet-5-5-low", "brief": "@commit-grunt [grunt-low]\nRun lint."},
            cfg=cfg,
            claude_quota_override=0.0,
            gemini_quota_override=0.0,
            ai_credits_active=True,
        )
        self.assertFalse(exp.claude_exhausted)
        self.assertEqual(model_family(exp.effective_model), "claude")

    def test_respect_flag_disabled_reverts_to_percentage_quota_failover(self) -> None:
        base = RouterConfig.default()
        cfg = dc_replace(base, thresholds=dc_replace(base.thresholds, respect_ai_credits_overage=False))
        self._write_cache(ai_credits_active=True)
        self.assertTrue(claude_pool_exhausted(now=self.now + 1.0, cfg=cfg, cache_file=self.cache_path))
        self.assertTrue(
            claude_pool_exhausted(now=self.now + 1.0, cfg=cfg, claude_quota_override=0.0, ai_credits_active=True)
        )
        self.assertFalse(ai_credits_overage_respected(cfg, ai_credits_active=True))
        exp = explain_swarm_route(
            {"action": "add", "name": "commit-grunt", "model": "claude-sonnet-5-5-low", "brief": "@commit-grunt [grunt-low]\nRun lint."},
            cfg=cfg,
            claude_quota_override=0.0,
            gemini_quota_override=0.90,
            ai_credits_active=True,
        )
        self.assertTrue(exp.claude_exhausted)
        self.assertEqual(model_family(exp.effective_model), "gemini")

    def test_without_credits_flag_percentage_exhaustion_still_fails_over(self) -> None:
        cfg = RouterConfig.default()
        self._write_cache()
        self.assertTrue(claude_pool_exhausted(now=self.now + 1.0, cfg=cfg, cache_file=self.cache_path))
        self.assertTrue(
            claude_pool_exhausted(now=self.now + 1.0, cfg=cfg, claude_quota_override=0.0, ai_credits_active=False)
        )

    def test_http_429_cooldown_still_fails_over_under_active_credits(self) -> None:
        cfg = RouterConfig.default()
        cooldown = cfg.thresholds.capacity_429_cooldown_seconds
        self.assertGreater(cooldown, 0.0)
        self._write_cache(ai_credits_active=True, error_ts=self.now - 10.0)
        self.assertTrue(claude_pool_exhausted(now=self.now + 1.0, cfg=cfg, cache_file=self.cache_path))

        # Once the 429 capacity cooldown elapses, active credits suppress failover again.
        self.assertFalse(
            claude_pool_exhausted(now=self.now + cooldown + 60.0, cfg=cfg, cache_file=self.cache_path)
        )

    def test_credits_flag_from_transcript_note_flows_into_routing_end_to_end(self) -> None:
        tr = self.transcript_full_path
        tr.write_text(
            make_swarm_models_line(self.now, "0%", "0%", quota_note=_CREDITS_NOTE) + "\n",
            encoding="utf-8",
        )
        self.assertTrue(
            ai_credits_overage_respected(
                RouterConfig.default(), transcript_path=str(self.transcript_path), now=self.now + 5.0
            )
        )
        self.assertFalse(
            claude_pool_exhausted(
                transcript_path=str(self.transcript_path), now=self.now + 5.0, cfg=RouterConfig.default()
            )
        )
        base = RouterConfig.default()
        off = dc_replace(base, thresholds=dc_replace(base.thresholds, respect_ai_credits_overage=False))
        self.assertFalse(ai_credits_overage_respected(off, transcript_path=str(self.transcript_path), now=self.now + 5.0))
        self.assertIn(iso_utc(self.now)[:4], self.transcript_full_path.read_text(encoding="utf-8"))

    def test_threshold_flag_defaults_on_and_parses_from_workspace_json_only_as_bool(self) -> None:
        self.assertIn("respect_ai_credits_overage", {f.name for f in dc_fields(Thresholds)})
        self.assertTrue(RouterConfig.default().thresholds.respect_ai_credits_overage)
        cfg_path = self.tmp_dir / "eutectic.json"
        for raw, expected in ((False, False), (True, True), ("no", True), (0, True)):
            with self.subTest(raw=raw):
                cfg_path.write_text(
                    json.dumps({"thresholds": {"respect_ai_credits_overage": raw}}), encoding="utf-8"
                )
                with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(cfg_path)}):
                    self.assertIs(load_config().thresholds.respect_ai_credits_overage, expected)


class TestHeliumTagsOverridesAndParents(RouterTestBase):
    def test_plain_english_helium_directives_set_helium_family_override(self) -> None:
        for text in (
            "use helium",
            "Please use Helium for the audit",
            "use gemini-helium-xhigh",
            "use gemini helium",
            "use gemini-helium-low for the review",
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_audit_family_override(text), "helium")
        for text in ("do not use helium", "never use gemini-helium-xhigh", "we use heliumx daily", ""):
            with self.subTest(negated=text):
                self.assertIsNone(extract_audit_family_override(text))
        self.assertEqual(extract_audit_family_override("use hydrogen"), "hydrogen")
        self.assertEqual(extract_audit_family_override("use neon"), "neon")

    def test_helium_override_authorizes_same_family_clean_room_cross_audit(self) -> None:
        for last_input in ("use helium", "use gemini-helium-xhigh"):
            with self.subTest(last_input=last_input):
                exp = explain_swarm_route(
                    {
                        "action": "add",
                        "name": "audit-diff",
                        "model": "claude-opus-5-5-high",
                        "brief": _CLEAN_AUDIT_BRIEF,
                    },
                    last_input=last_input,
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp.decision, "allow")
                self.assertEqual(exp.rule_id, "cross_audit.human_family_override")
                self.assertEqual(exp.effective_model, "gemini-helium-high")

        exp_explicit = explain_swarm_route(
            {
                "action": "add",
                "name": "audit-diff",
                "model": "gemini-helium-xhigh",
                "brief": _CLEAN_AUDIT_BRIEF,
            },
            last_input="use gemini-helium-xhigh",
            gemini_quota_override=0.90,
        )
        self.assertEqual(exp_explicit.rule_id, "cross_audit.human_family_override")
        self.assertEqual(exp_explicit.effective_model, "gemini-helium-xhigh")

        without_directive = explain_swarm_route(
            {
                "action": "add",
                "name": "audit-diff",
                "model": "claude-opus-5-5-high",
                "brief": _CLEAN_AUDIT_BRIEF,
            },
            gemini_quota_override=0.90,
        )
        self.assertNotEqual(without_directive.rule_id, "cross_audit.human_family_override")

    def test_helium_bracket_tags_are_recognized_and_route_to_slot_models(self) -> None:
        tags = extract_worker_tags("w", "@w [helium-xhigh] [helium-high] [helium-low] [helium]")
        self.assertEqual(tags, {"[helium-xhigh]", "[helium-high]", "[helium-low]", "[helium]"})

        for tag in ("[helium]", "[helium-high]", "[helium-low]"):
            with self.subTest(tag=tag):
                exp = explain_swarm_route(
                    {"action": "add", "name": "w", "model": "", "brief": f"@w {tag}\nTweak docstring in src/x.py."},
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp.rule_id, "neon.tag_high")
                self.assertEqual(exp.effective_model, "gemini-helium-high")
        exp_x = explain_swarm_route(
            {"action": "add", "name": "w", "model": "", "brief": "@w [helium-xhigh]\nImplement kernel in src/x.py."},
            gemini_quota_override=0.90,
        )
        self.assertEqual(exp_x.rule_id, "neon.tag_xhigh")
        self.assertEqual(exp_x.effective_model, RouterConfig.default().models.builder_xhigh)

    def test_helium_parent_sessions_are_lightweight_executors(self) -> None:
        cfg = RouterConfig.default()
        for model in ("gemini-helium-low", "gemini-helium-high", "Gemini Helium (High)", "gemini-helium-xhigh"):
            with self.subTest(model=model):
                self.assertTrue(is_parent_executor(model, cfg))
        for model in ("gemini-4-carbon-high", "gemini-4-neon-xhigh", "claude-opus-5-5-high", ""):
            with self.subTest(protected=model):
                self.assertFalse(is_parent_executor(model, cfg))

    def test_exhausted_claude_allows_helium_failover_tier_requests_for_worker_adds(self) -> None:
        cfg = RouterConfig.default("antigravity")
        for model in ("gemini-helium-high", "gemini-helium-low"):
            with self.subTest(model=model):
                exp = explain_swarm_route(
                    {"action": "add", "name": "q-scout", "model": model, "brief": "@q-scout [q-scout]\nExtract facts from the log."},
                    cfg=cfg,
                    claude_quota_override=0.0,
                    gemini_quota_override=0.90,
                )
                self.assertEqual(exp.decision, "allow")
                self.assertTrue(exp.claude_exhausted)
                self.assertEqual(model_family(exp.effective_model), "gemini")
                self.assertNotEqual(model_family(exp.effective_model), "claude")


class TestHeliumWorkspaceAliasBackwardCompatibility(RouterTestBase):
    def _load(self, models: dict[str, str]) -> RouterConfig:
        cfg_path = self.tmp_dir / "eutectic.json"
        cfg_path.write_text(json.dumps({"models": models}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"EUTECTIC_CONFIG_PATH": str(cfg_path)}):
            return load_config()

    def test_legacy_hydrogen_role_aliases_still_override_failover_slots(self) -> None:
        cfg = self._load({"hydrogen_high": "gemini-4-hydrogen-high", "hydrogen_low": "gemini-4-hydrogen-low"})
        self.assertEqual(cfg.models.hydrogen_high, "gemini-4-hydrogen-high")
        self.assertEqual(cfg.models.hydrogen_low, "gemini-4-hydrogen-low")
        self.assertEqual(cfg.models.failover_grunt_high, "gemini-4-hydrogen-high")
        self.assertEqual(cfg.models.failover_grunt_low, "gemini-4-hydrogen-low")

    def test_new_helium_role_aliases_override_the_same_failover_slots(self) -> None:
        cfg = self._load({"helium_high": "gemini-helium-medium", "helium_low": "gemini-helium-low"})
        self.assertEqual(cfg.models.hydrogen_high, "gemini-helium-medium")
        self.assertEqual(cfg.models.hydrogen_low, "gemini-helium-low")
        self.assertEqual(cfg.models.failover_grunt_high, "gemini-helium-medium")
        self.assertEqual(cfg.models.failover_grunt_low, "gemini-helium-low")

    def test_failover_grunt_aliases_and_unset_defaults_remain_stable(self) -> None:
        cfg = self._load({"failover_grunt_high": "gemini-helium-xhigh"})
        self.assertEqual(cfg.models.failover_grunt_high, "gemini-helium-xhigh")
        self.assertEqual(cfg.models.failover_grunt_low, "gemini-helium-low")
        defaults = self._load({})
        self.assertEqual(defaults.models.hydrogen_high, "gemini-helium-high")
        self.assertEqual(defaults.models.hydrogen_low, "gemini-helium-low")

    def test_legacy_hydrogen_workspace_pool_is_not_rewritten_to_helium(self) -> None:
        cfg = self._load(
            {
                "neon_high": "gemini-4-neon-high",
                "helium_high": "gemini-4-hydrogen-high",
                "helium_low": "gemini-4-hydrogen-low",
                "failover_builder_high": "gemini-4-neon-high",
            }
        )
        exp = explain_swarm_route(
            {"action": "model", "name": "zz", "model": "gemini-4-hydrogen-low"},
            cfg=cfg,
            claude_quota_override=0.0,
            gemini_quota_override=0.90,
        )
        self.assertNotEqual(exp.rule_id, "hydrogen.superseded")
        self.assertEqual(exp.effective_model, "gemini-4-hydrogen-low")


if __name__ == "__main__":
    unittest.main()
