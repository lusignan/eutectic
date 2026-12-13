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
_HEX = frozenset("0123456789abcdef")
_POS = frozenset({"+", "+1", "pos", "positive"})
_NEG = frozenset({"-", "-1", "neg", "negative"})
_ZERO = frozenset({"0", "null", "zero", "none"})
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


def _norm_null_sign(raw: Any) -> int:
    if not isinstance(raw, bool) and isinstance(raw, (int, float)) and isfinite(raw) and raw == 0:
        return 0
    if isinstance(raw, str) and raw.strip().lower() in _ZERO:
        return 0
    return _norm_sign(raw)


def _norm_null_baseline(raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        _err("null_baseline must be a mapping")
    mech = raw.get("mechanism")
    if not isinstance(mech, str) or not mech.strip():
        _err("null_baseline requires non-empty 'mechanism'")
    sign_val: int | None = _norm_null_sign(raw["sign"]) if "sign" in raw and raw["sign"] is not None else None
    raw_preds = raw.get("predictions")
    preds: dict[str, int] = {}
    if raw_preds is not None:
        if not isinstance(raw_preds, Mapping):
            _err("null_baseline 'predictions' must be a mapping")
        preds = {str(k): _norm_null_sign(v) for k, v in raw_preds.items()}
    if sign_val is None and not preds:
        _err("null_baseline requires 'sign' or non-empty 'predictions'")
    return {"mechanism": mech.strip(), "sign": sign_val, "predictions": preds}


def _null_sign_for(nb: Mapping[str, Any] | None, probe_id: str, consensus_sign: int) -> int | None:
    if nb is None:
        return -consensus_sign
    preds = nb.get("predictions")
    if isinstance(preds, Mapping) and probe_id in preds:
        return int(preds[probe_id])
    if nb.get("sign") is not None:
        return int(nb["sign"])
    return None


def _consensus_opposes_null(consensus_sign: int, null_sign: int | None) -> bool:
    if null_sign is None:
        return False
    if null_sign == 0:
        return consensus_sign != 0
    return consensus_sign * null_sign < 0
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
    """Blinded cross-family commitment resolver settling mechanism disputes or consensus vs. null in 1 probe turn."""

    def __init__(
        self,
        store: CurriculumStore | None = None,
        *,
        probes: Sequence[ProbeSpec] = (),
        max_probe_seconds: float = MAX_PROBE_SECONDS,
        allow_consensus: bool = False,
    ) -> None:
        self._local: dict[str, Any] = {}
        self._store = store
        self._probes = {p.probe_id: p for p in probes}
        self.max_probe_seconds = float(max_probe_seconds)
        self.allow_consensus = bool(allow_consensus)

    seal = staticmethod(seal)

    def register_probe(self, probe: ProbeSpec) -> None:
        self._probes[probe.probe_id] = probe

    def _mutate(self, fn: Callable[[dict[str, Any]], _T]) -> _T:
        return self._store.transact(lambda d: fn(d.setdefault("dyad", {}))) if self._store is not None else fn(self._local)

    def register_null_baseline(self, case: str, null_baseline: Mapping[str, Any]) -> dict[str, Any]:
        cid = case.strip() if isinstance(case, str) else ""
        if not cid:
            _err("Valid case id required")
        nb = _norm_null_baseline(null_baseline)
        assert nb is not None

        def _apply(dyad: dict[str, Any]) -> dict[str, Any]:
            st = dyad.setdefault("cases", {}).setdefault(cid, {"commits": {}, "reveals": {}, "settlement": None})
            if st.get("settlement") is not None:
                _err(f"Case {cid!r} already settled")
            st["null_baseline"] = nb
            st["allow_consensus"] = True
            return dict(nb)

        return self._mutate(_apply)

    def commit(self, case: str, family: str, commitment_sha256: str) -> str:
        cid, fam, dig = case.strip() if isinstance(case, str) else "", _norm_family(family), commitment_sha256.strip().lower() if isinstance(commitment_sha256, str) else ""

        def _apply(dyad: dict[str, Any]) -> str:
            st = dyad.setdefault("cases", {}).setdefault(cid, {"commits": {}, "reveals": {}, "settlement": None})
            st["commits"][fam] = _err(f"Case {cid!r} already settled or family {fam!r} already committed") if st.get("settlement") is not None or fam in st["commits"] else dig
            return dig

        return _err("Valid case id and 64-char hex SHA-256 commitment required") if not cid or len(dig) != 64 or not set(dig) <= _HEX else self._mutate(_apply)

    def reveal(
        self,
        case: str,
        family: str,
        proposal: Mapping[str, Any],
        nonce: str,
        *,
        null_baseline: Mapping[str, Any] | None = None,
        allow_consensus: bool | None = None,
    ) -> dict[str, Any]:
        cid, fam, expected = case.strip() if isinstance(case, str) else "", _norm_family(family), seal(case, family, proposal, nonce)
        mech, raw_preds = proposal.get("mechanism"), proposal.get("predictions")
        mech_s, preds = _err("proposal requires non-empty 'mechanism' and 'predictions' mapping") if not isinstance(mech, str) or not mech.strip() or not isinstance(raw_preds, Mapping) or not raw_preds else (mech.strip(), {str(k): _norm_sign(v) for k, v in raw_preds.items()})
        norm_nb = _norm_null_baseline(null_baseline) if null_baseline is not None else None

        def _apply(dyad: dict[str, Any]) -> dict[str, Any]:
            st0 = dyad.get("cases", {}).get(cid)
            st = st0 if isinstance(st0, dict) and set(st0["commits"]) == ALLOWED_FAMILIES and st0.get("settlement") is None and fam not in st0["reveals"] else _err("Both claude and gemini must commit before a single reveal")
            other_r = _err("Commitment SHA-256 verification failed") if not hmac.compare_digest(str(st["commits"][fam]), expected) else st["reveals"].get("gemini" if fam == "claude" else "claude")
            if norm_nb is not None:
                st["null_baseline"] = norm_nb
            if allow_consensus is True or norm_nb is not None:
                st["allow_consensus"] = True
            eff_nb = st.get("null_baseline") if isinstance(st.get("null_baseline"), dict) else None
            eff_allow_cons = (
                (allow_consensus is True)
                or bool(st.get("allow_consensus", False))
                or (eff_nb is not None)
                or self.allow_consensus
            )
            opp: list[str] = []
            cons: list[str] = []
            if other_r is not None:
                other_preds = other_r["predictions"]
                same_mech = str(other_r["mechanism"]).strip().lower() == mech_s.lower()
                opp = sorted(
                    pid
                    for pid in self._probes
                    if pid in preds and pid in other_preds and preds[pid] * int(other_preds[pid]) < 0
                )
                if eff_allow_cons:
                    cons = sorted(
                        pid
                        for pid in self._probes
                        if pid in preds
                        and pid in other_preds
                        and preds[pid] == int(other_preds[pid])
                        and _consensus_opposes_null(preds[pid], _null_sign_for(eff_nb, pid, preds[pid]))
                    )
                    if not ((opp and not same_mech) or cons):
                        _err("Proposals require >= 1 opposite-sign probe or consensus prediction opposing null_baseline")
                else:
                    if same_mech:
                        _err("Cross-family proposals must posit distinct mechanisms")
                    if not opp:
                        _err("Proposals require >= 1 opposite-sign prediction on registered probes")
            st["reveals"][fam] = {"mechanism": mech_s, "predictions": preds, "proposal": dict(proposal)}
            return {
                "case_id": cid,
                "family": fam,
                "mechanism": mech_s,
                "both_revealed": len(st["reveals"]) == 2,
                "opposite_probes": opp,
                "consensus_probes": cons,
            }

        return self._mutate(_apply)

    def select_probe(
        self,
        case: str,
        *,
        null_baseline: Mapping[str, Any] | None = None,
        allow_consensus: bool | None = None,
    ) -> ProbeSpec:
        cid, root = (case.strip() if isinstance(case, str) else ""), (self._store.read_snapshot().get("dyad") if self._store is not None else self._local)
        st0 = root.get("cases", {}).get(cid) if isinstance(root, dict) and isinstance(root.get("cases"), dict) else None
        st = st0 if isinstance(st0, dict) and set(st0.get("reveals", {})) == ALLOWED_FAMILIES else _err("Both families must reveal before selecting a probe")
        pc, pg = st["reveals"]["claude"]["predictions"], st["reveals"]["gemini"]["predictions"]
        same_mech = (
            str(st["reveals"]["claude"]["mechanism"]).strip().lower()
            == str(st["reveals"]["gemini"]["mechanism"]).strip().lower()
        )
        opp_cands = [
            p
            for pid, p in self._probes.items()
            if p.cost_seconds < self.max_probe_seconds
            and pid in pc
            and pid in pg
            and int(pc[pid]) * int(pg[pid]) < 0
        ]
        if opp_cands and not same_mech:
            return min(opp_cands, key=lambda p: (p.cost_seconds, p.probe_id))
        eff_nb = (
            _norm_null_baseline(null_baseline)
            if null_baseline is not None
            else (st.get("null_baseline") if isinstance(st.get("null_baseline"), dict) else None)
        )
        eff_allow_cons = (
            (allow_consensus is True)
            or bool(st.get("allow_consensus", False))
            or (eff_nb is not None)
            or self.allow_consensus
        )
        if eff_allow_cons:
            cons_cands = [
                p
                for pid, p in self._probes.items()
                if p.cost_seconds < self.max_probe_seconds
                and pid in pc
                and pid in pg
                and int(pc[pid]) == int(pg[pid])
                and _consensus_opposes_null(int(pc[pid]), _null_sign_for(eff_nb, pid, int(pc[pid])))
            ]
            if cons_cands:
                return min(cons_cands, key=lambda p: (p.cost_seconds, p.probe_id))
            _err(f"No opposite-sign or consensus-vs-null registered probe under {self.max_probe_seconds}s")
        _err(f"No opposite-sign registered probe under {self.max_probe_seconds}s")

    def settle(
        self,
        case: str,
        measurements: Mapping[str, Any],
        *,
        probe_id: str | None = None,
        null_baseline: Mapping[str, Any] | None = None,
        allow_consensus: bool | None = None,
    ) -> ResolutionReceipt:
        cid = case.strip() if isinstance(case, str) else ""
        norm_nb = _norm_null_baseline(null_baseline) if null_baseline is not None else None
        probe = self.select_probe(case, null_baseline=norm_nb, allow_consensus=allow_consensus)
        val = (
            _err(f"Must execute cheapest eligible probe {probe.probe_id!r}, got {probe_id!r}")
            if probe_id is not None and probe_id != probe.probe_id
            else evaluate_contrast(probe.contrast, measurements)
        )

        def _apply(dyad: dict[str, Any]) -> ResolutionReceipt:
            st = dyad["cases"][cid]
            if st.get("settlement") is not None:
                _err(f"Case {cid!r} already settled in 1 turn")
            rc, rg = st["reveals"]["claude"], st["reveals"]["gemini"]
            sc, sg = int(rc["predictions"][probe.probe_id]), int(rg["predictions"][probe.probe_id])
            is_consensus_probe = sc == sg
            if is_consensus_probe:
                eff_nb = (
                    norm_nb
                    if norm_nb is not None
                    else (st.get("null_baseline") if isinstance(st.get("null_baseline"), dict) else None)
                )
                null_sign = _null_sign_for(eff_nb, probe.probe_id, sc)
                if val > probe.threshold:
                    obs = 1
                elif val < -probe.threshold:
                    obs = -1
                elif null_sign == 0:
                    obs = 0
                else:
                    _err("Probe contrast is inconclusive within threshold")
                if obs == sc:
                    winner = "consensus"
                    mc, mg = str(rc["mechanism"]), str(rg["mechanism"])
                    win_mech = mc if mc.strip().lower() == mg.strip().lower() else f"{mc} / {mg}"
                    win_prop: dict[str, Any] = {"claude": rc["proposal"], "gemini": rg["proposal"]}
                else:
                    winner = "null_baseline"
                    win_mech = (
                        str(eff_nb["mechanism"])
                        if isinstance(eff_nb, dict) and eff_nb.get("mechanism")
                        else "null_baseline"
                    )
                    win_prop = (
                        dict(eff_nb)
                        if isinstance(eff_nb, dict)
                        else {"mechanism": "null_baseline", "sign": null_sign}
                    )
            else:
                obs = (
                    1
                    if val > probe.threshold
                    else (-1 if val < -probe.threshold else _err("Probe contrast is inconclusive within threshold"))
                )
                winner = "claude" if sc == obs else "gemini"
                win_r = st["reveals"][winner]
                win_mech = str(win_r["mechanism"])
                win_prop = win_r["proposal"]
            digest = sha256_json(
                {
                    "case_id": cid,
                    "probe_id": probe.probe_id,
                    "contrast": probe.contrast,
                    "observed_sign": obs,
                    "winning_family": winner,
                    "winning_mechanism": win_mech,
                    "winning_proposal": win_prop,
                    "commitments": dict(st["commits"]),
                }
            )
            receipt = ResolutionReceipt(cid, probe.probe_id, probe.contrast, val, obs, winner, win_mech, digest, 1)
            st["settlement"], dyad.setdefault("locked_specs", {})[cid] = receipt.to_dict(), digest
            return receipt

        return self._mutate(_apply)

    resolve = settle
__all__ = ["ALLOWED_FAMILIES", "CONTRAST_MODES", "MAX_PROBE_SECONDS", "DisagreementError", "DisagreementResolver", "ProbeSpec", "ResolutionReceipt", "evaluate_contrast", "seal"]
