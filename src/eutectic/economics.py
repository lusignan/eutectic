"""Exact integer-unit lifecycle cost accounting and artifact retention economics."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from .store import CurriculumStore

UNITS_PER_USD: int = 2_000_000_000
ATTEMPT_KINDS: frozenset[str] = frozenset({"acquisition", "serving", "verification", "retry", "failed_trial"})


@dataclass(frozen=True)
class PriceSchedule:
    """Per-million-token USD pricing schedule for a model tier."""

    name: str
    input_per_million: float
    output_per_million: float


SCHEDULE_A = PriceSchedule("A", 15.0, 75.0)
SCHEDULE_B = PriceSchedule("B", 5.0, 25.0)
SCHEDULE_WORKHORSE_A = PriceSchedule("workhorse_A", 3.0, 15.0)
SCHEDULE_WORKHORSE_B = PriceSchedule("workhorse_B", 2.0, 12.0)
SCHEDULE_FAST_A = PriceSchedule("fast_A", 0.8, 4.0)
SCHEDULE_FAST_B = PriceSchedule("fast_B", 0.3, 2.5)


@dataclass(frozen=True)
class TokenUsage:
    """Physical token counts for one model invocation."""

    ordinary_input: int
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0

    def __post_init__(self) -> None:
        if min(self.ordinary_input, self.cache_write, self.cache_read, self.output) < 0:
            raise ValueError("TokenUsage counts must be non-negative")


def charge_units(usage: TokenUsage, schedule: PriceSchedule) -> int:
    """Compute exact integer cost units via rational Fraction arithmetic."""
    if schedule.input_per_million < 0 or schedule.output_per_million < 0:
        raise ValueError("PriceSchedule rates must be non-negative")
    p = Fraction(str(schedule.input_per_million))
    q = Fraction(str(schedule.output_per_million))
    weighted_input = Fraction(usage.ordinary_input) + Fraction(5, 4) * usage.cache_write + Fraction(1, 10) * usage.cache_read
    exact = (p * weighted_input + q * usage.output) * UNITS_PER_USD / Fraction(1_000_000)
    return round(exact)


@dataclass
class ArtifactStats:
    """Cumulative usage, verification cost, and savings telemetry for an artifact."""

    artifact_id: str = ""
    uses: int = 0
    verified_hits: int = 0
    verify_cost_units: int = 0
    gross_savings_units: int = 0
    retired: bool = False

    @property
    def precision(self) -> float:
        return (self.verified_hits / self.uses) if self.uses > 0 else 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_id": self.artifact_id,
            "uses": self.uses,
            "verified_hits": self.verified_hits,
            "verify_cost_units": self.verify_cost_units,
            "gross_savings_units": self.gross_savings_units,
            "retired": self.retired,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ArtifactStats:
        return cls(
            artifact_id=str(raw.get("artifact_id", "")),
            uses=int(raw.get("uses", 0)),
            verified_hits=int(raw.get("verified_hits", 0)),
            verify_cost_units=int(raw.get("verify_cost_units", 0)),
            gross_savings_units=int(raw.get("gross_savings_units", 0)),
            retired=bool(raw.get("retired", False)),
        )


def should_demote_artifact(stats: ArtifactStats, *, min_uses: int = 3, min_precision: float = 0.5) -> bool:
    """Auto-retire when cumulative verify cost exceeds gross savings or precision drops below threshold."""
    if stats.retired:
        return True
    if stats.uses < min_uses:
        return False
    return stats.verify_cost_units > stats.gross_savings_units or stats.precision < min_precision


def break_even_uses(
    acquisition_units: int,
    baseline_per_task_units: int,
    learned_per_task_units: int,
    target_saving: float = 0.25,
) -> int | None:
    """Return smallest task count N >= 1 achieving target_saving net of acquisition, or None if unreachable."""
    if acquisition_units < 0 or baseline_per_task_units < 0 or learned_per_task_units < 0:
        raise ValueError("Cost units must be non-negative")
    if not (0.0 <= target_saving < 1.0):
        raise ValueError("target_saving must lie in [0.0, 1.0)")
    if baseline_per_task_units == 0:
        return None
    margin = (Fraction(1) - Fraction(str(target_saving))) * baseline_per_task_units - learned_per_task_units
    if margin < 0:
        return None
    if margin == 0:
        return 1 if acquisition_units == 0 else None
    if acquisition_units == 0:
        return 1
    ratio = Fraction(acquisition_units) / margin
    return max(1, -(-ratio.numerator // ratio.denominator))


class LifecycleLedger:
    """Physical-attempt cost ledger with optional CurriculumStore persistence."""

    def __init__(self, store: CurriculumStore | None = None) -> None:
        self._store: CurriculumStore | None = store
        self._local_entries: list[dict[str, Any]] = []

    def _entries(self) -> list[dict[str, Any]]:
        if self._store is None:
            return list(self._local_entries)
        snap = self._store.read_snapshot()
        econ = snap.get("economics")
        attempts = econ.get("attempts") if isinstance(econ, dict) else None
        return [dict(item) for item in attempts] if isinstance(attempts, list) else []

    def record(
        self,
        kind: str,
        usage: TokenUsage | None = None,
        schedule: PriceSchedule = SCHEDULE_A,
        *,
        task_id: str = "",
        artifact_id: str = "",
        units: int | None = None,
    ) -> int:
        """Record one physical attempt and return its exact integer unit charge."""
        if kind not in ATTEMPT_KINDS:
            raise ValueError(f"Unsupported attempt kind: {kind!r}")
        if units is not None:
            if units < 0:
                raise ValueError("Attempt units must be non-negative")
            charged = int(units)
        elif usage is not None:
            charged = charge_units(usage, schedule)
        else:
            raise ValueError("Either usage or units must be provided")
        entry: dict[str, Any] = {"kind": kind, "schedule": schedule.name, "units": charged}
        if task_id:
            entry["task_id"] = task_id
        if artifact_id:
            entry["artifact_id"] = artifact_id
        if self._store is None:
            self._local_entries.append(entry)
        else:
            self._store.transact(lambda d: d.setdefault("economics", {}).setdefault("attempts", []).append(entry))
        return charged

    @property
    def acquisition_cost_units(self) -> int:
        return sum(int(e["units"]) for e in self._entries() if e.get("kind") == "acquisition")

    @property
    def marginal_cost_units(self) -> int:
        return sum(int(e["units"]) for e in self._entries() if e.get("kind") != "acquisition")

    @property
    def total_cost_units(self) -> int:
        return sum(int(e["units"]) for e in self._entries())

    def net_savings_fraction(self, baseline_units: int, *, include_acquisition: bool = True) -> float:
        """Return net savings fraction relative to baseline_units."""
        if baseline_units <= 0:
            raise ValueError("baseline_units must be positive")
        cost = self.total_cost_units if include_acquisition else self.marginal_cost_units
        return float(Fraction(baseline_units - cost, baseline_units))

    def summary(self, baseline_units: int | None = None) -> dict[str, Any]:
        """Return aggregate unit and USD totals plus per-kind breakdown."""
        entries = self._entries()
        by_kind: dict[str, int] = {k: 0 for k in sorted(ATTEMPT_KINDS)}
        for e in entries:
            k = str(e["kind"])
            by_kind[k] = by_kind.get(k, 0) + int(e["units"])
        acq = by_kind["acquisition"]
        total = sum(by_kind.values())
        marginal = total - acq
        out: dict[str, Any] = {
            "attempts": len(entries),
            "acquisition_cost_units": acq,
            "marginal_cost_units": marginal,
            "total_cost_units": total,
            "acquisition_usd": acq / UNITS_PER_USD,
            "marginal_usd": marginal / UNITS_PER_USD,
            "total_usd": total / UNITS_PER_USD,
            "by_kind_units": by_kind,
        }
        if baseline_units is not None and baseline_units > 0:
            out["net_savings_with_acquisition"] = float(Fraction(baseline_units - total, baseline_units))
            out["net_savings_marginal"] = float(Fraction(baseline_units - marginal, baseline_units))
        return out
