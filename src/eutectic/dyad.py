"""Zero-debate cross-family disagreement probe resolver with blinded SHA-256 commitments."""
from __future__ import annotations

import hmac
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from math import isfinite, sqrt
from statistics import fmean, median
from typing import Any, NoReturn, TypeVar

from .store import CurriculumStore, sha256_json

_T = TypeVar("_T")
ALLOWED_FAMILIES: frozenset[str] = frozenset({"claude", "gemini"})
CONTRAST_MODES: frozenset[str] = frozenset({"difference", "balance", "concentration", "paired_median"})
MAX_PROBE_SECONDS: float = 30.0
_HEX, _POS, _NEG = frozenset("0123456789abcdef"), frozenset({"+", "+1", "pos", "positive"}), frozenset({"-", "-1", "neg", "negative"})
class DisagreementError(ValueError):
    """Raised when blinded commitment, reveal, probe selection, or settlement fails."""
def _err(msg: str) -> NoReturn:
    raise DisagreementError(msg)
@dataclass(frozen=True)
class ProbeSpec:
    probe_id: str
    cost_seconds: float
    contrast: str
    description: str = ""
    threshold: float = 0.0
    def __post_init__(self) -> None:
        _err(f"Invalid ProbeSpec: {self!r}") if not isinstance(self.probe_id, str) or not self.probe_id.strip() or self.contrast not in CONTRAST_MODES or isinstance(self.cost_seconds, bool) or not isfinite(self.cost_seconds) or self.cost_seconds < 0.0 or isinstance(self.threshold, bool) or not isfinite(self.threshold) or self.threshold < 0.0 else None
@dataclass(frozen=True)
class ResolutionReceipt:
    case_id: str
    probe_id: str
    contrast: str
    contrast_value: float
    observed_sign: int
    winning_family: str
    winning_mechanism: str
    spec_sha256: str
    turns: int = 1
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
def _norm_family(family: str) -> str:
    return fam if isinstance(family, str) and (fam := family.strip().lower()) in ALLOWED_FAMILIES else _err(f"family must be one of {sorted(ALLOWED_FAMILIES)}, got {family!r}")
def _norm_sign(raw: Any) -> int:
    return (1 if raw > 0 else -1) if not isinstance(raw, bool) and isinstance(raw, (int, float)) and isfinite(raw) and raw != 0 else ((1 if tok in _POS else -1) if isinstance(raw, str) and (tok := raw.strip().lower()) in (_POS | _NEG) else _err(f"Invalid non-zero prediction sign: {raw!r}"))
def _floats(raw: Any, label: str) -> list[float]:
    vals = [float(raw)] if not isinstance(raw, bool) and isinstance(raw, (int, float)) and isfinite(float(raw)) else (_err(f"{label} must be a non-empty numeric sequence") if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence) or not raw else [float(x) for x in raw if not isinstance(x, bool) and isinstance(x, (int, float)) and isfinite(float(x))])
    return vals if isinstance(raw, (int, float)) or len(vals) == len(raw) else _err(f"{label} must contain only finite real numbers")
def _pair(m: Mapping[str, Any]) -> tuple[list[float], list[float]]:
    return (_floats(m["treated"], "treated"), _floats(m["control"], "control")) if "treated" in m and "control" in m else ((_floats(m["a"], "a"), _floats(m["b"], "b")) if "a" in m and "b" in m else _err("Expected ('treated', 'control') or ('a', 'b') measurements"))
def _lorenz(values: Sequence[float], weights: Sequence[float] | None = None) -> float:
    ws = [1.0] * len(values) if weights is None else list(weights)
    tw, tl, cum, num = _err("concentration requires non-negative values and positive weights") if len(ws) != len(values) or any(v < 0.0 for v in values) or any(w <= 0.0 for w in ws) else (sum(ws), sum(v * w for v, w in zip(values, ws)), 0.0, 0.0)
    for v, w in (sorted(zip(values, ws), key=lambda vw: vw[0]) if tw > 0.0 and tl > 0.0 else ()):
        num, cum = num + v * w * (2.0 * cum + w - tw), cum + w
    return num / (tw * tl) if tw > 0.0 and tl > 0.0 else 0.0
def evaluate_contrast(contrast: str, measurements: Mapping[str, Any]) -> float:
    has_pair = _err(f"Unsupported contrast {contrast!r} or invalid measurements") if contrast not in CONTRAST_MODES or not isinstance(measurements, Mapping) else (("treated" in measurements and "control" in measurements) or ("a" in measurements and "b" in measurements))
    if contrast == "difference":
        return fmean(_floats(measurements["values"], "values")) if not has_pair and "values" in measurements else fmean((ab := _pair(measurements))[0]) - fmean(ab[1])
    if contrast == "balance":
        a, b = _pair(measurements)
        ma, mb = fmean(a), fmean(b)
        pooled = sqrt(0.5 * ((sum((x - ma) ** 2 for x in a) / max(1, len(a) - 1) if len(a) > 1 else 0.0) + (sum((x - mb) ** 2 for x in b) / max(1, len(b) - 1) if len(b) > 1 else 0.0)))
        return (ma - mb) / pooled if pooled > 0.0 else (ma - mb)
    if contrast == "concentration":
        if not has_pair and "values" in measurements:
            base = float(rb) if not isinstance((rb := measurements.get("baseline", 0.0)), bool) and isinstance(rb, (int, float)) and isfinite(float(rb)) else _err("baseline must be a finite number")
            return _lorenz(_floats(measurements["values"], "values"), _floats(measurements["weights"], "weights") if "weights" in measurements else None) - base
        return _lorenz((ab := _pair(measurements))[0]) - _lorenz(ab[1])
    if not has_pair and ("diffs" in measurements or "values" in measurements):
        return float(median(_floats(measurements[(k := "diffs" if "diffs" in measurements else "values")], k)))
    a, b = _pair(measurements)
    return float(median(x - y for x, y in zip(a, b))) if len(a) == len(b) else _err("paired_median requires equal-length sequences")
def seal(case: str, family: str, proposal: Mapping[str, Any], nonce: str) -> str:
    return _err("case and nonce must be non-empty strings and proposal must be a mapping") if not isinstance(case, str) or not case.strip() or not isinstance(nonce, str) or not nonce.strip() or not isinstance(proposal, Mapping) else sha256_json({"case": case.strip(), "family": _norm_family(family), "proposal": dict(proposal), "nonce": nonce})
class DisagreementResolver:
    """Blinded cross-family commitment resolver settling mechanism disputes in 1 probe turn."""
    def __init__(self, store: CurriculumStore | None = None, *, probes: Sequence[ProbeSpec] = (), max_probe_seconds: float = MAX_PROBE_SECONDS) -> None:
        self._local: dict[str, Any] = {}
        self._store, self._probes, self.max_probe_seconds = store, {p.probe_id: p for p in probes}, float(max_probe_seconds)
    seal = staticmethod(seal)
    def register_probe(self, probe: ProbeSpec) -> None:
        self._probes[probe.probe_id] = probe
    def _mutate(self, fn: Callable[[dict[str, Any]], _T]) -> _T:
        return self._store.transact(lambda d: fn(d.setdefault("dyad", {}))) if self._store is not None else fn(self._local)
    def commit(self, case: str, family: str, commitment_sha256: str) -> str:
        cid, fam, dig = case.strip() if isinstance(case, str) else "", _norm_family(family), commitment_sha256.strip().lower() if isinstance(commitment_sha256, str) else ""
        def _apply(dyad: dict[str, Any]) -> str:
            st = dyad.setdefault("cases", {}).setdefault(cid, {"commits": {}, "reveals": {}, "settlement": None})
            st["commits"][fam] = _err(f"Case {cid!r} already settled or family {fam!r} already committed") if st.get("settlement") is not None or fam in st["commits"] else dig
            return dig
        return _err("Valid case id and 64-char hex SHA-256 commitment required") if not cid or len(dig) != 64 or not set(dig) <= _HEX else self._mutate(_apply)
    def reveal(self, case: str, family: str, proposal: Mapping[str, Any], nonce: str) -> dict[str, Any]:
        cid, fam, expected = case.strip() if isinstance(case, str) else "", _norm_family(family), seal(case, family, proposal, nonce)
        mech, raw_preds = proposal.get("mechanism"), proposal.get("predictions")
        mech_s, preds = _err("proposal requires non-empty 'mechanism' and 'predictions' mapping") if not isinstance(mech, str) or not mech.strip() or not isinstance(raw_preds, Mapping) or not raw_preds else (mech.strip(), {str(k): _norm_sign(v) for k, v in raw_preds.items()})
        def _apply(dyad: dict[str, Any]) -> dict[str, Any]:
            st0 = dyad.get("cases", {}).get(cid)
            st = st0 if isinstance(st0, dict) and set(st0["commits"]) == ALLOWED_FAMILIES and st0.get("settlement") is None and fam not in st0["reveals"] else _err("Both claude and gemini must commit before a single reveal")
            other_r = _err("Commitment SHA-256 verification failed") if not hmac.compare_digest(str(st["commits"][fam]), expected) else st["reveals"].get("gemini" if fam == "claude" else "claude")
            opp: list[str] = [] if other_r is None else (_err("Cross-family proposals must posit distinct mechanisms") if str(other_r["mechanism"]).strip().lower() == mech_s.lower() else (op if (op := sorted(pid for pid in self._probes if pid in preds and pid in other_r["predictions"] and preds[pid] * int(other_r["predictions"][pid]) < 0)) else _err("Proposals require >= 1 opposite-sign prediction on registered probes")))
            st["reveals"][fam] = {"mechanism": mech_s, "predictions": preds, "proposal": dict(proposal)}
            return {"case_id": cid, "family": fam, "mechanism": mech_s, "both_revealed": len(st["reveals"]) == 2, "opposite_probes": opp}
        return self._mutate(_apply)
    def select_probe(self, case: str) -> ProbeSpec:
        cid, root = (case.strip() if isinstance(case, str) else ""), (self._store.read_snapshot().get("dyad") if self._store is not None else self._local)
        st0 = root.get("cases", {}).get(cid) if isinstance(root, dict) and isinstance(root.get("cases"), dict) else None
        st = st0 if isinstance(st0, dict) and set(st0.get("reveals", {})) == ALLOWED_FAMILIES else _err("Both families must reveal before selecting a probe")
        pc, pg = st["reveals"]["claude"]["predictions"], st["reveals"]["gemini"]["predictions"]
        cands = [p for pid, p in self._probes.items() if p.cost_seconds < self.max_probe_seconds and pid in pc and pid in pg and int(pc[pid]) * int(pg[pid]) < 0]
        return min(cands, key=lambda p: (p.cost_seconds, p.probe_id)) if cands else _err(f"No opposite-sign registered probe under {self.max_probe_seconds}s")
    def settle(self, case: str, measurements: Mapping[str, Any], *, probe_id: str | None = None) -> ResolutionReceipt:
        cid, probe = case.strip() if isinstance(case, str) else "", self.select_probe(case)
        val = _err(f"Must execute cheapest opposite-sign probe {probe.probe_id!r}, got {probe_id!r}") if probe_id is not None and probe_id != probe.probe_id else evaluate_contrast(probe.contrast, measurements)
        obs = 1 if val > probe.threshold else (-1 if val < -probe.threshold else _err("Probe contrast is inconclusive within threshold"))
        def _apply(dyad: dict[str, Any]) -> ResolutionReceipt:
            st = dyad["cases"][cid]
            winner = _err(f"Case {cid!r} already settled in 1 turn") if st.get("settlement") is not None else ("claude" if int(st["reveals"]["claude"]["predictions"][probe.probe_id]) == obs else "gemini")
            win_r = st["reveals"][winner]
            digest = sha256_json({"case_id": cid, "probe_id": probe.probe_id, "contrast": probe.contrast, "observed_sign": obs, "winning_family": winner, "winning_mechanism": win_r["mechanism"], "winning_proposal": win_r["proposal"], "commitments": dict(st["commits"])})
            receipt = ResolutionReceipt(cid, probe.probe_id, probe.contrast, val, obs, winner, str(win_r["mechanism"]), digest, 1)
            st["settlement"], dyad.setdefault("locked_specs", {})[cid] = receipt.to_dict(), digest
            return receipt
        return self._mutate(_apply)
    resolve = settle
__all__ = ["ALLOWED_FAMILIES", "CONTRAST_MODES", "MAX_PROBE_SECONDS", "DisagreementError", "DisagreementResolver", "ProbeSpec", "ResolutionReceipt", "evaluate_contrast", "seal"]
