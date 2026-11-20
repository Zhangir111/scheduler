"""Build and solve weekly gym schedules with OR-Tools CP-SAT.

The solver validates the format-independent types from :mod:`schedule_types`,
enforces staffing, availability, location, and hour-cap constraints, then
optimizes preference tiers and proportional fairness in priority order.
"""

from __future__ import annotations

import math
import time
from dataclasses import replace

from ortools.sat.python import cp_model

from schedule_types import (
    Assignment,
    CoverageGap,
    Gym,
    ScheduleInput,
    ScheduleResult,
)

FAIRNESS_SCALE = 1000


def _validate_input(data: ScheduleInput) -> None:
    if not isinstance(data.max_hours, int) or data.max_hours < 0:
        raise ValueError("max_hours must be a non-negative integer")
    if not isinstance(data.use_fairness, bool):
        raise TypeError("use_fairness must be a bool")

    for label, values in (("employees", data.employees),):
        if any(not isinstance(value, str) or not value for value in values):
            raise ValueError(f"{label} must contain non-empty strings")
        if len(set(values)) != len(values):
            raise ValueError(f"{label} must not contain duplicates")

    gym_names: set[str] = set()
    slot_set = set(data.slots)
    for gym in data.gyms:
        if not isinstance(gym, Gym):
            raise TypeError("gyms must contain Gym instances")
        if not isinstance(gym.name, str) or not gym.name:
            raise ValueError("gym names must be non-empty strings")
        if gym.name in gym_names:
            raise ValueError("gym names must not contain duplicates")
        gym_names.add(gym.name)
        if not isinstance(gym.workers_per_slot, int) or gym.workers_per_slot < 0:
            raise ValueError(
                f"workers_per_slot for {gym.name!r} must be a non-negative integer"
            )
        if len(set(gym.open_slots)) != len(gym.open_slots):
            raise ValueError(f"open_slots for {gym.name!r} must not contain duplicates")
        unknown = set(gym.open_slots) - slot_set
        if unknown:
            raise ValueError(
                f"open_slots for {gym.name!r} contains unknown slots: {unknown!r}"
            )

    employee_set = set(data.employees)
    if set(data.availability) != employee_set:
        missing = employee_set - set(data.availability)
        unexpected = set(data.availability) - employee_set
        raise ValueError(
            f"availability keys must match employees "
            f"(missing={sorted(missing)!r}, unexpected={sorted(unexpected)!r})"
        )

    if len(set(data.distinguished_employees)) != len(data.distinguished_employees):
        raise ValueError("distinguished_employees must not contain duplicates")
    unknown_distinguished = set(data.distinguished_employees) - employee_set
    if unknown_distinguished:
        raise ValueError(
            "distinguished_employees must contain employee IDs only; "
            f"unexpected IDs: {sorted(unknown_distinguished)!r}"
        )

    for employee, ranking in data.time_preferences.items():
        if employee not in employee_set:
            raise ValueError(
                f"time preference key {employee!r} is not a known employee"
            )
        if len(set(ranking)) != len(ranking):
            raise ValueError(
                f"time preference ranking for {employee!r} must not contain duplicates"
            )
        unknown_slots = set(ranking) - slot_set
        if unknown_slots:
            raise ValueError(
                f"time preference ranking for {employee!r} contains unknown slots: "
                f"{unknown_slots!r}"
            )
        unavailable_slots = set(ranking) - set(data.availability[employee])
        if unavailable_slots:
            raise ValueError(
                f"time preference ranking for {employee!r} includes unavailable slots: "
                f"{unavailable_slots!r}"
            )

    for employee, ranking in data.gym_preferences.items():
        if employee not in employee_set:
            raise ValueError(
                f"gym preference key {employee!r} is not a known employee"
            )
        if any(not isinstance(name, str) or not name for name in ranking):
            raise ValueError(
                f"gym preference ranking for {employee!r} must contain "
                "non-empty gym names"
            )
        if len(set(ranking)) != len(ranking):
            raise ValueError(
                f"gym preference ranking for {employee!r} must not contain duplicates"
            )
        unknown_gyms = set(ranking) - gym_names
        if unknown_gyms:
            raise ValueError(
                f"gym preference ranking for {employee!r} contains unknown gyms: "
                f"{unknown_gyms!r}"
            )

    if len(set(data.slots)) != len(data.slots):
        raise ValueError("slots must not contain duplicates")

    for employee, available_slots in data.availability.items():
        unknown = set(available_slots) - slot_set
        if unknown:
            raise ValueError(
                f"availability for {employee!r} contains unknown slots: {unknown!r}"
            )

    options = data.solver_options
    if options.max_time_in_seconds is not None and (
        not math.isfinite(options.max_time_in_seconds)
        or options.max_time_in_seconds <= 0
    ):
        raise ValueError("max_time_in_seconds must be finite and positive")
    if options.random_seed is not None and not isinstance(options.random_seed, int):
        raise ValueError("random_seed must be an integer or None")
    if options.num_search_workers is not None and (
        not isinstance(options.num_search_workers, int)
        or options.num_search_workers <= 0
    ):
        raise ValueError("num_search_workers must be a positive integer or None")


def solve_schedule(
    data: ScheduleInput, *, fallback_to_partial: bool = False
) -> ScheduleResult:
    """Try exact coverage, optionally falling back to the best partial schedule.

    The fallback is attempted when the exact model is infeasible or cannot
    produce a solution within its time limit.
    ``max_time_in_seconds`` applies to each attempt, so a fallback call may use
    up to twice that time.
    """
    if not isinstance(fallback_to_partial, bool):
        raise TypeError("fallback_to_partial must be a bool")

    exact_result = _solve_schedule_model(data, partial_coverage=False)
    if not fallback_to_partial or exact_result.status not in ("INFEASIBLE", "UNKNOWN"):
        return exact_result

    partial_result = _solve_schedule_model(data, partial_coverage=True)
    return replace(
        partial_result,
        exact_status=exact_result.status,
        wall_time_seconds=(
            exact_result.wall_time_seconds + partial_result.wall_time_seconds
        ),
    )


def _solve_schedule_model(
    data: ScheduleInput, *, partial_coverage: bool
) -> ScheduleResult:
    """Solve the staffing problem and return assignments plus basic diagnostics.

    Fairness minimizes the L1 distance from each employee's proportional share
    of required slots. Availability is counted in slot-hours, independent of
    which gym is staffed in a slot.
    """
    _validate_input(data)

    employees = tuple(data.employees)
    gyms = tuple(data.gyms)
    slots = tuple(data.slots)
    availability = {
        employee: set(data.availability[employee]) for employee in employees
    }
    open_slots_by_gym = {
        gym.name: set(gym.open_slots) for gym in gyms
    }
    active_gym_slots = tuple(
        (gym, slot)
        for gym in gyms
        for slot in slots
        if slot in open_slots_by_gym[gym.name]
    )
    required_slots = sum(
        len(open_slots_by_gym[gym.name]) * gym.workers_per_slot for gym in gyms
    )

    # TODO: Support arbitrary interval lengths, such as 9:00-9:20 or 9:00-9:25.
    # Represent durations in integer minutes and use duration-weighted values
    # for employee caps, fairness targets, and reported hours.
    model = cp_model.CpModel()
    assigned = {
        (employee, gym.name, slot): model.new_bool_var(
            f"assign_{employee_index}_{gym_index}_{slot_index}"
        )
        for employee_index, employee in enumerate(employees)
        for gym_index, gym in enumerate(gyms)
        for slot_index, slot in enumerate(slots)
        if slot in open_slots_by_gym[gym.name]
    }
    unfilled_by_gym_slot = {}

    for gym in gyms:
        for slot in slots:
            if slot not in open_slots_by_gym[gym.name]:
                continue
            staffed = sum(
                assigned[employee, gym.name, slot] for employee in employees
            )
            if partial_coverage and gym.workers_per_slot:
                unfilled = model.new_int_var(
                    0,
                    gym.workers_per_slot,
                    f"unfilled_{len(unfilled_by_gym_slot)}",
                )
                unfilled_by_gym_slot[gym.name, slot] = unfilled
                model.add(staffed + unfilled == gym.workers_per_slot)
            else:
                model.add(staffed == gym.workers_per_slot)

    for employee in employees:
        for slot in slots:
            model.add(
                sum(
                    assigned[employee, gym.name, slot]
                    for gym in gyms
                    if slot in open_slots_by_gym[gym.name]
                )
                <= 1
            )
            for gym in gyms:
                if (
                    slot in open_slots_by_gym[gym.name]
                    and slot not in availability[employee]
                ):
                    model.add(assigned[employee, gym.name, slot] == 0)

        model.add(
            sum(
                assigned[employee, gym.name, slot]
                for gym, slot in active_gym_slots
            )
            <= data.max_hours
        )

    distinguished_employees = set(data.distinguished_employees)
    preference_terms = {
        "distinguished_time": [],
        "distinguished_gym": [],
        "other_time": [],
        "other_gym": [],
    }

    for employee in employees:
        priority = (
            "distinguished"
            if employee in distinguished_employees
            else "other"
        )

        time_ranking = tuple(data.time_preferences.get(employee, ()))
        if time_ranking:
            time_ranks = {slot: rank for rank, slot in enumerate(time_ranking)}
            unranked_penalty = len(time_ranking)
            for slot in slots:
                if (
                    slot not in availability[employee]
                    or not any(
                        gym.workers_per_slot > 0
                        and slot in open_slots_by_gym[gym.name]
                        for gym in gyms
                    )
                ):
                    continue
                rank = time_ranks.get(slot, unranked_penalty)
                if rank:
                    work_at_slot = sum(
                        assigned[employee, gym.name, slot]
                        for gym in gyms
                        if slot in open_slots_by_gym[gym.name]
                    )
                    preference_terms[f"{priority}_time"].append(
                        rank * work_at_slot
                    )

        gym_ranking = tuple(data.gym_preferences.get(employee, ()))
        if gym_ranking:
            gym_ranks = {
                gym_name: rank for rank, gym_name in enumerate(gym_ranking)
            }
            unranked_penalty = len(gym_ranking)
            for gym, slot in active_gym_slots:
                rank = gym_ranks.get(gym.name, unranked_penalty)
                if rank:
                    preference_terms[f"{priority}_gym"].append(
                        rank * assigned[employee, gym.name, slot]
                    )

    fairness_deviations = []
    if data.use_fairness:
        open_slots = {
            slot
            for gym in gyms
            if gym.workers_per_slot > 0
            for slot in open_slots_by_gym[gym.name]
        }
        available_hours = {
            employee: len(availability[employee] & open_slots)
            for employee in employees
        }
        total_available_hours = sum(available_hours.values())
        if total_available_hours:
            for employee_index, employee in enumerate(employees):
                target_numerator = (
                    required_slots * available_hours[employee] * FAIRNESS_SCALE
                )
                target_scaled = (
                    target_numerator + total_available_hours // 2
                ) // total_available_hours
                employee_hours = sum(
                    assigned[employee, gym.name, slot]
                    for gym, slot in active_gym_slots
                )
                max_deviation = max(
                    data.max_hours * FAIRNESS_SCALE, target_scaled
                )
                deviation = model.new_int_var(
                    0, max_deviation, f"fairness_deviation_{employee_index}"
                )
                model.add_abs_equality(
                    deviation,
                    employee_hours * FAIRNESS_SCALE - target_scaled,
                )
                fairness_deviations.append(deviation)

    options = data.solver_options
    objective_stages: list[cp_model.LinearExpr] = []
    if unfilled_by_gym_slot:
        objective_stages.append(
            cp_model.LinearExpr.sum(list(unfilled_by_gym_slot.values()))
        )

    objective_terms = (
        preference_terms["distinguished_time"],
        preference_terms["distinguished_gym"],
        preference_terms["other_time"],
        preference_terms["other_gym"],
        fairness_deviations,
    )
    objective_stages.extend(
        cp_model.LinearExpr.sum(terms) for terms in objective_terms if terms
    )

    def create_solver(time_limit: float | None) -> cp_model.CpSolver:
        solver = cp_model.CpSolver()
        if time_limit is not None:
            solver.parameters.max_time_in_seconds = time_limit
        if options.random_seed is not None:
            solver.parameters.random_seed = options.random_seed
        if options.num_search_workers is not None:
            solver.parameters.num_search_workers = options.num_search_workers
        return solver

    solve_started = time.monotonic()
    total_wall_time = 0.0
    last_assignments: tuple[Assignment, ...] | None = None
    coverage_gaps: tuple[CoverageGap, ...] = ()
    last_objective_value: float | None = None
    all_stages_optimal = True
    last_status = "UNKNOWN"

    # Include a feasibility-only solve when no soft objectives are configured.
    stages: list[cp_model.LinearExpr | None] = list(objective_stages)
    if not stages:
        stages.append(None)
    for stage_index, objective in enumerate(stages):
        remaining_time = None
        if options.max_time_in_seconds is not None:
            remaining_time = options.max_time_in_seconds - (
                time.monotonic() - solve_started
            )
            if remaining_time <= 0:
                all_stages_optimal = False
                break

        if objective is not None:
            model.minimize(objective)
        solver = create_solver(remaining_time)
        status_code = solver.solve(model)
        total_wall_time += solver.wall_time
        last_status = solver.status_name(status_code)

        if status_code not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            all_stages_optimal = False
            break

        last_assignments = tuple(
            Assignment(employee=employee, gym=gym.name, slot=slot)
            for employee in employees
            for gym, slot in active_gym_slots
            if solver.value(assigned[employee, gym.name, slot])
        )
        coverage_gaps = tuple(
            CoverageGap(gym, slot, solver.value(unfilled))
            for (gym, slot), unfilled in unfilled_by_gym_slot.items()
            if solver.value(unfilled)
        )
        last_objective_value = (
            solver.objective_value if objective is not None else None
        )

        if status_code != cp_model.OPTIMAL:
            all_stages_optimal = False

        if (
            objective is not None
            and stage_index < len(stages) - 1
        ):
            model.add(objective == solver.value(objective))

    if last_assignments is None:
        return ScheduleResult(
            status=last_status,
            assignments=(),
            hours_by_employee={employee: 0 for employee in employees},
            required_slots=required_slots,
            objective_value=None,
            wall_time_seconds=total_wall_time,
        )

    hours_by_employee = {
        employee: sum(
            1
            for assignment in last_assignments
            if assignment.employee == employee
        )
        for employee in employees
    }
    return ScheduleResult(
        status="OPTIMAL" if all_stages_optimal else "FEASIBLE",
        assignments=last_assignments,
        hours_by_employee=hours_by_employee,
        required_slots=required_slots,
        objective_value=last_objective_value,
        wall_time_seconds=total_wall_time,
        coverage_gaps=coverage_gaps,
    )
