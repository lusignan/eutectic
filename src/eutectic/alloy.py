"""The Model Alloy Component: 8-stage cognitive-asymmetry & Paired Research Dyad classifier."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import RouterConfig, prose_audit_state_path, worker_roster_state_path
from .quota import (
    atomic_write_json,
    claude_pool_exhausted,
    effective_builder_xhigh_floors,
    gemini_headroom_ok,
    gemini_remaining_fraction,
    gpt_pool_exhausted,
)
from .text import (
    BYPASS_TURN_FLAGS,
    EXHAUSTED_FLAGS,
    QUARANTINED_SCOUT_TAGS,
    SCOUT_TAGS,
    SPEC_AUDIT_OVERRIDE_FLAGS,
    STEPDOWN_OVERRIDE_FLAGS,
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
_NEON_HIGH_TAGS: frozenset[str] = frozenset({
    "[neon-high]",
    "[builder-high]",
})
_NEON_UPGRADE_TAGS: frozenset[str] = frozenset({
    "[neon-kernel]",
    "[neon-research]",
    "[neon-dyad]",
    "[builder-xhigh]",
    "[builder-research]",
    "[builder-dyad]",
    "[dyad]",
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
    r"\b(?:audit|review|inspect|verify|check)\b(?:\s+(?:the|this|our|new|final))?\s+implementation\b",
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
    config_sources: tuple[str, ...] = ("defaults",)
    config_warnings: tuple[str, ...] = ()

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
            "config_sources": list(self.config_sources),
            "config_warnings": list(self.config_warnings),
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


def _select_neon_tier(
    name: str,
    brief: str,
    conf: RouterConfig,
    gem_rem: float,
    spec_floor: float | None = None,
    sub_floor: float | None = None,
) -> str:
    """Select Builder XHigh vs Builder High by task reasoning elasticity and remaining quota."""
    th = conf.thresholds
    eff_spec = th.gemini_healthy_specialist_quota if spec_floor is None else spec_floor
    eff_sub = th.gemini_neon_xhigh_floor if sub_floor is None else sub_floor
    tags = extract_worker_tags(name, brief)
    if (
        tags & (_NEON_HIGH_TAGS | SCOUT_TAGS | QUARANTINED_SCOUT_TAGS | {"[grunt]", "[grunt-low]"})
    ) and not (tags & _NEON_UPGRADE_TAGS):
        return conf.models.builder_high
    if _is_plumbing_for_builder(name, brief, conf) and not (tags & _EXCL_NON_GRUNT_TAGS):
        return conf.models.builder_high
    if is_neon_xhigh_task(name, brief, conf) and gem_rem >= eff_spec:
        return conf.models.builder_xhigh
    if is_substantive_builder_task(name, brief, conf) and gem_rem >= eff_sub:
        return conf.models.builder_xhigh
    return conf.models.builder_high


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
    if gem_rem < th.gemini_min_fallback_quota and not claude_exhausted:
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
    )


def neon_strict_gemini_model(
    name: str,
    brief: str,
    cfg: RouterConfig | None = None,
    gemini_quota_override: float | None = None,
    gemini_reset_ts_override: float | None = None,
    now: float | None = None,
    gemini_window_seconds_override: float | None = None,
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
) -> str:
    """Select overflow model when consecutive Architect prose-audit cap is reached."""
    if (
        not carbon_neon_only
        and not claude_exhausted
        and conf.models.forensic.lower() != conf.models.architect.lower()
    ):
        return conf.models.forensic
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
    has_audit_intent = any(tok in clean_low for tok in ("audit", "review", "git diff", "diff check"))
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
) -> str:
    """Route omitted/default workers under the Model Alloy cognitive-asymmetry stack."""
    conf = cfg or RouterConfig.default()
    tags = extract_worker_tags(name, brief)
    if tags & {"[grunt]", "[grunt-low]"}:
        return grunt_model(name, brief, claude_exhausted, conf)
    if (tags & QUARANTINED_SCOUT_TAGS) and not (tags & _NEON_UPGRADE_TAGS):
        return conf.models.failover_grunt_low
    if is_grunt_task(name, brief, conf) and not (tags & _NON_GRUNT_TAGS):
        return grunt_model(name, brief, claude_exhausted, conf)
    if (tags & _CROSS_AUDIT_TAGS) and is_carbon_authorized_role(name, brief, conf):
        if not claude_exhausted:
            return conf.models.forensic
        if gemini_headroom_ok(conf, gemini_quota_override=gemini_quota_override, now=now):
            return conf.models.architect
    if (
        (tags & _ARCHITECT_ROLE_TAGS)
        and is_carbon_authorized_role(name, brief, conf)
        and gemini_headroom_ok(conf, gemini_quota_override=gemini_quota_override, now=now)
    ):
        return conf.models.architect
    if (tags & _FORENSIC_TAGS) and opus_authorized(name, brief, conf):
        if not claude_exhausted:
            return conf.models.forensic
        if gemini_headroom_ok(conf, gemini_quota_override=gemini_quota_override, now=now):
            return conf.models.architect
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
    """Return ordinal capacity tier for a model identifier to detect downward Gemini 4 switches."""
    if not model_lower:
        return None
    if model_lower in _carbon_aliases(conf) or "carbon" in model_lower:
        return 4
    neon_xhigh_aliases = {
        conf.models.builder_xhigh.lower(),
        "gemini-4-neon-xhigh",
        "gemini 4 neon (xhigh)",
    }
    if model_lower in neon_xhigh_aliases or "neon-xhigh" in model_lower:
        return 3
    neon_high_aliases = {
        conf.models.builder_high.lower(),
        "gemini-4-neon-high",
        "gemini 4 neon (high)",
        "orchestrator (neon)",
        "gemini-pro-orchestrator-neon",
    }
    if model_lower in neon_high_aliases or "neon-high" in model_lower:
        return 2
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
    if model_lower.startswith(("gemini-4-hydrogen-", "gemini 4 hydrogen")):
        return 0 if "low" in model_lower else 1
    if model_lower.startswith(("claude-", "claude ")):
        if "opus" in model_lower:
            return None
        return 0 if ("low" in model_lower or "haiku" in model_lower) else 1
    return None


def _is_downward_gemini_model_switch(stored_eff: str, req_lower: str, conf: RouterConfig) -> bool:
    """Return True when switching a warm Gemini 4 worker to a strictly lower capacity tier."""
    if not stored_eff.startswith("gemini-4-") or not req_lower or req_lower == stored_eff:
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
    consecutive_spec_rounds: int = 0,
    gemini_window_seconds_override: float | None = None,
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
        consecutive_spec_rounds=consecutive_spec_rounds,
        gemini_window_seconds_override=gemini_window_seconds_override,
    )
    action = str(args.get("action") or "").strip().lower()
    stored_role = str((roster_entry or {}).get("role_class") or "")
    if (
        action == "model"
        and exp.decision == "allow"
        and exp.rule_id != "turn_flag.allow_gemini"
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
                config_sources=exp.config_sources,
                config_warnings=exp.config_warnings,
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
    consecutive_spec_rounds: int = 0,
    gemini_window_seconds_override: float | None = None,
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
    gem_rem = gemini_remaining_fraction(override=gemini_quota_override, now=now)
    spec_floor, sub_floor = effective_builder_xhigh_floors(
        conf,
        gemini_quota_override=gemini_quota_override,
        gemini_reset_ts_override=gemini_reset_ts_override,
        gemini_window_seconds_override=gemini_window_seconds_override,
        now=now,
    )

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
            gemini_quota=gem_rem,
            carbon_neon_exclusive=exclusive_state,
            preset=conf.preset,
            config_sources=conf.sources,
            config_warnings=conf.config_warnings,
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
            )
            or bool(worker_tags & EXHAUSTED_FLAGS)
            or bool(turn_flags & EXHAUSTED_FLAGS)
        )
        stored_brief = str((roster_entry or {}).get("brief") or "")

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
            # Rule C: Mid-flight escalation to builder_xhigh
            if req_lower in neon_xhigh_aliases:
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
            stored_eff = str((roster_entry or {}).get("effective_model") or "").strip().lower()
            hyst_bytes = conf.thresholds.cache_hysteresis_transcript_bytes
            if (
                hyst_bytes > 0
                and stored_eff.startswith("gemini-4-")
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
                        "[grunt] / [builder-high] worker instead (or pass [allow-stepdown])."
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
                and (
                    req_lower in grunt_targets
                    or req_lower.startswith(("claude-sonnet-", "claude-haiku-", "gemini-4-hydrogen-"))
                )
            ):
                want_low = (
                    req_lower in {conf.models.grunt_low.lower(), conf.models.failover_grunt_low.lower()}
                    or "low" in req_lower
                    or "haiku" in req_lower
                )
                target_g = (
                    (conf.models.failover_grunt_low if exhausted_sw else conf.models.grunt_low)
                    if want_low
                    else (conf.models.failover_grunt_high if exhausted_sw else conf.models.grunt_high)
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
                    "Rely on reactive swarm_wait and NotificationTimeoutSeconds instead (or pass [allow-monitor])."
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
                    "Stage 4 auditor (or pass [allow-red-audit])."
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
                    "the verified git diff (or pass [allow-spec-audit])."
                ),
                decision="deny",
                exclusive_state=carbon_neon_only,
            )

    # Stage 0: [carbon-neon] / [architect-builder-only] and code-scoped exclusivity regimes
    prose_cap = conf.thresholds.max_prose_audit_rounds
    prose_cap_reached = prose_cap > 0 and consecutive_prose_rounds >= prose_cap
    is_build_override = bool(worker_tags & _ARCHITECT_BUILD_TAGS)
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
            )
            or bool(worker_tags & EXHAUSTED_FLAGS)
            or bool(turn_flags & EXHAUSTED_FLAGS)
        )
        target_grunt = grunt_model(w_name, brief, exhausted_light, conf)
        overwrite = _resolve_grunt_overwrite(
            req_lower,
            target_grunt,
            exhausted_light,
            "[grunt-low]" in worker_tags,
            conf,
        )
        regime = "failover grunt tier (Claude <= 2%)" if exhausted_light else "primary grunt tier"
        return _make(
            "grunt.code_exclusivity_light_offload",
            f"Code-scoped exclusivity: light mechanical worker offloaded to {target_grunt} ({regime}).",
            overwrite_model=overwrite,
            effective_model=overwrite or req_model or target_grunt,
            exhausted_state=exhausted_light,
            exclusive_state=False,
        )

    if any_exclusivity:
        wants_carbon = not is_quarantined_scout and (
            is_build_override
            or (is_explicit_carbon and is_carbon_authorized_role(w_name, brief, conf))
            or (
                bool(worker_tags & (_ARCHITECT_ROLE_TAGS | _CROSS_AUDIT_TAGS))
                and is_carbon_authorized_role(w_name, brief, conf)
            )
        )
        if wants_carbon and gemini_headroom_ok(
            conf,
            conf.thresholds.gemini_min_fallback_quota,
            gemini_quota_override=gemini_quota_override,
            now=now,
        ):
            if prose_cap_reached and not is_build_override:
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
                )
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
        )
        or bool(worker_tags & EXHAUSTED_FLAGS)
        or bool(turn_flags & EXHAUSTED_FLAGS)
    )

    # Stage 1: Explicit header [grunt] / [grunt-low] and quarantined [q-scout] / [scout-low]
    # always win before body quotes, legacy rewrites, or heuristics.
    if worker_tags & {"[grunt]", "[grunt-low]"}:
        target_grunt = grunt_model(w_name, brief, exhausted, conf)
        overwrite = _resolve_grunt_overwrite(
            req_lower, target_grunt, exhausted, "[grunt-low]" in worker_tags, conf
        )
        regime = "failover grunt tier (Claude <= 2%)" if exhausted else "primary grunt tier"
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
        )
        if (
            prose_cap_reached
            and not is_build_override
            and target.lower() == conf.models.architect.lower()
        ):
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
            )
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
    if "hydrogen-xhigh" in req_lower or "hydrogen (xhigh)" in req_lower:
        return _rewrite_via_alloy(
            "hydrogen.xhigh_pareto_rewrite",
            "Pareto-dominated Hydrogen XHigh request rewritten to Alloy target",
        )

    # Stage 3: Untagged Grunt Work
    if is_grunt_task(w_name, brief, conf) and not (worker_tags & _NON_GRUNT_TAGS):
        target_grunt = grunt_model(w_name, brief, exhausted, conf)
        overwrite = _resolve_grunt_overwrite(req_lower, target_grunt, exhausted, False, conf)
        regime = "failover grunt tier (Claude <= 2%)" if exhausted else "primary grunt tier"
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
            if not exhausted:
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
                    )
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
                overwrite = None if req_lower == conf.models.forensic.lower() else conf.models.forensic
                return _make(
                    "cross_audit.forensic",
                    "Explicit [cross-audit]/[triad-audit] header routed to Forensic third-family reviewer.",
                    overwrite_model=overwrite,
                    effective_model=conf.models.forensic,
                    exhausted_state=False,
                )
            if gemini_headroom_ok(conf, gemini_quota_override=gemini_quota_override, now=now):
                if prose_cap_reached and not is_build_override:
                    target = _prose_cap_overflow_model(
                        w_name,
                        brief,
                        conf,
                        claude_exhausted=True,
                        carbon_neon_only=False,
                        gemini_quota_override=gemini_quota_override,
                        gemini_reset_ts_override=gemini_reset_ts_override,
                        now=now,
                        gemini_window_seconds_override=gemini_window_seconds_override,
                    )
                    overwrite = None if req_lower == target.lower() else target
                    return _make(
                        "carbon.prose_audit_cap_redirect",
                        (
                            f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                            f"without an intervening Builder spawn; redirected to {target}."
                        ),
                        overwrite_model=overwrite,
                        effective_model=target,
                        exhausted_state=True,
                    )
                overwrite = None if req_lower == conf.models.architect.lower() else conf.models.architect
                return _make(
                    "cross_audit.dyad_fallback",
                    "Primary/forensic pool exhausted; [cross-audit]/[triad-audit] failed over to Architect dyad reviewer.",
                    overwrite_model=overwrite,
                    effective_model=conf.models.architect,
                    exhausted_state=True,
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
                )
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
                )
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
        return _make(
            "carbon.coding_loop_redirect",
            f"Architect coding/rebuild loop redirected to {target} to protect frontier reasoning quota.",
            overwrite_model=target,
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
            )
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
    if req_lower in neon_xhigh_aliases:
        if (
            "[scout]" in worker_tags
            and not (worker_tags & _NEON_UPGRADE_TAGS)
            and gem_rem >= conf.thresholds.gemini_min_fallback_quota
        ):
            overwrite = None if req_lower == conf.models.builder_high.lower() else conf.models.builder_high
            return _make(
                "scout.tag_high",
                "Explicit [scout] header routed to Builder High for disposable 1M-context structural digest.",
                overwrite_model=overwrite,
                effective_model=conf.models.builder_high,
                exhausted_state=exhausted,
            )
        if (
            (worker_tags & _NEON_HIGH_TAGS)
            and not (worker_tags & _NEON_UPGRADE_TAGS)
            and gem_rem >= conf.thresholds.gemini_min_fallback_quota
        ):
            overwrite = None if req_lower == conf.models.builder_high.lower() else conf.models.builder_high
            return _make(
                "neon.tag_high",
                "Explicit [builder-high]/[neon-high] worker tag routed to Builder High.",
                overwrite_model=overwrite,
                effective_model=conf.models.builder_high,
                exhausted_state=exhausted,
            )
        if gem_rem >= spec_floor:
            return _make(
                "neon.explicit_xhigh",
                "Explicit Builder XHigh request preserved with healthy headroom.",
                overwrite_model=None,
                effective_model=conf.models.builder_xhigh,
                exhausted_state=exhausted,
            )
        if gem_rem >= conf.thresholds.gemini_min_fallback_quota:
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
                "neon.xhigh_quota_stepdown",
                f"Explicit Builder XHigh stepped down to {target} under constrained Builder headroom.",
                overwrite_model=overwrite,
                effective_model=target,
                exhausted_state=exhausted,
            )

    if req_lower in neon_high_aliases:
        if (worker_tags & _NEON_UPGRADE_TAGS) and gem_rem >= spec_floor:
            return _make(
                "neon.dyad_or_kernel_upgrade",
                "Dyad/research/kernel tag on Builder High upgraded to Builder XHigh.",
                overwrite_model=conf.models.builder_xhigh,
                exhausted_state=exhausted,
            )
        if "[scout]" in worker_tags and gem_rem >= conf.thresholds.gemini_min_fallback_quota:
            overwrite = None if req_lower == conf.models.builder_high.lower() else conf.models.builder_high
            return _make(
                "scout.tag_high",
                "Explicit [scout] header routed to Builder High for disposable 1M-context structural digest.",
                overwrite_model=overwrite,
                effective_model=conf.models.builder_high,
                exhausted_state=exhausted,
            )
        if gem_rem >= conf.thresholds.gemini_min_fallback_quota:
            return _make(
                "neon.explicit_high",
                "Explicit Builder High request preserved.",
                overwrite_model=None,
                effective_model=conf.models.builder_high,
                exhausted_state=exhausted,
            )

    if worker_tags & _NEON_UPGRADE_TAGS:
        if gem_rem >= spec_floor:
            return _make(
                "neon.tag_xhigh",
                "Explicit Tier A Builder/dyad/research/kernel worker tag routed to Builder XHigh.",
                overwrite_model=conf.models.builder_xhigh,
                exhausted_state=exhausted,
            )
        if gem_rem >= conf.thresholds.gemini_min_fallback_quota:
            return _make(
                "neon.tag_high_quota_saver",
                "Explicit Tier A Builder worker tag stepped down to Builder High under constrained Builder headroom.",
                overwrite_model=conf.models.builder_high,
                exhausted_state=exhausted,
            )

    if "[scout]" in worker_tags and gem_rem >= conf.thresholds.gemini_min_fallback_quota:
        overwrite = None if req_lower == conf.models.builder_high.lower() else conf.models.builder_high
        return _make(
            "scout.tag_high",
            "Explicit [scout] header routed to Builder High for disposable 1M-context structural digest.",
            overwrite_model=overwrite,
            effective_model=conf.models.builder_high,
            exhausted_state=exhausted,
        )

    if (worker_tags & _NEON_HIGH_TAGS) and gem_rem >= conf.thresholds.gemini_min_fallback_quota:
        return _make(
            "neon.tag_high",
            "Explicit [builder-high]/[neon-high] worker tag routed to Builder High.",
            overwrite_model=conf.models.builder_high,
            exhausted_state=exhausted,
        )

    if worker_tags & {"[builder]", "[neon]"}:
        if gem_rem >= sub_floor or (
            is_neon_xhigh_task(w_name, brief, conf) and gem_rem >= spec_floor
        ):
            return _make(
                "neon.tag_xhigh",
                "Explicit Builder worker tag routed to Builder XHigh.",
                overwrite_model=conf.models.builder_xhigh,
                exhausted_state=exhausted,
            )
        if gem_rem >= conf.thresholds.gemini_min_fallback_quota:
            return _make(
                "neon.tag_high_quota_saver",
                "Explicit Builder worker tag stepped down to Builder High under moderate Builder headroom.",
                overwrite_model=conf.models.builder_high,
                exhausted_state=exhausted,
            )

    # Stage 6: Claude Exhaustion Regime
    if exhausted:
        failover_ids = {
            conf.models.failover_grunt_high.lower(),
            conf.models.failover_grunt_low.lower(),
        }
        if req_lower in failover_ids or req_lower.startswith(
            ("gemini-4-hydrogen-", "gemini 4 hydrogen")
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
        if (
            prose_cap_reached
            and not is_build_override
            and target.lower() == conf.models.architect.lower()
        ):
            target = _prose_cap_overflow_model(
                w_name,
                brief,
                conf,
                claude_exhausted=True,
                carbon_neon_only=False,
                gemini_quota_override=gemini_quota_override,
                gemini_reset_ts_override=gemini_reset_ts_override,
                now=now,
                gemini_window_seconds_override=gemini_window_seconds_override,
            )
            overwrite = None if req_lower == target.lower() else target
            return _make(
                "carbon.prose_audit_cap_redirect",
                (
                    f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                    f"without an intervening Builder spawn; redirected to {target}."
                ),
                overwrite_model=overwrite,
                effective_model=target,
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
                )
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
            (gpt_quota_override is not None or claude_quota_override is None)
            and gem_rem > conf.thresholds.gemini_min_fallback_quota
            and gpt_pool_exhausted(
                now=now,
                cfg=conf,
                gemini_quota_override=gemini_quota_override,
                gpt_quota_override=gpt_quota_override,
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
                target = _prose_cap_overflow_model(
                    w_name,
                    brief,
                    conf,
                    claude_exhausted=True,
                    carbon_neon_only=False,
                    gemini_quota_override=gemini_quota_override,
                    gemini_reset_ts_override=gemini_reset_ts_override,
                    now=now,
                    gemini_window_seconds_override=gemini_window_seconds_override,
                )
                overwrite = None if req_lower == target.lower() else target
                return _make(
                    "carbon.prose_audit_cap_redirect",
                    (
                        f"Consecutive Architect prose-audit cap reached (max_prose_audit_rounds={prose_cap}) "
                        f"without an intervening Builder spawn; redirected to {target}."
                    ),
                    overwrite_model=overwrite,
                    effective_model=target,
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
    target = classify_alloy_worker(
        w_name,
        brief,
        conf,
        claude_exhausted=exhausted,
        gemini_quota_override=gemini_quota_override,
        gemini_reset_ts_override=gemini_reset_ts_override,
        now=now,
        gemini_window_seconds_override=gemini_window_seconds_override,
    )
    if (
        prose_cap_reached
        and not is_build_override
        and target.lower() == conf.models.architect.lower()
    ):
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
        )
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
    overwrite = None if req_lower == target.lower() else target
    return _make(
        "default.alloy_classify",
        f"Omitted/default model classified by Model Alloy policy to {target}.",
        overwrite_model=overwrite,
        effective_model=target,
        exhausted_state=exhausted,
    )


_PROSE_AUDIT_ALLOWED_RULES: frozenset[str] = frozenset({
    "exclusivity.carbon",
    "carbon.explicit_authorized",
    "carbon.tag_authorized",
    "cross_audit.forensic",
    "cross_audit.dyad_fallback",
    "opus.gated",
    "claude.exhausted_failover",
    "argon.superseded",
    "hydrogen.xhigh_pareto_rewrite",
    "default.alloy_classify",
})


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
        raw_ts = val.get("ts", 0.0)
        ts = float(raw_ts) if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool) else 0.0
        ordered.append((ts, key[len(prefix) :], val))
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

    worker_tags = set(exp.worker_tags)
    eff_low = exp.effective_model.lower()
    builder_models = {
        conf.models.builder_xhigh.lower(),
        conf.models.builder_high.lower(),
    }
    is_prose_audit_allowed = (
        action == "add"
        and exp.rule_id in _PROSE_AUDIT_ALLOWED_RULES
        and not (worker_tags & _ARCHITECT_BUILD_TAGS)
        and eff_low == conf.models.architect.lower()
    )
    is_spec_audit_allowed = (
        action == "add"
        and exp.rule_id in _PROSE_AUDIT_ALLOWED_RULES
        and is_spec_only_audit_dispatch(
            w_name,
            brief,
            worker_tags,
            str(args.get("model") or "").strip().lower(),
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
        )
        and eff_low in builder_models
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
            eff_low in {conf.models.architect.lower(), conf.models.forensic.lower()}
            and not (worker_tags & _ARCHITECT_BUILD_TAGS)
            and exp.rule_id in _PROSE_AUDIT_ALLOWED_RULES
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
            "ts": cur_now,
        }
        roster_state[f"{conv_key}:{w_lower}"] = dict(roster_record)
        raw_tasks = args.get("tasks")
        raw_n = args.get("n")
        if isinstance(raw_tasks, list) and len(raw_tasks) > 0:
            for idx in range(1, len(raw_tasks) + 1):
                roster_state[f"{conv_key}:{w_lower}-{idx}"] = dict(roster_record)
        elif isinstance(raw_n, int) and not isinstance(raw_n, bool) and raw_n > 1:
            for idx in range(1, min(raw_n, 64) + 1):
                roster_state[f"{conv_key}:{w_lower}-{idx}"] = dict(roster_record)
        roster_dirty = True
    elif action == "model" and w_lower:
        r_key = f"{conv_key}:{w_lower}"
        if r_key in roster_state:
            updated_entry = dict(roster_state[r_key])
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
        or action not in ("add", "model")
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
    )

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
