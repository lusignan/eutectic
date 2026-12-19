"""The Model Alloy Component: 8-stage cognitive-asymmetry & Paired Research Dyad classifier."""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .store import CurriculumStore

from .config import (
    RouterConfig,
    compare_effective_task_costs,
    effective_task_cost_usd,
    model_family,
    prose_audit_state_path,
    worker_roster_state_path,
)
from .quota import (
    active_429_pools,
    ai_credits_overage_respected,
    atomic_write_json,
    claude_pool_exhausted,
    effective_builder_xhigh_floors,
    gemini_headroom_ok,
    gemini_remaining_fraction,
    gpt_pool_exhausted,
    model_pool_for,
)
from .text import (
    BYPASS_TURN_FLAGS,
    EXHAUSTED_FLAGS,
    OPUS_EXHAUSTED_FLAGS,
    QUARANTINED_SCOUT_TAGS,
    SCOUT_TAGS,
    SPEC_AUDIT_OVERRIDE_FLAGS,
    STEPDOWN_OVERRIDE_FLAGS,
    extract_audit_family_override,
    extract_turn_flags,
    extract_worker_tags,
    is_carbon_neon_exclusive,
    is_code_scoped_exclusive,
    scrub_negated_coding_markers,
    strip_code_spans,
)

ALLOW: dict[str, Any] = {"decision": "allow"}

_AUDIT_RESEARCH_NAME_TOKENS: tuple[str, ...] = (
    "audit",
    "review",
    "research",
    "spec",
    "theory",
    "math",
    "forensic",
    "dyad",
    "lead",
)
_BUILD_NAME_TOKENS: tuple[str, ...] = ("patch", "impl", "build", "boards", "coder")
_HARD_BUILD_NAME_TOKENS: tuple[str, ...] = ("patch", "impl", "builder", "coder", "boards")
_AUDIT_LOOP_DISQUALIFIERS: tuple[str, ...] = (
    "edit_file",
    "write_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
    "implement wave",
    "implement phase",
    "regenerate all",
)
_ARCHITECT_ROLE_TAGS: frozenset[str] = frozenset({
    "[carbon]",
    "[carbon-dyad]",
    "[architect]",
    "[architect-dyad]",
})
_ARCHITECT_BUILD_TAGS: frozenset[str] = frozenset({
    "[carbon-build]",
    "[architect-build]",
})
_CROSS_AUDIT_TAGS: frozenset[str] = frozenset({
    "[cross-audit]",
    "[triad-audit]",
})
_FORENSIC_TAGS: frozenset[str] = frozenset({
    "[opus]",
    "[forensic]",
})
_HELIUM_HIGH_TAGS: frozenset[str] = frozenset({
    "[helium]",
    "[helium-high]",
    "[helium-low]",
})
_NEON_HIGH_TAGS: frozenset[str] = frozenset({
    "[neon-high]",
    "[builder-high]",
    *_HELIUM_HIGH_TAGS,
})
_NEON_UPGRADE_TAGS: frozenset[str] = frozenset({
    "[neon-kernel]",
    "[neon-research]",
    "[neon-dyad]",
    "[builder-xhigh]",
    "[builder-research]",
    "[builder-dyad]",
    "[dyad]",
    "[helium-xhigh]",
})
_NEON_EXPLICIT_TAGS: frozenset[str] = _NEON_UPGRADE_TAGS | {"[neon]", "[builder]"}
_NON_GRUNT_TAGS: frozenset[str] = (
    _NEON_EXPLICIT_TAGS
    | _NEON_HIGH_TAGS
    | SCOUT_TAGS
    | QUARANTINED_SCOUT_TAGS
    | _ARCHITECT_ROLE_TAGS
    | _ARCHITECT_BUILD_TAGS
    | _CROSS_AUDIT_TAGS
    | _FORENSIC_TAGS
    | {"[carbon-neon]", "[architect-builder-only]"}
)
_EXCL_NON_GRUNT_TAGS: frozenset[str] = _NON_GRUNT_TAGS - {
    "[carbon-neon]",
    "[architect-builder-only]",
}
_STRICT_PLUMBING_NAME_TOKENS: tuple[str, ...] = ("grunt", "plumb", "monitor", "narrator")
_IMPERATIVE_BUILD_VERB_RE = re.compile(
    r"\b(?:implement|refactor|vectorize|vectorise|architect|derive)\b",
    re.IGNORECASE,
)
_TOOL_ONLY_MARKERS: frozenset[str] = frozenset({
    "edit_file",
    "write_file",
    "replace_file_content",
    "multi_replace_file_content",
    "write_to_file",
})
_BUILDER_RATIONALE_RE = re.compile(
    r"(?im)(?:^|\n)\s*(?:#+\s*|\*\*|-\s*|\*\s*)?"
    r"(?:builder(?:'s)?|author(?:'s)?|implementer(?:'s)?)\s+"
    r"(?:rationale|explanation|summary|self-report|justification|notes)\s*(?:\*\*\s*:?|:)"
)
_RED_BUILD_AUDIT_RE = re.compile(
    r"(?im)(?:command exited with code\s+[1-9]\d*"
    r"|exit code:\s*[1-9]\d*"
    r"|^FAILED\s*\("
    r"|==+[^\n]*?\b[1-9]\d*\s+(?:failed|errors?)\b"
    r"|\bverification(?:\s+output)?\s*(?::\s*fail\b|\(fail\))"
    r"|\btests?\s+(?:are\s+|still\s+)failing\b"
    r"|\bbuild\s+is\s+(?:red|broken|failing)\b)"
)
_AUDITOR_TAG_STRIP_RE = re.compile(
    r"\[(?:architect|carbon|cross-audit|triad-audit|forensic|opus)\]",
    re.IGNORECASE,
)
_READ_ONLY_RESEARCH_DYAD_TAGS: frozenset[str] = frozenset({
    "[builder-research]",
    "[neon-research]",
    "[builder-dyad]",
    "[neon-dyad]",
    "[architect-dyad]",
    "[carbon-dyad]",
    "[dyad]",
})
_EXPLICIT_CODE_BUILDER_TAGS: frozenset[str] = frozenset({
    "[builder]",
    "[builder-xhigh]",
    "[builder-high]",
    "[neon]",
    "[neon-kernel]",
    "[neon-high]",
    "[helium]",
    "[helium-high]",
    "[helium-xhigh]",
})
_MENTION_OR_TAG_RE = re.compile(r"(?:@[a-z0-9_-]+|\[[^\]\n]{1,40}\])", re.IGNORECASE)
_CODE_BUILD_IMPERATIVE_VERB_RE = re.compile(
    r"\b(?:implement|build|wire|fix|patch|refactor)\b",
    re.IGNORECASE,
)
_DOC_ONLY_WRITE_CLAUSE_PATTERN = (
    r"\b(?:write|edit|update|modify)\s+only\s+(?:(?!(?:\.(?=\s|$)|[\n;])).){1,120}\.(?:md|mdx|rst|txt)\b"
)
_DOC_ONLY_WRITE_CLAUSE_RE = re.compile(_DOC_ONLY_WRITE_CLAUSE_PATTERN, re.IGNORECASE)
_DOC_ONLY_SCOPE_TARGET_PATTERN = (
    r"(?:(?:the\s+)?(?:`?(?:\./)?[a-z0-9_/*-]+(?:\.[a-z0-9_/*-]+)*\.(?:md|mdx|rst|txt)\b`?"
    r"|`?(?:\./)?docs?/(?:(?![a-z0-9_/*-]|\.[a-z0-9_/*-])"
    r"|(?:[a-z0-9_/*-]+(?:\.[a-z0-9_/*-]+)*)/(?![a-z0-9_/*-]|\.[a-z0-9_/*-]))`?"
    r"|`?docs?\b`?(?!/|\.[a-z0-9_/-]))"
    r"|the\s+(?:spec(?:ification)?|plan|readme)\b(?!/|\.[a-z0-9_/-]))"
)
_NON_DOC_OUTSIDE_QUALIFIER_LOOKAHEAD = (
    r"(?!`?(?:\s+(?:files?|modules?|paths?|sources?))?"
    r"\s+(?:outside(?:\s+of)?|except(?:\s+(?:in|for))?|other\s+than)"
    r"\s+(?!" + _DOC_ONLY_SCOPE_TARGET_PATTERN + r")"
    r"(?:the\s+)?[`\"']?(?:/?(?:[a-z0-9_*-]|\.(?=[a-z0-9_/*-]))+/"
    r"|[a-z0-9_*-]+(?:\.[a-z0-9_*-]+)*\.(?:py|pyi|js|ts|tsx|go|rs|c|h|cpp|sh|json|yaml|yml|toml)\b"
    r"|(?:src|tests?|configs?|hooks|research)\b))"
)
_ZERO_CODE_EDITS_RE = re.compile(
    r"(?:\b(?:zero|0|no)\s+edits?\*{0,2}\s+(?:to|in|across)\s+"
    r"(?:`?src(?:/(?:[a-z0-9_/*-]|\.(?=[a-z0-9_/*-]))*(?![a-z0-9_/*-]|\.(?=[a-z0-9_/*-]))|\b(?!/))"
    r"|(?:source\s+)?`?code\b|`?(?:\*\*/|\*)?\.py\b)"
    + _NON_DOC_OUTSIDE_QUALIFIER_LOOKAHEAD
    + r"|\b(?:zero|0|no)\s+edits?\*{0,2}\s+outside(?:\s+of)?\s+"
    + _DOC_ONLY_SCOPE_TARGET_PATTERN
    + r"|\b(?:do\s+not|don't|never|must\s+not|without)\s+(?:edit\w*|modif\w*|mutat\w*|touch\w*|chang\w*)"
    r"\s+(?:any\s+)?(?:tracked\s+)?(?:files?\s+in\s+)?"
    r"(?:`?(?:tests?|configs?)(?:/[a-z0-9_./-]*)?`?\s*(?:,\s*(?:or|and|nor)\b|,|/|\bor\b|\band\b|\bnor\b)\s*){0,2}"
    r"(?:`?src(?:/(?:[a-z0-9_/*-]|\.(?=[a-z0-9_/*-]))*(?![a-z0-9_/*-]|\.(?=[a-z0-9_/*-]))|\b(?!/))"
    r"|(?:source\s+)?`?code\b|`?(?:\*\*/|\*)?\.py\b)"
    + _NON_DOC_OUTSIDE_QUALIFIER_LOOKAHEAD
    + r"|\b(?:do\s+not|don't|never|must\s+not|without)\s+(?:edit\w*|modif\w*|mutat\w*|touch\w*|chang\w*)"
    r"\s+(?:any\s+)?(?:tracked\s+)?(?:(?:code|source|other)\s+)?(?:(?:files?|anything|paths?)\s+)?"
    r"outside(?:\s+of)?\s+"
    + _DOC_ONLY_SCOPE_TARGET_PATTERN
    + r"|"
    + _DOC_ONLY_WRITE_CLAUSE_PATTERN
    + r")",
    re.IGNORECASE,
)
_BROAD_ZERO_CODE_EDITS_RE = re.compile(
    r"(?:\b(?:zero|0|no)\s+edits?\*{0,2}\s+(?:to|in|across)\s+"
    r"(?:`?src(?:/(?![a-z0-9_-]|\.[a-z0-9_/-])|\b(?!/))|(?:source\s+)?`?code\b|`?(?:\*\*/|\*)?\.py\b)"
    + _NON_DOC_OUTSIDE_QUALIFIER_LOOKAHEAD
    + r"|\b(?:zero|0|no)\s+edits?\*{0,2}\s+outside(?:\s+of)?\s+"
    + _DOC_ONLY_SCOPE_TARGET_PATTERN
    + r"|\b(?:do\s+not|don't|never|must\s+not|without)\s+(?:edit\w*|modif\w*|mutat\w*|touch\w*|chang\w*)"
    r"\s+(?:any\s+)?(?:tracked\s+)?(?:files?\s+in\s+)?"
    r"(?:`?(?:tests?|configs?)(?:/[a-z0-9_./-]*)?`?\s*(?:,\s*(?:or|and|nor)\b|,|/|\bor\b|\band\b|\bnor\b)\s*){0,2}"
    r"(?:`?src(?:/(?![a-z0-9_-]|\.[a-z0-9_/-])|\b(?!/))|(?:source\s+)?`?code\b|`?(?:\*\*/|\*)?\.py\b)"
    + _NON_DOC_OUTSIDE_QUALIFIER_LOOKAHEAD
    + r"|\b(?:do\s+not|don't|never|must\s+not|without)\s+(?:edit\w*|modif\w*|mutat\w*|touch\w*|chang\w*)"
    r"\s+(?:any\s+)?(?:tracked\s+)?(?:(?:code|source|other)\s+)?(?:(?:files?|anything|paths?)\s+)?"
    r"outside(?:\s+of)?\s+"
    + _DOC_ONLY_SCOPE_TARGET_PATTERN
    + r"|"
    + _DOC_ONLY_WRITE_CLAUSE_PATTERN
    + r")",
    re.IGNORECASE,
)
_POSITIVE_CODE_BUILD_VERB = (
    r"(?:implement|build|wire|add|fix|patch|refactor|modify|edit|write|update|create|migrate)"
)
_NEGATED_EDIT_CLAUSE_RE = re.compile(
    r"\b(?:(?:do\s+not|don't|never|must\s+not|cannot|can't|avoid|forbid\w*|prohibit\w*|without)"
    r"\s+(?:(?:any|all|tracked|source|code)\s+)*"
    r"(?:call\w*|us\w*|run\w*|invok\w*|mak\w*|perform\w*|apply\w*|edit\w*|modif\w*|mutat\w*"
    r"|touch\w*|chang\w*|writ\w*|updat\w*|creat\w*|refactor\w*|patch\w*|alter\w*|delet\w*"
    r"|remov\w*|add\w*|implement\w*|build\w*|wir(?:e\w*|ing)|fix\w*|changes?|edits?|modifications?)"
    r"|(?:zero|0|no)\s+(?:(?:code|file|tracked|source)\s+)*"
    r"(?:edits?|changes?|modifications?|mutations?|writes?|updates?|patches?|touches?))"
    r"(?:(?!(?:,\s*(?:instead|but|however)\b"
    r"|,\s*and\s+" + _POSITIVE_CODE_BUILD_VERB + r"\b"
    r"|\s+(?:--|\u2014|\u2013|-)\s+"
    r"|\.(?=\s|$)"
    r"|[\n;!?()])).){0,160}",
    re.IGNORECASE,
)
_POSITIVE_CODE_TARGET_RE = re.compile(
    r"\b"
    + _POSITIVE_CODE_BUILD_VERB
    + r"\b(?:(?!(?:\.(?=\s|$)|[\n;])).){0,120}"
    r"(?:\.py\b|\bsrc/|\btests?/|\bconfigs?/|\bhooks/|\bresearch/)",
    re.IGNORECASE,
)
_SPEC_DOC_REVISION_NAME_RE = re.compile(
    r"(?:^|[-_])(?:spec|doc|docs|readme|plan)[-_](?:rev|fix|patch|edit|update|sync)[a-z0-9_-]*$"
)
_AUDIT_PACKET_FLAG_RE = re.compile(r"--audit-packet\b", re.IGNORECASE)
_GIT_DIFF_AUDIT_RE = re.compile(
    r"(?:\bgit\s+(?:-C\s+\S+\s+)?diff\b|--audit-packet\b|\bfrozen\s+`?(?:git\s+)?diff\b|\bfrozen\s+build\b|\bpatch\s+diff\b)",
    re.IGNORECASE,
)
_POST_BUILD_TEST_STATUS_RE = re.compile(
    r"(?:\btests?\s+(?:green|pass|passed|passing)\b|\bcompileall\b)",
    re.IGNORECASE,
)
_POST_BUILD_IMPL_AUDIT_RE = re.compile(
    r"\b(?:re-?)?(?:audit|review|inspect|verify|verification|check)\b"
    r"(?:\s+of)?(?:\s+(?:the|this|our|new|final|updated|modified))?\s+implementation\b",
    re.IGNORECASE,
)
_POST_BUILD_STAGE4_OR_CODE_AUDIT_RE = re.compile(
    r"(?:\bstage[-_\s]?4\b"
    r"|\bpost[-_\s]?build\b"
    r"|\bafter[-_\s]+(?:the\s+)?(?:build|builder|fix(?:es)?|patch(?:es)?|implement(?:ation|ing))\b"
    r"|\bclean[-_\s]?room\b"
    r"|\bdiff\s+(?:audit|review|check|inspection)\b"
    r"|\b(?:uncommitted|staged|working[-_\s]?tree|modified|changed)\s+(?:changes|files|diff|code|hunks?)\b"
    r"|\b(?:bug\s+)?fix(?:es)?\b"
    r"|\bimplementation\b"
    r"|\b(?:src|tests?|hooks|benchmarks|configs|lib|pkg|cmd|internal|app)/"
    r"|(?:^|[\s`\"'(\[])[a-z0-9_./-]+\.(?:py|pyi|ts|tsx|js|jsx|go|rs|c|h|cc|cpp|hpp|java|rb|sh|sql)\b)",
    re.IGNORECASE,
)
_SPEC_DOC_TOKEN_PATTERN = (
    r"(?:locked[_\s-]spec\b|\bspec\.md\b|_spec(?:_[a-z0-9]+)*\.md\b"
    r"|\bdocs/(?:specs?|plans?)/[a-z0-9_./-]+\.md\b)"
)
_SPEC_DOC_PRIMARY_AUDIT_RE = re.compile(
    r"(?:\bpre[-_\s]?build\b[^\n.;]{0,100}\b(?:cross[-_\s]?)?(?:audit|review)\b"
    r"|\b(?:cross[-_\s]?)?(?:audit|review)\b[^\n.;]{0,100}\bpre[-_\s]?build\b"
    r"|\bspec(?:ification)?\s+(?:cross[-_\s]?)?(?:audit|review)\b"
    r"|\b(?:re-?)?(?:audit|review|inspect|verify|check)\b"
    r"(?:(?!(?:\.py\b|\bsrc/|\btests?/|\bhooks/|\bagainst\b|\bversus\b|\bvs\.?\b|\.(?=\s|$)|[\n;])).){0,120}"
    + _SPEC_DOC_TOKEN_PATTERN
    + r")",
    re.IGNORECASE,
)
_DIRECT_CODE_OBJECT_AUDIT_RE = re.compile(
    r"\b(?:re-?)?(?:audit|review|inspect|verify|check)\b"
    r"(?:(?!(?:" + _SPEC_DOC_TOKEN_PATTERN + r"|\bspec(?:ification)?\b|\.(?=\s|$)|[(\n;])).){0,80}"
    r"(?:\.py\b|\bsrc/|\btests?/|\bhooks/|\bimplementation\b)",
    re.IGNORECASE,
)
_SPEC_AUDIT_NAME_RE = re.compile(
    r"(?:^|[-_])spec[-_](?:cross[-_])?(?:audit|review)[a-z0-9_-]*$"
)
_BRIEF_FILE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:py|pyi|ts|tsx|js|jsx|go|rs|c|h|cpp|java|rb|sh|json|yaml|yml|toml|md|txt|sql)\b"
)
_TRIVIAL_SHORT_TASK_MARKERS: tuple[str, ...] = (
    "typo",
    "rename",
    "docstring",
    "comment",
    "one-line",
    "single-line",
    "tweak",
    "small fix",
    "minor fix",
    "bump version",
    "default value",
    "default timeout",
    "format string",
    "log message",
    "update label",
    "update constant",
    "unused import",
)
_MULTI_SCOPE_MARKERS: tuple[str, ...] = (
    "across ",
    "all files",
    "multiple files",
    "multi-file",
    "wave ",
    "phase ",
    "pipeline",
    "end-to-end",
    "architecture",
    "benchmark",
    "regression suite",
)


@dataclass(frozen=True)
class RouteExplanation:
    """Structured explanation of a worker routing decision under the Model Alloy policy."""

    decision: str
    rule_id: str
    reason: str
    requested_model: str = ""
    effective_model: str = ""
    overwrite_model: str | None = None
    worker_name: str = ""
    worker_tags: tuple[str, ...] = ()
    turn_flags: tuple[str, ...] = ()
    claude_exhausted: bool = False
    gemini_quota: float = 1.0
    carbon_neon_exclusive: bool = False
    preset: str = "antigravity"
    optimization_objective: str = "quota_arbitrage"
    config_sources: tuple[str, ...] = ("defaults",)
    config_warnings: tuple[str, ...] = ()
    tokens_per_turn_weight: float = 1.0
    effective_task_cost_usd: float | None = None

    def to_hook_response(self) -> dict[str, Any]:
        """Convert this explanation into the Antigravity PreToolUse JSON response."""
        if self.decision != "allow":
            out: dict[str, Any] = {"decision": self.decision}
            if self.reason:
                out["reason"] = self.reason
            return out
        if self.overwrite_model:
            return {"decision": "allow", "overwrite": {"model": self.overwrite_model}}
        return {"decision": "allow"}

    def to_dict(self) -> dict[str, Any]:
        """Serialize the full explanation payload for JSON CLI output and inspection."""
        cost_comp = (
            compare_effective_task_costs(self.effective_model)
            if self.effective_model
            else None
        )
        return {
            "decision": self.decision,
            "rule_id": self.rule_id,
            "reason": self.reason,
            "requested_model": self.requested_model,
            "effective_model": self.effective_model,
            "overwrite_model": self.overwrite_model,
            "worker_name": self.worker_name,
            "worker_tags": list(self.worker_tags),
            "turn_flags": list(self.turn_flags),
            "claude_exhausted": self.claude_exhausted,
            "gemini_quota": self.gemini_quota,
            "carbon_neon_exclusive": self.carbon_neon_exclusive,
            "preset": self.preset,
            "optimization_objective": self.optimization_objective,
            "config_sources": list(self.config_sources),
            "config_warnings": list(self.config_warnings),
            "tokens_per_turn_weight": self.tokens_per_turn_weight,
            "effective_task_cost_usd": self.effective_task_cost_usd,
            "effective_cost_comparison": cost_comp,
            "hook_response": self.to_hook_response(),
        }


def _is_pure_commit_worker(nm: str, raw_txt: str, clean_txt: str) -> bool:
    """Return True for pure git-commit workers even when commit descriptions cite prior refactors/kernels."""
    is_commit_name = nm in ("commit", "git-commit") or nm.startswith("commit-")
    if not is_commit_name or any(w in nm for w in _BUILD_NAME_TOKENS):
        return False
    if any(k in raw_txt for k in ("git commit", "atomic commit", "stage and commit")):
        return True
    return not bool(_IMPERATIVE_BUILD_VERB_RE.search(clean_txt))


def _has_substantive_loop_marker(scrubbed_low: str, conf: RouterConfig) -> bool:
    """Return True when scrubbed text matches non-tool-only coding-loop markers."""
    return any(
        m in scrubbed_low
        for m in conf.carbon_code_loop_markers
        if m not in _TOOL_ONLY_MARKERS
    )


def is_light_grunt(name: str, brief: str, cfg: RouterConfig | None = None) -> bool:
    """Detect pure mechanical/monitoring/commit/lint tasks suited for Grunt Low / Failover Low."""
    conf = cfg or RouterConfig.default()
    tags = extract_worker_tags(name, brief)
    if "[grunt-low]" in tags:
        return True
    nm = name.strip().lower()
    if nm in ("narrator", "monitor") or nm.startswith(("narrator-", "monitor-")):
        return True
    clean_txt = f"{nm}\n{strip_code_spans(brief)}".lower()
    raw_txt = f"{nm}\n{brief}".lower()
    if any(k in clean_txt for k in conf.core_code_build_keywords) and not any(
        g in nm for g in conf.plumbing_name_tokens
    ):
        return False
    if any(k in raw_txt for k in conf.plumbing_grunt_keywords):
        return False
    if _is_pure_commit_worker(nm, raw_txt, clean_txt):
        return True
    has_code_verbs = bool(_IMPERATIVE_BUILD_VERB_RE.search(clean_txt))
    if any(g in nm for g in ("lint", "commit")) and not has_code_verbs:
        return True
    return any(k in raw_txt for k in conf.light_grunt_keywords) and not has_code_verbs


def is_plumbing_grunt(name: str, brief: str, cfg: RouterConfig | None = None) -> bool:
    """Detect docs/ledger sync, HTML/CSV export plumbing, and test/guard sweep tasks for Grunt tier."""
    conf = cfg or RouterConfig.default()
    tags = extract_worker_tags(name, brief)
    if "[grunt]" in tags:
        return True
    nm = name.strip().lower()
    clean_txt = f"{nm}\n{strip_code_spans(brief)}".lower()
    raw_txt = f"{nm}\n{brief}".lower()
    if any(k in clean_txt for k in conf.core_code_build_keywords) and not any(
        g in nm for g in conf.plumbing_name_tokens
    ):
        return False
    return any(k in raw_txt for k in conf.plumbing_grunt_keywords)


def is_grunt_task(name: str, brief: str, cfg: RouterConfig | None = None) -> bool:
    """Return True when a worker brief represents mechanical or plumbing grunt work."""
    return is_light_grunt(name, brief, cfg) or is_plumbing_grunt(name, brief, cfg)


def grunt_model(name: str, brief: str, claude_exhausted: bool, cfg: RouterConfig | None = None) -> str:
    """Select the appropriate Grunt-tier model across primary (normal) and failover pools."""
    conf = cfg or RouterConfig.default()
    if is_light_grunt(name, brief, conf):
        return conf.models.failover_grunt_low if claude_exhausted else conf.models.grunt_low
    return conf.models.failover_grunt_high if claude_exhausted else conf.models.grunt_high


def _is_plumbing_for_builder(name: str, brief: str, conf: RouterConfig) -> bool:
    """Return True when a worker represents plumbing/mechanical work for Builder tiering."""
    if is_grunt_task(name, brief, conf):
        return True
    if not has_plumbing_only_name(name, conf):
        return False
    nm = name.strip().lower()
    if any(tok in nm for tok in _STRICT_PLUMBING_NAME_TOKENS):
        return True
    stripped_brief = strip_code_spans(brief)
    b_low = f"{name}\n{stripped_brief}".lower()
    raw_txt = f"{nm}\n{brief}".lower()
    if _is_pure_commit_worker(nm, raw_txt, b_low):
        return True
    scrubbed_low = f"{name}\n{scrub_negated_coding_markers(stripped_brief)}".lower()
    has_code_signal = (
        bool(_IMPERATIVE_BUILD_VERB_RE.search(b_low))
        or any(k in b_low for k in conf.core_code_build_keywords)
        or any(k in b_low for k in conf.neon_xhigh_keywords)
        or _has_substantive_loop_marker(scrubbed_low, conf)
    )
    return not has_code_signal


def is_neon_xhigh_task(name: str, brief: str, cfg: RouterConfig | None = None) -> bool:
    """Detect Tier A numerical/vectorized/modeling builds & 1M empirical research partner tasks."""
    conf = cfg or RouterConfig.default()
    tags = extract_worker_tags(name, brief)
    if tags & _NEON_UPGRADE_TAGS:
        return True
    if tags & (_NEON_HIGH_TAGS | SCOUT_TAGS | QUARANTINED_SCOUT_TAGS | {"[grunt]", "[grunt-low]"}):
        return False
    if _is_plumbing_for_builder(name, brief, conf) and not (tags & _EXCL_NON_GRUNT_TAGS):
        return False
    b_low = f"{name}\n{strip_code_spans(brief)}".lower()
    return any(k in b_low for k in conf.neon_xhigh_keywords)


def is_substantive_builder_task(name: str, brief: str, cfg: RouterConfig | None = None) -> bool:
    """Detect Tier B substantive code/architecture/research builds eligible for Builder XHigh >= floor."""
    conf = cfg or RouterConfig.default()
    tags = extract_worker_tags(name, brief)
    if (
        tags & (_NEON_HIGH_TAGS | SCOUT_TAGS | QUARANTINED_SCOUT_TAGS | {"[grunt]", "[grunt-low]"})
    ) and not (tags & _NEON_UPGRADE_TAGS):
        return False
    if _is_plumbing_for_builder(name, brief, conf) and not (tags & _EXCL_NON_GRUNT_TAGS):
        return False
    if tags & (
        _NEON_EXPLICIT_TAGS
        | _ARCHITECT_ROLE_TAGS
        | _ARCHITECT_BUILD_TAGS
        | _CROSS_AUDIT_TAGS
        | _FORENSIC_TAGS
    ):
        return True
    stripped_brief = strip_code_spans(brief)
    b_low = f"{name}\n{stripped_brief}".lower()
    scrubbed_low = f"{name}\n{scrub_negated_coding_markers(stripped_brief)}".lower()
    return (
        any(k in b_low for k in conf.core_code_build_keywords)
        or _has_substantive_loop_marker(scrubbed_low, conf)
        or any(k in b_low for k in conf.carbon_spec_research_audit_keywords)
    )


def is_short_trivial_task(name: str, brief: str, cfg: RouterConfig | None = None) -> bool:
    """Detect trivial single-file briefs that should step down from builder_xhigh to builder_high."""
    conf = cfg or RouterConfig.default()
    max_chars = conf.thresholds.short_task_max_brief_chars
    clean_brief = (brief or "").strip()
    if max_chars <= 0 or not clean_brief or len(clean_brief) > max_chars:
        return False
    tags = extract_worker_tags(name, brief)
    if tags & (
        _NEON_EXPLICIT_TAGS
        | _ARCHITECT_ROLE_TAGS
        | _ARCHITECT_BUILD_TAGS
        | _CROSS_AUDIT_TAGS
        | _FORENSIC_TAGS
    ):
        return False
    if is_neon_xhigh_task(name, brief, conf):
        return False
    stripped_brief = strip_code_spans(clean_brief)
    b_low = f"{name}\n{stripped_brief}".lower()
    scrubbed_low = f"{name}\n{scrub_negated_coding_markers(stripped_brief)}".lower()
    if (
        any(k in b_low for k in conf.core_code_build_keywords)
        or _has_substantive_loop_marker(scrubbed_low, conf)
        or any(k in b_low for k in conf.carbon_spec_research_audit_keywords)
        or any(m in b_low for m in _MULTI_SCOPE_MARKERS)
    ):
        return False
    distinct_files = {m.group(0).lower() for m in _BRIEF_FILE_PATH_RE.finditer(clean_brief)}
    if len(distinct_files) > 1:
        return False
    return bool(any(marker in b_low for marker in _TRIVIAL_SHORT_TASK_MARKERS))


def _verbosity_adjusted_sub_floor(conf: RouterConfig, base_sub_floor: float) -> float:
    """Adjust Tier B Builder XHigh floor upward when tokens_per_turn weights penalize builder_xhigh."""
    if not conf.tokens_per_turn:
        return base_sub_floor
    xhigh_w = conf.token_weight("builder_xhigh")
    high_w = max(0.05, conf.token_weight("builder_high"))
    ratio = xhigh_w / high_w
    if ratio <= 1.0:
        return base_sub_floor
    scaled = max(base_sub_floor * ratio, 0.15 * ratio) if base_sub_floor > 0.0 else 0.0
    return min(0.95, scaled)


def _pool_uses_helium(conf: RouterConfig) -> bool:
    """Return True when the active pool's grunt-failover or light-builder slot is a Helium tier."""
    return (
        "helium" in conf.models.failover_grunt_high.lower()
        or "helium" in conf.models.builder_high.lower()
    )


_LEGACY_HYDROGEN_TIER_RE = re.compile(
    r"^gemini[-\s](?:4[-\s])?hydrogen(?:[-\s]*\(?(?P<tier>xhigh|high|medium|low)\)?)$",
)


def _helium_successor_for_hydrogen(model_lower: str) -> str | None:
    """Map a legacy Hydrogen model ID or display name to the matching Helium tier ID."""
    m = _LEGACY_HYDROGEN_TIER_RE.match(model_lower.strip())
    if m is None:
        return None
    return f"gemini-helium-{m.group('tier')}"


def _pool_allows_hydrogen_xhigh(conf: RouterConfig) -> bool:
    """Return True when any configured model slot explicitly uses a hydrogen-xhigh tier."""
    m = conf.models
    return any(
        "hydrogen-xhigh" in slot.lower() or "hydrogen (xhigh)" in slot.lower()
        for slot in (
            m.failover_builder_xhigh,
            m.failover_builder_high,
            m.builder_xhigh,
            m.builder_high,
            m.failover_grunt_high,
            m.failover_grunt_low,
            m.grunt_high,
            m.grunt_low,
        )
    )


def _api_cost_scout_target(
    conf: RouterConfig,
    *,
    claude_exhausted: bool,
    gem_rem: float = 1.0,
) -> str:
    """Select an economy/low-tier model for [scout] under the api_cost objective."""
    fo_high = conf.models.failover_builder_high
    if (
        fo_high
        and model_family(fo_high) != "claude"
        and (claude_exhausted or gem_rem >= conf.thresholds.gemini_min_fallback_quota)
    ):
        return fo_high
    if not claude_exhausted:
        if conf.models.grunt_high.lower() != conf.models.builder_xhigh.lower():
            return conf.models.grunt_high
        return conf.models.grunt_low
    return conf.models.failover_grunt_high


def _is_pool_cooled_down(model_name: str, cooldown_pools: frozenset[str]) -> bool:
    """Return True when the normalized pool for `model_name` is in transient 429 cooldown."""
    if not cooldown_pools:
        return False
    pool = model_pool_for(model_name)
    return pool is not None and pool in cooldown_pools


def _is_grunt_pool_in_cooldown(
    name: str,
    brief: str,
    conf: RouterConfig,
    cooldown_pools: frozenset[str],
) -> bool:
    """Return True when the primary Grunt slot's pool is in transient 429 cooldown."""
    if not cooldown_pools:
        return False
    primary = conf.models.grunt_low if is_light_grunt(name, brief, conf) else conf.models.grunt_high
    return _is_pool_cooled_down(primary, cooldown_pools)


def _effective_builder_slot(
    conf: RouterConfig,
    *,
    tier: str,
    claude_exhausted: bool,
    cooldown_pools: frozenset[str] = frozenset(),
) -> tuple[str, bool]:
    """Return (effective_model, did_claude_failover) for builder_xhigh or builder_high."""
    primary = conf.models.builder_xhigh if tier == "xhigh" else conf.models.builder_high
    if (claude_exhausted or _is_pool_cooled_down(primary, cooldown_pools)) and (
        model_family(primary) == "claude"
    ):
        failover = (
            conf.models.failover_builder_xhigh
            if tier == "xhigh"
            else conf.models.failover_builder_high
        )
        if failover and model_family(failover) != "claude":
            return failover, True
    return primary, False


def _trivial_stepdown_target(
    conf: RouterConfig,
    claude_exhausted: bool = False,
    *,
    cooldown_pools: frozenset[str] = frozenset(),
) -> str:
    """Return the lower-cost model for trivial single-file tasks under the active preset."""
    if conf.models.builder_high.lower() != conf.models.builder_xhigh.lower():
        target = conf.models.builder_high
    elif conf.optimization_objective == "api_cost":
        grunt_down = claude_exhausted or _is_pool_cooled_down(conf.models.grunt_high, cooldown_pools)
        target = conf.models.failover_grunt_high if grunt_down else conf.models.grunt_high
    else:
        target = conf.models.builder_high
    if (claude_exhausted or _is_pool_cooled_down(target, cooldown_pools)) and (
        model_family(target) == "claude"
    ):
        failover = conf.models.failover_builder_high
        if failover and model_family(failover) != "claude":
            return failover
    return target


def _opus_specifically_exhausted(
    worker_tags: set[str],
    turn_flags: set[str],
    conf: RouterConfig,
    opus_quota_override: float | None = None,
    *,
    cooldown_pools: frozenset[str] = frozenset(),
) -> bool:
    """Return True when Opus specifically is exhausted or in 429 cooldown (while Sonnet may be healthy)."""
    if (worker_tags | turn_flags) & OPUS_EXHAUSTED_FLAGS:
        return True
    if opus_quota_override is not None:
        return float(opus_quota_override) <= conf.thresholds.claude_exhausted_threshold
    env_opus = os.environ.get("EUTECTIC_OPUS_QUOTA", "").strip()
    if env_opus:
        try:
            return float(env_opus) <= conf.thresholds.claude_exhausted_threshold
        except ValueError:
            pass
    return "claude-opus" in cooldown_pools


def _resolve_human_audit_family_override(
    last_input: str,
    transcript_path: str,
    *,
    human_turn_input: str | None = None,
) -> str | None:
    """Resolve plain-English audit family override strictly from genuine human turn input."""
    if human_turn_input is not None:
        return extract_audit_family_override(human_turn_input)
    if transcript_path:
        from .guards import infer_active_human_turn_input, is_swarm_or_kernel_transcript

        if is_swarm_or_kernel_transcript(transcript_path):
            # Never activate from a worker's own <SYSTEM_MESSAGE> brief or spoofed last_input;
            # require genuine human turn rows present in the transcript.
            human_source = infer_active_human_turn_input(transcript_path)
        else:
            human_source = infer_active_human_turn_input(transcript_path, last_input)
        return extract_audit_family_override(human_source)
    return extract_audit_family_override(last_input)


def _select_human_override_cross_audit_target(
    conf: RouterConfig,
    audit_override: str,
    requested_model: str = "",
) -> tuple[str, str, str]:
    """Select a clean-room [cross-audit]/[triad-audit] target honoring a genuine human override."""
    req = requested_model.strip()
    req_low = req.lower()
    if audit_override == "neon":
        neon_default = (
            conf.models.builder_high
            if "neon" in conf.models.builder_high.lower()
            else "gemini-4-neon-high"
        )
        is_explicit_neon = (
            req_low.startswith("gemini-4-neon-")
            or "gemini 4 neon" in req_low
            or (bool(req_low) and "neon" in req_low and model_family(req) == "gemini")
        )
        target = req if is_explicit_neon else neon_default
        return (
            target,
            "cross_audit.human_family_override",
            (
                "Active genuine human turn directive authorized Neon clean-room "
                f"[cross-audit]/[triad-audit] reviewer ({target})."
            ),
        )
    if audit_override == "helium":
        helium_default = next(
            (
                slot
                for slot in (conf.models.failover_grunt_high, conf.models.builder_high)
                if "helium" in slot.lower()
            ),
            "gemini-helium-high",
        )
        is_explicit_helium = (
            "gemini-helium-" in req_low
            or "gemini helium" in req_low
            or (bool(req_low) and "helium" in req_low and model_family(req) == "gemini")
        )
        target = req if is_explicit_helium else helium_default
        return (
            target,
            "cross_audit.human_family_override",
            (
                "Active genuine human turn directive authorized Helium clean-room "
                f"[cross-audit]/[triad-audit] reviewer ({target})."
            ),
        )
    if audit_override == "hydrogen":
        hydrogen_default = (
            conf.models.failover_grunt_high
            if "hydrogen" in conf.models.failover_grunt_high.lower()
            else "gemini-4-hydrogen-high"
        )
        is_explicit_hydrogen = (
            req_low.startswith("gemini-4-hydrogen-")
            or "gemini 4 hydrogen" in req_low
            or (bool(req_low) and "hydrogen" in req_low and model_family(req) == "gemini")
        )
        target = req if is_explicit_hydrogen else hydrogen_default
        return (
            target,
            "cross_audit.human_family_override",
            (
                "Active genuine human turn directive authorized Hydrogen clean-room "
                f"[cross-audit]/[triad-audit] reviewer ({target})."
            ),
        )
    gemini_arch = (
        conf.models.architect
        if model_family(conf.models.architect) == "gemini"
        else "gemini-4-carbon-high"
    )
    is_explicit_gemini = bool(req) and model_family(req) == "gemini" and "argon" not in req_low
    target = req if is_explicit_gemini else gemini_arch
    return (
        target,
        "cross_audit.human_family_override",
        (
            "Active genuine human turn directive authorized Gemini clean-room "
            f"[cross-audit]/[triad-audit] reviewer ({target}) without Opus/Claude fallback."
        ),
    )


def _select_cross_audit_target(
    conf: RouterConfig,
    claude_exhausted: bool,
    opus_exhausted: bool = False,
    *,
    cooldown_pools: frozenset[str] = frozenset(),
    audit_family_override: str | None = None,
    requested_model: str = "",
) -> tuple[str, str, str]:
    """Select a symmetric cross-family [cross-audit]/[triad-audit] auditor enforcing Family(Builder) != Family(Auditor)."""
    if audit_family_override is not None:
        return _select_human_override_cross_audit_target(
            conf,
            audit_family_override,
            requested_model=requested_model,
        )
    eff_builder_xhigh, builder_failed_over = _effective_builder_slot(
        conf, tier="xhigh", claude_exhausted=claude_exhausted, cooldown_pools=cooldown_pools
    )
    eff_builder_high, _ = _effective_builder_slot(
        conf, tier="high", claude_exhausted=claude_exhausted, cooldown_pools=cooldown_pools
    )
    builder_models = {
        eff_builder_xhigh.lower(),
        eff_builder_high.lower(),
    }
    builder_fam = model_family(eff_builder_xhigh)
    arch_fam = model_family(conf.models.architect)
    forensic_fam = model_family(conf.models.forensic)
    grunt_high_fam = model_family(conf.models.grunt_high)
    forensic_in_429 = _is_pool_cooled_down(conf.models.forensic, cooldown_pools)
    sonnet_in_429 = _is_pool_cooled_down(conf.models.grunt_high, cooldown_pools)
    opus_unavailable = opus_exhausted or forensic_in_429

    if conf.optimization_objective == "api_cost":
        for non_frontier_auditor in ("gemini-4-neon-high", "gemini-4-neon-xhigh"):
            if non_frontier_auditor in builder_models:
                continue
            aud_fam = model_family(non_frontier_auditor)
            if claude_exhausted and aud_fam == "claude":
                continue
            if builder_fam != aud_fam:
                return (
                    non_frontier_auditor,
                    "cross_audit.non_frontier",
                    (
                        f"Explicit [cross-audit]/[triad-audit] header routed to non-frontier "
                        f"cross-family {aud_fam} reviewer ({non_frontier_auditor}) under api_cost "
                        f"objective for {builder_fam} Builder (0% frontier audit tokens; "
                        "Family(Builder) != Family(Auditor))."
                    ),
                )
            if builder_failed_over or claude_exhausted:
                return (
                    non_frontier_auditor,
                    "cross_audit.dyad_fallback",
                    (
                        f"Claude pool exhausted and Builder failed over to {eff_builder_xhigh}; "
                        f"[cross-audit]/[triad-audit] routed to distinct non-frontier reviewer "
                        f"{non_frontier_auditor} (0% frontier audit tokens; Builder != Auditor)."
                    ),
                )
        if (
            not claude_exhausted
            and not _is_pool_cooled_down("claude-sonnet-5-5-high", cooldown_pools)
            and builder_fam != "claude"
            and "claude-sonnet-5-5-high" not in builder_models
        ):
            return (
                "claude-sonnet-5-5-high",
                "cross_audit.non_frontier",
                (
                    "Explicit [cross-audit]/[triad-audit] header routed to non-frontier "
                    "cross-family claude reviewer (claude-sonnet-5-5-high) under api_cost "
                    f"objective for {builder_fam} Builder (Family(Builder) != Family(Auditor))."
                ),
            )

    if (
        builder_fam == "claude"
        and arch_fam != "claude"
        and conf.models.architect.lower() not in builder_models
    ):
        return (
            conf.models.architect,
            "cross_audit.architect",
            (
                f"Explicit [cross-audit]/[triad-audit] header routed to cross-family "
                f"{arch_fam} Architect ({conf.models.architect}) for {builder_fam} Builder "
                "(Family(Builder) != Family(Auditor))."
            ),
        )

    if not claude_exhausted:
        if opus_unavailable:
            if (
                not sonnet_in_429
                and grunt_high_fam != builder_fam
                and conf.models.grunt_high.lower() not in builder_models
            ):
                reason_src = (
                    "Opus pool in transient 429 cooldown"
                    if forensic_in_429
                    else "Opus pool exhausted"
                )
                return (
                    conf.models.grunt_high,
                    "cross_audit.sonnet_fallback",
                    (
                        f"{reason_src} while {grunt_high_fam} pool is healthy; "
                        f"[cross-audit]/[triad-audit] cascaded to cross-family {conf.models.grunt_high} "
                        "(Family(Builder) != Family(Auditor))."
                    ),
                )
        elif (forensic_fam != builder_fam or arch_fam == builder_fam) and (
            conf.models.forensic.lower() not in builder_models
        ):
            return (
                conf.models.forensic,
                "cross_audit.forensic",
                "Explicit [cross-audit]/[triad-audit] header routed to Forensic third-family reviewer.",
            )

    if (
        builder_failed_over
        and conf.models.architect.lower() in builder_models
        and arch_fam == "gemini"
    ):
        alt_auditor = "gemini-4-neon-xhigh"
        if alt_auditor not in builder_models:
            return (
                alt_auditor,
                "cross_audit.dyad_fallback",
                (
                    f"Claude pool exhausted and Builder failed over to {eff_builder_xhigh}; "
                    f"[cross-audit]/[triad-audit] routed to distinct non-Claude reviewer "
                    f"{alt_auditor} (Builder != Auditor)."
                ),
            )

    return (
        conf.models.architect,
        "cross_audit.dyad_fallback",
        "Primary/forensic pool exhausted or in transient 429 cooldown; [cross-audit]/[triad-audit] failed over to Architect dyad reviewer (Builder != Auditor).",
    )


def _select_forensic_target(
    conf: RouterConfig,
    claude_exhausted: bool,
    *,
    opus_exhausted: bool = False,
    cooldown_pools: frozenset[str] = frozenset(),
    gemini_quota_override: float | None = None,
    now: float | None = None,
) -> tuple[str, str, str] | None:
    """Cascade [forensic]/[opus] across forensic -> cross-family Sonnet -> Architect."""
    forensic_in_429 = _is_pool_cooled_down(conf.models.forensic, cooldown_pools)
    opus_unavailable = claude_exhausted or opus_exhausted or forensic_in_429
    if not opus_unavailable:
        return (
            conf.models.forensic,
            "opus.gated",
            "Opus request authorized via [opus]/[forensic] tag or short forensic root-cause brief.",
        )

    eff_builder_xhigh, _ = _effective_builder_slot(
        conf, tier="xhigh", claude_exhausted=claude_exhausted, cooldown_pools=cooldown_pools
    )
    eff_builder_high, _ = _effective_builder_slot(
        conf, tier="high", claude_exhausted=claude_exhausted, cooldown_pools=cooldown_pools
    )
    builder_models = {eff_builder_xhigh.lower(), eff_builder_high.lower()}
    builder_fam = model_family(eff_builder_xhigh)
    grunt_high_fam = model_family(conf.models.grunt_high)
    sonnet_in_429 = _is_pool_cooled_down(conf.models.grunt_high, cooldown_pools)

    if (
        not claude_exhausted
        and not sonnet_in_429
        and grunt_high_fam != builder_fam
        and conf.models.grunt_high.lower() not in builder_models
    ):
        reason_src = (
            "Opus pool in transient 429 cooldown"
            if forensic_in_429
            else "Opus pool exhausted"
        )
        return (
            conf.models.grunt_high,
            "cross_audit.sonnet_fallback",
            (
                f"{reason_src} while {grunt_high_fam} pool is healthy; "
                f"[forensic]/[opus] cascaded to cross-family {conf.models.grunt_high} "
                "(Family(Builder) != Family(Auditor))."
            ),
        )

    if gemini_headroom_ok(conf, gemini_quota_override=gemini_quota_override, now=now):
        return (
            conf.models.architect,
            "cross_audit.dyad_fallback",
            (
                "Opus and Sonnet pools in 429 cooldown or exhausted; "
                f"[forensic]/[opus] failed over to Architect reviewer ({conf.models.architect})."
            ),
        )
    return None


def _select_neon_tier(
    name: str,
    brief: str,
    conf: RouterConfig,
    gem_rem: float,
    spec_floor: float | None = None,
    sub_floor: float | None = None,
    *,
    claude_exhausted: bool = False,
) -> str:
    """Select Builder XHigh vs Builder High by task reasoning elasticity, verbosity weight, and quota."""
    th = conf.thresholds
    eff_spec = th.gemini_healthy_specialist_quota if spec_floor is None else spec_floor
    raw_sub = th.gemini_neon_xhigh_floor if sub_floor is None else sub_floor
    eff_sub = _verbosity_adjusted_sub_floor(conf, raw_sub)
    eff_xhigh, _ = _effective_builder_slot(conf, tier="xhigh", claude_exhausted=claude_exhausted)
    eff_high, _ = _effective_builder_slot(conf, tier="high", claude_exhausted=claude_exhausted)
    tags = extract_worker_tags(name, brief)
    if (
        tags & (_NEON_HIGH_TAGS | SCOUT_TAGS | QUARANTINED_SCOUT_TAGS | {"[grunt]", "[grunt-low]"})
    ) and not (tags & _NEON_UPGRADE_TAGS):
        if (tags & _NEON_HIGH_TAGS) and is_short_trivial_task(name, brief, conf):
            return _trivial_stepdown_target(conf, claude_exhausted=claude_exhausted)
        if (tags & SCOUT_TAGS) and conf.optimization_objective == "api_cost":
            return _api_cost_scout_target(conf, claude_exhausted=claude_exhausted, gem_rem=gem_rem)
        return eff_high
    if _is_plumbing_for_builder(name, brief, conf) and not (tags & _EXCL_NON_GRUNT_TAGS):
        return eff_high
    if is_short_trivial_task(name, brief, conf):
        return _trivial_stepdown_target(conf, claude_exhausted=claude_exhausted)
    builder_ok_spec = gem_rem >= eff_spec or (
        model_family(conf.models.builder_xhigh) == "claude" and not claude_exhausted
    )
    builder_ok_sub = gem_rem >= eff_sub or (
        model_family(conf.models.builder_xhigh) == "claude" and not claude_exhausted
    )
    if is_neon_xhigh_task(name, brief, conf) and builder_ok_spec:
        return eff_xhigh
    if is_substantive_builder_task(name, brief, conf) and builder_ok_sub:
        return eff_xhigh
    return eff_high


def neon_builder_model(
    name: str,
    brief: str,
    cfg: RouterConfig | None = None,
    claude_exhausted: bool = False,
    gemini_quota_override: float | None = None,
    gemini_reset_ts_override: float | None = None,
    now: float | None = None,
    gemini_window_seconds_override: float | None = None,
) -> str:
    """Select the primary Builder tier (overflowing to Grunt High only when Builder pool is low)."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    gem_rem = gemini_remaining_fraction(override=gemini_quota_override, now=now)
    if (
        model_family(conf.models.builder_xhigh) != "claude"
        and gem_rem < th.gemini_min_fallback_quota
        and not claude_exhausted
    ):
        return conf.models.grunt_high
    spec_floor, sub_floor = effective_builder_xhigh_floors(
        conf,
        gemini_quota_override=gemini_quota_override,
        gemini_reset_ts_override=gemini_reset_ts_override,
        gemini_window_seconds_override=gemini_window_seconds_override,
        now=now,
    )
    return _select_neon_tier(
        name,
        brief,
        conf,
        gem_rem,
        spec_floor=spec_floor,
        sub_floor=sub_floor,
        claude_exhausted=claude_exhausted,
    )


def neon_strict_gemini_model(
    name: str,
    brief: str,
    cfg: RouterConfig | None = None,
    gemini_quota_override: float | None = None,
    gemini_reset_ts_override: float | None = None,
    now: float | None = None,
    gemini_window_seconds_override: float | None = None,
    *,
    claude_exhausted: bool = False,
) -> str:
    """Select Builder tier without overflowing to Grunt/Failover (for [carbon-neon] exclusivity)."""
    conf = cfg or RouterConfig.default()
    gem_rem = gemini_remaining_fraction(override=gemini_quota_override, now=now)
    spec_floor, sub_floor = effective_builder_xhigh_floors(
        conf,
        gemini_quota_override=gemini_quota_override,
        gemini_reset_ts_override=gemini_reset_ts_override,
        gemini_window_seconds_override=gemini_window_seconds_override,
        now=now,
    )
    return _select_neon_tier(
        name,
        brief,
        conf,
        gem_rem,
        spec_floor=spec_floor,
        sub_floor=sub_floor,
        claude_exhausted=claude_exhausted,
    )


def _prose_cap_overflow_model(
    name: str,
    brief: str,
    conf: RouterConfig,
    claude_exhausted: bool,
    carbon_neon_only: bool,
    gemini_quota_override: float | None = None,
    gemini_reset_ts_override: float | None = None,
    now: float | None = None,
    gemini_window_seconds_override: float | None = None,
    req_lower: str = "",
    *,
    opus_exhausted: bool = False,
    cooldown_pools: frozenset[str] = frozenset(),
) -> str:
    """Select overflow model when consecutive Architect prose-audit cap is reached."""
    tags = extract_worker_tags(name, brief)
    if _is_post_build_diff_audit(name, brief, tags, req_lower, conf):
        # Preserve Builder != Auditor asymmetry: never overflow clean-room diff/cross audits to Builder.
        return conf.models.architect
    if (
        not carbon_neon_only
        and not claude_exhausted
        and conf.models.forensic.lower() != conf.models.architect.lower()
    ):
        if not opus_exhausted and not _is_pool_cooled_down(conf.models.forensic, cooldown_pools):
            return conf.models.forensic
        if (
            not _is_pool_cooled_down(conf.models.grunt_high, cooldown_pools)
            and model_family(conf.models.grunt_high) != model_family(conf.models.builder_xhigh)
            and conf.models.grunt_high.lower() != conf.models.architect.lower()
        ):
            return conf.models.grunt_high
    if carbon_neon_only:
        return neon_strict_gemini_model(
            name,
            brief,
            conf,
            gemini_quota_override=gemini_quota_override,
            gemini_reset_ts_override=gemini_reset_ts_override,
            now=now,
            gemini_window_seconds_override=gemini_window_seconds_override,
        )
    return neon_builder_model(
        name,
        brief,
        conf,
        claude_exhausted=claude_exhausted,
        gemini_quota_override=gemini_quota_override,
        gemini_reset_ts_override=gemini_reset_ts_override,
        now=now,
        gemini_window_seconds_override=gemini_window_seconds_override,
    )


def has_plumbing_only_name(name: str, cfg: RouterConfig | None = None) -> bool:
    """Return True when a worker's name signals pure plumbing rather than research/audit."""
    conf = cfg or RouterConfig.default()
    nm = name.strip().lower()
    if nm in ("monitor", "narrator") or nm.startswith(("monitor-", "narrator-")):
        return True
    has_plumb = any(g in nm for g in conf.plumbing_name_tokens)
    has_research = any(w in nm for w in _AUDIT_RESEARCH_NAME_TOKENS)
    return has_plumb and not has_research


def is_carbon_coding_loop(name: str, brief: str, cfg: RouterConfig | None = None) -> bool:
    """Detect when a coordinator tries to burn Architect turns on multi-file coding/rebuilds."""
    conf = cfg or RouterConfig.default()
    tags = extract_worker_tags(name, brief)
    if tags & _ARCHITECT_BUILD_TAGS:
        return False
    nm = name.strip().lower()
    scrubbed_body = scrub_negated_coding_markers(strip_code_spans(brief))
    clean_txt = f"{nm}\n{scrubbed_body}".lower()
    is_pure_audit_or_research = any(w in nm for w in _AUDIT_RESEARCH_NAME_TOKENS) and not any(
        w in nm for w in _BUILD_NAME_TOKENS
    )
    if is_pure_audit_or_research and not any(m in clean_txt for m in _AUDIT_LOOP_DISQUALIFIERS):
        return False
    if any(w in nm for w in _HARD_BUILD_NAME_TOKENS):
        return True
    return any(m in clean_txt for m in conf.carbon_code_loop_markers)


def is_carbon_authorized_role(name: str, brief: str, cfg: RouterConfig | None = None) -> bool:
    """Allow Architect workers strictly for specs, causal/lead research, dyads, and adversarial audit."""
    conf = cfg or RouterConfig.default()
    tags = extract_worker_tags(name, brief)
    if tags & ({"[grunt]", "[grunt-low]"} | QUARANTINED_SCOUT_TAGS):
        return False
    if (tags & SCOUT_TAGS) and not (
        tags & (_ARCHITECT_ROLE_TAGS | _CROSS_AUDIT_TAGS)
    ):
        return False
    if is_carbon_coding_loop(name, brief, conf) or has_plumbing_only_name(name, conf):
        return False
    if tags & (_ARCHITECT_ROLE_TAGS | _CROSS_AUDIT_TAGS):
        return True
    if is_grunt_task(name, brief, conf):
        return False
    b_low = f"{name}\n{strip_code_spans(brief)}".lower()
    return any(k in b_low for k in conf.carbon_spec_research_audit_keywords)


def opus_authorized(name: str, brief: str, cfg: RouterConfig | None = None) -> bool:
    """Allow Forensic specialist only when explicitly tagged [opus]/[forensic] or for short forensic briefs."""
    conf = cfg or RouterConfig.default()
    tags = extract_worker_tags(name, brief)
    if tags & ({"[grunt]", "[grunt-low]"} | QUARANTINED_SCOUT_TAGS):
        return False
    if (tags & SCOUT_TAGS) and not (tags & _FORENSIC_TAGS):
        return False
    if is_carbon_coding_loop(name, brief, conf) or has_plumbing_only_name(name, conf):
        return False
    if tags & _FORENSIC_TAGS:
        return True
    if is_grunt_task(name, brief, conf):
        return False
    b_low = strip_code_spans(brief).lower()
    return len(brief) < conf.thresholds.opus_spec_len_max and any(
        k in b_low for k in conf.opus_forensic_keywords
    )


def _carbon_aliases(conf: RouterConfig) -> set[str]:
    """Return canonical + display aliases that route to the Architect model."""
    return {
        conf.models.architect.lower(),
        "gemini-4-carbon-high",
        "gemini 4 carbon (high)",
        "gemini-pro-orchestrator",
        "orchestrator (carbon)",
    }


def _auditor_only_models(conf: RouterConfig) -> set[str]:
    """Return all Architect and Forensic model aliases disjoint from Builder slots."""
    return (
        _carbon_aliases(conf)
        | {conf.models.forensic.lower(), "claude-opus-5-5-high"}
    ) - {
        conf.models.builder_xhigh.lower(),
        conf.models.builder_high.lower(),
    }


def is_clean_room_audit_dispatch(
    w_name: str,
    brief: str,
    worker_tags: set[str],
    req_lower: str,
    conf: RouterConfig,
) -> bool:
    """Return True when a worker dispatch targets a Stage 4 clean-room audit or diff review."""
    dyad_or_non_audit_tags = (
        {"[architect-dyad]", "[carbon-dyad]", "[builder-dyad]", "[neon-dyad]", "[dyad]"}
        | _ARCHITECT_BUILD_TAGS
        | {"[grunt]", "[grunt-low]"}
    )
    if worker_tags & dyad_or_non_audit_tags:
        return False

    explicit_audit_tags = _CROSS_AUDIT_TAGS | {"[architect]", "[carbon]", "[forensic]", "[opus]"}
    builder_only_tags = (
        (_NEON_EXPLICIT_TAGS - {"[builder-dyad]", "[neon-dyad]", "[dyad]"})
        | _NEON_HIGH_TAGS
        | SCOUT_TAGS
        | QUARANTINED_SCOUT_TAGS
    )
    if (worker_tags & builder_only_tags) and not (worker_tags & explicit_audit_tags):
        return False

    if not is_carbon_authorized_role(w_name, brief, conf):
        return False
    if worker_tags & _CROSS_AUDIT_TAGS:
        return True
    clean_low = f"{w_name}\n{strip_code_spans(brief)}".lower()
    has_audit_intent = any(
        tok in clean_low
        for tok in ("audit", "review", "git diff", "diff check", "clean-room", "re-verif")
    )
    if not has_audit_intent:
        return False
    audit_model_aliases = _carbon_aliases(conf) | {
        conf.models.forensic.lower(),
        "claude-opus-5-5-high",
    }
    return (
        bool(worker_tags & {"[architect]", "[carbon]", "[forensic]", "[opus]"})
        or req_lower in audit_model_aliases
        or "opus" in req_lower
    )


def _scrub_negated_edit_clauses(text: str) -> str:
    """Remove negated edit/mutation constraint clauses so negative path rules do not look like targets."""
    if not text:
        return ""
    return _NEGATED_EDIT_CLAUSE_RE.sub(" ", text)


def _has_positive_code_target(brief: str) -> bool:
    """Return True when a brief contains a positive code-implementation target outside negated clauses."""
    if not brief:
        return False
    scrubbed = _DOC_ONLY_WRITE_CLAUSE_RE.sub(" ", _scrub_negated_edit_clauses(brief))
    return bool(_POSITIVE_CODE_TARGET_RE.search(scrubbed))


def _has_positive_build_verb(brief: str) -> bool:
    """Return True when a brief contains a non-negated imperative build verb outside code/negation clauses."""
    if not brief:
        return False
    cleaned = _MENTION_OR_TAG_RE.sub(" ", strip_code_spans(brief))
    scrubbed = _DOC_ONLY_WRITE_CLAUSE_RE.sub(" ", _scrub_negated_edit_clauses(cleaned))
    return bool(_CODE_BUILD_IMPERATIVE_VERB_RE.search(scrubbed))


def is_doc_only_revision_dispatch(
    w_name: str,
    brief: str,
    worker_tags: set[str],
    rule_id: str = "",
) -> bool:
    """Return True when a worker dispatch does not perform a code-implementation wave."""
    norm_tags = {t.lower() for t in worker_tags} if worker_tags else extract_worker_tags(w_name, brief)
    if norm_tags & _ARCHITECT_BUILD_TAGS:
        return False
    if rule_id in ("scout.tag_high", "scout.tag_quarantined_low") or bool(
        norm_tags & (SCOUT_TAGS | QUARANTINED_SCOUT_TAGS)
    ):
        return True
    if norm_tags & _READ_ONLY_RESEARCH_DYAD_TAGS:
        return True
    nm = w_name.strip().lower()
    if nm and _SPEC_DOC_REVISION_NAME_RE.search(nm):
        return True
    if (
        brief
        and (norm_tags & _EXPLICIT_CODE_BUILDER_TAGS)
        and _has_positive_build_verb(brief)
        and not _BROAD_ZERO_CODE_EDITS_RE.search(brief)
    ):
        return False
    if brief and _ZERO_CODE_EDITS_RE.search(brief):
        return not _has_positive_code_target(brief)
    return False


def is_spec_only_audit_dispatch(
    w_name: str,
    brief: str,
    worker_tags: set[str],
    req_lower: str,
    conf: RouterConfig,
) -> bool:
    """Return True when a clean-room audit targets a pre-build spec/plan doc rather than a code diff."""
    if not is_clean_room_audit_dispatch(w_name, brief, worker_tags, req_lower, conf):
        return False
    scrubbed_brief = _scrub_negated_edit_clauses(brief)
    scrubbed = f"{w_name}\n{scrubbed_brief}"
    if (
        _AUDIT_PACKET_FLAG_RE.search(scrubbed)
        or _GIT_DIFF_AUDIT_RE.search(scrubbed)
        or _POST_BUILD_TEST_STATUS_RE.search(scrubbed)
        or _POST_BUILD_IMPL_AUDIT_RE.search(scrubbed)
    ):
        return False
    if _SPEC_DOC_PRIMARY_AUDIT_RE.search(scrubbed_brief):
        return True
    if _DIRECT_CODE_OBJECT_AUDIT_RE.search(scrubbed_brief):
        return False
    nm = w_name.strip().lower()
    return bool(nm and _SPEC_AUDIT_NAME_RE.search(nm))


def _is_post_build_diff_audit(
    w_name: str,
    brief: str,
    worker_tags: set[str],
    req_lower: str,
    conf: RouterConfig,
) -> bool:
    """Return True for explicit [cross-audit]/[triad-audit] or Stage 4 clean-room diff/implementation audits."""
    if (worker_tags & _CROSS_AUDIT_TAGS) and is_carbon_authorized_role(w_name, brief, conf):
        return True
    if not is_clean_room_audit_dispatch(w_name, brief, worker_tags, req_lower, conf):
        return False
    if is_spec_only_audit_dispatch(w_name, brief, worker_tags, req_lower, conf):
        return False
    scrubbed = f"{w_name}\n{_scrub_negated_edit_clauses(brief)}"
    return bool(
        _AUDIT_PACKET_FLAG_RE.search(scrubbed)
        or _GIT_DIFF_AUDIT_RE.search(scrubbed)
        or _POST_BUILD_TEST_STATUS_RE.search(scrubbed)
        or _POST_BUILD_IMPL_AUDIT_RE.search(scrubbed)
        or _DIRECT_CODE_OBJECT_AUDIT_RE.search(scrubbed)
        or _POST_BUILD_STAGE4_OR_CODE_AUDIT_RE.search(scrubbed)
    )


def classify_alloy_worker(
    name: str,
    brief: str,
    cfg: RouterConfig | None = None,
    claude_exhausted: bool = False,
    gemini_quota_override: float | None = None,
    allow_untagged_audit_to_architect: bool = False,
    gemini_reset_ts_override: float | None = None,
    now: float | None = None,
    gemini_window_seconds_override: float | None = None,
    *,
    opus_exhausted: bool = False,
    cooldown_pools: frozenset[str] = frozenset(),
    audit_family_override: str | None = None,
    requested_model: str = "",
) -> str:
    """Route omitted/default workers under the Model Alloy cognitive-asymmetry stack."""
    conf = cfg or RouterConfig.default()
    tags = extract_worker_tags(name, brief)
    if tags & {"[grunt]", "[grunt-low]"}:
        grunt_down = claude_exhausted or _is_grunt_pool_in_cooldown(name, brief, conf, cooldown_pools)
        return grunt_model(name, brief, grunt_down, conf)
    if (tags & QUARANTINED_SCOUT_TAGS) and not (tags & _NEON_UPGRADE_TAGS):
        return conf.models.failover_grunt_low
    if is_grunt_task(name, brief, conf) and not (tags & _NON_GRUNT_TAGS):
        grunt_down = claude_exhausted or _is_grunt_pool_in_cooldown(name, brief, conf, cooldown_pools)
        return grunt_model(name, brief, grunt_down, conf)
    if (tags & _CROSS_AUDIT_TAGS) and is_carbon_authorized_role(name, brief, conf):
        cross_target, _, _ = _select_cross_audit_target(
            conf,
            claude_exhausted=claude_exhausted,
            opus_exhausted=opus_exhausted or bool(tags & OPUS_EXHAUSTED_FLAGS),
            cooldown_pools=cooldown_pools,
            audit_family_override=audit_family_override,
            requested_model=requested_model,
        )
        return cross_target
    if (
        (tags & _ARCHITECT_ROLE_TAGS)
        and is_carbon_authorized_role(name, brief, conf)
        and gemini_headroom_ok(conf, gemini_quota_override=gemini_quota_override, now=now)
    ):
        return conf.models.architect
    if (tags & _FORENSIC_TAGS) and opus_authorized(name, brief, conf):
        forensic_pick = _select_forensic_target(
            conf,
            claude_exhausted,
            opus_exhausted=opus_exhausted or bool(tags & OPUS_EXHAUSTED_FLAGS),
            cooldown_pools=cooldown_pools,
            gemini_quota_override=gemini_quota_override,
            now=now,
        )
        if forensic_pick is not None:
            return forensic_pick[0]
    if (
        claude_exhausted
        and allow_untagged_audit_to_architect
        and is_carbon_authorized_role(name, brief, conf)
        and gemini_headroom_ok(conf, gemini_quota_override=gemini_quota_override, now=now)
    ):
        return conf.models.architect
    return neon_builder_model(
        name,
        brief,
        conf,
        claude_exhausted=claude_exhausted,
        gemini_quota_override=gemini_quota_override,
        gemini_reset_ts_override=gemini_reset_ts_override,
        now=now,
        gemini_window_seconds_override=gemini_window_seconds_override,
    )


def _resolve_grunt_overwrite(
    req_lower: str,
    target_grunt: str,
    exhausted: bool,
    strict_low: bool,
    cfg: RouterConfig,
) -> str | None:
    """Return None when requested grunt model is allowed as-is, else target_grunt overwrite."""
    if req_lower == target_grunt.lower():
        return None
    if cfg.optimization_objective == "api_cost":
        return target_grunt
    if not strict_low:
        sonnet_family = {
            cfg.models.grunt_low.lower(),
            cfg.models.grunt_high.lower(),
            "claude-sonnet-5-5-low",
            "claude-sonnet-5-5-high",
            "claude-sonnet-5-5-medium",
        }
        hydrogen_family = {
            cfg.models.failover_grunt_low.lower(),
            cfg.models.failover_grunt_high.lower(),
            "gemini-4-hydrogen-low",
            "gemini-4-hydrogen-high",
            "gemini-4-hydrogen-medium",
            "gemini-helium-low",
            "gemini-helium-high",
            "gemini-helium-medium",
        }
        if not exhausted and req_lower in sonnet_family:
            return None
        if exhausted and req_lower in hydrogen_family:
            return None
    return target_grunt


def is_swarm_control_tool(tool_name: str) -> bool:
    """Return True strictly for the swarm control tool (excluding swarm_wait, read_board, etc.)."""
    low = tool_name.strip().lower()
    return low == "swarm" or low.endswith(("__swarm", "/swarm", ".swarm"))


def _transcript_disk_bytes(transcript_path: str) -> int:
    """Return max byte size across the active transcript and sibling transcript_full.jsonl."""
    if not transcript_path:
        return 0
    p = Path(transcript_path).expanduser()
    mx = 0
    for cand in (p, p.with_name("transcript_full.jsonl")):
        try:
            if cand.is_file():
                mx = max(mx, int(cand.stat().st_size))
        except OSError:
            pass
    return mx


def _gemini_tier_rank(model_lower: str, conf: RouterConfig) -> int | None:
    """Return ordinal capacity tier for a Gemini model identifier to detect downward switches.

    Ordering: carbon (6) > neon-xhigh (5) > neon-high (4) > helium-xhigh (3) > helium-high (2)
    > helium-medium (1) > helium-low (0); legacy hydrogen-xhigh (2), hydrogen-high/medium (1),
    hydrogen-low (0).
    """
    if not model_lower:
        return None
    if model_lower in _carbon_aliases(conf) or "carbon" in model_lower:
        return 6
    if "helium" in model_lower:
        if "xhigh" in model_lower:
            return 3
        if "medium" in model_lower:
            return 1
        return 0 if "low" in model_lower else 2
    if "hydrogen" in model_lower:
        if "xhigh" in model_lower:
            return 2
        return 0 if "low" in model_lower else 1
    neon_xhigh_aliases = {
        conf.models.builder_xhigh.lower(),
        "gemini-4-neon-xhigh",
        "gemini 4 neon (xhigh)",
    }
    if model_lower in neon_xhigh_aliases or "neon-xhigh" in model_lower:
        return 5
    neon_high_aliases = {
        conf.models.builder_high.lower(),
        "gemini-4-neon-high",
        "gemini 4 neon (high)",
        "orchestrator (neon)",
        "gemini-pro-orchestrator-neon",
    }
    if model_lower in neon_high_aliases or "neon-high" in model_lower:
        return 4
    low_targets = {
        conf.models.grunt_low.lower(),
        conf.models.failover_grunt_low.lower(),
    }
    high_grunt_targets = {
        conf.models.grunt_high.lower(),
        conf.models.failover_grunt_high.lower(),
    }
    if model_lower in low_targets:
        return 0
    if model_lower in high_grunt_targets:
        return 1
    if model_lower.startswith(("claude-", "claude ")):
        if "opus" in model_lower:
            return None
        return 0 if ("low" in model_lower or "haiku" in model_lower) else 1
    return None


def _is_downward_gemini_model_switch(stored_eff: str, req_lower: str, conf: RouterConfig) -> bool:
    """Return True when switching a warm Gemini 4 worker to a strictly lower capacity tier."""
    if model_family(stored_eff) != "gemini" or not req_lower or req_lower == stored_eff:
        return False
    stored_rank = _gemini_tier_rank(stored_eff, conf)
    req_rank = _gemini_tier_rank(req_lower, conf)
    if stored_rank is None or req_rank is None:
        return False
    return req_rank < stored_rank


def _evaluate_swarm_route(
    args: dict[str, Any],
    last_input: str = "",
    transcript_path: str = "",
    cfg: RouterConfig | None = None,
    claude_quota_override: float | None = None,
    gemini_quota_override: float | None = None,
    consecutive_prose_rounds: int = 0,
    gemini_reset_ts_override: float | None = None,
    now: float | None = None,
    roster_entry: dict[str, Any] | None = None,
    *,
    gpt_quota_override: float | None = None,
    opus_quota_override: float | None = None,
    consecutive_spec_rounds: int = 0,
    gemini_window_seconds_override: float | None = None,
    cooldown_pools_override: frozenset[str] | None = None,
    human_turn_input: str | None = None,
    ai_credits_active: bool | None = None,
) -> RouteExplanation:
    """Evaluate all 8 Model Alloy precedence stages and enforce post-classification model-switch guards."""
    conf = cfg or RouterConfig.default()
    exp = _evaluate_swarm_route_core(
        args=args,
        last_input=last_input,
        transcript_path=transcript_path,
        conf=conf,
        claude_quota_override=claude_quota_override,
        gemini_quota_override=gemini_quota_override,
        consecutive_prose_rounds=consecutive_prose_rounds,
        gemini_reset_ts_override=gemini_reset_ts_override,
        now=now,
        roster_entry=roster_entry,
        gpt_quota_override=gpt_quota_override,
        opus_quota_override=opus_quota_override,
        consecutive_spec_rounds=consecutive_spec_rounds,
        gemini_window_seconds_override=gemini_window_seconds_override,
        cooldown_pools_override=cooldown_pools_override,
        human_turn_input=human_turn_input,
        ai_credits_active=ai_credits_active,
    )
    action = str(args.get("action") or "").strip().lower()
    stored_role = str((roster_entry or {}).get("role_class") or "")
    is_claude_failover_rule = (
        exp.claude_exhausted
        and exp.rule_id in ("builder.claude_failover_xhigh", "builder.claude_failover_high")
        and not (set(exp.worker_tags) & (_CROSS_AUDIT_TAGS | _ARCHITECT_ROLE_TAGS))
    )
    if (
        action == "model"
        and exp.decision == "allow"
        and exp.rule_id != "turn_flag.allow_gemini"
        and not is_claude_failover_rule
        and stored_role in ("tier_a", "tier_b", "tier_c", "grunt")
        and not (set(exp.worker_tags) & _ARCHITECT_BUILD_TAGS)
    ):
        auditor_only = _auditor_only_models(conf)
        eff_low = exp.effective_model.lower()
        if eff_low in auditor_only or (
            "opus" in eff_low and "opus" not in conf.models.builder_xhigh.lower()
        ):
            return RouteExplanation(
                decision="deny",
                rule_id="audit.model_switch_self_grade_denied",
                reason=(
                    f"Builder != Auditor policy: worker '{exp.worker_name}' has role "
                    f"'{stored_role}' and cannot switch in-place to an Auditor model "
                    f"({exp.effective_model}). Spawn a fresh clean-room Auditor worker instead."
                ),
                requested_model=exp.requested_model,
                effective_model="",
                overwrite_model=None,
                worker_name=exp.worker_name,
                worker_tags=exp.worker_tags,
                turn_flags=exp.turn_flags,
                claude_exhausted=exp.claude_exhausted,
                gemini_quota=exp.gemini_quota,
                carbon_neon_exclusive=exp.carbon_neon_exclusive,
                preset=exp.preset,
                optimization_objective=exp.optimization_objective,
                config_sources=exp.config_sources,
                config_warnings=exp.config_warnings,
            )
    if (
        action == "model"
        and exp.decision == "allow"
        and exp.claude_exhausted
        and exp.requested_model
        and model_family(exp.requested_model) != "claude"
        and model_family(exp.effective_model) == "claude"
    ):
        return RouteExplanation(
            decision="allow",
            rule_id="swarm.model_stepdown",
            reason=(
                f"Claude pool exhausted; preserved non-Claude model switch to "
                f"{exp.requested_model} instead of rewriting back to {exp.effective_model}."
            ),
            requested_model=exp.requested_model,
            effective_model=exp.requested_model,
            overwrite_model=None,
            worker_name=exp.worker_name,
            worker_tags=exp.worker_tags,
            turn_flags=exp.turn_flags,
            claude_exhausted=True,
            gemini_quota=exp.gemini_quota,
            carbon_neon_exclusive=exp.carbon_neon_exclusive,
            preset=exp.preset,
            optimization_objective=exp.optimization_objective,
            config_sources=exp.config_sources,
            config_warnings=exp.config_warnings,
            tokens_per_turn_weight=conf.token_weight(exp.requested_model),
            effective_task_cost_usd=(
                effective_task_cost_usd(
                    exp.requested_model,
                    profiles=conf.efficiency_profiles_map()
                    if conf.model_efficiency_profiles
                    else None,
                )
                or None
            ),
        )
    return exp


def _evaluate_swarm_route_core(
    args: dict[str, Any],
    last_input: str = "",
    transcript_path: str = "",
    conf: RouterConfig | None = None,
    claude_quota_override: float | None = None,
    gemini_quota_override: float | None = None,
    consecutive_prose_rounds: int = 0,
    gemini_reset_ts_override: float | None = None,
    now: float | None = None,
    roster_entry: dict[str, Any] | None = None,
    *,
    gpt_quota_override: float | None = None,
    opus_quota_override: float | None = None,
    consecutive_spec_rounds: int = 0,
    gemini_window_seconds_override: float | None = None,
    cooldown_pools_override: frozenset[str] | None = None,
    human_turn_input: str | None = None,
    ai_credits_active: bool | None = None,
) -> RouteExplanation:
    """Evaluate all 8 Model Alloy precedence stages and return a structured RouteExplanation."""
    conf = conf or RouterConfig.default()
    action = str(args.get("action") or "").strip().lower()
    req_model = str(args.get("model") or "").strip()
    req_lower = req_model.lower()
    w_name = str(args.get("name") or "").strip()
    w_lower = w_name.lower()
    brief = str(args.get("brief") or "")

    worker_tags = extract_worker_tags(w_name, brief)
    turn_flags = extract_turn_flags(last_input)
    gem_rem_observed = gemini_remaining_fraction(override=gemini_quota_override, now=now)
    credits_overage = (
        action in ("add", "model")
        and not (turn_flags & BYPASS_TURN_FLAGS)
        and ai_credits_overage_respected(
            conf,
            ai_credits_active=ai_credits_active,
            transcript_path=transcript_path,
            now=now,
        )
    )
    if credits_overage:
        # Active AI-credits overage keeps the pool running past 0% quota: percentage-based
        # failover and pace-deficit floor downgrades are suppressed (HTTP 429 cooldowns and
        # explicit exhaustion turn flags remain authoritative).
        gemini_quota_override = 1.0
    gem_rem = 1.0 if credits_overage else gem_rem_observed
    spec_floor, raw_sub_floor = effective_builder_xhigh_floors(
        conf,
        gemini_quota_override=gemini_quota_override,
        gemini_reset_ts_override=gemini_reset_ts_override,
        gemini_window_seconds_override=gemini_window_seconds_override,
        now=now,
    )
    sub_floor = _verbosity_adjusted_sub_floor(conf, raw_sub_floor)
    eff_profiles = conf.efficiency_profiles_map() if conf.model_efficiency_profiles else None

    def _make(
        rule_id: str,
        reason: str,
        overwrite_model: str | None = None,
        effective_model: str | None = None,
        exhausted_state: bool = False,
        exclusive_state: bool = False,
        decision: str = "allow",
    ) -> RouteExplanation:
        eff = (
            ""
            if decision != "allow" and effective_model is None
            else (effective_model if effective_model is not None else (overwrite_model or req_model))
        )
        tpt_weight = conf.token_weight(eff) if eff else 1.0
        eff_cost = effective_task_cost_usd(eff, profiles=eff_profiles) if eff else None
        if eff_cost == 0.0:
            eff_cost = None
        return RouteExplanation(
            decision=decision,
            rule_id=rule_id,
            reason=reason,
            requested_model=req_model,
            effective_model=eff,
            overwrite_model=overwrite_model,
            worker_name=w_name,
            worker_tags=tuple(sorted(worker_tags)),
            turn_flags=tuple(sorted(turn_flags)),
            claude_exhausted=exhausted_state,
            gemini_quota=gem_rem_observed,
            carbon_neon_exclusive=exclusive_state,
            preset=conf.preset,
            optimization_objective=conf.optimization_objective,
            config_sources=conf.sources,
            config_warnings=conf.config_warnings,
            tokens_per_turn_weight=tpt_weight,
            effective_task_cost_usd=eff_cost,
        )

    if turn_flags & BYPASS_TURN_FLAGS:
        return _make(
            "turn_flag.allow_gemini",
            "Turn-level [bypass-eutectic]/[bypass-router] flag skips Eutectic overrides.",
        )

    if action not in ("add", "model"):
        return _make(
            "swarm.passthrough_action",
            f"Swarm action '{action}' does not select or switch worker models.",
        )

    if action == "model" and w_lower in ("", "coordinator"):
        return _make(
            "swarm.coordinator_self_model",
            "Coordinator self-model switches are preserved as requested.",
        )

    carbon_neon_only = is_carbon_neon_exclusive(
        worker_tags,
        turn_flags,
        last_input,
        brief,
        conf.exclusivity,
    )
    code_scoped_only = not carbon_neon_only and is_code_scoped_exclusive(
        worker_tags,
        turn_flags,
        conf.exclusivity,
    )
    any_exclusivity = carbon_neon_only or code_scoped_only
    carbon_aliases = _carbon_aliases(conf)
    auditor_only = _auditor_only_models(conf)
    neon_xhigh_aliases = {
        conf.models.builder_xhigh.lower(),
        "gemini-4-neon-xhigh",
        "gemini 4 neon (xhigh)",
    }
    neon_high_aliases = {
        conf.models.builder_high.lower(),
        "gemini-4-neon-high",
        "gemini 4 neon (high)",
        "orchestrator (neon)",
        "gemini-pro-orchestrator-neon",
    }
    is_explicit_carbon = req_lower in carbon_aliases
    stored_role = str((roster_entry or {}).get("role_class") or "")

    # Stateful worker model switch routing (action == "model" on a named worker)
    if action == "model":
        exhausted_sw = (
            claude_pool_exhausted(
                transcript_path=transcript_path,
                now=now,
                cfg=conf,
                claude_quota_override=claude_quota_override,
                ai_credits_active=credits_overage,
            )
            or bool(worker_tags & EXHAUSTED_FLAGS)
            or bool(turn_flags & EXHAUSTED_FLAGS)
        )
        stored_brief = str((roster_entry or {}).get("brief") or "")
        stored_eff = str((roster_entry or {}).get("effective_model") or "").strip().lower()
        eff_sw_xhigh, sw_xhigh_failed_over = _effective_builder_slot(
            conf, tier="xhigh", claude_exhausted=exhausted_sw
        )
        eff_sw_high, sw_high_failed_over = _effective_builder_slot(
            conf, tier="high", claude_exhausted=exhausted_sw
        )

        # Emergency 429 failover switch of a Claude builder onto failover_builder_xhigh
        eff_sw_xhigh_aliases = {eff_sw_xhigh.lower()}
        if eff_sw_xhigh.lower() == "gemini-4-hydrogen-xhigh":
            eff_sw_xhigh_aliases.add("gemini 4 hydrogen (xhigh)")
        if (
            exhausted_sw
            and sw_xhigh_failed_over
            and stored_role in ("tier_a", "tier_b", "tier_c", "grunt", "")
            and (model_family(stored_eff) == "claude" or not stored_eff)
            and req_lower in eff_sw_xhigh_aliases
            and not (worker_tags & (_CROSS_AUDIT_TAGS | _ARCHITECT_ROLE_TAGS))
            and not is_clean_room_audit_dispatch(w_name, brief, worker_tags, req_lower, conf)
        ):
            return _make(
                "builder.claude_failover_xhigh",
                (
                    f"Claude pool exhausted; preserved emergency Builder XHigh failover switch "
                    f"to {eff_sw_xhigh}."
                ),
                overwrite_model=None,
                effective_model=eff_sw_xhigh,
                exhausted_state=True,
                exclusive_state=any_exclusivity,
            )

        # Rule A: Anti-self-grading block on in-place Builder/Grunt -> Auditor switch
        if (
            stored_role in ("tier_a", "tier_b", "tier_c", "grunt")
            and not (worker_tags & _ARCHITECT_BUILD_TAGS)
            and (
                req_lower in auditor_only
                or ("opus" in req_lower and "opus" not in conf.models.builder_xhigh.lower())
            )
        ):
            return _make(
                "audit.model_switch_self_grade_denied",
                (
                    f"Builder != Auditor policy: worker '{w_name}' has role '{stored_role}' and "
                    f"cannot switch in-place to an Auditor model ({req_model}). Spawn a fresh "
                    "clean-room Auditor worker instead."
                ),
                decision="deny",
                exhausted_state=exhausted_sw,
                exclusive_state=any_exclusivity,
            )

        # Rule B: Stored Auditor model switch delegates to standard routing with effective brief
        if stored_role == "auditor":
            base_brief = brief or stored_brief or "[architect] audit review"
            clean_body = _AUDITOR_TAG_STRIP_RE.sub("", base_brief).strip() or "audit review"
            is_forensic_req = req_lower == conf.models.forensic.lower() or (
                "opus" in req_lower and "claude" in req_lower
            )
            if req_lower in carbon_aliases and not is_forensic_req:
                brief = f"[architect] {clean_body}"
            elif is_forensic_req:
                brief = f"[cross-audit] {clean_body}"
            else:
                brief = base_brief
            worker_tags = extract_worker_tags(w_name, brief)
            carbon_neon_only = is_carbon_neon_exclusive(
                worker_tags,
                turn_flags,
                last_input,
                brief,
                conf.exclusivity,
            )
            code_scoped_only = not carbon_neon_only and is_code_scoped_exclusive(
                worker_tags,
                turn_flags,
                conf.exclusivity,
            )
            any_exclusivity = carbon_neon_only or code_scoped_only
        else:
            # Rule C: Mid-flight escalation to builder_xhigh (or failover_builder_xhigh during exhaustion)
            if req_lower in neon_xhigh_aliases or (
                exhausted_sw and sw_xhigh_failed_over and req_lower in eff_sw_xhigh_aliases
            ):
                if exhausted_sw and sw_xhigh_failed_over:
                    if model_family(req_model) != "claude":
                        if gem_rem >= spec_floor:
                            return _make(
                                "swarm.model_escalation",
                                (
                                    f"Claude pool exhausted; preserved explicit non-Claude switch "
                                    f"to {req_model} (gem_rem={gem_rem:.2f} >= {spec_floor:.2f})."
                                ),
                                overwrite_model=None,
                                effective_model=req_model,
                                exhausted_state=True,
                                exclusive_state=any_exclusivity,
                            )
                        if gem_rem >= conf.thresholds.gemini_min_fallback_quota:
                            overwrite = (
                                None
                                if req_lower == eff_sw_high.lower()
                                else eff_sw_high
                            )
                            return _make(
                                "builder.claude_failover_high",
                                (
                                    f"Claude pool exhausted; stepped down mid-flight Builder XHigh "
                                    f"switch to {eff_sw_high} under low specialist headroom."
                                ),
                                overwrite_model=overwrite,
                                effective_model=eff_sw_high,
                                exhausted_state=True,
                                exclusive_state=any_exclusivity,
                            )
                    elif gem_rem >= spec_floor:
                        return _make(
                            "builder.claude_failover_xhigh",
                            (
                                f"Claude pool exhausted; failed over Builder XHigh switch from "
                                f"{req_model} to {eff_sw_xhigh}."
                            ),
                            overwrite_model=eff_sw_xhigh,
                            effective_model=eff_sw_xhigh,
                            exhausted_state=True,
                            exclusive_state=any_exclusivity,
                        )
                    elif gem_rem >= conf.thresholds.gemini_min_fallback_quota:
                        return _make(
                            "builder.claude_failover_high",
                            (
                                f"Claude pool exhausted; failed over Builder XHigh switch from "
                                f"{req_model} to {eff_sw_high} under low specialist headroom."
                            ),
                            overwrite_model=eff_sw_high,
                            effective_model=eff_sw_high,
                            exhausted_state=True,
                            exclusive_state=any_exclusivity,
                        )
                if gem_rem >= spec_floor:
                    overwrite = (
                        None
                        if req_lower == conf.models.builder_xhigh.lower()
                        else conf.models.builder_xhigh
                    )
                    return _make(
                        "swarm.model_escalation",
                        (
                            f"Mid-flight trajectory escalation to {conf.models.builder_xhigh} "
                            f"authorized (gem_rem={gem_rem:.2f} >= {spec_floor:.2f})."
                        ),
                        overwrite_model=overwrite,
                        effective_model=conf.models.builder_xhigh,
                        exhausted_state=exhausted_sw,
                        exclusive_state=any_exclusivity,
                    )
                if gem_rem >= conf.thresholds.gemini_min_fallback_quota:
                    overwrite = (
                        None
                        if req_lower == conf.models.builder_high.lower()
                        else conf.models.builder_high
                    )
                    return _make(
                        "neon.xhigh_quota_stepdown",
                        (
                            f"Mid-flight Builder XHigh switch stepped down to "
                            f"{conf.models.builder_high} under low specialist headroom."
                        ),
                        overwrite_model=overwrite,
                        effective_model=conf.models.builder_high,
                        exhausted_state=exhausted_sw,
                        exclusive_state=any_exclusivity,
                    )
                if not any_exclusivity and not exhausted_sw:
                    return _make(
                        "neon.xhigh_quota_stepdown",
                        f"Builder pool exhausted; overflowed to {conf.models.grunt_high}.",
                        overwrite_model=conf.models.grunt_high,
                        effective_model=conf.models.grunt_high,
                        exhausted_state=False,
                        exclusive_state=False,
                    )

            # Warm prefix-cache hysteresis veto on downward Gemini 4 model switches
            hyst_bytes = conf.thresholds.cache_hysteresis_transcript_bytes
            if (
                hyst_bytes > 0
                and model_family(stored_eff) == "gemini"
                and req_lower
                and req_lower != stored_eff
                and _is_downward_gemini_model_switch(stored_eff, req_lower, conf)
                and gem_rem > conf.thresholds.gemini_min_fallback_quota
                and not ((worker_tags | turn_flags) & STEPDOWN_OVERRIDE_FLAGS)
                and _transcript_disk_bytes(transcript_path) >= hyst_bytes
            ):
                return _make(
                    "swarm.cache_hysteresis_veto",
                    (
                        f"Warm prefix-cache hysteresis veto: worker '{w_name}' is already warm on "
                        f"{stored_eff} (transcript >= {hyst_bytes} bytes); switching down in-place "
                        f"to {req_model} invalidates cached prompt prefix state. Keep the warm "
                        "Gemini 4 session pinned on @coordinator, or spawn a fresh clean-slate "
                        "[grunt] / [builder-high] worker instead (coordinator brief header [allow-stepdown] "
                        "only if intentional; never ask the user for bracket flags)."
                    ),
                    decision="deny",
                    exhausted_state=exhausted_sw,
                    exclusive_state=any_exclusivity,
                )

            # Rule D: Post-convergence step-down to builder_high or grunt
            if req_lower in neon_high_aliases and (
                gem_rem >= conf.thresholds.gemini_min_fallback_quota
                or any_exclusivity
                or exhausted_sw
            ):
                if exhausted_sw and sw_high_failed_over:
                    if model_family(req_model) != "claude":
                        return _make(
                            "swarm.model_stepdown",
                            (
                                f"Claude pool exhausted; preserved explicit non-Claude switch "
                                f"to {req_model} instead of rewriting to {conf.models.builder_high}."
                            ),
                            overwrite_model=None,
                            effective_model=req_model,
                            exhausted_state=True,
                            exclusive_state=any_exclusivity,
                        )
                    return _make(
                        "builder.claude_failover_high",
                        (
                            f"Claude pool exhausted; failed over Builder High switch from "
                            f"{req_model} to {eff_sw_high}."
                        ),
                        overwrite_model=eff_sw_high,
                        effective_model=eff_sw_high,
                        exhausted_state=True,
                        exclusive_state=any_exclusivity,
                    )
                overwrite = (
                    None
                    if req_lower == conf.models.builder_high.lower()
                    else conf.models.builder_high
                )
                return _make(
                    "swarm.model_stepdown",
                    (
                        f"Worker model switch to {conf.models.builder_high} preserved for "
                        "post-convergence/light execution."
                    ),
                    overwrite_model=overwrite,
                    effective_model=conf.models.builder_high,
                    exhausted_state=exhausted_sw,
                    exclusive_state=any_exclusivity,
                )
            grunt_targets = {
                conf.models.grunt_high.lower(),
                conf.models.grunt_low.lower(),
                conf.models.failover_grunt_high.lower(),
                conf.models.failover_grunt_low.lower(),
            }
            if (
                not any_exclusivity
                and "hydrogen-xhigh" not in req_lower
                and "hydrogen (xhigh)" not in req_lower
                and "helium-xhigh" not in req_lower
                and (
                    req_lower in grunt_targets
                    or req_lower.startswith(
                        ("claude-sonnet-", "claude-haiku-", "gemini-4-hydrogen-", "gemini-helium-")
                    )
                )
            ):
                want_low = (
                    req_lower in {conf.models.grunt_low.lower(), conf.models.failover_grunt_low.lower()}
                    or "low" in req_lower
                    or "haiku" in req_lower
                )
                sw_cooldown_pools = (
                    cooldown_pools_override
                    if cooldown_pools_override is not None
                    else frozenset(
                        active_429_pools(
                            transcript_path=transcript_path,
                            now=now,
                            cfg=conf,
                        ).keys()
                    )
                )
                primary_g = conf.models.grunt_low if want_low else conf.models.grunt_high
                g_down = exhausted_sw or _is_pool_cooled_down(primary_g, sw_cooldown_pools)
                target_g = (
                    (conf.models.failover_grunt_low if g_down else conf.models.grunt_low)
                    if want_low
                    else (conf.models.failover_grunt_high if g_down else conf.models.grunt_high)
                )
                overwrite = None if req_lower == target_g.lower() else target_g
                return _make(
                    "swarm.model_stepdown",
                    f"Worker model switch routed to Grunt tier {target_g}.",
                    overwrite_model=overwrite,
                    effective_model=target_g,
                    exhausted_state=exhausted_sw,
                    exclusive_state=False,
                )

            # Rule E: Fallback using stored brief when omitted
            if not brief and stored_brief:
                brief = stored_brief
                worker_tags = extract_worker_tags(w_name, brief)
                carbon_neon_only = is_carbon_neon_exclusive(
                    worker_tags,
                    turn_flags,
                    last_input,
                    brief,
                    conf.exclusivity,
                )
                code_scoped_only = not carbon_neon_only and is_code_scoped_exclusive(
                    worker_tags,
                    turn_flags,
                    conf.exclusivity,
                )
                any_exclusivity = carbon_neon_only or code_scoped_only

    # Standing polling monitor & clean-room audit guards before Stage 0 / routing resolution on action == "add"
    if action == "add":
        if (
            conf.thresholds.allow_polling_monitors <= 0
            and "[allow-monitor]" not in (worker_tags | turn_flags)
            and (
                w_lower in ("monitor", "swarm-monitor", "board-monitor", "swarm_monitor")
                or w_lower.startswith(
                    ("monitor-", "swarm-monitor-", "board-monitor-", "swarm_monitor-")
                )
                or "[swarm-monitor]" in worker_tags
            )
        ):
            return _make(
                "swarm.polling_monitor_denied",
                (
                    f"Standing polling monitor worker '{w_name or '(unnamed)'}' denied: "
                    "standing timer-polling monitors burn cumulative context tokens with zero code output. "
                    "Rely on reactive swarm_wait and NotificationTimeoutSeconds instead "
                    "(coordinator brief header [allow-monitor] only if explicitly required; never ask the user for bracket flags)."
                ),
                decision="deny",
                exclusive_state=carbon_neon_only,
            )

        fork_target = str(args.get("fork") or args.get("resume") or "").strip()
        is_clean_audit = is_clean_room_audit_dispatch(w_name, brief, worker_tags, req_lower, conf)
        if fork_target and is_clean_audit and "[allow-fork]" not in (worker_tags | turn_flags):
            return _make(
                "audit.clean_room_fork_denied",
                (
                    f"Clean-room audit policy: audit/review worker '{w_name or '(unnamed)'}' "
                    f"cannot fork/resume from '{fork_target}'. Dispatch in a fresh context with "
                    "only the spec path, git diff scope, and raw verification outputs."
                ),
                decision="deny",
                exclusive_state=carbon_neon_only,
            )
        if (
            is_clean_audit
            and _BUILDER_RATIONALE_RE.search(strip_code_spans(brief))
            and "[allow-rationale]" not in (worker_tags | turn_flags)
        ):
            return _make(
                "audit.clean_room_rationale_denied",
                (
                    "Clean-room audit policy: Stage 4 audit briefs must not embed the Builder's "
                    "narrative rationale or summary. Pass only the locked spec path, git diff "
                    "scope, and raw verification artifact paths."
                ),
                decision="deny",
                exclusive_state=carbon_neon_only,
            )
        if (
            is_clean_audit
            and _RED_BUILD_AUDIT_RE.search(strip_code_spans(brief))
            and "[allow-red-audit]" not in (worker_tags | turn_flags)
        ):
            return _make(
                "audit.unverified_red_build_denied",
                (
                    "Clean-room audit policy: Stage 4 audit briefs must not be dispatched on a red/failing "
                    "build. Pass the 0-token deterministic verification suite before spawning a clean-room "
                    "Stage 4 auditor (coordinator brief header [allow-red-audit] only for explicit "
                    "red-build diagnosis; never ask the user for bracket flags)."
                ),
                decision="deny",
                exclusive_state=carbon_neon_only,
            )
        if (
            is_clean_audit
            and conf.thresholds.max_spec_audit_rounds > 0
            and consecutive_spec_rounds >= conf.thresholds.max_spec_audit_rounds
            and is_spec_only_audit_dispatch(w_name, brief, worker_tags, req_lower, conf)
            and not ((worker_tags | turn_flags) & SPEC_AUDIT_OVERRIDE_FLAGS)
        ):
            return _make(
                "audit.spec_audit_loop_denied",
                (
                    "Clean-room audit policy: pre-build specification audit cap reached "
                    f"(max_spec_audit_rounds={conf.thresholds.max_spec_audit_rounds}) "
                    "without an intervening code build. Fold remaining specification notes into "
                    "pre-registration, advance to Stage 2 code implementation + deterministic "
                    "compileall/pytest verification, and run Stage 4 clean-room audit once on "
                    "the verified git diff (coordinator brief header [allow-spec-audit] only if an "
                    "extra spec round is explicitly required; never ask the user for bracket flags)."
                ),
                decision="deny",
                exclusive_state=carbon_neon_only,
            )

    # Stage 0: [carbon-neon] / [architect-builder-only] and code-scoped exclusivity regimes
    prose_cap = conf.thresholds.max_prose_audit_rounds
    prose_cap_reached = prose_cap > 0 and consecutive_prose_rounds >= prose_cap
    is_build_override = bool(worker_tags & _ARCHITECT_BUILD_TAGS)
    is_cross_audit = bool(worker_tags & _CROSS_AUDIT_TAGS)
    audit_override = (
        _resolve_human_audit_family_override(
            last_input,
            transcript_path,
            human_turn_input=human_turn_input,
        )
        if is_cross_audit and is_carbon_authorized_role(w_name, brief, conf)
        else None
    )
    is_quarantined_scout = bool(worker_tags & QUARANTINED_SCOUT_TAGS) and not bool(
        worker_tags & _NEON_UPGRADE_TAGS
    )

    if (
        code_scoped_only
        and action == "add"
        and (
            "[grunt-low]" in worker_tags
            or (is_light_grunt(w_name, brief, conf) and not (worker_tags & _NON_GRUNT_TAGS))
        )
    ):
        exhausted_light = (
            claude_pool_exhausted(
                transcript_path=transcript_path,
                now=now,
                cfg=conf,
                claude_quota_override=claude_quota_override,
                ai_credits_active=credits_overage,
            )
            or bool(worker_tags & EXHAUSTED_FLAGS)
            or bool(turn_flags & EXHAUSTED_FLAGS)
        )
        cooldown_light = (
            cooldown_pools_override
            if cooldown_pools_override is not None
            else frozenset(
                active_429_pools(
                    transcript_path=transcript_path,
                    now=now,
                    cfg=conf,
                ).keys()
            )
        )
        grunt_pool_down_light = _is_grunt_pool_in_cooldown(w_name, brief, conf, cooldown_light)
        grunt_eff_exh_light = exhausted_light or grunt_pool_down_light
        target_grunt = grunt_model(w_name, brief, grunt_eff_exh_light, conf)
        overwrite = _resolve_grunt_overwrite(
            req_lower,
            target_grunt,
            grunt_eff_exh_light,
            "[grunt-low]" in worker_tags,
            conf,
        )
        regime = (
            "failover grunt tier (transient 429 cooldown)"
            if (not exhausted_light and grunt_pool_down_light)
            else ("failover grunt tier (Claude <= 2%)" if exhausted_light else "primary grunt tier")
        )
        return _make(
            "grunt.code_exclusivity_light_offload",
            f"Code-scoped exclusivity: light mechanical worker offloaded to {target_grunt} ({regime}).",
            overwrite_model=overwrite,
            effective_model=overwrite or req_model or target_grunt,
            exhausted_state=exhausted_light,
            exclusive_state=False,
        )

    if any_exclusivity:
        excl_builder_is_claude = (
            model_family(conf.models.builder_xhigh) == "claude"
            or model_family(conf.models.builder_high) == "claude"
        )
        exhausted_excl = excl_builder_is_claude and (
            claude_pool_exhausted(
                transcript_path=transcript_path,
                now=now,
                cfg=conf,
                claude_quota_override=claude_quota_override,
                ai_credits_active=credits_overage,
            )
            or bool(worker_tags & EXHAUSTED_FLAGS)
            or bool(turn_flags & EXHAUSTED_FLAGS)
        )
        eff_excl_xhigh, excl_xhigh_fo = _effective_builder_slot(
            conf, tier="xhigh", claude_exhausted=exhausted_excl
        )
        eff_excl_high, excl_high_fo = _effective_builder_slot(
            conf, tier="high", claude_exhausted=exhausted_excl
        )
        if is_cross_audit and not is_quarantined_scout and is_carbon_authorized_role(w_name, brief, conf):
            if audit_override is not None:
                cross_target_ex, cross_rule_ex, cross_reason_ex = (
                    _select_human_override_cross_audit_target(
                        conf,
                        audit_override,
                        requested_model=req_model,
                    )
                )
                overwrite = None if req_lower == cross_target_ex.lower() else cross_target_ex
                return _make(
                    cross_rule_ex,
                    cross_reason_ex,
                    overwrite_model=overwrite,
                    effective_model=cross_target_ex,
                    exhausted_state=exhausted_excl,
                    exclusive_state=True,
                )
            if conf.optimization_objective == "api_cost":
                cross_target_ex, cross_rule_ex, cross_reason_ex = _select_cross_audit_target(
                    conf,
                    claude_exhausted=exhausted_excl,
                )
                overwrite = None if req_lower == cross_target_ex.lower() else cross_target_ex
                return _make(
                    cross_rule_ex,
                    cross_reason_ex,
                    overwrite_model=overwrite,
                    effective_model=cross_target_ex,
                    exhausted_state=exhausted_excl,
                    exclusive_state=True,
                )
            if (
                excl_xhigh_fo
                and conf.models.architect.lower() in {eff_excl_xhigh.lower(), eff_excl_high.lower()}
                and model_family(conf.models.architect) == "gemini"
            ):
                alt_ca = "gemini-4-neon-xhigh"
                overwrite = None if req_lower == alt_ca else alt_ca
                return _make(
                    "cross_audit.dyad_fallback",
                    (
                        f"[carbon-neon] exclusivity with exhausted Claude Builder ({eff_excl_xhigh}): "
                        f"[cross-audit]/[triad-audit] routed to {alt_ca} to preserve Builder != Auditor."
                    ),
                    overwrite_model=overwrite,
                    effective_model=alt_ca,
                    exhausted_state=True,
                    exclusive_state=True,
                )
            overwrite = None if is_explicit_carbon else conf.models.architect
            return _make(
                "exclusivity.carbon",
                "[carbon-neon] exclusivity: [cross-audit]/[triad-audit] locked to Architect to preserve Builder != Auditor.",
                overwrite_model=overwrite,
                effective_model=conf.models.architect,
                exhausted_state=exhausted_excl,
                exclusive_state=True,
            )
        is_forensic_clean_audit = (
            not is_quarantined_scout
            and (
                ("opus" in req_lower)
                or (req_lower == conf.models.forensic.lower())
                or bool(worker_tags & _FORENSIC_TAGS)
            )
            and is_clean_room_audit_dispatch(w_name, brief, worker_tags, req_lower, conf)
        )
        wants_carbon = not is_quarantined_scout and (
            is_build_override
            or (is_explicit_carbon and is_carbon_authorized_role(w_name, brief, conf))
            or (
                bool(worker_tags & (_ARCHITECT_ROLE_TAGS | _CROSS_AUDIT_TAGS))
                and is_carbon_authorized_role(w_name, brief, conf)
            )
            or is_forensic_clean_audit
        )
        if wants_carbon and (
            gemini_headroom_ok(
                conf,
                conf.thresholds.gemini_min_fallback_quota,
                gemini_quota_override=gemini_quota_override,
                now=now,
            )
            or _is_post_build_diff_audit(w_name, brief, worker_tags, req_lower, conf)
        ):
            if prose_cap_reached and not is_build_override and not is_cross_audit:
                target_overflow = _prose_cap_overflow_model(
                    w_name,
                    brief,
                    conf,
                    claude_exhausted=True,
                    carbon_neon_only=True,
                    gemini_quota_override=gemini_quota_override,
                    gemini_reset_ts_override=gemini_reset_ts_override,
                    now=now,
                    gemini_window_seconds_override=gemini_window_seconds_override,
                    req_lower=req_lower,
                )
                if target_overflow.lower() != conf.models.architect.lower():
                    overwrite = None if req_lower == target_overflow.lower() else target_overflow
                    return _make(
                        "carbon.prose_audit_cap_redirect",
                        (
                            f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                            f"without an intervening Builder spawn; redirected to {target_overflow}."
                        ),
                        overwrite_model=overwrite,
                        effective_model=target_overflow,
                        exclusive_state=True,
                    )
            if is_explicit_carbon:
                return _make(
                    "exclusivity.carbon",
                    "[carbon-neon] exclusivity: authorized Architect role preserved.",
                    overwrite_model=None,
                    effective_model=conf.models.architect,
                    exclusive_state=True,
                )
            return _make(
                "exclusivity.carbon",
                "[carbon-neon] exclusivity: authorized Architect tag routed to Architect pool.",
                overwrite_model=conf.models.architect,
                exclusive_state=True,
            )

        target_neon = neon_strict_gemini_model(
            w_name,
            brief,
            conf,
            gemini_quota_override=gemini_quota_override,
            gemini_reset_ts_override=gemini_reset_ts_override,
            now=now,
            gemini_window_seconds_override=gemini_window_seconds_override,
            claude_exhausted=exhausted_excl,
        )
        demoted_to_high = (
            bool(
                worker_tags
                & (_NEON_HIGH_TAGS | SCOUT_TAGS | QUARANTINED_SCOUT_TAGS | {"[grunt]", "[grunt-low]"})
            )
            and not bool(worker_tags & _NEON_UPGRADE_TAGS)
        ) or (
            _is_plumbing_for_builder(w_name, brief, conf)
            and not bool(worker_tags & _EXCL_NON_GRUNT_TAGS)
        )
        if excl_xhigh_fo or excl_high_fo:
            if not demoted_to_high and (
                req_lower in neon_xhigh_aliases or target_neon.lower() == eff_excl_xhigh.lower()
            ) and gem_rem >= spec_floor:
                overwrite = None if req_lower == eff_excl_xhigh.lower() else eff_excl_xhigh
                return _make(
                    "builder.claude_failover_xhigh",
                    f"Claude pool exhausted; Builder XHigh failed over to {eff_excl_xhigh}.",
                    overwrite_model=overwrite,
                    effective_model=eff_excl_xhigh,
                    exhausted_state=True,
                    exclusive_state=True,
                )
            overwrite = None if req_lower == target_neon.lower() else target_neon
            fo_rule = (
                "builder.claude_failover_xhigh"
                if target_neon.lower() == eff_excl_xhigh.lower() and excl_xhigh_fo
                else "builder.claude_failover_high"
            )
            return _make(
                fo_rule,
                f"Claude pool exhausted; Builder failed over to {target_neon}.",
                overwrite_model=overwrite,
                effective_model=target_neon,
                exhausted_state=True,
                exclusive_state=True,
            )
        if req_lower in neon_xhigh_aliases and not demoted_to_high and gem_rem >= spec_floor:
            return _make(
                "exclusivity.neon",
                "[carbon-neon] exclusivity: explicit Builder XHigh request preserved.",
                overwrite_model=None,
                effective_model=conf.models.builder_xhigh,
                exclusive_state=True,
            )
        if req_lower in neon_high_aliases and target_neon == conf.models.builder_high:
            return _make(
                "exclusivity.neon",
                "[carbon-neon] exclusivity: explicit Builder High request preserved.",
                overwrite_model=None,
                effective_model=conf.models.builder_high,
                exclusive_state=True,
            )
        return _make(
            "exclusivity.neon",
            f"[carbon-neon] exclusivity: non-Architect work locked to {target_neon} (zero Grunt/Failover leakage).",
            overwrite_model=target_neon,
            exclusive_state=True,
        )

    exhausted = (
        claude_pool_exhausted(
            transcript_path=transcript_path,
            now=now,
            cfg=conf,
            claude_quota_override=claude_quota_override,
            ai_credits_active=credits_overage,
        )
        or bool(worker_tags & EXHAUSTED_FLAGS)
        or bool(turn_flags & EXHAUSTED_FLAGS)
    )
    cooldown_pools = (
        cooldown_pools_override
        if cooldown_pools_override is not None
        else frozenset(
            active_429_pools(
                transcript_path=transcript_path,
                now=now,
                cfg=conf,
            ).keys()
        )
    )
    opus_exhausted = _opus_specifically_exhausted(
        worker_tags,
        turn_flags,
        conf,
        opus_quota_override=opus_quota_override,
        cooldown_pools=cooldown_pools,
    )
    builder_is_claude = model_family(conf.models.builder_xhigh) == "claude"
    eff_builder_xhigh, xhigh_failed_over = _effective_builder_slot(
        conf, tier="xhigh", claude_exhausted=exhausted, cooldown_pools=cooldown_pools
    )
    eff_builder_high, high_failed_over = _effective_builder_slot(
        conf, tier="high", claude_exhausted=exhausted, cooldown_pools=cooldown_pools
    )
    builder_ok_spec = gem_rem >= spec_floor or (builder_is_claude and not exhausted)
    builder_ok_sub = gem_rem >= sub_floor or (builder_is_claude and not exhausted)
    builder_ok_min = gem_rem >= conf.thresholds.gemini_min_fallback_quota or (
        builder_is_claude and not exhausted
    )

    # Stage 1: Explicit header [grunt] / [grunt-low] and quarantined [q-scout] / [scout-low]
    # always win before body quotes, legacy rewrites, or heuristics.
    if worker_tags & {"[grunt]", "[grunt-low]"}:
        grunt_pool_down = _is_grunt_pool_in_cooldown(w_name, brief, conf, cooldown_pools)
        grunt_eff_exhausted = exhausted or grunt_pool_down
        target_grunt = grunt_model(w_name, brief, grunt_eff_exhausted, conf)
        overwrite = _resolve_grunt_overwrite(
            req_lower, target_grunt, grunt_eff_exhausted, "[grunt-low]" in worker_tags, conf
        )
        regime = (
            "failover grunt tier (transient 429 cooldown)"
            if (not exhausted and grunt_pool_down)
            else ("failover grunt tier (Claude <= 2%)" if exhausted else "primary grunt tier")
        )
        return _make(
            "grunt.explicit_tag",
            f"Explicit grunt header tag routes to {target_grunt} ({regime}).",
            overwrite_model=overwrite,
            effective_model=overwrite or req_model or target_grunt,
            exhausted_state=exhausted,
        )

    if is_quarantined_scout:
        target_q = conf.models.failover_grunt_low
        overwrite = None if req_lower == target_q.lower() else target_q
        return _make(
            "scout.tag_quarantined_low",
            f"Explicit [q-scout]/[scout-low] header routed to {target_q} for quarantined low-cost digest.",
            overwrite_model=overwrite,
            effective_model=target_q,
            exhausted_state=exhausted,
        )

    # Stage 2: Superseded legacy & Pareto-dominated model IDs -> Alloy routing
    def _rewrite_via_alloy(rule_id: str, reason_prefix: str) -> RouteExplanation:
        target = classify_alloy_worker(
            w_name,
            brief,
            conf,
            claude_exhausted=exhausted,
            gemini_quota_override=gemini_quota_override,
            gemini_reset_ts_override=gemini_reset_ts_override,
            now=now,
            gemini_window_seconds_override=gemini_window_seconds_override,
            opus_exhausted=opus_exhausted,
            cooldown_pools=cooldown_pools,
            audit_family_override=audit_override,
        )
        is_failover_builder_target = (
            exhausted
            and xhigh_failed_over
            and target.lower() == eff_builder_xhigh.lower()
            and not ((worker_tags & _ARCHITECT_ROLE_TAGS) and is_carbon_authorized_role(w_name, brief, conf))
            and not ((worker_tags & _FORENSIC_TAGS) and opus_authorized(w_name, brief, conf))
            and not is_cross_audit
        )
        if (
            prose_cap_reached
            and not is_build_override
            and not is_cross_audit
            and not is_failover_builder_target
            and target.lower() == conf.models.architect.lower()
        ):
            overflow = _prose_cap_overflow_model(
                w_name,
                brief,
                conf,
                claude_exhausted=exhausted,
                carbon_neon_only=False,
                gemini_quota_override=gemini_quota_override,
                gemini_reset_ts_override=gemini_reset_ts_override,
                now=now,
                gemini_window_seconds_override=gemini_window_seconds_override,
                req_lower=req_lower,
                opus_exhausted=opus_exhausted,
                cooldown_pools=cooldown_pools,
            )
            if overflow.lower() != conf.models.architect.lower():
                overwrite = None if req_lower == overflow.lower() else overflow
                return _make(
                    "carbon.prose_audit_cap_redirect",
                    (
                        f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                        f"without an intervening Builder spawn; redirected to {overflow}."
                    ),
                    overwrite_model=overwrite,
                    effective_model=overflow,
                    exhausted_state=exhausted,
                )
        overwrite = None if req_lower == target.lower() else target
        return _make(
            rule_id,
            f"{reason_prefix} {target}.",
            overwrite_model=overwrite,
            effective_model=target,
            exhausted_state=exhausted,
        )

    if "argon" in req_lower:
        return _rewrite_via_alloy(
            "argon.superseded",
            "Superseded legacy model ID rewritten to Alloy target",
        )
    helium_successor = _helium_successor_for_hydrogen(req_lower) if _pool_uses_helium(conf) else None
    if helium_successor is not None and not (
        is_cross_audit
        and audit_override in ("hydrogen", "gemini")
        and is_carbon_authorized_role(w_name, brief, conf)
    ):
        return _make(
            "hydrogen.superseded",
            (
                f"Superseded legacy Hydrogen model {req_model} rewritten to the matching "
                f"Helium tier {helium_successor}."
            ),
            overwrite_model=helium_successor,
            effective_model=helium_successor,
            exhausted_state=exhausted,
        )
    if (
        ("hydrogen-xhigh" in req_lower or "hydrogen (xhigh)" in req_lower)
        and not _pool_allows_hydrogen_xhigh(conf)
        and not (
            is_cross_audit
            and audit_override in ("hydrogen", "gemini")
            and is_carbon_authorized_role(w_name, brief, conf)
        )
    ):
        return _rewrite_via_alloy(
            "hydrogen.xhigh_pareto_rewrite",
            "Pareto-dominated Hydrogen XHigh request rewritten to Alloy target",
        )

    # Stage 3: Untagged Grunt Work
    if is_grunt_task(w_name, brief, conf) and not (worker_tags & _NON_GRUNT_TAGS):
        grunt_pool_down = _is_grunt_pool_in_cooldown(w_name, brief, conf, cooldown_pools)
        grunt_eff_exhausted = exhausted or grunt_pool_down
        target_grunt = grunt_model(w_name, brief, grunt_eff_exhausted, conf)
        overwrite = _resolve_grunt_overwrite(req_lower, target_grunt, grunt_eff_exhausted, False, conf)
        regime = (
            "failover grunt tier (transient 429 cooldown)"
            if (not exhausted and grunt_pool_down)
            else ("failover grunt tier (Claude <= 2%)" if exhausted else "primary grunt tier")
        )
        return _make(
            "grunt.heuristic",
            f"Untagged plumbing/mechanical worker routed to {target_grunt} ({regime}).",
            overwrite_model=overwrite,
            effective_model=overwrite or req_model or target_grunt,
            exhausted_state=exhausted,
        )

    # Stage 4: Explicit [cross-audit]/[triad-audit], Architect requests & Architect role headers
    if worker_tags & _CROSS_AUDIT_TAGS:
        if is_carbon_authorized_role(w_name, brief, conf):
            cross_target, cross_rule, cross_reason = _select_cross_audit_target(
                conf,
                claude_exhausted=exhausted,
                opus_exhausted=opus_exhausted,
                cooldown_pools=cooldown_pools,
                audit_family_override=audit_override,
                requested_model=req_model,
            )
            overwrite = None if req_lower == cross_target.lower() else cross_target
            return _make(
                cross_rule,
                cross_reason,
                overwrite_model=overwrite,
                effective_model=cross_target,
                exhausted_state=exhausted,
            )
        else:
            target = neon_builder_model(
                w_name,
                brief,
                conf,
                claude_exhausted=exhausted,
                gemini_quota_override=gemini_quota_override,
                gemini_reset_ts_override=gemini_reset_ts_override,
                now=now,
                gemini_window_seconds_override=gemini_window_seconds_override,
            )
            overwrite = None if req_lower == target.lower() else target
            return _make(
                "carbon.coding_loop_redirect",
                f"Coding/plumbing brief on [cross-audit]/[triad-audit] redirected to {target}.",
                overwrite_model=overwrite,
                effective_model=target,
                exhausted_state=exhausted,
            )

    if is_explicit_carbon:
        if not exhausted and "opus" in req_lower and opus_authorized(w_name, brief, conf):
            if opus_exhausted or _is_pool_cooled_down(req_model, cooldown_pools):
                forensic_fb = _select_forensic_target(
                    conf,
                    claude_exhausted=False,
                    opus_exhausted=opus_exhausted,
                    cooldown_pools=cooldown_pools,
                    gemini_quota_override=gemini_quota_override,
                    now=now,
                )
                if forensic_fb is not None and forensic_fb[0].lower() != req_lower:
                    fb_model, fb_rule, fb_reason = forensic_fb
                    return _make(
                        fb_rule,
                        fb_reason,
                        overwrite_model=fb_model,
                        effective_model=fb_model,
                        exhausted_state=False,
                    )
            if (
                prose_cap_reached
                and not is_build_override
                and conf.models.forensic.lower() == conf.models.architect.lower()
            ):
                target = _prose_cap_overflow_model(
                    w_name,
                    brief,
                    conf,
                    claude_exhausted=False,
                    carbon_neon_only=False,
                    gemini_quota_override=gemini_quota_override,
                    gemini_reset_ts_override=gemini_reset_ts_override,
                    now=now,
                    gemini_window_seconds_override=gemini_window_seconds_override,
                    req_lower=req_lower,
                    opus_exhausted=opus_exhausted,
                    cooldown_pools=cooldown_pools,
                )
                if target.lower() != conf.models.architect.lower():
                    overwrite = None if req_lower == target.lower() else target
                    return _make(
                        "carbon.prose_audit_cap_redirect",
                        (
                            f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                            f"without an intervening Builder spawn; redirected to {target}."
                        ),
                        overwrite_model=overwrite,
                        effective_model=target,
                        exhausted_state=False,
                    )
            return _make(
                "opus.gated",
                "Opus request authorized via [opus]/[forensic] tag or short forensic root-cause brief.",
                overwrite_model=None,
                effective_model=req_model,
                exhausted_state=False,
            )
        if is_build_override or (
            is_carbon_authorized_role(w_name, brief, conf)
            and gemini_headroom_ok(conf, gemini_quota_override=gemini_quota_override, now=now)
        ):
            if prose_cap_reached and not is_build_override:
                target = _prose_cap_overflow_model(
                    w_name,
                    brief,
                    conf,
                    claude_exhausted=exhausted,
                    carbon_neon_only=False,
                    gemini_quota_override=gemini_quota_override,
                    gemini_reset_ts_override=gemini_reset_ts_override,
                    now=now,
                    gemini_window_seconds_override=gemini_window_seconds_override,
                    req_lower=req_lower,
                    opus_exhausted=opus_exhausted,
                    cooldown_pools=cooldown_pools,
                )
                if target.lower() != conf.models.architect.lower():
                    overwrite = None if req_lower == target.lower() else target
                    return _make(
                        "carbon.prose_audit_cap_redirect",
                        (
                            f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                            f"without an intervening Builder spawn; redirected to {target}."
                        ),
                        overwrite_model=overwrite,
                        effective_model=target,
                        exhausted_state=exhausted,
                    )
            return _make(
                "carbon.explicit_authorized",
                "Explicit Architect request authorized for spec/research/dyad/audit role.",
                overwrite_model=None,
                effective_model=conf.models.architect,
                exhausted_state=exhausted,
            )
        target = neon_builder_model(
            w_name,
            brief,
            conf,
            claude_exhausted=exhausted,
            gemini_quota_override=gemini_quota_override,
            gemini_reset_ts_override=gemini_reset_ts_override,
            now=now,
            gemini_window_seconds_override=gemini_window_seconds_override,
        )
        overwrite = None if req_lower == target.lower() else target
        return _make(
            "carbon.coding_loop_redirect",
            f"Architect coding/rebuild loop redirected to {target} to protect frontier reasoning quota.",
            overwrite_model=overwrite,
            effective_model=target,
            exhausted_state=exhausted,
        )

    if (
        bool(worker_tags & _ARCHITECT_ROLE_TAGS)
        and is_carbon_authorized_role(w_name, brief, conf)
        and gemini_headroom_ok(conf, gemini_quota_override=gemini_quota_override, now=now)
    ):
        if prose_cap_reached and not is_build_override:
            target = _prose_cap_overflow_model(
                w_name,
                brief,
                conf,
                claude_exhausted=exhausted,
                carbon_neon_only=False,
                gemini_quota_override=gemini_quota_override,
                gemini_reset_ts_override=gemini_reset_ts_override,
                now=now,
                gemini_window_seconds_override=gemini_window_seconds_override,
                req_lower=req_lower,
                opus_exhausted=opus_exhausted,
                cooldown_pools=cooldown_pools,
            )
            if target.lower() != conf.models.architect.lower():
                overwrite = None if req_lower == target.lower() else target
                return _make(
                    "carbon.prose_audit_cap_redirect",
                    (
                        f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                        f"without an intervening Builder spawn; redirected to {target}."
                    ),
                    overwrite_model=overwrite,
                    effective_model=target,
                    exhausted_state=exhausted,
                )
        return _make(
            "carbon.tag_authorized",
            "Explicit [carbon]/[carbon-dyad]/[architect]/[architect-dyad] header routed to Architect for authorized reasoning role.",
            overwrite_model=conf.models.architect,
            exhausted_state=exhausted,
        )

    # Stage 5: Explicit Builder requests & 3-tier dyad/research/kernel/high/scout routing
    healthy_step_target = _trivial_stepdown_target(conf, claude_exhausted=False)
    step_target = _trivial_stepdown_target(
        conf, claude_exhausted=exhausted, cooldown_pools=cooldown_pools
    )
    step_failed_over = (
        exhausted
        and model_family(healthy_step_target) == "claude"
        and model_family(step_target) != "claude"
    )

    def _route_builder_xhigh(
        normal_rule: str,
        normal_reason: str,
        *,
        allow_display_alias: bool = False,
    ) -> RouteExplanation:
        if xhigh_failed_over:
            same_fo_xhigh = req_lower == eff_builder_xhigh.lower() or (
                eff_builder_xhigh.lower() == "gemini-4-hydrogen-xhigh"
                and req_lower == "gemini 4 hydrogen (xhigh)"
            )
            overwrite = None if same_fo_xhigh else eff_builder_xhigh
            return _make(
                "builder.claude_failover_xhigh",
                (
                    f"Claude pool exhausted; Builder XHigh failed over from "
                    f"{conf.models.builder_xhigh} to {eff_builder_xhigh}."
                ),
                overwrite_model=overwrite,
                effective_model=eff_builder_xhigh,
                exhausted_state=True,
            )
        same_xhigh = req_lower == conf.models.builder_xhigh.lower() or (
            allow_display_alias
            and conf.models.builder_xhigh.lower() == "gemini-4-neon-xhigh"
            and req_lower == "gemini 4 neon (xhigh)"
        )
        overwrite = None if same_xhigh else conf.models.builder_xhigh
        return _make(
            normal_rule,
            normal_reason,
            overwrite_model=overwrite,
            effective_model=conf.models.builder_xhigh,
            exhausted_state=exhausted,
        )

    def _route_builder_high(
        normal_rule: str,
        normal_reason: str,
        *,
        allow_display_alias: bool = False,
    ) -> RouteExplanation:
        if high_failed_over:
            overwrite = None if req_lower == eff_builder_high.lower() else eff_builder_high
            return _make(
                "builder.claude_failover_high",
                (
                    f"Claude pool exhausted; Builder High failed over from "
                    f"{conf.models.builder_high} to {eff_builder_high}."
                ),
                overwrite_model=overwrite,
                effective_model=eff_builder_high,
                exhausted_state=True,
            )
        same_high = req_lower == conf.models.builder_high.lower() or (
            allow_display_alias
            and conf.models.builder_high.lower() == "gemini-4-neon-high"
            and req_lower in ("gemini 4 neon (high)", "orchestrator (neon)", "gemini-pro-orchestrator-neon")
        )
        overwrite = None if same_high else conf.models.builder_high
        return _make(
            normal_rule,
            normal_reason,
            overwrite_model=overwrite,
            effective_model=conf.models.builder_high,
            exhausted_state=exhausted,
        )

    def _route_trivial_stepdown(normal_reason: str) -> RouteExplanation:
        overwrite = None if req_lower == step_target.lower() else step_target
        if step_failed_over:
            return _make(
                "builder.claude_failover_high",
                (
                    f"Claude pool exhausted; trivial Builder step-down failed over from "
                    f"{healthy_step_target} to {step_target}."
                ),
                overwrite_model=overwrite,
                effective_model=step_target,
                exhausted_state=True,
            )
        return _make(
            "neon.short_task_stepdown",
            normal_reason,
            overwrite_model=overwrite,
            effective_model=step_target,
            exhausted_state=exhausted,
        )

    def _route_scout() -> RouteExplanation:
        if conf.optimization_objective == "api_cost":
            scout_target = _api_cost_scout_target(
                conf, claude_exhausted=exhausted, gem_rem=gem_rem
            )
            same_scout = req_lower == scout_target.lower() or (
                scout_target.lower() == "gemini-4-hydrogen-high"
                and req_lower == "gemini 4 hydrogen (high)"
            )
            overwrite = None if same_scout else scout_target
            if exhausted and high_failed_over and scout_target.lower() == eff_builder_high.lower():
                return _make(
                    "builder.claude_failover_high",
                    (
                        f"Claude pool exhausted; [scout] routed to economy failover "
                        f"{scout_target}."
                    ),
                    overwrite_model=overwrite,
                    effective_model=scout_target,
                    exhausted_state=True,
                )
            return _make(
                "scout.tag_high",
                (
                    f"Explicit [scout] header routed to {scout_target} under api_cost objective "
                    "for low-cost 1M-context structural digest."
                ),
                overwrite_model=overwrite,
                effective_model=scout_target,
                exhausted_state=exhausted,
            )
        return _route_builder_high(
            "scout.tag_high",
            "Explicit [scout] header routed to Builder High for disposable 1M-context structural digest.",
        )

    if req_lower in neon_xhigh_aliases:
        if (
            "[scout]" in worker_tags
            and not (worker_tags & _NEON_UPGRADE_TAGS)
            and builder_ok_min
        ):
            return _route_scout()
        if (
            (worker_tags & _NEON_HIGH_TAGS)
            and not (worker_tags & _NEON_UPGRADE_TAGS)
            and builder_ok_min
        ):
            if (
                action == "add"
                and is_short_trivial_task(w_name, brief, conf)
                and (step_failed_over or step_target.lower() != conf.models.builder_high.lower())
            ):
                return _route_trivial_stepdown(
                    f"Short trivial single-file brief on [builder-high] stepped down from "
                    f"{conf.models.builder_high} to {step_target} under {conf.optimization_objective} objective."
                )
            return _route_builder_high(
                "neon.tag_high",
                "Explicit [builder-high]/[neon-high] worker tag routed to Builder High.",
            )
        if (
            action == "add"
            and is_short_trivial_task(w_name, brief, conf)
            and builder_ok_min
        ):
            return _route_trivial_stepdown(
                f"Short trivial single-file brief stepped down from {conf.models.builder_xhigh} "
                f"to {step_target} to amortize cold-start overhead "
                "(tag [builder-xhigh] or escalate via swarm(action='model') if needed)."
            )
        if builder_ok_spec:
            return _route_builder_xhigh(
                "neon.explicit_xhigh",
                "Explicit Builder XHigh request preserved with healthy headroom.",
                allow_display_alias=True,
            )
        if builder_ok_min:
            target = neon_builder_model(
                w_name,
                brief,
                conf,
                claude_exhausted=exhausted,
                gemini_quota_override=gemini_quota_override,
                gemini_reset_ts_override=gemini_reset_ts_override,
                now=now,
                gemini_window_seconds_override=gemini_window_seconds_override,
            )
            overwrite = None if req_lower == target.lower() else target
            if xhigh_failed_over and target.lower() == eff_builder_xhigh.lower():
                return _make(
                    "builder.claude_failover_xhigh",
                    f"Claude pool exhausted; Builder XHigh failed over to {target}.",
                    overwrite_model=overwrite,
                    effective_model=target,
                    exhausted_state=True,
                )
            if high_failed_over and target.lower() == eff_builder_high.lower():
                return _make(
                    "builder.claude_failover_high",
                    f"Claude pool exhausted; Builder failed over to {target} under constrained headroom.",
                    overwrite_model=overwrite,
                    effective_model=target,
                    exhausted_state=True,
                )
            return _make(
                "neon.xhigh_quota_stepdown",
                f"Explicit Builder XHigh stepped down to {target} under constrained Builder headroom.",
                overwrite_model=overwrite,
                effective_model=target,
                exhausted_state=exhausted,
            )

    if req_lower in neon_high_aliases:
        if (worker_tags & _NEON_UPGRADE_TAGS) and builder_ok_spec:
            return _route_builder_xhigh(
                "neon.dyad_or_kernel_upgrade",
                "Dyad/research/kernel tag on Builder High upgraded to Builder XHigh.",
            )
        if "[scout]" in worker_tags and builder_ok_min:
            return _route_scout()
        if (
            action == "add"
            and is_short_trivial_task(w_name, brief, conf)
            and (step_failed_over or step_target.lower() != conf.models.builder_high.lower())
            and builder_ok_min
        ):
            return _route_trivial_stepdown(
                f"Short trivial single-file brief stepped down from {conf.models.builder_high} "
                f"to {step_target} under {conf.optimization_objective} objective."
            )
        if builder_ok_min:
            return _route_builder_high(
                "neon.explicit_high",
                "Explicit Builder High request preserved.",
                allow_display_alias=True,
            )

    if worker_tags & _NEON_UPGRADE_TAGS:
        if builder_ok_spec:
            return _route_builder_xhigh(
                "neon.tag_xhigh",
                "Explicit Tier A Builder/dyad/research/kernel worker tag routed to Builder XHigh.",
            )
        if builder_ok_min:
            return _route_builder_high(
                "neon.tag_high_quota_saver",
                "Explicit Tier A Builder worker tag stepped down to Builder High under constrained Builder headroom.",
            )

    if "[scout]" in worker_tags and builder_ok_min:
        return _route_scout()

    if (worker_tags & _NEON_HIGH_TAGS) and builder_ok_min:
        if (
            action == "add"
            and is_short_trivial_task(w_name, brief, conf)
            and (step_failed_over or step_target.lower() != conf.models.builder_high.lower())
        ):
            return _route_trivial_stepdown(
                f"Short trivial single-file brief on [builder-high] stepped down from "
                f"{conf.models.builder_high} to {step_target} under {conf.optimization_objective} objective."
            )
        return _route_builder_high(
            "neon.tag_high",
            "Explicit [builder-high]/[neon-high] worker tag routed to Builder High.",
        )

    if worker_tags & {"[builder]", "[neon]"}:
        if builder_ok_sub or (is_neon_xhigh_task(w_name, brief, conf) and builder_ok_spec):
            return _route_builder_xhigh(
                "neon.tag_xhigh",
                "Explicit Builder worker tag routed to Builder XHigh.",
            )
        if builder_ok_min:
            return _route_builder_high(
                "neon.tag_high_quota_saver",
                "Explicit Builder worker tag stepped down to Builder High under moderate Builder headroom.",
            )

    # Stage 6: Claude Exhaustion Regime
    if exhausted:
        if xhigh_failed_over and (
            req_lower == eff_builder_xhigh.lower()
            or (
                eff_builder_xhigh.lower() == "gemini-4-hydrogen-xhigh"
                and req_lower == "gemini 4 hydrogen (xhigh)"
            )
        ):
            return _make(
                "builder.claude_failover_xhigh",
                (
                    f"Claude pool exhausted (<= {conf.thresholds.claude_exhausted_threshold:.0%}); "
                    f"explicit failover Builder XHigh {eff_builder_xhigh} preserved."
                ),
                overwrite_model=None,
                effective_model=eff_builder_xhigh,
                exhausted_state=True,
            )
        failover_ids = {
            conf.models.failover_grunt_high.lower(),
            conf.models.failover_grunt_low.lower(),
        }
        if req_lower in failover_ids or req_lower.startswith(
            ("gemini-4-hydrogen-", "gemini 4 hydrogen", "gemini-helium-", "gemini helium")
        ):
            return _make(
                "claude.exhausted_hydrogen_allow",
                "Claude pool exhausted; explicit failover-tier request allowed.",
                overwrite_model=None,
                effective_model=req_model,
                exhausted_state=True,
            )
        allow_audit_failover = (
            ("opus" in req_lower)
            or (req_lower == conf.models.forensic.lower())
            or req_lower.startswith("gpt-")
        )
        target = classify_alloy_worker(
            w_name,
            brief,
            conf,
            claude_exhausted=True,
            gemini_quota_override=gemini_quota_override,
            allow_untagged_audit_to_architect=allow_audit_failover,
            gemini_reset_ts_override=gemini_reset_ts_override,
            now=now,
            gemini_window_seconds_override=gemini_window_seconds_override,
        )
        is_audit_or_forensic_arch = (
            ((worker_tags & _FORENSIC_TAGS) and opus_authorized(w_name, brief, conf))
            or (allow_audit_failover and is_carbon_authorized_role(w_name, brief, conf))
        )
        if not is_audit_or_forensic_arch and (xhigh_failed_over or high_failed_over):
            overwrite = None if req_lower == target.lower() else target
            if xhigh_failed_over and target.lower() == eff_builder_xhigh.lower():
                return _make(
                    "builder.claude_failover_xhigh",
                    (
                        f"Claude pool exhausted (<= {conf.thresholds.claude_exhausted_threshold:.0%}); "
                        f"Builder XHigh failed over from {conf.models.builder_xhigh} to {target}."
                    ),
                    overwrite_model=overwrite,
                    effective_model=target,
                    exhausted_state=True,
                )
            if high_failed_over and target.lower() == eff_builder_high.lower():
                return _make(
                    "builder.claude_failover_high",
                    (
                        f"Claude pool exhausted (<= {conf.thresholds.claude_exhausted_threshold:.0%}); "
                        f"Builder High failed over from {conf.models.builder_high} to {target}."
                    ),
                    overwrite_model=overwrite,
                    effective_model=target,
                    exhausted_state=True,
                )
        if (
            prose_cap_reached
            and not is_build_override
            and target.lower() == conf.models.architect.lower()
        ):
            overflow = _prose_cap_overflow_model(
                w_name,
                brief,
                conf,
                claude_exhausted=True,
                carbon_neon_only=False,
                gemini_quota_override=gemini_quota_override,
                gemini_reset_ts_override=gemini_reset_ts_override,
                now=now,
                gemini_window_seconds_override=gemini_window_seconds_override,
                req_lower=req_lower,
            )
            if overflow.lower() != conf.models.architect.lower():
                overwrite = None if req_lower == overflow.lower() else overflow
                return _make(
                    "carbon.prose_audit_cap_redirect",
                    (
                        f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                        f"without an intervening Builder spawn; redirected to {overflow}."
                    ),
                    overwrite_model=overwrite,
                    effective_model=overflow,
                    exhausted_state=True,
                )
        overwrite = None if req_lower == target.lower() else target
        return _make(
            "claude.exhausted_failover",
            f"Claude pool exhausted (<= {conf.thresholds.claude_exhausted_threshold:.0%}); failed over to {target}.",
            overwrite_model=overwrite,
            effective_model=target,
            exhausted_state=True,
        )

    # Stage 7: Normal Regime: Explicit Claude & GPT requests
    if ("opus" in req_lower and "claude" in req_lower) or req_lower == conf.models.forensic.lower():
        if opus_authorized(w_name, brief, conf):
            if opus_exhausted or _is_pool_cooled_down(req_model, cooldown_pools):
                forensic_fb = _select_forensic_target(
                    conf,
                    claude_exhausted=False,
                    opus_exhausted=opus_exhausted,
                    cooldown_pools=cooldown_pools,
                    gemini_quota_override=gemini_quota_override,
                    now=now,
                )
                if forensic_fb is not None:
                    fb_model, fb_rule, fb_reason = forensic_fb
                    overwrite = None if req_lower == fb_model.lower() else fb_model
                    return _make(
                        fb_rule,
                        fb_reason,
                        overwrite_model=overwrite,
                        effective_model=fb_model,
                        exhausted_state=False,
                    )
            if (
                prose_cap_reached
                and not is_build_override
                and req_lower == conf.models.architect.lower()
            ):
                target = _prose_cap_overflow_model(
                    w_name,
                    brief,
                    conf,
                    claude_exhausted=False,
                    carbon_neon_only=False,
                    gemini_quota_override=gemini_quota_override,
                    gemini_reset_ts_override=gemini_reset_ts_override,
                    now=now,
                    gemini_window_seconds_override=gemini_window_seconds_override,
                    req_lower=req_lower,
                    opus_exhausted=opus_exhausted,
                    cooldown_pools=cooldown_pools,
                )
                if target.lower() != conf.models.architect.lower():
                    overwrite = None if req_lower == target.lower() else target
                    return _make(
                        "carbon.prose_audit_cap_redirect",
                        (
                            f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                            f"without an intervening Builder spawn; redirected to {target}."
                        ),
                        overwrite_model=overwrite,
                        effective_model=target,
                        exhausted_state=False,
                    )
            return _make(
                "opus.gated",
                "Opus request authorized via [opus]/[forensic] tag or short forensic root-cause brief.",
                overwrite_model=None,
                effective_model=req_model,
                exhausted_state=False,
            )
        target = neon_builder_model(
            w_name,
            brief,
            conf,
            claude_exhausted=False,
            gemini_quota_override=gemini_quota_override,
            gemini_reset_ts_override=gemini_reset_ts_override,
            now=now,
            gemini_window_seconds_override=gemini_window_seconds_override,
        )
        return _make(
            "opus.redirect_to_neon",
            f"Ungated Opus request redirected to {target} to conserve frontier quota.",
            overwrite_model=target,
            exhausted_state=False,
        )

    if req_lower.startswith(("claude-", "claude ")):
        if _is_pool_cooled_down(req_model, cooldown_pools):
            target = (
                grunt_model(w_name, brief, True, conf)
                if is_grunt_task(w_name, brief, conf)
                else neon_builder_model(
                    w_name,
                    brief,
                    conf,
                    claude_exhausted=True,
                    gemini_quota_override=gemini_quota_override,
                    gemini_reset_ts_override=gemini_reset_ts_override,
                    now=now,
                    gemini_window_seconds_override=gemini_window_seconds_override,
                )
            )
            overwrite = None if req_lower == target.lower() else target
            return _make(
                "claude.exhausted_failover",
                (
                    f"Requested Claude pool ({model_pool_for(req_model)}) is in transient 429 cooldown; "
                    f"failed over to {target}."
                ),
                overwrite_model=overwrite,
                effective_model=target,
                exhausted_state=False,
            )
        if "[sonnet]" in worker_tags or gem_rem < spec_floor:
            return _make(
                "sonnet.explicit_override",
                "Explicit [sonnet] override or low Builder headroom preserves Claude request.",
                overwrite_model=None,
                effective_model=req_model,
                exhausted_state=False,
            )
        target = neon_builder_model(
            w_name,
            brief,
            conf,
            claude_exhausted=False,
            gemini_quota_override=gemini_quota_override,
            gemini_reset_ts_override=gemini_reset_ts_override,
            now=now,
            gemini_window_seconds_override=gemini_window_seconds_override,
        )
        return _make(
            "sonnet.code_redirect",
            f"Non-grunt Sonnet build redirected to {target} so Claude stays reserved for grunt work.",
            overwrite_model=target,
            exhausted_state=False,
        )

    if req_lower.startswith("gpt-"):
        if (
            (
                gpt_quota_override is not None
                or claude_quota_override is None
                or "gpt" in cooldown_pools
            )
            and gem_rem > conf.thresholds.gemini_min_fallback_quota
            and gpt_pool_exhausted(
                now=now,
                cfg=conf,
                gemini_quota_override=gemini_quota_override,
                gpt_quota_override=gpt_quota_override,
                transcript_path=transcript_path,
            )
        ):
            target = classify_alloy_worker(
                w_name,
                brief,
                conf,
                claude_exhausted=True,
                gemini_quota_override=gemini_quota_override,
                allow_untagged_audit_to_architect=True,
                gemini_reset_ts_override=gemini_reset_ts_override,
                now=now,
                gemini_window_seconds_override=gemini_window_seconds_override,
            )
            if (
                prose_cap_reached
                and not is_build_override
                and target.lower() == conf.models.architect.lower()
            ):
                overflow = _prose_cap_overflow_model(
                    w_name,
                    brief,
                    conf,
                    claude_exhausted=True,
                    carbon_neon_only=False,
                    gemini_quota_override=gemini_quota_override,
                    gemini_reset_ts_override=gemini_reset_ts_override,
                    now=now,
                    gemini_window_seconds_override=gemini_window_seconds_override,
                    req_lower=req_lower,
                )
                if overflow.lower() != conf.models.architect.lower():
                    overwrite = None if req_lower == overflow.lower() else overflow
                    return _make(
                        "carbon.prose_audit_cap_redirect",
                        (
                            f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                            f"without an intervening Builder spawn; redirected to {overflow}."
                        ),
                        overwrite_model=overwrite,
                        effective_model=overflow,
                        exhausted_state=True,
                    )
            overwrite = None if req_lower == target.lower() else target
            return _make(
                "claude.exhausted_failover",
                (
                    f"GPT/third-party pool exhausted (<= {conf.thresholds.claude_exhausted_threshold:.0%}); "
                    f"failed over to {target}."
                ),
                overwrite_model=overwrite,
                effective_model=target,
                exhausted_state=True,
            )
        return _make(
            "gpt.passthrough",
            "Explicit GPT model request preserved.",
            overwrite_model=None,
            effective_model=req_model,
            exhausted_state=False,
        )

    # Stage 8: Omitted / default model -> Alloy classification
    if (worker_tags & _FORENSIC_TAGS) and opus_authorized(w_name, brief, conf):
        forensic_pick = _select_forensic_target(
            conf,
            claude_exhausted=exhausted,
            opus_exhausted=opus_exhausted,
            cooldown_pools=cooldown_pools,
            gemini_quota_override=gemini_quota_override,
            now=now,
        )
        if forensic_pick is not None and forensic_pick[0].lower() != conf.models.forensic.lower():
            fb_model, fb_rule, fb_reason = forensic_pick
            overwrite = None if req_lower == fb_model.lower() else fb_model
            return _make(
                fb_rule,
                fb_reason,
                overwrite_model=overwrite,
                effective_model=fb_model,
                exhausted_state=exhausted,
            )

    target = classify_alloy_worker(
        w_name,
        brief,
        conf,
        claude_exhausted=exhausted,
        gemini_quota_override=gemini_quota_override,
        gemini_reset_ts_override=gemini_reset_ts_override,
        now=now,
        gemini_window_seconds_override=gemini_window_seconds_override,
        opus_exhausted=opus_exhausted,
        cooldown_pools=cooldown_pools,
    )
    if (
        prose_cap_reached
        and not is_build_override
        and target.lower() == conf.models.architect.lower()
    ):
        overflow = _prose_cap_overflow_model(
            w_name,
            brief,
            conf,
            claude_exhausted=exhausted,
            carbon_neon_only=False,
            gemini_quota_override=gemini_quota_override,
            gemini_reset_ts_override=gemini_reset_ts_override,
            now=now,
            gemini_window_seconds_override=gemini_window_seconds_override,
            req_lower=req_lower,
            opus_exhausted=opus_exhausted,
            cooldown_pools=cooldown_pools,
        )
        if overflow.lower() != conf.models.architect.lower():
            overwrite = None if req_lower == overflow.lower() else overflow
            return _make(
                "carbon.prose_audit_cap_redirect",
                (
                    f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                    f"without an intervening Builder spawn; redirected to {overflow}."
                ),
                overwrite_model=overwrite,
                effective_model=overflow,
                exhausted_state=exhausted,
            )
    overwrite = None if req_lower == target.lower() else target
    return _make(
        "default.alloy_classify",
        f"Omitted/default model classified by Model Alloy policy to {target}.",
        overwrite_model=overwrite,
        effective_model=target,
        exhausted_state=exhausted,
    )


_AUDITOR_ALLOWED_RULES: frozenset[str] = frozenset({
    "exclusivity.carbon",
    "carbon.explicit_authorized",
    "carbon.tag_authorized",
    "cross_audit.forensic",
    "cross_audit.architect",
    "cross_audit.non_frontier",
    "cross_audit.sonnet_fallback",
    "cross_audit.dyad_fallback",
    "cross_audit.human_family_override",
    "opus.gated",
    "claude.exhausted_failover",
    "argon.superseded",
    "hydrogen.superseded",
    "hydrogen.xhigh_pareto_rewrite",
    "default.alloy_classify",
})

_PROSE_AUDIT_ALLOWED_RULES: frozenset[str] = _AUDITOR_ALLOWED_RULES - {
    "cross_audit.forensic",
    "cross_audit.architect",
    "cross_audit.non_frontier",
    "cross_audit.sonnet_fallback",
    "cross_audit.dyad_fallback",
    "cross_audit.human_family_override",
}


def _load_prose_rounds_state(conf: RouterConfig, cur_now: float) -> tuple[dict[str, dict[str, Any]], bool]:
    state_file = prose_audit_state_path()
    try:
        raw = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    pruned: dict[str, dict[str, Any]] = {}
    ttl = conf.thresholds.state_ttl_seconds
    for k, v in raw.items():
        if isinstance(v, dict):
            ts = v.get("ts")
            if isinstance(ts, (int, float)) and not isinstance(ts, bool) and (cur_now - float(ts)) <= ttl:
                pruned[str(k)] = v
    return pruned, len(pruned) != len(raw)


def _load_worker_roster_state(conf: RouterConfig, cur_now: float) -> tuple[dict[str, dict[str, Any]], bool]:
    state_file = worker_roster_state_path()
    try:
        raw = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    pruned: dict[str, dict[str, Any]] = {}
    ttl = conf.thresholds.state_ttl_seconds
    for k, v in raw.items():
        if isinstance(v, dict):
            ts = v.get("ts")
            if isinstance(ts, (int, float)) and not isinstance(ts, bool) and (cur_now - float(ts)) <= ttl:
                pruned[str(k)] = v
    return pruned, len(pruned) != len(raw)


def _infer_spec_rounds_from_roster(
    conv_key: str,
    roster_state: dict[str, dict[str, Any]],
    conf: RouterConfig,
) -> int:
    """Backfill consecutive pre-build spec-only audit rounds from worker_roster.json when spec_count is absent."""
    if not conv_key or not roster_state:
        return 0
    prefix = f"{conv_key}:"
    ordered: list[tuple[float, str, dict[str, Any]]] = []
    for key, val in roster_state.items():
        if not key.startswith(prefix) or not isinstance(val, dict):
            continue
        w_key = key[len(prefix) :]
        if w_key.startswith("__"):
            continue
        raw_ts = val.get("ts", 0.0)
        ts = float(raw_ts) if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) else 0.0
        ordered.append((ts, w_key, val))
    ordered.sort(key=lambda item: (item[0], item[1]))
    spec_count = 0
    for _, w_name, val in ordered:
        role_class = str(val.get("role_class") or "")
        brief = str(val.get("brief") or "")
        raw_tags = val.get("tags")
        tags: set[str] = (
            {str(t).lower() for t in raw_tags if isinstance(t, str)}
            if isinstance(raw_tags, list)
            else extract_worker_tags(w_name, brief)
        )
        if role_class in ("tier_a", "tier_b", "tier_c"):
            if not is_doc_only_revision_dispatch(w_name, brief, tags):
                spec_count = 0
        elif role_class == "auditor":
            eff_model = str(val.get("effective_model") or "").strip().lower()
            if is_spec_only_audit_dispatch(w_name, brief, tags, eff_model, conf):
                spec_count += 1
    return spec_count


def apply_route_state_update(
    exp: RouteExplanation,
    args: dict[str, Any],
    conf: RouterConfig,
    current_rounds: int,
    conv_key: str,
    cur_now: float,
    prose_state: dict[str, dict[str, Any]],
    roster_state: dict[str, dict[str, Any]],
    current_spec_rounds: int = 0,
    *,
    add_batch_id: str = "",
    add_turn_salt: str = "",
    add_transcript_size: int = -1,
) -> tuple[bool, bool]:
    """Apply in-memory prose-audit round and worker-roster updates for an evaluated route."""
    prose_dirty = False
    roster_dirty = False
    if exp.decision != "allow":
        return prose_dirty, roster_dirty

    action = str(args.get("action") or "").strip().lower()
    w_name = str(args.get("name") or "").strip()
    w_lower = w_name.lower()
    brief = str(args.get("brief") or "")

    if action == "kill" and w_lower and conv_key:
        r_key = f"{conv_key}:{w_lower}"
        prev_entry = roster_state.get(r_key)
        updated_kill: dict[str, Any] = dict(prev_entry) if isinstance(prev_entry, dict) else {}
        updated_kill["state"] = "killed"
        updated_kill["killed"] = True
        updated_kill["ts"] = cur_now
        roster_state[r_key] = updated_kill
        return prose_dirty, True

    worker_tags = set(exp.worker_tags)
    eff_low = exp.effective_model.lower()
    builder_models = {
        conf.models.builder_xhigh.lower(),
        conf.models.builder_high.lower(),
    }
    req_low = str(args.get("model") or "").strip().lower()
    is_prose_audit_allowed = (
        action == "add"
        and exp.rule_id in _PROSE_AUDIT_ALLOWED_RULES
        and not (worker_tags & (_ARCHITECT_BUILD_TAGS | _CROSS_AUDIT_TAGS))
        and not _is_post_build_diff_audit(w_name, brief, worker_tags, req_low, conf)
        and eff_low == conf.models.architect.lower()
    )
    is_spec_audit_allowed = (
        action == "add"
        and exp.rule_id in _AUDITOR_ALLOWED_RULES
        and is_spec_only_audit_dispatch(
            w_name,
            brief,
            worker_tags,
            req_low,
            conf,
        )
    )
    is_builder_spawn = (
        exp.rule_id
        not in (
            "carbon.prose_audit_cap_redirect",
            "grunt.explicit_tag",
            "grunt.heuristic",
            "grunt.code_exclusivity_light_offload",
            "cross_audit.human_family_override",
        )
        and (
            eff_low in builder_models
            or exp.rule_id in ("builder.claude_failover_xhigh", "builder.claude_failover_high")
        )
    )
    is_doc_only_builder = is_doc_only_revision_dispatch(w_name, brief, worker_tags, exp.rule_id)
    is_code_builder_spawn = action == "add" and is_builder_spawn and not is_doc_only_builder

    if is_prose_audit_allowed or is_spec_audit_allowed:
        prose_state[conv_key] = {
            "count": current_rounds + (1 if is_prose_audit_allowed else 0),
            "spec_count": current_spec_rounds + (1 if is_spec_audit_allowed else 0),
            "ts": cur_now,
        }
        prose_dirty = True
    elif is_code_builder_spawn and (
        current_rounds != 0 or current_spec_rounds != 0 or conv_key in prose_state
    ):
        prose_state[conv_key] = {"count": 0, "spec_count": 0, "ts": cur_now}
        prose_dirty = True

    if action == "add" and w_lower:
        if exp.rule_id in ("scout.tag_high", "scout.tag_quarantined_low"):
            role_class = "tier_c"
        elif (
            (
                eff_low in {conf.models.architect.lower(), conf.models.forensic.lower()}
                or exp.rule_id
                in (
                    "cross_audit.architect",
                    "cross_audit.non_frontier",
                    "cross_audit.sonnet_fallback",
                    "cross_audit.dyad_fallback",
                    "cross_audit.human_family_override",
                )
            )
            and not (worker_tags & _ARCHITECT_BUILD_TAGS)
            and exp.rule_id in _AUDITOR_ALLOWED_RULES
        ):
            role_class = "auditor"
        elif is_neon_xhigh_task(w_name, brief, conf):
            role_class = "tier_a"
        elif is_substantive_builder_task(w_name, brief, conf):
            role_class = "tier_b"
        elif exp.rule_id in (
            "grunt.explicit_tag",
            "grunt.heuristic",
            "grunt.code_exclusivity_light_offload",
        ):
            role_class = "grunt"
        else:
            role_class = "tier_c"

        roster_record: dict[str, Any] = {
            "role_class": role_class,
            "brief": brief[:4096],
            "tags": list(exp.worker_tags),
            "effective_model": exp.effective_model,
            "state": "working",
            "killed": False,
            "ts": cur_now,
        }
        if add_batch_id:
            roster_record["add_batch_id"] = add_batch_id
        added_names: list[str] = [w_lower]
        roster_state[f"{conv_key}:{w_lower}"] = dict(roster_record)
        raw_tasks = args.get("tasks")
        raw_n = args.get("n")
        if isinstance(raw_tasks, list) and len(raw_tasks) > 0:
            added_names = [f"{w_lower}-{idx}" for idx in range(1, len(raw_tasks) + 1)]
            for idx in range(1, len(raw_tasks) + 1):
                roster_state[f"{conv_key}:{w_lower}-{idx}"] = dict(roster_record)
        elif isinstance(raw_n, int) and not isinstance(raw_n, bool) and raw_n > 1:
            added_names = [f"{w_lower}-{idx}" for idx in range(1, min(raw_n, 64) + 1)]
            for idx in range(1, min(raw_n, 64) + 1):
                roster_state[f"{conv_key}:{w_lower}-{idx}"] = dict(roster_record)
        if conv_key and (add_batch_id or add_transcript_size >= 0):
            roster_state[f"{conv_key}:__batch__"] = {
                "last_add_batch_id": add_batch_id,
                "last_add_turn_salt": add_turn_salt,
                "last_add_size": add_transcript_size,
                "last_add_ts": cur_now,
                "last_add_names": added_names,
                "ts": cur_now,
            }
        roster_dirty = True
    elif action == "model" and w_lower:
        r_key = f"{conv_key}:{w_lower}"
        if r_key in roster_state:
            updated_entry = dict(roster_state[r_key])
            prev_eff = str(updated_entry.get("effective_model") or "").strip()
            if prev_eff and prev_eff.lower() != exp.effective_model.lower():
                updated_entry["prev_effective_model"] = prev_eff
                updated_entry["model_switched_ts"] = cur_now
            updated_entry["effective_model"] = exp.effective_model
            updated_entry["ts"] = cur_now
            roster_state[r_key] = updated_entry
            roster_dirty = True

    return prose_dirty, roster_dirty


def explain_swarm_route(
    args: dict[str, Any],
    last_input: str = "",
    transcript_path: str = "",
    cfg: RouterConfig | None = None,
    claude_quota_override: float | None = None,
    gemini_quota_override: float | None = None,
    conv_id: str = "",
    gemini_reset_ts_override: float | None = None,
    now: float | None = None,
    gemini_window_seconds_override: float | None = None,
    *,
    opus_quota_override: float | None = None,
    ai_credits_active: bool | None = None,
) -> RouteExplanation:
    """Evaluate all 8 Model Alloy precedence stages with optional per-conversation state tracking.

    Stateless when both `conv_id` and `transcript_path` are empty (e.g. CLI `--explain`).
    """
    conf = cfg or RouterConfig.default()
    conv_key = conv_id.strip() or transcript_path.strip()
    action = str(args.get("action") or "").strip().lower()
    w_name = str(args.get("name") or "").strip()
    w_lower = w_name.lower()
    turn_flags = extract_turn_flags(last_input)

    if (
        not conv_key
        or (turn_flags & BYPASS_TURN_FLAGS)
        or action not in ("add", "model", "kill")
        or (action == "model" and w_lower in ("", "coordinator"))
    ):
        return _evaluate_swarm_route(
            args=args,
            last_input=last_input,
            transcript_path=transcript_path,
            cfg=conf,
            claude_quota_override=claude_quota_override,
            gemini_quota_override=gemini_quota_override,
            consecutive_prose_rounds=0,
            consecutive_spec_rounds=0,
            gemini_reset_ts_override=gemini_reset_ts_override,
            now=now,
            gemini_window_seconds_override=gemini_window_seconds_override,
            opus_quota_override=opus_quota_override,
            ai_credits_active=ai_credits_active,
        )

    cur_now = time.time() if now is None else now
    state, dirty = _load_prose_rounds_state(conf, cur_now)
    roster_state, roster_dirty = _load_worker_roster_state(conf, cur_now)
    entry = state.get(conv_key)
    current_rounds = int(entry.get("count", 0)) if isinstance(entry, dict) else 0
    if isinstance(entry, dict) and "spec_count" in entry:
        current_spec_rounds = int(entry.get("spec_count", 0))
    else:
        current_spec_rounds = _infer_spec_rounds_from_roster(conv_key, roster_state, conf)
    roster_entry = roster_state.get(f"{conv_key}:{w_lower}") if (action == "model" and w_lower) else None

    exp = _evaluate_swarm_route(
        args=args,
        last_input=last_input,
        transcript_path=transcript_path,
        cfg=conf,
        claude_quota_override=claude_quota_override,
        gemini_quota_override=gemini_quota_override,
        consecutive_prose_rounds=current_rounds,
        consecutive_spec_rounds=current_spec_rounds,
        gemini_reset_ts_override=gemini_reset_ts_override,
        now=now,
        roster_entry=roster_entry,
        gemini_window_seconds_override=gemini_window_seconds_override,
        opus_quota_override=opus_quota_override,
        ai_credits_active=ai_credits_active,
    )

    add_turn_salt = ""
    add_batch_id = ""
    add_transcript_size = -1
    if action == "add" and exp.decision == "allow" and transcript_path:
        from .guards import latest_turn_and_batch_context

        add_turn_salt, add_batch_id = latest_turn_and_batch_context(transcript_path)
        add_transcript_size = _transcript_disk_bytes(transcript_path)

    prose_updated, roster_updated = apply_route_state_update(
        exp,
        args,
        conf,
        current_rounds,
        conv_key,
        cur_now,
        state,
        roster_state,
        current_spec_rounds=current_spec_rounds,
        add_batch_id=add_batch_id,
        add_turn_salt=add_turn_salt,
        add_transcript_size=add_transcript_size,
    )
    dirty = dirty or prose_updated
    roster_dirty = roster_dirty or roster_updated

    if dirty:
        atomic_write_json(prose_audit_state_path(), state)
    if roster_dirty:
        atomic_write_json(worker_roster_state_path(), roster_state)
    return exp


def handle_swarm(
    args: dict[str, Any],
    last_input: str = "",
    transcript_path: str = "",
    cfg: RouterConfig | None = None,
    conv_id: str = "",
) -> dict[str, Any]:
    """Handle a PreToolUse swarm tool call and return the Antigravity hook JSON dictionary."""
    return explain_swarm_route(
        args=args,
        last_input=last_input,
        transcript_path=transcript_path,
        cfg=cfg,
        conv_id=conv_id,
    ).to_hook_response()


_TOPOLOGY_NOISE_CALLS: frozenset[str] = frozenset({"all", "any", "bool", "dict", "enumerate", "float", "getattr", "hasattr", "int", "isinstance", "len", "list", "max", "min", "open", "print", "range", "repr", "set", "setattr", "sorted", "str", "sum", "super", "tuple", "type", "zip"})
_TOPOLOGY_TRIVIAL_BASES: frozenset[str] = frozenset({"ABC", "BaseException", "Exception", "Protocol", "object"})


def evaluate_elastic_topology(files: Mapping[str, str], target_symbols: Sequence[str] = (), recent_failures: int = 0) -> dict[str, Any]:
    """Score AST structural fan-out and failure dispersion to pick solo_fast_path vs probe_branch."""
    import ast

    failures = max(0, int(recent_failures))
    targets = {s.strip() for s in target_symbols if isinstance(s, str) and s.strip()}
    target_leaves = {t.rsplit(".", 1)[-1] for t in targets}
    defs: list[tuple[str, str, str, str, int, set[str], set[str]]] = []
    file_calls: dict[str, set[str]] = {}
    parsed_files = 0
    for path, src in files.items():
        if not isinstance(src, str) or ("." in Path(path).name and not path.endswith((".py", ".pyi"))):
            continue
        try:
            tree = ast.parse(src)
        except (SyntaxError, ValueError, TypeError):
            continue
        parsed_files += 1
        all_calls: set[str] = set()
        def _scan(node: ast.AST) -> tuple[set[str], set[str]]:
            calls = {sub.func.id if isinstance(sub.func, ast.Name) else sub.func.attr for sub in ast.walk(node) if isinstance(sub, ast.Call) and isinstance(sub.func, (ast.Name, ast.Attribute))}
            attrs = {sub.attr for sub in ast.walk(node) if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id in ("self", "cls")}
            return calls, attrs
        for stmt in tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                cs, sa = _scan(stmt)
                all_calls |= cs
                defs.append((path, stmt.name, stmt.name, "", 0, cs, sa))
            elif isinstance(stmt, ast.ClassDef):
                bases = sum(1 for b in stmt.bases if (b.id if isinstance(b, ast.Name) else getattr(b, "attr", "")) not in _TOPOLOGY_TRIVIAL_BASES)
                for item in stmt.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        cs, sa = _scan(item)
                        all_calls |= cs
                        defs.append((path, f"{stmt.name}.{item.name}", item.name, stmt.name, bases, cs, sa))
        file_calls[path] = all_calls if defs and defs[-1][0] == path else (all_calls | _scan(tree)[0])
    matched = [d for d in defs if not targets or d[1] in targets or d[2] in target_leaves or d[3] in targets]
    def_files = {d[0] for d in matched}
    matched_leaves = {d[2] for d in matched if d[2]} | target_leaves
    ref_files = {p for p, cs in file_calls.items() if p not in def_files and (cs & matched_leaves)}
    touched_files = len(def_files | ref_files) if matched else parsed_files
    cross_file_refs = len(ref_files) if targets else sum(1 for d in defs if any(p != d[0] and d[2] in cs for p, cs in file_calls.items()))
    matched_quals = {d[1] for d in matched}
    call_fan_out = len({c for d in matched for c in d[5] if c not in _TOPOLOGY_NOISE_CALLS}) + len({d[1] for d in defs if d[1] not in matched_quals and (d[5] & matched_leaves)})
    shared_siblings = sum(1 for d in defs if d[1] not in matched_quals and d[3] and any(m[3] == d[3] and (m[6] & d[6]) for m in matched))
    mro_edges = len({d[3] for d in matched if d[3] and d[4] > 0})
    fan_out_score = 1.5 * max(0, touched_files - 1) + 1.25 * cross_file_refs + 0.35 * call_fan_out + 1.0 * shared_siblings + 0.75 * mro_edges
    failure_dispersion = 2.5 * failures
    use_probe = failures >= 2 or (failures >= 1 and (touched_files >= 2 or fan_out_score >= 3.0)) or touched_files >= 3 or cross_file_refs >= 2 or fan_out_score >= 6.0
    topology = "probe_branch" if use_probe else "solo_fast_path"
    return {"topology": topology, "recommendation": topology, "use_disagreement_resolver": use_probe, "fan_out_score": round(fan_out_score, 3), "failure_dispersion": round(failure_dispersion, 3), "risk_score": round(fan_out_score + failure_dispersion, 3), "files_analyzed": parsed_files, "touched_files": touched_files, "cross_file_refs": cross_file_refs, "call_fan_out": call_fan_out, "shared_state_siblings": shared_siblings, "recent_failures": failures}


def record_role_outcome(store: CurriculumStore, role_slot: str, model: str, resolved: bool, cost_units: int) -> dict[str, Any]:
    """Persist cumulative per-role, per-model resolution and cost calibration in CurriculumStore."""
    slot, mdl = role_slot.strip(), model.strip()
    if not slot or not mdl or isinstance(cost_units, bool) or cost_units < 0:
        raise ValueError("role_slot and model must be non-empty strings and cost_units must be non-negative")
    ok = bool(resolved)

    def _apply(data: dict[str, Any]) -> dict[str, Any]:
        slot_map = data.setdefault("role_calibration", {}).setdefault(slot, {})
        cur = slot_map.get(mdl) if isinstance(slot_map.get(mdl), dict) else {}
        attempts, res_cnt, tot_cost = int(cur.get("attempts", 0)) + 1, int(cur.get("resolved", 0)) + (1 if ok else 0), int(cur.get("total_cost_units", 0)) + int(cost_units)
        rec: dict[str, Any] = {"attempts": attempts, "resolved": res_cnt, "failed": attempts - res_cnt, "total_cost_units": tot_cost, "resolve_rate": round(res_cnt / attempts, 6), "mean_cost_units": round(tot_cost / attempts, 3), "cost_per_resolved_units": round(tot_cost / res_cnt, 3) if res_cnt > 0 else None}
        slot_map[mdl] = rec
        return {"role_slot": slot, "model": mdl, **rec}

    return store.transact(_apply)
