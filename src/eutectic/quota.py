"""Dual-window resetTime-aware quota polling, caching, and PostToolUse flush-race state machine."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from .config import RouterConfig, quota_cache_path, worker_roster_state_path
from .text import strip_code_spans

QUOTA_ERROR_MARKERS: tuple[str, ...] = (
    "resource_exhausted",
    "quota",
    "rate limit",
    "rate_limit",
    "429",
    "too many requests",
)

_CLAUDE_OR_THIRD_PARTY_MODEL_TOKENS: tuple[str, ...] = (
    "claude",
    "sonnet",
    "opus",
    "haiku",
    "gpt",
)

TRANSIENT_429_POOLS: frozenset[str] = frozenset({
    "claude-opus",
    "claude-sonnet",
    "claude-haiku",
    "gpt",
    "gemini",
})

_TRANSIENT_429_ERROR_FRAMING_TOKENS: tuple[str, ...] = (
    "error",
    "failed",
    "http 429",
    "code 429",
    "status 429",
    "resource_exhausted",
    "too many requests",
    "rate limit",
    "rate_limit",
    "overloaded",
)

_POOL_WORD_GPT_RE = re.compile(r"\bgpt(?:[-_][a-z0-9.]+)?\b", re.IGNORECASE)
_POOL_WORD_GEMINI_RE = re.compile(r"\bgemini(?:[-_][a-z0-9.]+)?\b", re.IGNORECASE)

_TAIL_QUOTA_SIGNAL_TOKENS: tuple[bytes, ...] = (
    b"429",
    b"resource_exhausted",
    b"quota",
    b"rate limit",
    b"rate_limit",
    b"too many requests",
)

_ISO_FRAC_RE = re.compile(r"\.(\d+)(?=[+-]\d\d:\d\d$)")
_UNTIL_ISO_RE = re.compile(
    r"(?:until|resets?\s+at)\s+(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))",
    re.IGNORECASE,
)
_QUOTA_LOW_WARNING_RE = re.compile(
    r"\[quota\]\s+model\s+([a-z0-9._-]+)\s+is\s+low\s+on\s+quota"
    r"\s*\(\s*(\d+(?:\.\d+)?%?)\s+remaining(?:,\s*resets?\s+at\s+([^)\s]+))?",
    re.IGNORECASE,
)
_SWARM_WORKER_CRASH_RE = re.compile(
    r"swarm\s+worker\s*\(\s*([a-z0-9_.-]+)\s*\)",
    re.IGNORECASE,
)
_RESETS_IN_RE = re.compile(
    r"resets\s+in\s+(?:(\d+)\s*d)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?![a-z]))?\s*(?:(\d+(?:\.\d+)?)\s*s)?",
    re.IGNORECASE,
)
_NON_ALERT_SYSTEM_MARKERS: tuple[str, ...] = (
    "plan mode is off:",
    "<plan>",
    "<user_request>",
    "<context_summary>",
    "you have just started. your assignment",
)
_FENCED_CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
_SYSTEM_WRAPPER_BOILERPLATE_RE = re.compile(
    r"(?:The following is a <SYSTEM_MESSAGE> not actually sent by the user\.?"
    r"(?:\s*It is provided by the system as important information to pay attention to\.?)?"
    r"|</?SYSTEM_MESSAGE>)",
    re.IGNORECASE,
)
_MESSAGE_ENVELOPE_START_RE = re.compile(
    r"(?:(?:^|(?<=\n)|(?<=<SYSTEM_MESSAGE>))[ \t]*\[Message\](?=\s|$))"
    r"|(?:(?<=[ \t])\[Message\](?:[ \t]+(?!content=)[a-z_][a-z0-9_-]*=[^\s\]]+)*?[ \t]+sender=[^\s\]]+)",
    re.IGNORECASE,
)
_MESSAGE_ENVELOPE_SENDER_RE = re.compile(
    r"^[ \t]*\[Message\](?:[ \t]+(?!content=)[a-z_][a-z0-9_-]*=[^\s\]]+)*?[ \t]+sender=([^\s\]]+)",
    re.IGNORECASE,
)
_QUOTED_LITERAL_RE = re.compile(
    r'"(?:[^"\\\n]|\\.)*"|(?<!\w)(?:[rRuUbBfF]{1,2})?\'(?:[^\'\\\n]|\\.)*\'(?!\w)'
)


def _scrub_system_alert_segment(segment: str) -> str:
    """Scrub fenced/inline code spans and quoted literals from a single alert segment."""
    scrubbed = strip_code_spans(segment)
    return _QUOTED_LITERAL_RE.sub(" ", scrubbed)


def _extract_system_alert_text(content: str) -> str:
    """Return scrubbed alert text for genuine host SYSTEM_MESSAGE rows, or '' for non-alert prose."""
    if not content:
        return ""

    fenced_spans = [(m.start(), m.end()) for m in _FENCED_CODE_BLOCK_RE.finditer(content)]

    def _in_fenced_span(pos: int) -> bool:
        return any(start <= pos < end for start, end in fenced_spans)

    envelope_starts = [
        m.start()
        for m in _MESSAGE_ENVELOPE_START_RE.finditer(content)
        if not _in_fenced_span(m.start())
    ]

    if not envelope_starts:
        low = content.lower()
        if any(marker in low for marker in _NON_ALERT_SYSTEM_MARKERS):
            return ""
        return _scrub_system_alert_segment(content)

    kept: list[str] = []

    leading = content[: envelope_starts[0]]
    leading_body = _SYSTEM_WRAPPER_BOILERPLATE_RE.sub("", leading).strip()
    if leading_body and not any(
        marker in leading_body.lower() for marker in _NON_ALERT_SYSTEM_MARKERS
    ):
        kept.append(_scrub_system_alert_segment(leading_body))

    for idx, start in enumerate(envelope_starts):
        end = envelope_starts[idx + 1] if idx + 1 < len(envelope_starts) else len(content)
        segment = content[start:end]
        m_sender = _MESSAGE_ENVELOPE_SENDER_RE.match(segment)
        if m_sender is None or m_sender.group(1).strip().lower() != "system":
            continue
        seg_low = segment.lower()
        if any(marker in seg_low for marker in _NON_ALERT_SYSTEM_MARKERS):
            continue
        if _SWARM_WORKER_CRASH_RE.search(segment):
            kept.append(strip_code_spans(segment))
        else:
            kept.append(_scrub_system_alert_segment(segment))

    return "\n".join(kept)


_AI_CREDITS_ACTIVE_MARKERS: tuple[str, ...] = (
    "ai credits are on",
    "keeps running on credits",
    "do not switch models for quota",
)


def detect_ai_credits_active(quota_note: Any) -> bool:
    """Return True when a swarm(models) ``quota_note`` reports active AI-credits quota overage."""
    if not isinstance(quota_note, str) or not quota_note:
        return False
    low = " ".join(quota_note.lower().split())
    return any(marker in low for marker in _AI_CREDITS_ACTIVE_MARKERS)


def model_pool_for(model_name: str) -> str | None:
    """Normalize a model identifier or display alias to its transient 429 cooldown pool key."""
    low = (model_name or "").strip().lower()
    if not low:
        return None
    if low in TRANSIENT_429_POOLS:
        return low
    if "opus" in low:
        return "claude-opus"
    if "sonnet" in low:
        return "claude-sonnet"
    if "haiku" in low:
        return "claude-haiku"
    if (
        "gpt" in low
        or "codex" in low
        or low in ("o1", "o3", "o4")
        or low.startswith(("o1-", "o3-", "o4-"))
    ):
        return "gpt"
    if "gemini" in low or any(tok in low for tok in ("carbon", "neon", "hydrogen", "helium", "argon")):
        return "gemini"
    return None


def _infer_pools_from_error_text(text_low: str, model_hint: str = "") -> set[str]:
    """Identify normalized transient-429 pool keys from a model hint and scrubbed alert text."""
    pools: set[str] = set()
    hinted = model_pool_for(model_hint)
    if hinted is not None:
        pools.add(hinted)
    if not text_low:
        return pools
    if "opus" in text_low:
        pools.add("claude-opus")
    if "sonnet" in text_low:
        pools.add("claude-sonnet")
    if "haiku" in text_low:
        pools.add("claude-haiku")
    if _POOL_WORD_GPT_RE.search(text_low):
        pools.add("gpt")
    if _POOL_WORD_GEMINI_RE.search(text_low):
        pools.add("gemini")
    return pools


def _transient_429_cooldown_seconds(conf: RouterConfig) -> float:
    """Return the effective per-pool transient HTTP 429 cooldown window in seconds."""
    th = conf.thresholds
    if th.transient_429_cooldown_seconds != 900.0:
        return float(th.transient_429_cooldown_seconds)
    if th.capacity_429_cooldown_seconds != 180.0:
        return float(th.capacity_429_cooldown_seconds)
    return float(th.transient_429_cooldown_seconds)


def _in_pool_429_cooldown(
    error_ts: float | None,
    now: float,
    conf: RouterConfig,
) -> bool:
    """Return True while a per-pool 429 error_ts remains inside the transient cooldown window."""
    if error_ts is None or error_ts <= 0.0:
        return False
    cooldown = _transient_429_cooldown_seconds(conf)
    if cooldown <= 0.0:
        return False
    return 0.0 <= (now - error_ts) < cooldown


def _extract_active_pool_429_ts(
    source: dict[str, Any] | None,
    now: float,
    conf: RouterConfig,
) -> dict[str, float]:
    """Return normalized {pool: error_ts} entries from `source` still inside transient 429 cooldown."""
    if not isinstance(source, dict):
        return {}
    raw = source.get("pool_429_ts")
    if not isinstance(raw, dict):
        return {}
    active: dict[str, float] = {}
    for raw_pool, raw_ts in raw.items():
        pool = model_pool_for(str(raw_pool))
        ts = _as_float(raw_ts)
        if pool is not None and ts is not None and _in_pool_429_cooldown(ts, now, conf):
            active[pool] = max(active.get(pool, 0.0), ts)
    return active


def _merge_active_pool_429_ts(
    target: dict[str, Any],
    cached: dict[str, Any] | None,
    now: float,
    conf: RouterConfig,
    extra: dict[str, float] | None = None,
) -> None:
    """Merge all active per-pool transient 429 timestamps into `target` without clearing active windows."""
    merged = _extract_active_pool_429_ts(cached, now, conf)
    for pool, ts in _extract_active_pool_429_ts(target, now, conf).items():
        merged[pool] = max(merged.get(pool, 0.0), ts)
    if extra:
        for raw_pool, raw_ts in extra.items():
            norm_pool = model_pool_for(str(raw_pool))
            if norm_pool is not None and _in_pool_429_cooldown(raw_ts, now, conf):
                merged[norm_pool] = max(merged.get(norm_pool, 0.0), float(raw_ts))
    if merged:
        target["pool_429_ts"] = merged
    else:
        target.pop("pool_429_ts", None)


def _clear_expired_reset_windows(
    snap: dict[str, Any],
    now: float,
    conf: RouterConfig,
) -> None:
    """Clear expired Claude/GPT reset timestamps, prune expired pool 429s, and replenish stale zeros."""
    th = conf.thresholds
    c_rst = _as_float(snap.get("claude_reset_ts"))
    if c_rst is not None and c_rst > 0.0 and now >= c_rst:
        snap["claude_reset_ts"] = None
        snap["exhausted"] = False
        c_rem = _as_float(snap.get("claude_rem"))
        if c_rem is None or c_rem <= th.claude_exhausted_threshold:
            snap["claude_rem"] = 1.0
    g_rst = _as_float(snap.get("gpt_reset_ts"))
    if g_rst is not None and g_rst > 0.0 and now >= g_rst:
        snap["gpt_reset_ts"] = None
        g_rem = _as_float(snap.get("gpt_rem"))
        if g_rem is None or g_rem <= th.claude_exhausted_threshold:
            snap["gpt_rem"] = 1.0
    _merge_active_pool_429_ts(snap, None, now, conf)


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically write JSON to path via a sibling temp file and os.replace."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, separators=(",", ":"))
        os.replace(tmp_name, path)
    except OSError:
        pass


def parse_iso_utc(raw: str) -> float | None:
    """Parse an ISO-8601 timestamp (including trailing 'Z' on Python 3.9) into UTC epoch seconds."""
    s = raw.strip()
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    s = _ISO_FRAC_RE.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), s)
    try:
        parsed = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return float(parsed.timestamp())


def parse_reset_timestamp(raw_text: str, base_ts: float) -> float | None:
    """Parse an 'until <ISO-8601>', 'resets at <ISO-8601>', or 'Resets in <duration>' offset into UTC epoch seconds."""
    if not raw_text:
        return None
    m_until = _UNTIL_ISO_RE.search(raw_text)
    if m_until:
        parsed = parse_iso_utc(m_until.group(1))
        if parsed is not None:
            return parsed
    for m_in in _RESETS_IN_RE.finditer(raw_text):
        if not any(g is not None for g in m_in.groups()):
            continue
        days = int(m_in.group(1)) if m_in.group(1) is not None else 0
        hours = int(m_in.group(2)) if m_in.group(2) is not None else 0
        mins = int(m_in.group(3)) if m_in.group(3) is not None else 0
        secs = float(m_in.group(4)) if m_in.group(4) is not None else 0.0
        delta = days * 86400.0 + hours * 3600.0 + mins * 60.0 + secs
        if delta > 0.0:
            return base_ts + delta
    return None


def parse_pct_fraction(raw: Any) -> float | None:
    """Parse a percentage string ('55%') or fractional float ('0.55') into [0.0, 1.0]."""
    s = str(raw or "").strip()
    if not s:
        return None
    if s.endswith("%"):
        s = s[:-1].strip()
        try:
            return float(s) / 100.0
        except ValueError:
            return None
    try:
        return float(s)
    except ValueError:
        return None


def _env_first(*names: str) -> str:
    for name in names:
        val = os.environ.get(name)
        if val is not None and val.strip() != "":
            return val.strip()
    return ""


def candidate_full_transcripts(transcript_path: str, now: float) -> list[Path]:
    """Collect active and recently modified transcript_full.jsonl paths for clean hook-env quota sensing."""
    seen: set[str] = set()
    out: list[Path] = []

    if transcript_path:
        tp = Path(transcript_path).expanduser()
        for cand in (tp.with_name("transcript_full.jsonl"), tp):
            key = str(cand)
            if key not in seen and cand.is_file():
                seen.add(key)
                out.append(cand)

    brain_override = _env_first("EUTECTIC_BRAIN_DIR", "MODEL_ROUTER_BRAIN_DIR", "AGY_ROUTER_BRAIN_DIR")
    if brain_override:
        brain_dir: Path | None = Path(brain_override).expanduser()
    elif transcript_path and "/brain/" in transcript_path:
        prefix = transcript_path.split("/brain/", 1)[0]
        brain_dir = Path(prefix) / "brain"
    else:
        try:
            brain_dir = Path.home() / ".gemini" / "antigravity" / "brain"
        except (OSError, RuntimeError):
            brain_dir = None

    if brain_dir is not None and brain_dir.is_dir():
        recent: list[tuple[float, Path]] = []
        try:
            for sub in brain_dir.iterdir():
                cand = sub / ".system_generated" / "logs" / "transcript_full.jsonl"
                try:
                    st = cand.stat()
                except OSError:
                    continue
                if (now - st.st_mtime) <= 604800.0:
                    recent.append((st.st_mtime, cand))
        except OSError:
            recent = []
        recent.sort(key=lambda item: item[0], reverse=True)
        for _, cand in recent[:8]:
            key = str(cand)
            if key not in seen:
                seen.add(key)
                out.append(cand)
    return out


def _resolve_active_transcript(transcript_path: str) -> Path | None:
    """Resolve the active transcript_full.jsonl (or fallback transcript) path if present."""
    if not transcript_path:
        return None
    tp = Path(transcript_path).expanduser()
    full = tp.with_name("transcript_full.jsonl")
    if full.is_file():
        return full
    if tp.is_file():
        return tp
    return None


def _active_transcript_for_check(
    transcript_path: str,
    cached: dict[str, Any] | None,
) -> Path | None:
    """Resolve explicit transcript_path or fall back to cached transcript_path when empty."""
    if transcript_path:
        return _resolve_active_transcript(transcript_path)
    if cached is not None:
        cached_tp = str(cached.get("transcript_path") or "").strip()
        if cached_tp:
            return _resolve_active_transcript(cached_tp)
    return None


def _transcript_cursor_stat(
    transcript_path: str,
    now: float,
) -> tuple[str, int, float] | None:
    """Capture (path_str, byte_size, mtime) of the active transcript before polling."""
    active = _resolve_active_transcript(transcript_path)
    if active is None and not transcript_path:
        cands = candidate_full_transcripts("", now)
        if cands:
            active = cands[0]
    if active is None:
        return None
    try:
        st = active.stat()
    except OSError:
        return None
    return str(active), int(st.st_size), float(st.st_mtime)


def _apply_transcript_cursor(
    snap: dict[str, Any],
    cursor: tuple[str, int, float] | None,
) -> None:
    """Stamp active transcript path, size, and mtime onto a quota cache snapshot."""
    if cursor is None:
        return
    path_str, byte_size, mtime = cursor
    snap["transcript_path"] = path_str
    snap["transcript_size"] = byte_size
    snap["transcript_mtime"] = mtime


def _tail_bytes_have_quota_signal(
    path: Path,
    start_offset: int,
    end_size: int,
    max_scan_bytes: int,
) -> bool:
    """Scan newly appended transcript bytes for quota/429 markers in sub-millisecond time."""
    if end_size <= 0:
        return False
    bounded_start = max(start_offset, end_size - max_scan_bytes)
    read_offset = max(0, bounded_start - 64) if bounded_start > 0 else 0
    if read_offset >= end_size:
        return False
    try:
        with path.open("rb") as fh:
            fh.seek(read_offset)
            chunk = fh.read(end_size - read_offset)
    except OSError:
        return False
    if read_offset < bounded_start:
        prefix_len = bounded_start - read_offset
        last_nl = chunk[:prefix_len].rfind(b"\n")
        if last_nl != -1:
            chunk = chunk[last_nl + 1 :]
    if not chunk:
        return False
    low = chunk.lower()
    return any(tok in low for tok in _TAIL_QUOTA_SIGNAL_TOKENS)


def _transcript_tail_invalidates_cache(
    transcript_path: str,
    cached: dict[str, Any],
    target_cache: Path,
    conf: RouterConfig,
) -> tuple[bool, str]:
    """Check whether transcript growth invalidates a TTL-fresh quota cache entry.

    Unchanged transcripts return (False, path) in O(1) via a single stat(). When the
    transcript grew or switched, scans newly appended tail bytes for quota/429 tokens:
    returns (True, path) to trigger immediate full re-poll on a signal, or advances
    the cached byte cursor without extending cached ts so subsequent checks stay O(1).
    """
    active = _active_transcript_for_check(transcript_path, cached)
    if active is None:
        return False, transcript_path
    try:
        st = active.stat()
    except OSError:
        return False, transcript_path

    cur_path = str(active)
    cur_size = int(st.st_size)
    cur_mtime = float(st.st_mtime)
    effective_path = transcript_path or cur_path

    cached_path = str(cached.get("transcript_path") or "")
    raw_cached_size = cached.get("transcript_size")
    cached_size = (
        int(raw_cached_size)
        if isinstance(raw_cached_size, int) and not isinstance(raw_cached_size, bool)
        else None
    )
    cached_mtime = _as_float(cached.get("transcript_mtime"))

    if (
        cached_path == cur_path
        and cached_size is not None
        and cur_size == cached_size
        and (cached_mtime is None or abs(cur_mtime - cached_mtime) <= 1e-6)
    ):
        return False, effective_path

    if cached_path == cur_path and cached_size is not None and cur_size > cached_size:
        scan_start = cached_size
    else:
        scan_start = 0

    if _tail_bytes_have_quota_signal(
        active,
        scan_start,
        cur_size,
        conf.thresholds.transcript_quota_scan_bytes,
    ):
        return True, effective_path

    advanced = dict(cached)
    advanced["transcript_path"] = cur_path
    advanced["transcript_size"] = cur_size
    advanced["transcript_mtime"] = cur_mtime
    atomic_write_json(target_cache, advanced)
    return False, effective_path


def _roster_worker_effective_model(
    worker_name: str,
    roster_data: dict[str, Any],
    cand_path: Path | None,
    transcript_path: str,
    event_ts: float = 0.0,
) -> str:
    """Return the lowercased effective_model for the matching worker_roster.json entry, or ''."""
    w_low = worker_name.strip().lower()
    if not w_low or not roster_data:
        return ""
    conv_hints: set[str] = set()
    if transcript_path:
        conv_hints.add(transcript_path.strip().lower())
    if cand_path is not None:
        conv_hints.add(str(cand_path).lower())
        conv_hints.add(str(cand_path.with_name("transcript.jsonl")).lower())
        if cand_path.parent.name == "logs" and cand_path.parent.parent.name == ".system_generated":
            conv_dir = cand_path.parent.parent.parent.name.strip().lower()
            if conv_dir:
                conv_hints.add(conv_dir)

    matches: list[tuple[bool, float, str]] = []
    suffix = f":{w_low}"
    for key, val in roster_data.items():
        if not isinstance(val, dict):
            continue
        k_low = str(key).strip().lower()
        if k_low == w_low:
            is_conv_match = False
        elif k_low.endswith(suffix):
            prefix = k_low[: -len(suffix)]
            is_conv_match = bool(prefix and prefix in conv_hints)
        else:
            continue
        ts = _as_float(val.get("ts")) or 0.0
        eff = str(val.get("effective_model") or "").strip().lower()
        prev_eff = str(val.get("prev_effective_model") or "").strip().lower()
        switched_ts = _as_float(val.get("model_switched_ts"))
        if (
            event_ts > 0.0
            and prev_eff
            and switched_ts is not None
            and switched_ts > 0.0
            and event_ts <= switched_ts
        ):
            eff = prev_eff
        matches.append((is_conv_match, ts, eff))

    if not matches:
        return ""
    _, _, best_eff = max(matches, key=lambda item: (item[0], item[1]))
    return best_eff


def _roster_worker_uses_third_party_model(
    worker_name: str,
    roster_data: dict[str, Any],
    cand_path: Path,
    transcript_path: str,
    event_ts: float = 0.0,
) -> bool:
    """Return True when the matching worker_roster.json entry runs on a Claude/third-party model."""
    best_eff = _roster_worker_effective_model(
        worker_name, roster_data, cand_path, transcript_path, event_ts=event_ts
    )
    return any(tok in best_eff for tok in _CLAUDE_OR_THIRD_PARTY_MODEL_TOKENS)


def poll_transcripts_for_quota(
    transcript_path: str,
    now: float,
    cfg: RouterConfig | None = None,
    min_step_ts: float = 0.0,
    min_error_ts: float = 0.0,
    cache_file: Path | None = None,
) -> dict[str, Any] | None:
    """Extract newest swarm(models) quota snapshot and SYSTEM_MESSAGE alerts from transcript tails."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    best_models: dict[str, Any] | None = None
    best_models_ts = min_step_ts
    best_warn_gemini: tuple[float, float, float | None] | None = None
    best_warn_claude: tuple[float, float, float | None] | None = None
    best_warn_gpt: tuple[float, float, float | None] | None = None
    best_err: dict[str, Any] | None = None
    best_err_ts = min_error_ts
    best_pool_429_ts: dict[str, float] = {}
    roster_cache: dict[str, Any] | None = None

    def _get_roster() -> dict[str, Any]:
        nonlocal roster_cache
        if roster_cache is None:
            roster_path = worker_roster_state_path()
            try:
                if roster_path.is_file():
                    loaded = json.loads(roster_path.read_text(encoding="utf-8"))
                    roster_cache = loaded if isinstance(loaded, dict) else {}
                else:
                    roster_cache = {}
            except (OSError, ValueError):
                roster_cache = {}
        return roster_cache

    for cand in candidate_full_transcripts(transcript_path, now):
        try:
            size = cand.stat().st_size
            if size <= 0:
                continue
            with cand.open("rb") as fh:
                offset = max(0, size - th.transcript_quota_scan_bytes)
                fh.seek(offset)
                chunk = fh.read(size - offset).decode("utf-8", errors="ignore")
        except OSError:
            continue

        lines = chunk.splitlines()
        if offset > 0 and lines:
            lines = lines[1:]

        for line in reversed(lines):
            if "quotas" in line and "quota_remaining" in line:
                try:
                    step_obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(step_obj, dict):
                    continue
                step_ts = parse_iso_utc(str(step_obj.get("created_at") or "")) or 0.0
                if step_ts <= best_models_ts:
                    continue
                content = str(step_obj.get("content") or "")
                for subline in content.splitlines():
                    sub = subline.strip()
                    if not (sub.startswith("{") and '"quotas"' in sub):
                        continue
                    try:
                        q_obj = json.loads(sub)
                    except ValueError:
                        continue
                    if not (
                        isinstance(q_obj, dict)
                        and isinstance(q_obj.get("models"), list)
                        and isinstance(q_obj.get("display_names"), dict)
                        and isinstance(q_obj.get("quotas"), dict)
                    ):
                        continue
                    quotas = q_obj["quotas"]
                    if not quotas:
                        continue

                    claude_vals: list[float] = []
                    claude_resets: list[float] = []
                    gpt_vals: list[float] = []
                    gpt_resets: list[float] = []
                    gemini_vals: list[float] = []
                    gemini_resets: list[float] = []
                    for m_id, qinfo in quotas.items():
                        if not isinstance(qinfo, dict):
                            continue
                        rem = parse_pct_fraction(qinfo.get("quota_remaining"))
                        if rem is None:
                            continue
                        rst = parse_iso_utc(str(qinfo.get("quota_resets") or ""))
                        low_id = str(m_id).lower()
                        if "claude" in low_id:
                            claude_vals.append(rem)
                            if rst is not None:
                                claude_resets.append(rst)
                        elif "gpt" in low_id:
                            gpt_vals.append(rem)
                            if rst is not None:
                                gpt_resets.append(rst)
                        elif "gemini" in low_id and "flash" not in low_id:
                            gemini_vals.append(rem)
                            if rst is not None:
                                gemini_resets.append(rst)

                    if not (claude_vals or gpt_vals) or not gemini_vals:
                        continue

                    claude_rem = max(claude_vals) if claude_vals else max(gpt_vals)
                    gpt_rem = max(gpt_vals) if gpt_vals else None
                    gemini_rem = max(gemini_vals)
                    claude_reset_ts = (
                        max(claude_resets)
                        if claude_resets
                        else (max(gpt_resets) if (not claude_vals and gpt_resets) else None)
                    )
                    gpt_reset_ts = max(gpt_resets) if gpt_resets else None
                    gemini_reset_ts = max(gemini_resets) if gemini_resets else None
                    gemini_window_seconds: float | None = None
                    if gemini_reset_ts is not None:
                        span = gemini_reset_ts - (step_ts if step_ts > 0.0 else now)
                        gemini_window_seconds = (
                            th.quota_weekly_window_seconds
                            if span > th.quota_rolling_window_seconds * 1.2
                            else th.quota_rolling_window_seconds
                        )
                    eff_gemini_rem = (
                        1.0
                        if (gemini_reset_ts is not None and gemini_reset_ts > 0.0 and now >= gemini_reset_ts)
                        else gemini_rem
                    )
                    exhausted = (
                        claude_rem <= th.claude_exhausted_threshold
                        and eff_gemini_rem > th.gemini_min_fallback_quota
                        and (
                            (claude_reset_ts is not None and now < claude_reset_ts)
                            or (
                                claude_reset_ts is None
                                and (now - step_ts) <= th.legacy_exhausted_grace_seconds
                            )
                        )
                    )
                    best_models_ts = step_ts
                    best_models = {
                        "ts": step_ts,
                        "step_ts": step_ts,
                        "exhausted": exhausted,
                        "claude_rem": claude_rem,
                        "claude_reset_ts": claude_reset_ts,
                        "gpt_rem": gpt_rem,
                        "gpt_reset_ts": gpt_reset_ts,
                        "gemini_rem": gemini_rem,
                        "gemini_reset_ts": gemini_reset_ts,
                        "gemini_window_seconds": gemini_window_seconds,
                        "ai_credits_active": detect_ai_credits_active(q_obj.get("quota_note")),
                        "source": "transcript",
                    }
                    _clear_expired_reset_windows(best_models, now, conf)
                    break
            elif "SYSTEM_MESSAGE" in line:
                line_low = line.lower()
                has_third_party = "third-party quota reached" in line_low
                has_quota_warn = "[quota]" in line_low
                has_line_err = any(m in line_low for m in QUOTA_ERROR_MARKERS)
                has_worker_crash = "swarm" in line_low and "worker" in line_low and has_line_err
                has_model_429 = has_line_err and any(
                    tok in line_low
                    for tok in (
                        "claude-opus",
                        "claude-sonnet",
                        "claude-haiku",
                        "opus",
                        "sonnet",
                        "haiku",
                        "gpt-",
                        "gemini-",
                    )
                )
                if not (has_third_party or has_quota_warn or has_worker_crash or has_model_429):
                    continue
                try:
                    step_obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(step_obj, dict):
                    continue
                if step_obj.get("type") != "SYSTEM_MESSAGE":
                    continue
                if step_obj.get("source") not in ("SYSTEM", "", None):
                    continue
                content = _extract_system_alert_text(str(step_obj.get("content") or ""))
                if not content:
                    continue
                content_low = content.lower()
                step_ts = parse_iso_utc(str(step_obj.get("created_at") or "")) or 0.0

                if "[quota]" in content_low and step_ts > min_step_ts:
                    for m_q in _QUOTA_LOW_WARNING_RE.finditer(content):
                        rem = parse_pct_fraction(m_q.group(2))
                        if rem is None:
                            continue
                        rst = parse_iso_utc(m_q.group(3)) if m_q.group(3) else None
                        low_m = m_q.group(1).lower()
                        if any(tok in low_m for tok in ("claude", "sonnet", "opus", "haiku")):
                            if best_warn_claude is None or step_ts > best_warn_claude[0]:
                                best_warn_claude = (step_ts, rem, rst)
                        elif "gpt" in low_m:
                            if best_warn_gpt is None or step_ts > best_warn_gpt[0]:
                                best_warn_gpt = (step_ts, rem, rst)
                        elif "gemini" in low_m and "flash" not in low_m and (
                            best_warn_gemini is None or step_ts > best_warn_gemini[0]
                        ):
                            best_warn_gemini = (step_ts, rem, rst)

                has_err_marker = any(m in content_low for m in QUOTA_ERROR_MARKERS)
                is_third_party_msg = has_err_marker and "third-party quota reached" in content_low
                crash_third_party = False
                err_pools: set[str] = set()
                matched_crash = False
                if has_err_marker:
                    for m_crash in _SWARM_WORKER_CRASH_RE.finditer(content):
                        matched_crash = True
                        w_eff = _roster_worker_effective_model(
                            m_crash.group(1),
                            _get_roster(),
                            cand,
                            transcript_path,
                            event_ts=step_ts,
                        )
                        err_pools |= _infer_pools_from_error_text(content_low, w_eff)
                        if any(
                            tok in content_low for tok in _CLAUDE_OR_THIRD_PARTY_MODEL_TOKENS
                        ) or any(tok in w_eff for tok in _CLAUDE_OR_THIRD_PARTY_MODEL_TOKENS):
                            crash_third_party = True
                    if is_third_party_msg or (
                        not matched_crash
                        and any(tok in content_low for tok in _TRANSIENT_429_ERROR_FRAMING_TOKENS)
                    ):
                        err_pools |= _infer_pools_from_error_text(content_low)
                    if err_pools and step_ts > 0.0 and _in_pool_429_cooldown(step_ts, now, conf):
                        for pool_key in err_pools:
                            if step_ts > best_pool_429_ts.get(pool_key, 0.0):
                                best_pool_429_ts[pool_key] = step_ts

                err_rst = (
                    parse_reset_timestamp(content, step_ts if step_ts > 0.0 else now)
                    if has_err_marker
                    else None
                )
                is_third_party_err = is_third_party_msg or (
                    crash_third_party and (err_rst is not None or not err_pools)
                )

                if is_third_party_err and step_ts > best_err_ts:
                    grace_s = max(th.legacy_exhausted_grace_seconds, th.capacity_429_cooldown_seconds)
                    err_active = (
                        (err_rst is not None and now < err_rst)
                        or (
                            err_rst is None
                            and step_ts > 0.0
                            and 0.0 <= (now - step_ts) <= grace_s
                        )
                    )
                    best_err_ts = step_ts
                    best_err = {
                        "step_ts": step_ts,
                        "claude_reset_ts": err_rst,
                        "active": err_active,
                    }

    best_claude_obs_ts = best_models_ts if best_models is not None else 0.0
    newer_gem = (
        best_warn_gemini
        if (best_warn_gemini is not None and best_warn_gemini[0] > best_models_ts)
        else None
    )
    newer_claude = (
        best_warn_claude
        if (best_warn_claude is not None and best_warn_claude[0] > best_models_ts)
        else None
    )
    newer_gpt = (
        best_warn_gpt
        if (best_warn_gpt is not None and best_warn_gpt[0] > best_models_ts)
        else None
    )
    if newer_gem is not None or newer_claude is not None or newer_gpt is not None:
        if best_models is None:
            cached_q = read_quota_cache(cache_file)
            base_claude_rst = _as_float(cached_q.get("claude_reset_ts")) if cached_q is not None else None
            if base_claude_rst is not None and base_claude_rst > 0.0 and now >= base_claude_rst:
                base_claude_rem = 1.0
                base_claude_rst = None
            else:
                cached_c_rem = _as_float(cached_q.get("claude_rem")) if cached_q is not None else None
                base_claude_rem = cached_c_rem if cached_c_rem is not None else 1.0

            base_gpt_rst = _as_float(cached_q.get("gpt_reset_ts")) if cached_q is not None else None
            if base_gpt_rst is not None and base_gpt_rst > 0.0 and now >= base_gpt_rst:
                base_gpt_rem: float | None = 1.0
                base_gpt_rst = None
            else:
                base_gpt_rem = _as_float(cached_q.get("gpt_rem")) if cached_q is not None else None

            base_gem_rst = _as_float(cached_q.get("gemini_reset_ts")) if cached_q is not None else None
            if base_gem_rst is not None and base_gem_rst > 0.0 and now >= base_gem_rst:
                base_gem_rem = 1.0
                base_gem_rst = None
                base_gem_win: float | None = None
            else:
                cached_g_rem = (
                    _cached_effective_gemini_rem(cached_q, now) if cached_q is not None else None
                )
                base_gem_rem = cached_g_rem if cached_g_rem is not None else 1.0
                base_gem_win = (
                    _as_float(cached_q.get("gemini_window_seconds")) if cached_q is not None else None
                )

            base_ai_credits = bool(cached_q.get("ai_credits_active", False)) if cached_q is not None else False
            claude_ref_ts = (
                (
                    _as_float(cached_q.get("error_ts"))
                    or _as_float(cached_q.get("step_ts"))
                    or _as_float(cached_q.get("ts"))
                    or 0.0
                )
                if cached_q is not None
                else 0.0
            )
        else:
            base_claude_rem = float(best_models["claude_rem"])
            base_claude_rst = _as_float(best_models.get("claude_reset_ts"))
            base_gpt_rem = _as_float(best_models.get("gpt_rem"))
            base_gpt_rst = _as_float(best_models.get("gpt_reset_ts"))
            base_gem_rem = float(best_models["gemini_rem"])
            base_gem_rst = _as_float(best_models.get("gemini_reset_ts"))
            base_gem_win = _as_float(best_models.get("gemini_window_seconds"))
            claude_ref_ts = float(best_models["step_ts"])
            base_ai_credits = bool(best_models.get("ai_credits_active", False))

        merged_ts = best_models_ts
        if newer_claude is not None:
            c_ts, c_rem, c_rst = newer_claude
            base_claude_rem = c_rem
            if c_rst is not None:
                base_claude_rst = c_rst
            elif base_claude_rst is not None and now >= base_claude_rst:
                base_claude_rst = None
            claude_ref_ts = c_ts
            best_claude_obs_ts = max(best_claude_obs_ts, c_ts)
            merged_ts = max(merged_ts, c_ts)
        if newer_gpt is not None:
            g_ts, g_rem, g_rst = newer_gpt
            base_gpt_rem = g_rem
            if g_rst is not None:
                base_gpt_rst = g_rst
            elif base_gpt_rst is not None and now >= base_gpt_rst:
                base_gpt_rst = None
            merged_ts = max(merged_ts, g_ts)
        if newer_gem is not None:
            gm_ts, gm_rem, gm_rst = newer_gem
            base_gem_rem = gm_rem
            if gm_rst is not None:
                base_gem_rst = gm_rst
                span = gm_rst - (gm_ts if gm_ts > 0.0 else now)
                base_gem_win = (
                    th.quota_weekly_window_seconds
                    if span > th.quota_rolling_window_seconds * 1.2
                    else th.quota_rolling_window_seconds
                )
            elif base_gem_rst is not None and now >= base_gem_rst:
                base_gem_rst = None
                base_gem_win = None
            merged_ts = max(merged_ts, gm_ts)

        eff_gem = (
            1.0
            if (base_gem_rst is not None and base_gem_rst > 0.0 and now >= base_gem_rst)
            else base_gem_rem
        )
        exhausted = (
            base_claude_rem <= th.claude_exhausted_threshold
            and eff_gem > th.gemini_min_fallback_quota
            and (
                (base_claude_rst is not None and now < base_claude_rst)
                or (
                    base_claude_rst is None
                    and claude_ref_ts > 0.0
                    and (now - claude_ref_ts) <= th.legacy_exhausted_grace_seconds
                )
            )
        )
        best_models_ts = merged_ts
        best_models = {
            "ts": merged_ts,
            "step_ts": merged_ts,
            "exhausted": exhausted,
            "claude_rem": base_claude_rem,
            "claude_reset_ts": base_claude_rst,
            "gpt_rem": base_gpt_rem,
            "gpt_reset_ts": base_gpt_rst,
            "gemini_rem": base_gem_rem,
            "gemini_reset_ts": base_gem_rst,
            "gemini_window_seconds": base_gem_win,
            "ai_credits_active": base_ai_credits,
            "source": "transcript",
        }

    if best_err is not None and bool(best_err["active"]):
        err_step_ts = float(best_err["step_ts"])
        in_cooldown = _in_capacity_429_cooldown(err_step_ts, now, conf)
        if (
            not in_cooldown
            and best_models is not None
            and best_claude_obs_ts > err_step_ts
            and float(best_models["claude_rem"]) > th.claude_exhausted_threshold
        ):
            best_models["exhausted"] = False
            best_models["claude_reset_ts"] = None
            bm_gpt_rem = _as_float(best_models.get("gpt_rem"))
            if bm_gpt_rem is None or bm_gpt_rem > th.claude_exhausted_threshold:
                best_models["gpt_reset_ts"] = None
            _merge_active_pool_429_ts(best_models, None, now, conf, extra=best_pool_429_ts)
            return best_models
        if in_cooldown or not (
            best_err["claude_reset_ts"] is None
            and best_models is not None
            and best_claude_obs_ts > err_step_ts
        ):
            gem_rem = (
                _cached_effective_gemini_rem(best_models, now)
                if best_models is not None
                else None
            )
            if gem_rem is None:
                gem_rem = gemini_remaining_fraction(cache_file=cache_file, now=now)
            models_step_ts = float(best_models["step_ts"]) if best_models is not None else 0.0
            err_result: dict[str, Any] = {
                "ts": max(err_step_ts, models_step_ts),
                "step_ts": models_step_ts if best_models is not None else err_step_ts,
                "error_ts": err_step_ts,
                "exhausted": gem_rem > th.gemini_min_fallback_quota,
                "claude_rem": 0.0,
                "claude_reset_ts": best_err["claude_reset_ts"],
                "gpt_rem": 0.0,
                "gpt_reset_ts": best_err["claude_reset_ts"],
                "gemini_rem": gem_rem,
                "gemini_reset_ts": best_models["gemini_reset_ts"] if best_models is not None else None,
                "gemini_window_seconds": (
                    best_models.get("gemini_window_seconds") if best_models is not None else None
                ),
                "ai_credits_active": (
                    bool(best_models.get("ai_credits_active", False))
                    if best_models is not None
                    else cached_ai_credits_active(cache_file)
                ),
                "source": "transcript",
            }
            _merge_active_pool_429_ts(err_result, None, now, conf, extra=best_pool_429_ts)
            return err_result

    if best_models is not None:
        _merge_active_pool_429_ts(best_models, None, now, conf, extra=best_pool_429_ts)
        return best_models

    if best_pool_429_ts:
        cached_q = read_quota_cache(cache_file)
        cached_active_pools = _extract_active_pool_429_ts(cached_q, now, conf)
        has_new_pool_429 = cached_q is None or any(
            ts > cached_active_pools.get(pool, 0.0) for pool, ts in best_pool_429_ts.items()
        )
        if has_new_pool_429:
            pool_claude_rem = _as_float(cached_q.get("claude_rem")) if cached_q is not None else None
            pool_gem_rem = _cached_effective_gemini_rem(cached_q, now) if cached_q is not None else None
            if pool_gem_rem is None:
                pool_gem_rem = gemini_remaining_fraction(cache_file=cache_file, now=now)
            pool_snap: dict[str, Any] = {
                "ts": max(best_pool_429_ts.values()),
                "step_ts": (_as_float(cached_q.get("step_ts")) or 0.0) if cached_q is not None else 0.0,
                "exhausted": bool(cached_q.get("exhausted", False)) if cached_q is not None else False,
                "claude_rem": pool_claude_rem if pool_claude_rem is not None else 1.0,
                "claude_reset_ts": (
                    _as_float(cached_q.get("claude_reset_ts")) if cached_q is not None else None
                ),
                "gpt_rem": _as_float(cached_q.get("gpt_rem")) if cached_q is not None else None,
                "gpt_reset_ts": _as_float(cached_q.get("gpt_reset_ts")) if cached_q is not None else None,
                "gemini_rem": pool_gem_rem,
                "gemini_reset_ts": (
                    _as_float(cached_q.get("gemini_reset_ts")) if cached_q is not None else None
                ),
                "gemini_window_seconds": (
                    _as_float(cached_q.get("gemini_window_seconds")) if cached_q is not None else None
                ),
                "ai_credits_active": (
                    bool(cached_q.get("ai_credits_active", False)) if cached_q is not None else False
                ),
                "source": "transcript",
            }
            cached_err_ts = _as_float(cached_q.get("error_ts")) if cached_q is not None else None
            if cached_err_ts is not None and cached_err_ts > 0.0:
                pool_snap["error_ts"] = cached_err_ts
            _merge_active_pool_429_ts(pool_snap, cached_q, now, conf, extra=best_pool_429_ts)
            return pool_snap

    return None


def poll_ls_for_quota(
    addr: str,
    tok: str,
    now: float,
    cfg: RouterConfig | None = None,
) -> dict[str, Any] | None:
    """Poll GetCascadeModelConfigData when ANTIGRAVITY_LS_* env vars are available."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    import urllib.request

    try:
        req = urllib.request.Request(
            f"http://{addr}/exa.language_server_pb.LanguageServerService/GetCascadeModelConfigData",
            data=b"{}",
            headers={"Content-Type": "application/json", "x-codeium-csrf-token": tok},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None

    cfgs = payload.get("clientModelConfigs")
    if not isinstance(cfgs, list) or not cfgs:
        return None

    claude_vals: list[float] = []
    claude_resets: list[float] = []
    gpt_vals: list[float] = []
    gpt_resets: list[float] = []
    gemini_vals: list[float] = []
    gemini_resets: list[float] = []
    for item in cfgs:
        if not isinstance(item, dict):
            continue
        lbl = str(item.get("label") or "").lower()
        qi = item.get("quotaInfo")
        rem = float((qi or {}).get("remainingFraction", 0.0)) if isinstance(qi, dict) else 0.0
        rst = parse_iso_utc(str((qi or {}).get("resetTime") or "")) if isinstance(qi, dict) else None
        if "claude" in lbl:
            claude_vals.append(rem)
            if rst is not None:
                claude_resets.append(rst)
        elif "gpt" in lbl:
            gpt_vals.append(rem)
            if rst is not None:
                gpt_resets.append(rst)
        elif "gemini" in lbl and "flash" not in lbl:
            gemini_vals.append(rem)
            if rst is not None:
                gemini_resets.append(rst)

    if not (claude_vals or gpt_vals) or not gemini_vals:
        return None

    claude_rem = max(claude_vals) if claude_vals else max(gpt_vals)
    gpt_rem = max(gpt_vals) if gpt_vals else None
    gemini_rem = max(gemini_vals)
    claude_reset_ts = (
        max(claude_resets)
        if claude_resets
        else (max(gpt_resets) if (not claude_vals and gpt_resets) else None)
    )
    gpt_reset_ts = max(gpt_resets) if gpt_resets else None
    gemini_reset_ts = max(gemini_resets) if gemini_resets else None
    eff_ls_gem = (
        1.0
        if (gemini_reset_ts is not None and gemini_reset_ts > 0.0 and now >= gemini_reset_ts)
        else gemini_rem
    )
    exhausted = (
        claude_rem <= th.claude_exhausted_threshold
        and eff_ls_gem > th.gemini_min_fallback_quota
        and (claude_reset_ts is None or now < claude_reset_ts)
    )
    return {
        "addr": addr,
        "ts": now,
        "exhausted": exhausted,
        "claude_rem": claude_rem,
        "claude_reset_ts": claude_reset_ts,
        "gpt_rem": gpt_rem,
        "gpt_reset_ts": gpt_reset_ts,
        "gemini_rem": gemini_rem,
        "gemini_reset_ts": gemini_reset_ts,
        "gemini_window_seconds": th.quota_rolling_window_seconds,
        "source": "ls",
    }


def _as_float(val: Any) -> float | None:
    """Return val as float if it is a non-bool int/float, else None."""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return None


def _in_capacity_429_cooldown(
    error_ts: float | None,
    now: float,
    conf: RouterConfig,
) -> bool:
    """Return True while an observed 429 error_ts remains inside the upstream capacity cooldown window."""
    if error_ts is None or error_ts <= 0.0:
        return False
    cooldown = conf.thresholds.capacity_429_cooldown_seconds
    if cooldown <= 0.0:
        return False
    return 0.0 <= (now - error_ts) < cooldown


def cached_exhaustion_still_valid(
    cached: dict[str, Any],
    now: float,
    cfg: RouterConfig | None = None,
) -> bool | None:
    """Check whether cached exhaustion state remains authoritative when LS polling is unavailable."""
    conf = cfg or RouterConfig.default()
    if not bool(cached.get("exhausted", False)):
        return None
    rst = _as_float(cached.get("claude_reset_ts"))
    if rst is not None and rst > 0.0:
        return now < rst
    ref_ts = _as_float(cached.get("error_ts"))
    if ref_ts is None or ref_ts <= 0.0:
        ref_ts = _as_float(cached.get("ts"))
    grace_s = max(
        conf.thresholds.legacy_exhausted_grace_seconds,
        conf.thresholds.capacity_429_cooldown_seconds,
    )
    if ref_ts is not None and 0.0 <= (now - ref_ts) <= grace_s:
        return True
    return None


def read_quota_cache(cache_file: Path | None = None) -> dict[str, Any] | None:
    """Read cached quota JSON dictionary if present and valid."""
    target = cache_file or quota_cache_path()
    try:
        if target.exists():
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
    except (OSError, ValueError):
        pass
    return None


def cached_ai_credits_active(cache_file: Path | None = None) -> bool:
    """Return the last observed AI-credits overage flag (False for snapshots that predate it)."""
    cached = read_quota_cache(cache_file)
    return bool(cached.get("ai_credits_active", False)) if cached is not None else False


def ai_credits_overage_respected(
    cfg: RouterConfig | None = None,
    *,
    ai_credits_active: bool | None = None,
    transcript_path: str = "",
    now: float | None = None,
    cache_file: Path | None = None,
) -> bool:
    """Return True when active AI-credits overage must suppress quota-percentage failover.

    An explicit ``ai_credits_active`` wins over the cached swarm(models) observation. The
    ``respect_ai_credits_overage`` threshold gates both sources.
    """
    conf = cfg or RouterConfig.default()
    if not conf.thresholds.respect_ai_credits_overage:
        return False
    if ai_credits_active is not None:
        return bool(ai_credits_active)
    cur_now = time.time() if now is None else now
    target_cache = cache_file or quota_cache_path()
    cached = read_quota_cache(target_cache)
    if cached is not None and transcript_path:
        tail_invalidated, eff_tr_path = _transcript_tail_invalidates_cache(
            transcript_path, cached, target_cache, conf
        )
        if tail_invalidated:
            _, cached = _reconcile_and_persist_quota(
                eff_tr_path, cur_now, conf, target_cache, cached
            )
    elif cached is None and transcript_path:
        _, cached = _reconcile_and_persist_quota(transcript_path, cur_now, conf, target_cache, None)
    return bool(cached.get("ai_credits_active", False)) if cached is not None else False


def _cached_effective_gemini_rem(cached: dict[str, Any], now: float) -> float | None:
    """Return effective cached Gemini quota fraction, replenishing to 1.0 once gemini_reset_ts <= now."""
    rst = _as_float(cached.get("gemini_reset_ts"))
    if rst is not None and rst > 0.0 and now >= rst:
        return 1.0
    return _as_float(cached.get("gemini_rem"))


def gemini_remaining_fraction(
    override: float | None = None,
    cache_file: Path | None = None,
    now: float | None = None,
) -> float:
    """Return explicit, env-overridden, or cached Gemini remaining quota fraction (defaults to 1.0)."""
    if override is not None:
        return float(override)
    env_gem = _env_first("EUTECTIC_GEMINI_QUOTA", "MODEL_ROUTER_GEMINI_QUOTA", "AGY_ROUTER_GEMINI_QUOTA")
    if env_gem:
        try:
            return float(env_gem)
        except ValueError:
            pass
    cached = read_quota_cache(cache_file)
    if cached is not None:
        eff_rem = _cached_effective_gemini_rem(cached, time.time() if now is None else now)
        if eff_rem is not None:
            return eff_rem
    return 1.0


def effective_builder_xhigh_floors(
    cfg: RouterConfig | None = None,
    gemini_quota_override: float | None = None,
    gemini_reset_ts_override: float | None = None,
    gemini_window_seconds_override: float | None = None,
    cache_file: Path | None = None,
    now: float | None = None,
) -> tuple[float, float]:
    """Compute horizon-modulated (specialist_floor, substantive_floor) for Builder XHigh routing."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    f_min = th.gemini_min_fallback_quota
    f_spec = th.gemini_healthy_specialist_quota
    f_sub = th.gemini_neon_xhigh_floor
    base_sub = max(f_min, f_sub)
    base_spec = max(f_min, min(f_spec, base_sub))

    if gemini_quota_override is not None and gemini_reset_ts_override is None and cache_file is None:
        return (base_spec, base_sub)

    env_gem = _env_first("EUTECTIC_GEMINI_QUOTA", "MODEL_ROUTER_GEMINI_QUOTA", "AGY_ROUTER_GEMINI_QUOTA")
    env_rst = _env_first(
        "EUTECTIC_GEMINI_RESET_TS",
        "MODEL_ROUTER_GEMINI_RESET_TS",
        "AGY_ROUTER_GEMINI_RESET_TS",
    )
    env_gem_val: float | None = None
    if env_gem:
        try:
            env_gem_val = float(env_gem)
        except ValueError:
            env_gem_val = None
    if (
        gemini_quota_override is None
        and env_gem
        and gemini_reset_ts_override is None
        and not env_rst
        and cache_file is None
    ):
        return (base_spec, base_sub)

    cached: dict[str, Any] | None = None
    rst: float | None = None
    if gemini_reset_ts_override is not None:
        rst = float(gemini_reset_ts_override)
        if cache_file is not None or (gemini_quota_override is None and env_gem_val is None):
            cached = read_quota_cache(cache_file)
    elif env_rst:
        try:
            rst = float(env_rst)
        except ValueError:
            rst = None
        if rst is not None and (
            cache_file is not None or (gemini_quota_override is None and env_gem_val is None)
        ):
            cached = read_quota_cache(cache_file)
    else:
        cached = read_quota_cache(cache_file)
        if cached is not None:
            rst = _as_float(cached.get("gemini_reset_ts"))

    cur_now = time.time() if now is None else now
    if rst is None or rst <= 0.0 or cur_now >= rst:
        return (base_spec, base_sub)

    tau_rem = rst - cur_now
    if gemini_window_seconds_override is not None and gemini_window_seconds_override > 0.0:
        window_s = float(gemini_window_seconds_override)
    else:
        cached_win = _as_float(cached.get("gemini_window_seconds")) if cached is not None else None
        if cached_win is not None and cached_win > 0.0 and tau_rem <= cached_win * 1.2:
            window_s = cached_win
        elif tau_rem > th.quota_rolling_window_seconds * 1.2:
            window_s = th.quota_weekly_window_seconds
        else:
            window_s = th.quota_rolling_window_seconds

    if window_s <= 0.0:
        return (base_spec, base_sub)

    u = max(0.0, min(1.0, tau_rem / window_s))
    if base_sub <= f_min:
        horizon_sub = base_sub
    else:
        slope = (base_sub - f_min) / 0.60
        f_cap = min(1.0, max(0.85, base_sub))
        f_max = min(f_cap, base_sub + (base_sub - f_min) * (2.0 / 3.0))
        horizon_sub = max(f_min, min(f_max, f_min + slope * u))

    pace_sub = f_min
    if u >= 0.25 and th.pace_deficit_gamma > 0.0:
        q_rem: float | None = None
        if gemini_quota_override is not None:
            q_rem = float(gemini_quota_override)
        elif env_gem_val is not None:
            q_rem = env_gem_val
        elif cached is not None:
            q_rem = _cached_effective_gemini_rem(cached, cur_now)
        if q_rem is not None and q_rem < 0.50 * u:
            pace_sub = min(0.35, f_min + th.pace_deficit_gamma * (0.50 * u - q_rem))

    dyn_sub = max(horizon_sub, pace_sub)
    dyn_spec = max(f_min, min(base_spec, dyn_sub))
    return (dyn_spec, dyn_sub)


def gemini_headroom_ok(
    cfg: RouterConfig | None = None,
    floor: float | None = None,
    gemini_quota_override: float | None = None,
    cache_file: Path | None = None,
    now: float | None = None,
) -> bool:
    """Return True unless Gemini quota is known to be below `floor`."""
    conf = cfg or RouterConfig.default()
    target_floor = conf.thresholds.gemini_healthy_specialist_quota if floor is None else floor
    return (
        gemini_remaining_fraction(override=gemini_quota_override, cache_file=cache_file, now=now)
        >= target_floor
    )


def _cached_gpt_exhaustion_active(
    cached: dict[str, Any],
    now: float,
    conf: RouterConfig,
) -> bool:
    """Return True when cached transcript/post_tool_error state holds an active weekly GPT exhaustion."""
    gpt_src = cached.get("gpt_source") or cached.get("source")
    if gpt_src not in ("transcript", "post_tool_error"):
        return False
    th = conf.thresholds
    gpt_rem = _as_float(cached.get("gpt_rem"))
    if gpt_rem is None or gpt_rem > th.claude_exhausted_threshold:
        return False
    gpt_rst = _as_float(cached.get("gpt_reset_ts"))
    if gpt_rst is not None and gpt_rst > 0.0:
        return now < gpt_rst
    ref_ts = (
        _as_float(cached.get("error_ts"))
        or _as_float(cached.get("step_ts"))
        or _as_float(cached.get("ts"))
    )
    if ref_ts is not None:
        return 0.0 <= (now - ref_ts) <= th.legacy_exhausted_grace_seconds
    return False


def _preserve_cached_gpt_exhaustion(
    target: dict[str, Any],
    cached: dict[str, Any] | None,
    now: float,
    conf: RouterConfig,
) -> None:
    """Preserve active weekly/third-party GPT exhaustion unless superseded by a newer healthy snapshot."""
    if cached is None or not _cached_gpt_exhaustion_active(cached, now, conf):
        return
    th = conf.thresholds
    target_step = _as_float(target.get("step_ts")) or 0.0
    target_gpt_rem = _as_float(target.get("gpt_rem"))
    if target.get("source") == "transcript" and target_step > 0.0:
        cached_err_ts = _as_float(cached.get("error_ts"))
        in_cooldown = _in_capacity_429_cooldown(cached_err_ts, now, conf)
        cached_ref_ts = cached_err_ts or _as_float(cached.get("step_ts")) or _as_float(cached.get("ts")) or 0.0
        if (
            not in_cooldown
            and target_gpt_rem is not None
            and target_gpt_rem > th.claude_exhausted_threshold
            and target_step > cached_ref_ts
        ):
            target["gpt_reset_ts"] = None
            return
        target_claude_rem = _as_float(target.get("claude_rem"))
        if (
            not in_cooldown
            and target_gpt_rem is None
            and cached_err_ts is not None
            and target_step > cached_err_ts
            and target_claude_rem is not None
            and target_claude_rem > th.claude_exhausted_threshold
        ):
            target["gpt_reset_ts"] = None
            return
    cached_gpt_rem = _as_float(cached.get("gpt_rem"))
    if cached_gpt_rem is None:
        return
    cached_gpt_rst = _as_float(cached.get("gpt_reset_ts"))
    cached_gpt_src = cached.get("gpt_source") or cached.get("source")
    target_gpt_rst = _as_float(target.get("gpt_reset_ts"))
    if target_gpt_rem is None or cached_gpt_rem < target_gpt_rem:
        target["gpt_rem"] = cached_gpt_rem
        target["gpt_reset_ts"] = cached_gpt_rst
        if cached_gpt_src in ("transcript", "post_tool_error"):
            target["gpt_source"] = cached_gpt_src
    elif cached_gpt_rem == target_gpt_rem:
        if cached_gpt_rst is not None and (target_gpt_rst is None or cached_gpt_rst > target_gpt_rst):
            target["gpt_reset_ts"] = cached_gpt_rst
        if cached_gpt_src in ("transcript", "post_tool_error"):
            target["gpt_source"] = cached_gpt_src


def _transcript_poll_watermarks(
    cached: dict[str, Any] | None,
    now: float,
    conf: RouterConfig,
) -> tuple[float, float]:
    """Compute (min_step_ts, min_error_ts) watermarks from cached quota state."""
    min_step_ts = 0.0
    min_err_ts = 0.0
    if cached is None:
        return min_step_ts, min_err_ts
    step_ts = _as_float(cached.get("step_ts"))
    if step_ts is not None:
        min_step_ts = step_ts
        if not bool(cached.get("exhausted", False)):
            c_rem = _as_float(cached.get("claude_rem"))
            if c_rem is None or c_rem > conf.thresholds.claude_exhausted_threshold:
                min_err_ts = max(min_err_ts, step_ts)
    err_ts = _as_float(cached.get("error_ts"))
    if err_ts is not None:
        min_err_ts = max(min_err_ts, err_ts)
        if (
            bool(cached.get("exhausted", False))
            and step_ts is not None
            and step_ts > err_ts
            and not _in_capacity_429_cooldown(err_ts, now, conf)
        ):
            # Cooldown elapsed with a newer model snapshot already recorded at step_ts > err_ts:
            # re-scan after err_ts so that healthy snapshot can supersede the expired cooldown.
            min_step_ts = err_ts
        elif (
            cached.get("source") == "post_tool_error"
            and cached_exhaustion_still_valid(cached, now, conf) is True
        ):
            min_step_ts = max(min_step_ts, err_ts)
    return min_step_ts, min_err_ts


def _preserve_cached_error_exhaustion(
    target: dict[str, Any],
    cached: dict[str, Any] | None,
    now: float,
    conf: RouterConfig,
) -> None:
    """Preserve active HTTP 429 or SYSTEM_MESSAGE 429 exhaustion unless superseded by a newer healthy snapshot."""
    if bool(target.get("exhausted", False)) or cached is None:
        return
    if cached.get("source") not in ("transcript", "post_tool_error"):
        return
    if cached_exhaustion_still_valid(cached, now, conf) is not True:
        return
    err_ts = _as_float(cached.get("error_ts"))
    if err_ts is None:
        return
    th = conf.thresholds
    target_step = _as_float(target.get("step_ts")) or 0.0
    target_claude_rem = _as_float(target.get("claude_rem"))
    in_cooldown = _in_capacity_429_cooldown(err_ts, now, conf)
    if (
        not in_cooldown
        and target_step > err_ts
        and target_claude_rem is not None
        and target_claude_rem > th.claude_exhausted_threshold
    ):
        target["exhausted"] = False
        target["claude_reset_ts"] = None
        target.pop("error_ts", None)
        target_gpt_rem = _as_float(target.get("gpt_rem"))
        if target_gpt_rem is None or target_gpt_rem > th.claude_exhausted_threshold:
            target["gpt_reset_ts"] = None
        return
    rst_ts = _as_float(cached.get("claude_reset_ts"))
    if not in_cooldown:
        if rst_ts is not None and rst_ts > 0.0:
            if now >= rst_ts:
                return
        elif target_step > err_ts:
            return
    gem_rem = _cached_effective_gemini_rem(target, now)
    if gem_rem is None:
        gem_rem = gemini_remaining_fraction(now=now)
    target["exhausted"] = gem_rem > th.gemini_min_fallback_quota
    target["claude_rem"] = 0.0
    target["claude_reset_ts"] = rst_ts
    target["gpt_rem"] = 0.0
    target["gpt_reset_ts"] = rst_ts
    target["error_ts"] = err_ts
    if cached.get("source") == "post_tool_error":
        target["source"] = "post_tool_error"


def _reconcile_and_persist_quota(
    transcript_path: str,
    now: float,
    conf: RouterConfig,
    target_cache: Path,
    cached: dict[str, Any] | None,
) -> tuple[bool, dict[str, Any] | None]:
    """Poll transcripts before LS 5h RPC, reconcile weekly/429 state with cache, and persist."""
    th = conf.thresholds
    min_step_ts, min_err_ts = _transcript_poll_watermarks(cached, now, conf)
    tr_cursor = _transcript_cursor_stat(transcript_path, now)

    # Poll authoritative transcript snapshots/429s BEFORE LS 5h RPC so LS cannot preempt weekly caps.
    tr_snap = poll_transcripts_for_quota(
        transcript_path,
        now,
        conf,
        min_step_ts=min_step_ts,
        min_error_ts=min_err_ts,
        cache_file=target_cache,
    )

    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    tok = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    ls_snap = poll_ls_for_quota(addr, tok, now, conf) if (addr and tok) else None

    if tr_snap is not None:
        merged = dict(tr_snap)
        merged["ts"] = now
        if cached is not None and merged.get("gemini_reset_ts") is None:
            cached_gem_rst = _as_float(cached.get("gemini_reset_ts"))
            if cached_gem_rst is not None and cached_gem_rst > now:
                merged["gemini_reset_ts"] = cached_gem_rst
                if merged.get("gemini_window_seconds") is None:
                    merged["gemini_window_seconds"] = cached.get("gemini_window_seconds")
        if merged.get("gpt_rem") is None:
            _preserve_cached_gpt_exhaustion(merged, cached, now, conf)
        if ls_snap is not None:
            merged["gemini_rem"] = ls_snap["gemini_rem"]
            merged["gemini_reset_ts"] = ls_snap["gemini_reset_ts"]
            merged["gemini_window_seconds"] = ls_snap.get("gemini_window_seconds")
            ls_gpt_rem = _as_float(ls_snap.get("gpt_rem"))
            if ls_gpt_rem is not None:
                cur_gpt_rem = _as_float(merged.get("gpt_rem"))
                if cur_gpt_rem is None:
                    merged["gpt_rem"] = ls_gpt_rem
                    merged["gpt_reset_ts"] = ls_snap.get("gpt_reset_ts")
                elif ls_gpt_rem < cur_gpt_rem:
                    merged["gpt_rem"] = ls_gpt_rem
                    if ls_snap.get("gpt_reset_ts") is not None:
                        merged["gpt_reset_ts"] = ls_snap.get("gpt_reset_ts")
            if bool(ls_snap["exhausted"]):
                merged["exhausted"] = True
                merged["claude_rem"] = min(float(merged["claude_rem"]), float(ls_snap["claude_rem"]))
                ls_rst = _as_float(ls_snap.get("claude_reset_ts"))
                tr_rst = _as_float(merged.get("claude_reset_ts"))
                if not bool(tr_snap["exhausted"]):
                    merged["claude_reset_ts"] = ls_rst
                elif ls_rst is not None and tr_rst is not None:
                    merged["claude_reset_ts"] = max(tr_rst, ls_rst)
                elif ls_rst is not None and tr_rst is None:
                    merged["claude_reset_ts"] = ls_rst
            else:
                m_rst = _as_float(merged.get("claude_reset_ts"))
                m_step_ts = float(merged.get("error_ts") or merged.get("step_ts") or 0.0)
                rst_ok = (m_rst is not None and now < m_rst) or (
                    m_rst is None
                    and m_step_ts > 0.0
                    and 0.0 <= (now - m_step_ts) <= th.legacy_exhausted_grace_seconds
                )
                eff_merged_gem = _cached_effective_gemini_rem(merged, now)
                merged["exhausted"] = (
                    float(merged["claude_rem"]) <= th.claude_exhausted_threshold
                    and (eff_merged_gem if eff_merged_gem is not None else 1.0)
                    > th.gemini_min_fallback_quota
                    and rst_ok
                )

        _preserve_cached_error_exhaustion(merged, cached, now, conf)
        _clear_expired_reset_windows(merged, now, conf)
        _merge_active_pool_429_ts(merged, cached, now, conf)
        _apply_transcript_cursor(merged, tr_cursor)
        atomic_write_json(target_cache, merged)
        return bool(merged["exhausted"]), merged

    if ls_snap is not None:
        # LS GetCascadeModelConfigData reports the 5h window and omits weekly Claude/GPT caps
        # enforced by swarm(models). Never clear active weekly/429 exhaustion before reset_ts.
        if (
            not bool(ls_snap["exhausted"])
            and cached is not None
            and cached.get("source") in ("transcript", "post_tool_error")
            and cached_exhaustion_still_valid(cached, now, conf) is True
        ):
            merged = dict(cached)
            merged["gemini_rem"] = ls_snap["gemini_rem"]
            merged["gemini_reset_ts"] = ls_snap["gemini_reset_ts"]
            merged["gemini_window_seconds"] = ls_snap.get("gemini_window_seconds")
            merged["ts"] = now
            _preserve_cached_gpt_exhaustion(merged, cached, now, conf)
            _merge_active_pool_429_ts(merged, cached, now, conf)
            _apply_transcript_cursor(merged, tr_cursor)
            atomic_write_json(target_cache, merged)
            eff_merged_gem = _cached_effective_gemini_rem(merged, now)
            return (eff_merged_gem if eff_merged_gem is not None else 1.0) > th.gemini_min_fallback_quota, merged
        ls_out = dict(ls_snap)
        if cached is not None:
            ls_out["ai_credits_active"] = bool(cached.get("ai_credits_active", False))
            step_ts = _as_float(cached.get("step_ts"))
            if step_ts is not None:
                ls_out["step_ts"] = step_ts
            err_ts = _as_float(cached.get("error_ts"))
            if err_ts is not None:
                ls_out["error_ts"] = err_ts
        _preserve_cached_gpt_exhaustion(ls_out, cached, now, conf)
        _merge_active_pool_429_ts(ls_out, cached, now, conf)
        _apply_transcript_cursor(ls_out, tr_cursor)
        atomic_write_json(target_cache, ls_out)
        return bool(ls_out["exhausted"]), ls_out

    if cached is not None:
        still_exhausted = cached_exhaustion_still_valid(cached, now, conf)
        if still_exhausted is True:
            refreshed = dict(cached)
            refreshed["ts"] = now
            _merge_active_pool_429_ts(refreshed, cached, now, conf)
            _apply_transcript_cursor(refreshed, tr_cursor)
            atomic_write_json(target_cache, refreshed)
            return True, refreshed
        if still_exhausted is False:
            expired = dict(cached)
            expired["exhausted"] = False
            expired["claude_reset_ts"] = None
            c_rem = _as_float(expired.get("claude_rem"))
            if c_rem is None or c_rem <= th.claude_exhausted_threshold:
                expired["claude_rem"] = 1.0
            _clear_expired_reset_windows(expired, now, conf)
            expired["ts"] = now
            _apply_transcript_cursor(expired, tr_cursor)
            atomic_write_json(target_cache, expired)
            return False, expired
        if bool(cached.get("exhausted", False)):
            expired_grace = dict(cached)
            expired_grace["exhausted"] = False
            expired_grace["claude_reset_ts"] = None
            c_rem = _as_float(expired_grace.get("claude_rem"))
            if c_rem is None or c_rem <= th.claude_exhausted_threshold:
                expired_grace["claude_rem"] = 1.0
            _clear_expired_reset_windows(expired_grace, now, conf)
            g_rst = _as_float(expired_grace.get("gpt_reset_ts"))
            g_rem = _as_float(expired_grace.get("gpt_rem"))
            if g_rst is None and g_rem is not None and g_rem <= th.claude_exhausted_threshold:
                expired_grace["gpt_rem"] = 1.0
            expired_grace["ts"] = now
            _apply_transcript_cursor(expired_grace, tr_cursor)
            atomic_write_json(target_cache, expired_grace)
            return False, expired_grace
        step_ts = _as_float(cached.get("step_ts"))
        if step_ts is not None or cached.get("pool_429_ts"):
            refreshed = dict(cached)
            _clear_expired_reset_windows(refreshed, now, conf)
            refreshed["ts"] = now
            _apply_transcript_cursor(refreshed, tr_cursor)
            atomic_write_json(target_cache, refreshed)
            return bool(refreshed.get("exhausted", False)), refreshed
        if tr_cursor is not None:
            cursor_only = dict(cached)
            _apply_transcript_cursor(cursor_only, tr_cursor)
            atomic_write_json(target_cache, cursor_only)
            return False, cursor_only

    return False, cached


def gpt_pool_exhausted(
    now: float | None = None,
    cfg: RouterConfig | None = None,
    cache_file: Path | None = None,
    gemini_quota_override: float | None = None,
    *,
    gpt_quota_override: float | None = None,
    transcript_path: str = "",
) -> bool:
    """Detect whether the third-party GPT bucket is exhausted while Gemini has headroom."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds

    gem_rem: float | None = float(gemini_quota_override) if gemini_quota_override is not None else None
    if gem_rem is not None and gem_rem <= th.gemini_min_fallback_quota:
        return False

    if gpt_quota_override is not None:
        return float(gpt_quota_override) <= th.claude_exhausted_threshold

    env_override = _env_first("EUTECTIC_GPT_QUOTA", "MODEL_ROUTER_GPT_QUOTA", "AGY_ROUTER_GPT_QUOTA")
    if env_override:
        try:
            return float(env_override) <= th.claude_exhausted_threshold
        except ValueError:
            pass

    cur_now = time.time() if now is None else now
    target_cache = cache_file or quota_cache_path()
    cached = read_quota_cache(target_cache)
    if cached is not None:
        tail_invalidated, eff_tr_path = _transcript_tail_invalidates_cache(
            transcript_path, cached, target_cache, conf
        )
        if tail_invalidated:
            _, cached = _reconcile_and_persist_quota(
                eff_tr_path, cur_now, conf, target_cache, cached
            )
    elif transcript_path:
        _, cached = _reconcile_and_persist_quota(
            transcript_path, cur_now, conf, target_cache, None
        )
    if cached is None:
        return False

    active_pools = _extract_active_pool_429_ts(cached, cur_now, conf)
    if "gpt" in active_pools:
        if gem_rem is None:
            cached_gem = _cached_effective_gemini_rem(cached, cur_now)
            gem_rem = (
                cached_gem
                if cached_gem is not None
                else gemini_remaining_fraction(cache_file=target_cache, now=cur_now)
            )
        if gem_rem > th.gemini_min_fallback_quota:
            return True

    gpt_rem = _as_float(cached.get("gpt_rem"))
    if gpt_rem is None or gpt_rem > th.claude_exhausted_threshold:
        return False

    if gem_rem is None:
        cached_gem = _cached_effective_gemini_rem(cached, cur_now)
        gem_rem = (
            cached_gem
            if cached_gem is not None
            else gemini_remaining_fraction(cache_file=target_cache, now=cur_now)
        )
    if gem_rem <= th.gemini_min_fallback_quota:
        return False

    gpt_rst = _as_float(cached.get("gpt_reset_ts"))
    if gpt_rst is not None and gpt_rst > 0.0:
        return cur_now < gpt_rst

    ref_ts = (
        _as_float(cached.get("error_ts"))
        or _as_float(cached.get("step_ts"))
        or _as_float(cached.get("ts"))
    )
    grace_s = max(th.legacy_exhausted_grace_seconds, th.capacity_429_cooldown_seconds)
    if ref_ts is not None:
        return 0.0 <= (cur_now - ref_ts) <= grace_s
    return False


def claude_pool_exhausted(
    transcript_path: str = "",
    now: float | None = None,
    cfg: RouterConfig | None = None,
    claude_quota_override: float | None = None,
    cache_file: Path | None = None,
    *,
    ai_credits_active: bool | None = None,
) -> bool:
    """Detect whether the Third-Party/Claude bucket is exhausted while Gemini has headroom.

    With AI-credits overage respected, percentage-based exhaustion is ignored and only an
    observed HTTP 429 inside its capacity cooldown window still reports exhaustion.
    """
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    credits_respected = ai_credits_overage_respected(
        conf,
        ai_credits_active=ai_credits_active,
        transcript_path=transcript_path,
        now=now,
        cache_file=cache_file,
    )
    if credits_respected:
        if claude_quota_override is not None:
            return False
        cur_now = time.time() if now is None else now
        cache_cred = read_quota_cache(cache_file or quota_cache_path())
        err_ts = _as_float(cache_cred.get("error_ts")) if cache_cred is not None else None
        if cache_cred is None or not bool(cache_cred.get("exhausted", False)):
            return False
        return _in_capacity_429_cooldown(err_ts, cur_now, conf)

    if claude_quota_override is not None:
        return float(claude_quota_override) <= th.claude_exhausted_threshold

    env_override = _env_first(
        "EUTECTIC_CLAUDE_QUOTA",
        "MODEL_ROUTER_CLAUDE_QUOTA",
        "AGY_ROUTER_CLAUDE_QUOTA",
    )
    if env_override:
        try:
            return float(env_override) <= th.claude_exhausted_threshold
        except ValueError:
            pass

    if now is None:
        now = time.time()

    target_cache = cache_file or quota_cache_path()
    cached = read_quota_cache(target_cache)
    eff_tr_path = transcript_path

    if cached is not None:
        cached_ts = _as_float(cached.get("ts"))
        if cached_ts is not None:
            rst = _as_float(cached.get("claude_reset_ts"))
            reset_passed = (
                bool(cached.get("exhausted", False))
                and rst is not None
                and rst > 0.0
                and now >= rst
            )
            err_ts = _as_float(cached.get("error_ts"))
            cooldown = th.capacity_429_cooldown_seconds
            cooldown_passed = (
                bool(cached.get("exhausted", False))
                and err_ts is not None
                and err_ts > 0.0
                and cooldown > 0.0
                and cached_ts < (err_ts + cooldown)
                and now >= (err_ts + cooldown)
            )
            age = now - cached_ts
            if (
                not reset_passed
                and not cooldown_passed
                and 0.0 <= age <= th.quota_cache_ttl_seconds
            ):
                tail_invalidated, eff_tr_path = _transcript_tail_invalidates_cache(
                    transcript_path, cached, target_cache, conf
                )
                if not tail_invalidated:
                    return bool(cached.get("exhausted", False))

    exhausted, _ = _reconcile_and_persist_quota(eff_tr_path, now, conf, target_cache, cached)
    return exhausted


def active_429_pools(
    *,
    transcript_path: str = "",
    now: float | None = None,
    cfg: RouterConfig | None = None,
    cache_file: Path | None = None,
) -> dict[str, float]:
    """Return {pool_key: error_ts} for all pools currently inside transient HTTP 429 cooldown."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    cur_now = time.time() if now is None else now
    target_cache = cache_file or quota_cache_path()
    cached = read_quota_cache(target_cache)

    if cached is not None:
        tail_invalidated, eff_tr_path = _transcript_tail_invalidates_cache(
            transcript_path, cached, target_cache, conf
        )
        cached_ts = _as_float(cached.get("ts"))
        ttl_stale = bool(transcript_path) and (
            cached_ts is None or not (0.0 <= (cur_now - cached_ts) <= th.quota_cache_ttl_seconds)
        )
        if tail_invalidated or ttl_stale:
            _, cached = _reconcile_and_persist_quota(
                eff_tr_path or transcript_path, cur_now, conf, target_cache, cached
            )
    elif transcript_path:
        _, cached = _reconcile_and_persist_quota(
            transcript_path, cur_now, conf, target_cache, None
        )

    return _extract_active_pool_429_ts(cached, cur_now, conf)


def is_pool_in_429_cooldown(
    model_or_pool: str,
    *,
    transcript_path: str = "",
    now: float | None = None,
    cfg: RouterConfig | None = None,
    cache_file: Path | None = None,
) -> bool:
    """Return True when the normalized pool for `model_or_pool` is in transient 429 cooldown."""
    pool = model_pool_for(model_or_pool)
    if pool is None:
        return False
    return pool in active_429_pools(
        transcript_path=transcript_path,
        now=now,
        cfg=cfg,
        cache_file=cache_file,
    )


def handle_post_tool_use(
    payload: dict[str, Any],
    cfg: RouterConfig | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Update quota cache immediately after quota errors or swarm(models) calls."""
    conf = cfg or RouterConfig.default()
    th = conf.thresholds
    cur_now = time.time() if now is None else now
    transcript_path = str(payload.get("transcriptPath") or "")
    target_cache = quota_cache_path()
    cached = read_quota_cache(target_cache)
    prev_step_ts = (_as_float(cached.get("step_ts")) or 0.0) if cached is not None else 0.0
    tr_cursor = _transcript_cursor_stat(transcript_path, cur_now)

    tool_call = payload.get("toolCall")
    tool_name = str(tool_call.get("name") or "").strip().lower() if isinstance(tool_call, dict) else ""
    raw_args = tool_call.get("args") if isinstance(tool_call, dict) else None
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except ValueError:
            raw_args = None
    is_swarm_models = (
        "swarm" in tool_name
        and isinstance(raw_args, dict)
        and str(raw_args.get("action") or "").strip().lower() == "models"
    )

    err_raw = str(payload.get("error") or "")
    err = err_raw.lower()
    req_model = str((raw_args or {}).get("model") or "").lower() if isinstance(raw_args, dict) else ""
    if not req_model and isinstance(raw_args, dict):
        w_arg = str(raw_args.get("name") or "").strip()
        if w_arg:
            roster_path = worker_roster_state_path()
            try:
                if roster_path.is_file():
                    r_data = json.loads(roster_path.read_text(encoding="utf-8"))
                    if isinstance(r_data, dict):
                        req_model = _roster_worker_effective_model(
                            w_arg, r_data, None, transcript_path, event_ts=cur_now
                        )
            except (OSError, ValueError):
                pass
    is_claude_or_third_party = (not req_model) or any(
        tok in req_model for tok in _CLAUDE_OR_THIRD_PARTY_MODEL_TOKENS
    )
    if err and any(m in err for m in QUOTA_ERROR_MARKERS):
        parsed_rst = parse_reset_timestamp(err_raw, cur_now)
        is_third_party_msg = "third-party quota reached" in err
        pools = _infer_pools_from_error_text(err, req_model)
        is_bucket_exhaustion = (
            is_third_party_msg
            or (parsed_rst is not None and is_claude_or_third_party)
            or (not pools and is_claude_or_third_party)
        )
        if is_bucket_exhaustion:
            err_snap: dict[str, Any] = {
                "ts": cur_now,
                "error_ts": cur_now,
                "exhausted": True,
                "claude_rem": 0.0,
                "claude_reset_ts": parsed_rst,
                "gpt_rem": 0.0,
                "gpt_reset_ts": parsed_rst,
                "gemini_rem": gemini_remaining_fraction(cache_file=target_cache),
                "source": "post_tool_error",
            }
            if prev_step_ts > 0.0:
                err_snap["step_ts"] = prev_step_ts
            _merge_active_pool_429_ts(
                err_snap,
                cached,
                cur_now,
                conf,
                extra={p: cur_now for p in pools},
            )
            _apply_transcript_cursor(err_snap, tr_cursor)
            atomic_write_json(target_cache, err_snap)
            return {}
        if pools:
            pool_err_snap: dict[str, Any] = (
                dict(cached)
                if cached is not None
                else {
                    "exhausted": False,
                    "claude_rem": 1.0,
                    "claude_reset_ts": None,
                    "gpt_rem": None,
                    "gpt_reset_ts": None,
                    "gemini_rem": gemini_remaining_fraction(cache_file=target_cache),
                    "source": "post_tool_error",
                }
            )
            pool_err_snap["ts"] = cur_now
            if prev_step_ts > 0.0 and "step_ts" not in pool_err_snap:
                pool_err_snap["step_ts"] = prev_step_ts
            _merge_active_pool_429_ts(
                pool_err_snap,
                cached,
                cur_now,
                conf,
                extra={p: cur_now for p in pools},
            )
            _apply_transcript_cursor(pool_err_snap, tr_cursor)
            atomic_write_json(target_cache, pool_err_snap)
            return {}

    eff_min_step_ts, eff_min_err_ts = _transcript_poll_watermarks(cached, cur_now, conf)
    tr_snap = poll_transcripts_for_quota(
        transcript_path,
        cur_now,
        conf,
        min_step_ts=eff_min_step_ts,
        min_error_ts=eff_min_err_ts,
        cache_file=target_cache,
    )
    if tr_snap is not None:
        out_snap = dict(tr_snap)
        if out_snap.get("gpt_rem") is None:
            _preserve_cached_gpt_exhaustion(out_snap, cached, cur_now, conf)
        _preserve_cached_error_exhaustion(out_snap, cached, cur_now, conf)
        _merge_active_pool_429_ts(out_snap, cached, cur_now, conf)
        tr_step_ts = _as_float(tr_snap.get("step_ts")) or 0.0
        out_err_ts = _as_float(out_snap.get("error_ts"))
        is_stale_unflushed = is_swarm_models and (
            (prev_step_ts > 0.0 and tr_step_ts <= prev_step_ts)
            or (out_err_ts is not None and tr_step_ts <= out_err_ts)
            or (cur_now - tr_step_ts) > th.quota_cache_ttl_seconds
        )
        if is_stale_unflushed:
            # Un-flushed swarm(models): preserve watermarks without arming TTL on an older step/error.
            out_snap["ts"] = 0.0
        else:
            out_snap["ts"] = cur_now
        _apply_transcript_cursor(out_snap, tr_cursor)
        atomic_write_json(target_cache, out_snap)
        return {}

    if is_swarm_models and cached is not None:
        pending = dict(cached)
        pending["ts"] = 0.0
        _apply_transcript_cursor(pending, tr_cursor)
        atomic_write_json(target_cache, pending)
        return {}

    return {}


def refresh_quota_snapshot(
    cfg: RouterConfig | None = None,
    transcript_path: str = "",
    now: float | None = None,
) -> dict[str, Any]:
    """Refresh and persist a reconciled transcript + LS quota snapshot without clobbering active caps."""
    conf = cfg or RouterConfig.default()
    cur_now = time.time() if now is None else now
    target_cache = quota_cache_path()
    cached = read_quota_cache(target_cache)
    if (
        cached is not None
        and cached.get("source") == "transcript"
        and _as_float(cached.get("error_ts")) is not None
    ):
        # Re-verify transcript-sourced error exhaustions from scratch on explicit refresh so
        # superseded or invalidated transcript errors cannot pin stale cache state.
        reverified = poll_transcripts_for_quota(
            transcript_path,
            cur_now,
            conf,
            min_step_ts=0.0,
            min_error_ts=0.0,
        )
        if reverified is not None or cached_exhaustion_still_valid(cached, cur_now, conf) is not True:
            cached = None
    _, snap = _reconcile_and_persist_quota(transcript_path, cur_now, conf, target_cache, cached)
    exhausted = claude_pool_exhausted(transcript_path=transcript_path, now=cur_now, cfg=conf)
    return {
        "exhausted": exhausted,
        "cache": str(target_cache),
        "snapshot": read_quota_cache(target_cache) if snap is not None else None,
    }
