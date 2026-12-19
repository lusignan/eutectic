"""Code-span masking, header tag extraction, and negation-safe text scrubbing."""
from __future__ import annotations

import re

_CODE_SPAN_RE = re.compile(r"```.*?```|`[^`]*`", re.DOTALL)

BYPASS_TURN_FLAGS: frozenset[str] = frozenset({
    "[bypass-eutectic]",
    "[bypass-router]",
})

INLINE_EDIT_TURN_FLAGS: frozenset[str] = frozenset({
    "[allow-inline]",
    "[allow-gemini]",
    "[inline-gemini]",
})

EXHAUSTED_FLAGS: frozenset[str] = frozenset({
    "[claude-exhausted]",
    "[primary-exhausted]",
})

OPUS_EXHAUSTED_FLAGS: frozenset[str] = frozenset({
    "[opus-exhausted]",
})

EXCLUSIVITY_FLAGS: frozenset[str] = frozenset({
    "[carbon-neon]",
    "[architect-builder-only]",
})

CLEAN_ROOM_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-fork]",
    "[allow-rationale]",
    "[allow-red-audit]",
})

SCOUT_TAGS: frozenset[str] = frozenset({
    "[scout]",
})

QUARANTINED_SCOUT_TAGS: frozenset[str] = frozenset({
    "[q-scout]",
    "[scout-low]",
})

CODE_EXCLUSIVITY_FLAGS: frozenset[str] = frozenset({
    "[architect-builder-code]",
    "[carbon-neon-code]",
})

MONITOR_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-monitor]",
})

SCHEDULE_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-schedule]",
})

LONG_WORKER_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-long-worker]",
})

PARENT_READ_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-parent-reads]",
})

RED_AUDIT_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-red-audit]",
})

SPEC_AUDIT_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-spec-audit]",
})

STEPDOWN_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-stepdown]",
})

REREAD_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-reread]",
})

WORKER_EDIT_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-worker-edit]",
})

TEST_LOCK_TAGS: frozenset[str] = frozenset({
    "[locked-tests]",
    "[ratchet]",
})

TEST_EDIT_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-test-edit]",
})

EMPTY_WAIT_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-empty-wait]",
})

LARGE_DIFF_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-large-diff]",
})

UNMENTIONED_POST_OVERRIDE_FLAGS: frozenset[str] = frozenset({
    "[allow-unmentioned-post]",
})

_WORKER_TAG_RE = re.compile(
    r"\[(?:grunt-low|grunt|q-scout|scout-low|scout|swarm-monitor"
    r"|neon-kernel|neon-research|neon-dyad|neon-high|neon"
    r"|helium-xhigh|helium-high|helium-low|helium"
    r"|builder-xhigh|builder-research|builder-dyad|builder-high|builder"
    r"|carbon-build|carbon-dyad|carbon-neon-code|carbon-neon|carbon"
    r"|architect-build|architect-dyad|architect-builder-code|architect-builder-only|architect"
    r"|cross-audit|triad-audit|dyad|opus|forensic|sonnet"
    r"|locked-tests|ratchet"
    r"|claude-exhausted|primary-exhausted|opus-exhausted"
    r"|allow-fork|allow-rationale|allow-red-audit|allow-spec-audit|allow-monitor|allow-long-worker"
    r"|allow-stepdown|allow-reread|allow-worker-edit|allow-test-edit"
    r"|allow-empty-wait|allow-large-diff|allow-unmentioned-post)\]",
    re.IGNORECASE,
)

_TURN_FLAG_RE = re.compile(
    r"\[(?:allow-gemini|inline-gemini|allow-inline|bypass-eutectic|bypass-router"
    r"|claude-exhausted|primary-exhausted|opus-exhausted"
    r"|carbon-neon-code|carbon-neon|architect-builder-code|architect-builder-only|dyad"
    r"|q-scout|scout-low|locked-tests|ratchet"
    r"|allow-fork|allow-rationale|allow-red-audit|allow-spec-audit"
    r"|allow-monitor|allow-schedule|allow-long-worker|allow-parent-reads"
    r"|allow-stepdown|allow-reread|allow-worker-edit|allow-test-edit"
    r"|allow-empty-wait|allow-large-diff|allow-unmentioned-post)\]",
    re.IGNORECASE,
)

_CARBON_NEON_PHRASE_RE = re.compile(
    r"\b(?:carbon\s*(?:and|\+|&|/)\s*neon|architect\s*(?:and|\+|&|/)\s*builder)\s+exclusively\b",
    re.IGNORECASE,
)

_TOOL_OR_PATCH_TERM = (
    r"(?:edit_file|write_file|replace_file_content|multi_replace_file_content"
    r"|write_to_file|file\s+edits?|patches\b|patch\b)"
)

_NEGATED_CODING_RE = re.compile(
    r"\b(?:do\s+not|don't|never|must\s+not|without|forbid\w*|prohibit\w*|avoid|no)\s+"
    r"(?:call\w*|us\w*|run\w*|invok\w*|mak\w*|perform\w*|apply\w*|touch\w*)?\s*"
    r"(?:any\s+)?"
    + _TOOL_OR_PATCH_TERM
    + r"(?:\s*(?:,|/|\bor\b|\band\b|\bnor\b)\s*"
    + _TOOL_OR_PATCH_TERM
    + r")*",
    re.IGNORECASE,
)

_AUDIT_PATCH_NOUN_RE = re.compile(
    r"\b(?:audit\w*|review\w*|inspect\w*|verif\w*|check\w*|red-team\w*"
    r"|evaluat\w*|diagnos\w*|critiqu\w*)\s+(?:the\s+|this\s+|each\s+|all\s+)?patch(?:es)?\b",
    re.IGNORECASE,
)

_SYSTEM_MESSAGE_BLOCK_RE = re.compile(
    r"<SYSTEM_MESSAGE\b[^>]*>.*?</SYSTEM_MESSAGE>",
    re.IGNORECASE | re.DOTALL,
)

_WORKER_ASSIGNMENT_BOILERPLATE_RE = re.compile(
    r"<swarm_worker>|you\s+have\s+just\s+started\.\s*your\s+assignment|you\s+are\s+a\s+worker",
    re.IGNORECASE,
)

_AUDIT_CLAUSE_SPLIT_RE = re.compile(
    r"[.;,!?\n]+|\b(?:so|but|therefore)\b",
    re.IGNORECASE,
)

_AUDIT_DIRECTIVE_NEG_PREFIX_RE = re.compile(
    r"(?:"
    r"\b(?:do\s+not|don['\u2019]t|does\s+not|doesn['\u2019]t|did\s+not|didn['\u2019]t"
    r"|never|must\s+not|mustn['\u2019]t|should\s+not|shouldn['\u2019]t"
    r"|cannot|can['\u2019]t|will\s+not|won['\u2019]t|would\s+not|wouldn['\u2019]t"
    r"|avoid|without|forbid\w*|prohibit\w*|refuse\s+to|rather\s+not|better\s+not"
    r"|let['\u2019]s\s+not|please\s+not|not|no)"
    r"\s+(?:(?:just|ever|actually|really|still|automatically|blindly|silently)\s+)*"
    r")$",
    re.IGNORECASE,
)

_NEGATED_CLAUSE_ACTION_RE = re.compile(
    r"\b(?:do\s+not|don['\u2019]t|does\s+not|doesn['\u2019]t|did\s+not|didn['\u2019]t"
    r"|never|must\s+not|mustn['\u2019]t|should\s+not|shouldn['\u2019]t"
    r"|cannot|can['\u2019]t|will\s+not|won['\u2019]t|would\s+not|wouldn['\u2019]t"
    r"|avoid|without|forbid\w*|prohibit\w*)\s+"
    r"(?:(?:just|ever|actually|really|still)\s+)*"
    r"(?:us(?:e|ing)|run(?:ning)?|rout(?:e|ing)|audit(?:ing)?|review(?:ing)?"
    r"|switch(?:ing)?|swap(?:ping)?|pick(?:ing)?|choos(?:e|ing)|select(?:ing)?|skip(?:ping)?)\b",
    re.IGNORECASE,
)

_OR_NOR_SUFFIX_RE = re.compile(r"\b(?:or|nor)\s+$", re.IGNORECASE)

_AUDIT_OVERRIDE_PHRASE_RE = re.compile(
    r"\b(?:"
    r"(?P<neon>use\s+(?:gemini(?:-4)?-)?neon(?:-(?:high|xhigh|low))?)"
    r"|(?P<helium>use\s+(?:gemini[-\s])?helium(?:-(?:high|xhigh|medium|low))?)"
    r"|(?P<hydrogen>use\s+(?:gemini(?:-4)?-)?hydrogen(?:-(?:high|xhigh|low))?)"
    r"|(?P<carbon>use\s+(?:gemini(?:-4)?-)?carbon(?:-(?:high|xhigh|low))?)"
    r"|(?P<gemini>use\s+gemini(?:-4(?:-(?:carbon|neon|hydrogen|helium)(?:-(?:high|xhigh|medium|low))?)?)?)"
    r"|(?P<instead>instead\s+of\s+(?:claude\s+|claude-)?(?:opus|claude)(?:-[\w.-]+)?)"
    r"|(?P<skip>skip(?:ping)?\s+(?:claude\s+|claude-)?(?:opus|claude)(?:-[\w.-]+)?)"
    r")(?![-\w])",
    re.IGNORECASE,
)


def strip_code_spans(text: str) -> str:
    """Strip fenced (```...```) and inline (`...`) markdown code spans."""
    return _CODE_SPAN_RE.sub(" ", text or "")


def mask_code_spans(text: str) -> str:
    """Blank markdown code spans while preserving character offsets and line breaks."""
    return _CODE_SPAN_RE.sub(
        lambda m: "".join("\n" if ch == "\n" else " " for ch in m.group(0)),
        text or "",
    )


def scrub_negated_coding_markers(text: str) -> str:
    """Neutralize negated edit/tool prohibitions and audit/review noun phrases referencing patches."""
    if not text:
        return ""
    scrubbed = _NEGATED_CODING_RE.sub(" ", text)
    return _AUDIT_PATCH_NOUN_RE.sub(" ", scrubbed)


def extract_worker_tags(worker_name: str, brief: str) -> set[str]:
    """Extract explicit worker role tags from worker_name + brief header (first non-empty line / 240 chars)."""
    clean_name = strip_code_spans(worker_name)
    raw_stripped = (brief or "").lstrip()
    masked_brief = mask_code_spans(raw_stripped)
    head_window = masked_brief[:240]
    first_line = ""
    if "\n" in raw_stripped:
        first_raw_line = next((ln for ln in raw_stripped.splitlines() if ln.strip()), "")
        first_line = strip_code_spans(first_raw_line)[:240]
    header_text = f"{clean_name}\n{first_line}\n{head_window}".lower()
    return {m.lower() for m in _WORKER_TAG_RE.findall(header_text)}


def extract_turn_flags(last_input: str) -> set[str]:
    """Extract turn-level escape flags from last_input (never worker role tags or code spans)."""
    clean_input = strip_code_spans(last_input).lower()
    return {m.lower() for m in _TURN_FLAG_RE.findall(clean_input)}


def is_carbon_neon_exclusive(
    worker_tags: set[str],
    turn_flags: set[str],
    last_input: str,
    brief: str,
    cfg_exclusivity: str = "",
) -> bool:
    """Return True when config, user input, or worker header requests strict Architect/Builder exclusivity."""
    if cfg_exclusivity.strip().lower() in ("architect-builder-only", "carbon-neon"):
        return True
    if (worker_tags & EXCLUSIVITY_FLAGS) or (turn_flags & EXCLUSIVITY_FLAGS):
        return True
    clean_in = strip_code_spans(last_input)
    if clean_in and _CARBON_NEON_PHRASE_RE.search(clean_in):
        return True
    clean_brief_head = strip_code_spans((brief or "").lstrip())[:400]
    return bool(clean_brief_head and _CARBON_NEON_PHRASE_RE.search(clean_brief_head))


def is_code_scoped_exclusive(
    worker_tags: set[str],
    turn_flags: set[str],
    cfg_exclusivity: str = "",
) -> bool:
    """Return True when config, turn flags, or worker header requests code-scoped exclusivity."""
    if cfg_exclusivity.strip().lower().replace("_", "-") in (
        "architect-builder-code",
        "carbon-neon-code",
    ):
        return True
    return bool((worker_tags | turn_flags) & CODE_EXCLUSIVITY_FLAGS)


def extract_audit_family_override(text: str) -> str | None:
    """Parse an explicit plain-English audit family override from genuine human turn input.

    Returns ``"neon"``, ``"hydrogen"``, ``"helium"``, ``"gemini"``, or ``None``. Ignores fenced/inline
    code spans, ``<SYSTEM_MESSAGE>`` envelopes, worker-assignment boilerplate, and negated
    clauses (e.g. ``"do not use gemini"``, ``"don't skip opus"``, ``"never skip claude"``).
    """
    if not text or not text.strip():
        return None
    without_sys = _SYSTEM_MESSAGE_BLOCK_RE.sub(" ", text)
    clean = strip_code_spans(without_sys)
    if not clean.strip() or _WORKER_ASSIGNMENT_BOILERPLATE_RE.search(clean):
        return None

    specific_choice: str | None = None
    has_generic_gemini = False
    for clause in _AUDIT_CLAUSE_SPLIT_RE.split(clean):
        if not clause.strip():
            continue
        for match in _AUDIT_OVERRIDE_PHRASE_RE.finditer(clause):
            prefix = clause[: match.start()]
            kind = match.lastgroup or ""
            if _AUDIT_DIRECTIVE_NEG_PREFIX_RE.search(prefix):
                continue
            if kind == "instead":
                if _NEGATED_CLAUSE_ACTION_RE.search(prefix):
                    continue
            elif _NEGATED_CLAUSE_ACTION_RE.search(prefix) and _OR_NOR_SUFFIX_RE.search(prefix):
                continue

            if kind in ("neon", "hydrogen", "helium", "carbon"):
                specific_choice = kind
            elif kind in ("gemini", "instead", "skip"):
                has_generic_gemini = True

    if specific_choice == "carbon":
        return "gemini"
    if specific_choice is not None:
        return specific_choice
    if has_generic_gemini:
        return "gemini"
    return None
