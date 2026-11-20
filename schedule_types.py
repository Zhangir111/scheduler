"""Typed, solver-independent input and output contract for shift scheduling.

These dataclasses let data-ingestion and presentation layers exchange schedule
data without depending on CP-SAT or any particular file format.
"""

from __future__ import annotations

from collections.abc import Collection, Hashable, Mapping, Sequence
from dataclasses import dataclass, field


@dataclass(frozen=True)
class SolverOptions:
    """Optional CP-SAT settings."""

    max_time_in_seconds: float | None = None
    random_seed: int | None = None
    num_search_workers: int | None = None


@dataclass(frozen=True)
class Gym:
    """A gym's operating slots and required staffing per open slot."""

    name: str
    open_slots: Collection[Hashable]
    workers_per_slot: int


@dataclass(frozen=True)
class ScheduleInput:
    """Input data for one schedule.

    Availability is a hard constraint. Time and gym rankings are soft and list
    the most preferred option first; omitted options are less preferred.
    Distinguished employees' preference tiers are optimized before others'.
    """

    employees: Sequence[str]
    gyms: Sequence[Gym]
    slots: Sequence[Hashable]
    availability: Mapping[str, Collection[Hashable]]
    max_hours: int = 20
    use_fairness: bool = True
    distinguished_employees: Collection[str] = ()
    time_preferences: Mapping[str, Sequence[Hashable]] = field(default_factory=dict)
    gym_preferences: Mapping[str, Sequence[str]] = field(default_factory=dict)
    solver_options: SolverOptions = field(default_factory=SolverOptions)


@dataclass(frozen=True)
class Assignment:
    employee: str
    gym: str
    slot: Hashable


@dataclass(frozen=True)
class CoverageGap:
    gym: str
    slot: Hashable
    unfilled_workers: int


@dataclass(frozen=True)
class ScheduleResult:
    """Schedule and solver diagnostics.

    With multiple preference tiers, objective_value is the value of the last
    tier optimized, not a combined score for all tiers. Coverage gaps report
    unfilled positions; exact_status records the strict attempt on fallback.
    """

    status: str
    assignments: tuple[Assignment, ...]
    hours_by_employee: Mapping[str, int]
    required_slots: int
    objective_value: float | None
    wall_time_seconds: float
    coverage_gaps: tuple[CoverageGap, ...] = ()
    exact_status: str | None = None

    @property
    def coverage_complete(self) -> bool:
        return self.status in ("OPTIMAL", "FEASIBLE") and not self.coverage_gaps

    @property
    def coverage_ratio(self) -> float:
        if self.required_slots == 0:
            return 1.0 if self.coverage_complete else 0.0
        return len(self.assignments) / self.required_slots
