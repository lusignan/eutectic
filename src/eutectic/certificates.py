"""Verified solver procedure library, counterfactual causal audit, and artifact retirement."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from . import _cert_solvers as _cs
from .economics import ArtifactStats, should_demote_artifact

if TYPE_CHECKING:
    from .store import CurriculumStore

    SolverFn = Callable[[Mapping[str, Any]], Any]
    VerifierFn = Callable[[Mapping[str, Any], Any], bool]
    ProcedureEntry = tuple[str, SolverFn, VerifierFn]

__all__ = ["BUILTIN_PROCEDURES", "CertifiedResult", "ProcedureLibrary", "causal_audit"]
_INCONCLUSIVE_OUTCOMES: frozenset[str] = frozenset({"abstained", "inconclusive", "infra_error", "skipped", "timed_out", "timeout"})


def causal_audit(baseline_ok: bool, counterfactual_ok: bool, counterfactual_outcome: Any = None) -> dict[str, Any]:
    """Distinguish causal dependency from coincidental correlation under counterfactual ablation."""
    b_ok, cf_ok = bool(baseline_ok), bool(counterfactual_ok)
    inconclusive = isinstance(counterfactual_outcome, str) and counterfactual_outcome.strip().lower() in _INCONCLUSIVE_OUTCOMES
    if b_ok and not cf_ok:
        classification, causal, spurious = ("inconclusive", False, False) if inconclusive else ("causal_dependency", True, False)
    elif b_ok and cf_ok:
        classification, causal, spurious = "spurious_correlation", False, True
    else:
        classification, causal, spurious = ("regression" if cf_ok else "ineffective"), False, False
    return {"baseline_ok": b_ok, "counterfactual_ok": cf_ok, "counterfactual_outcome": counterfactual_outcome, "causal": causal, "spurious": spurious, "classification": classification, "admit": causal}


@dataclass(frozen=True)
class CertifiedResult:
    """Outcome of one independently verified ProcedureLibrary invocation."""
    executed: bool
    verified: bool
    domain: str
    task_family: str
    artifact_id: str
    result: Any = None
    verify_cost_units: int = 0
    net_savings_units: int = 0
    retired: bool = False
    reason: str = ""
    @property
    def hit(self) -> bool:
        return self.executed and self.verified
    @property
    def value(self) -> Any:
        return self.result
    @property
    def abstained(self) -> bool:
        return not self.executed or not self.verified
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


BUILTIN_PROCEDURES: dict[tuple[str, str], ProcedureEntry] = {
    ("number_theory", "modular_roots"): ("builtin:number_theory:modular_roots", _cs.solve_modular_roots, _cs.verify_modular_roots),
    ("arithmetic", "affine_floor"): ("builtin:arithmetic:affine_floor", _cs.solve_affine_floor, _cs.verify_affine_floor),
    ("algebra", "poly_basis"): ("builtin:algebra:poly_basis", _cs.solve_poly_basis, _cs.verify_poly_basis),
}


class ProcedureLibrary:
    """Registry of solver/verifier procedures with store-backed ArtifactStats retirement."""
    def __init__(self, store: CurriculumStore | None = None, *, include_builtins: bool = True) -> None:
        self._store: CurriculumStore | None = store
        self._procedures: dict[tuple[str, str], ProcedureEntry] = dict(BUILTIN_PROCEDURES) if include_builtins else {}
        self._stats: dict[str, ArtifactStats] = {}
    def register(self, domain: str, task_family: str, solver: SolverFn, verifier: VerifierFn, artifact_id: str = "") -> str:
        """Register a solver and independent verifier for (domain, task_family)."""
        dom, fam = domain.strip(), task_family.strip()
        if not dom or not fam:
            raise ValueError("domain and task_family must be non-empty strings")
        aid = artifact_id.strip() or f"{dom}:{fam}"
        self._procedures[(dom, fam)] = (aid, solver, verifier)
        return aid
    def _stats_map(self, store: CurriculumStore | None) -> dict[str, ArtifactStats]:
        if store is None:
            return {k: ArtifactStats.from_dict(v.to_dict()) for k, v in self._stats.items()}
        raw = store.read_snapshot().get("artifact_stats")
        return {str(aid): ArtifactStats.from_dict({**entry, "artifact_id": str(entry.get("artifact_id") or aid)}) for aid, entry in raw.items() if isinstance(entry, Mapping)} if isinstance(raw, dict) else {}
    def list_procedures(self, *, store: CurriculumStore | None = None) -> list[dict[str, Any]]:
        """Return sorted metadata and ArtifactStats for all registered procedures."""
        by_id = self._stats_map(store if store is not None else self._store)
        return [{"domain": d, "task_family": f, "artifact_id": aid, "retired": (st := by_id.get(aid, ArtifactStats(artifact_id=aid))).retired, "stats": st.to_dict()} for (d, f), (aid, _, _) in sorted(self._procedures.items())]
    def _record_stats(self, artifact_id: str, store: CurriculumStore | None, verified: bool, verify_cost_units: int, gross_savings_units: int, min_uses: int, min_precision: float) -> ArtifactStats:
        def _mutate(bucket: dict[str, Any]) -> ArtifactStats:
            raw = bucket.get(artifact_id)
            st = ArtifactStats.from_dict(raw) if isinstance(raw, Mapping) else ArtifactStats(artifact_id=artifact_id)
            st.artifact_id, st.uses, st.verified_hits = st.artifact_id or artifact_id, st.uses + 1, st.verified_hits + int(verified)
            st.verify_cost_units, st.gross_savings_units = st.verify_cost_units + verify_cost_units, st.gross_savings_units + gross_savings_units
            st.retired = should_demote_artifact(st, min_uses=min_uses, min_precision=min_precision)
            bucket[artifact_id] = st.to_dict()
            return st

        if store is not None:
            def _tx(data: dict[str, Any]) -> ArtifactStats:
                bucket = data.setdefault("artifact_stats", {})
                if not isinstance(bucket, dict):
                    data["artifact_stats"] = bucket = {}
                return _mutate(bucket)
            return store.transact(_tx)
        st = _mutate({k: v.to_dict() for k, v in self._stats.items()})
        self._stats[artifact_id] = st
        return st

    def try_execute(self, domain: str, task_family: str, payload: Mapping[str, Any], *, store: CurriculumStore | None = None, baseline_units: int = 0, verify_cost_units: int = 0, min_uses: int = 3, min_precision: float = 0.5) -> CertifiedResult:
        """Execute solver -> independent verifier, persisting ArtifactStats and auto-retiring weak artifacts."""
        if baseline_units < 0 or verify_cost_units < 0:
            raise ValueError("baseline_units and verify_cost_units must be non-negative")
        if (entry := self._procedures.get((domain, task_family))) is None:
            return CertifiedResult(False, False, domain, task_family, f"{domain}:{task_family}", reason="unregistered")
        aid, solver, verifier = entry
        active_store = store if store is not None else self._store
        if (existing := self._stats_map(active_store).get(aid)) is not None and should_demote_artifact(existing, min_uses=min_uses, min_precision=min_precision):
            return CertifiedResult(False, False, domain, task_family, aid, retired=True, reason="retired")
        try:
            candidate = solver(payload)
        except Exception as exc:
            st = self._record_stats(aid, active_store, False, 0, 0, min_uses, min_precision)
            return CertifiedResult(True, False, domain, task_family, aid, retired=st.retired, reason=f"solver_error:{type(exc).__name__}")
        if candidate is None:
            return CertifiedResult(False, False, domain, task_family, aid, reason="abstained")
        ver_err = ""
        try:
            ok = bool(verifier(payload, candidate))
        except Exception as exc:
            ok, ver_err = False, type(exc).__name__
        gross = baseline_units if ok else 0
        st = self._record_stats(aid, active_store, ok, verify_cost_units, gross, min_uses, min_precision)
        return CertifiedResult(True, ok, domain, task_family, aid, candidate if ok else None, verify_cost_units, gross - verify_cost_units, st.retired, "verified" if ok else (f"verifier_error:{ver_err}" if ver_err else "verification_failed"))
