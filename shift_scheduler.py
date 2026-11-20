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
            raise ValueError(f"gym preference key {employee!r} is not a known employee")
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
    data: ScheduleInput, *, fallback_to_partial: bool = True
) -> ScheduleResult:
    """Try exact coverage, optionally falling back to the best partial schedule.

    The fallback is attempted when the exact model is infeasible or cannot
    produce a solution within its time limit.
    ``max_time_in_seconds`` applies to each attempt, so a fallback call may use
    up to twice that time. Fairness is optimized for exact schedules only; the
    partial fallback prioritizes coverage and preferences without fairness.
    """
    if not isinstance(fallback_to_partial, bool):
        raise TypeError("fallback_to_partial must be a bool")

    #try exact coverage
    exact_result = _solve_schedule_model(data, partial_coverage=False)
    if not fallback_to_partial or exact_result.status not in ("INFEASIBLE", "UNKNOWN"):
        return exact_result

    #if can't exactly cover - try partial
    partial_result = _solve_schedule_model(data, partial_coverage=True)
    return replace( #bcs frozen, need replace
        partial_result,
        exact_status=exact_result.status, #why failed
        wall_time_seconds=( #runtime of both attempts
            exact_result.wall_time_seconds + partial_result.wall_time_seconds
        ),
    )

#the core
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
    open_slots_by_gym = {gym.name: set(gym.open_slots) for gym in gyms}
    active_gym_slots = tuple(
        (gym, slot)
        for gym in gyms
        for slot in slots
        if slot in open_slots_by_gym[gym.name]
    )
    required_slots = sum(
        len(open_slots_by_gym[gym.name]) * gym.workers_per_slot for gym in gyms
    )
    #converted the ncoming scheduleInput into a format usable by the solver (generic stuff into immutablesets, tuples, etc). It also optimizes by choosing right data structures for generic data.

    # TODO (maybe): Support arbitrary interval lengths, such as 9:00-9:20 or 9:00-9:25. Idk, i guess the smaller intervals are only for closing - so we can just assume all intervals are hour long, and in the output, extend the closing shifts by n-minutes.
    # Represent durations in integer minutes and use duration-weighted values
    # for employee caps, fairness targets, and reported hours.
    
    model = cp_model.CpModel()
    assigned = { #assignment to 0/1
        (employee, gym.name, slot): model.new_bool_var(
            f"assign_{employee_index}_{gym_index}_{slot_index}" #naming for debugging purposes
        )
        for employee_index, employee in enumerate(employees)
        for gym_index, gym in enumerate(gyms)
        for slot_index, slot in enumerate(slots)
        if slot in open_slots_by_gym[gym.name] #skips when gym is closed for that slot
    }
    unfilled_by_gym_slot = {} #slack var for partial coverage. Number of unfilled workers. (gym, slot) -> how many workers missing. Only used when partial_coverage is True.

    #add coverage constraint of rall shifts
    for gym in gyms:
        for slot in slots: #iterate every slot of every gym
            if slot not in open_slots_by_gym[gym.name]:
                continue #skip closed
            staffed = sum(assigned[employee, gym.name, slot] for employee in employees) #number of employees assigned to this shift
            if partial_coverage and gym. workers_per_slot: 
                unfilled = model.new_int_var( #CP-sat int var for # of unfilled. between 0 and gym.workers_per_slot. 
                    0,
                    gym.workers_per_slot,
                    f"unfilled_{len(unfilled_by_gym_slot)}", #name for debugging purposes
                )
                unfilled_by_gym_slot[gym.name, slot] = unfilled
                model.add(staffed + unfilled == gym.workers_per_slot) #store the constraint that the number of staffed + unfilled = required workers for this gym and slot. To be minimized later
            else: #in strict mode, add hard constraint that the number of staffed workers must equal the required number of workers for this gym and slot.
                model.add(staffed == gym.workers_per_slot) 

    #2 more hard constraints
    for employee in employees:
        for slot in slots:
            model.add(
                sum(
                    assigned[employee, gym.name, slot]
                    for gym in gyms
                    if slot in open_slots_by_gym[gym.name]
                )
                <= 1
            ) #each employee can only be assigned to at most 1 gym per slot. (hard constraint)
            for gym in gyms:
                if (
                    slot in open_slots_by_gym[gym.name]
                    and slot not in availability[employee]
                ):
                    model.add(assigned[employee, gym.name, slot] == 0)
                    #if the employee is not available for this slot, then they cannot be assigned to any gym for this slot. (hard constraint)

        model.add( #enforce max hours constraint
            sum(assigned[employee, gym.name, slot] for gym, slot in active_gym_slots)
            <= data.max_hours #20
        )

    distinguished_employees = set(data.distinguished_employees)

    #soft constraints now. 4 buckets for collecting math-penalties, in order of priority. The solver will minimize the sum of these penalties, in order of priority. The first bucket is the most important, the last bucket is the least important.
    preference_terms = {
        "distinguished_time": [],
        "distinguished_gym": [],
        "other_time": [],
        "other_gym": [],
    }

    for employee in employees:
        priority = "distinguished" if employee in distinguished_employees else "other"
        #select which bucket the penalty goes into

        time_ranking = tuple(data.time_preferences.get(employee, ())) #fetch preference if any
        if time_ranking:
            time_ranks = {slot: rank for rank, slot in enumerate(time_ranking)} #dict slot to rank, lower is preferred
            unranked_penalty = len(time_ranking) #unranked slots get the lowest priority (highest penalty - 1 more than worst)
            for slot in slots:
                if slot not in availability[employee] or not any(
                    gym.workers_per_slot > 0 and slot in open_slots_by_gym[gym.name]
                    for gym in gyms
                ):
                    continue #skip where can't work
                rank = time_ranks.get(slot, unranked_penalty) #the rank of the slot
                if rank: #skip the best slot (rank 0) since it has no penalty
                    work_at_slot = sum(
                        assigned[employee, gym.name, slot] #since we don't have a variable for whether an employee works at a slot, we need to check if they work at any gym in that slot, for which we have the vars
                        for gym in gyms
                        if (
                            gym.workers_per_slot > 0
                            and slot in open_slots_by_gym[gym.name]
                        ) #since we didn't create 'assigned' vars where the gym is closed or needs 0 workers

                    ) #sums the indicator variables across all open, staffed gymsduring that hour. Can sum to 1 or 0, since the employee can only work at one gym per slot. If they are assigned to a gym, this will be 1, otherwise 0.
                    preference_terms[f"{priority}_time"].append(rank * work_at_slot) #multiply the penalty(rank) by whether the employee actually works that hour and drops into corresponding bucket. If the employee is not assigned to any gym during that hour, this will be 0 and will not contribute to the penalty.

        #now this block mirrors but for gym preferences instead of time
        gym_ranking = tuple(data.gym_preferences.get(employee, ()))
        if gym_ranking:
            gym_ranks = {gym_name: rank for rank, gym_name in enumerate(gym_ranking)}
            unranked_penalty = len(gym_ranking)
            for gym, slot in active_gym_slots:
                rank = gym_ranks.get(gym.name, unranked_penalty)
                if rank:
                    preference_terms[f"{priority}_gym"].append(
                        rank * assigned[employee, gym.name, slot]
                    )

    #now fairness constraint
    fairness_deviations = [] #list of abs difference of each employee's target hours minus assigned hours
    if data.use_fairness and not partial_coverage: 
        open_slots = {slot for gym in gyms for slot in open_slots_by_gym[gym.name]} #union of all slots where any gym is open
        available_hours = { #dict employee to their available useful hours
            employee: len(availability[employee] & open_slots) for employee in employees  
        } #set intersection to find useful (when gyms work) hours that each employee marked as available 
        total_available_hours = sum(available_hours.values()) #sum across entire staff
        if total_available_hours:
            for employee_index, employee in enumerate(employees):
                target_numerator = (
                    required_slots * available_hours[employee] * FAIRNESS_SCALE
                ) #note: all needs be ints
                target_scaled = (
                    target_numerator + total_available_hours // 2
                ) // total_available_hours #finding each employee's fair share
                employee_hours = sum(
                    assigned[employee, gym.name, slot] for gym, slot in active_gym_slots
                ) #the assigned hours. Checks against fair hours.
                max_deviation = max(data.max_hours * FAIRNESS_SCALE, target_scaled) #upper bound on how unfair could be (eg works 0 and miss the target)
                deviation = model.new_int_var(
                    0, max_deviation, f"fairness_deviation_{employee_index}"
                ) #the magnitude of imbalance, between 0 and upper bound
                model.add_abs_equality( #empl_hours need to be scaled too, since we scaled target
                    deviation,
                    employee_hours * FAIRNESS_SCALE - target_scaled,
                ) #relation is deviation = abs val of that expression
                fairness_deviations.append(deviation) #collect each employee's deviation into the list. Then can work on minimizing

    #now we start assembling the constrains pipeline
    options = data.solver_options #grab the solver options (dataclass)
    objective_stages: list[cp_model.LinearExpr] = [] #init list of CP-SAT expressions. Minimizing items 1 by 1
    if unfilled_by_gym_slot: #check for slack vars (when partial)
        objective_stages.append( #highest priority optimization - minimize slack
            cp_model.LinearExpr.sum(list(unfilled_by_gym_slot.values()))
        )

    #the hierarchy of soft constraints to optimize
    objective_terms = (
        preference_terms["distinguished_time"],
        preference_terms["distinguished_gym"],
        preference_terms["other_time"],
        preference_terms["other_gym"],
        fairness_deviations,
    )
    objective_stages.extend( #add the constraints - convert non-empty buckets into summed cp-sat exprs
        cp_model.LinearExpr.sum(terms) for terms in objective_terms if terms
    )

    def create_solver(time_limit: float | None) -> cp_model.CpSolver:
        '''constructs fresh solver - do for each stage of multi-pass solve'''
        solver = cp_model.CpSolver()
        if time_limit is not None:
            solver.parameters.max_time_in_seconds = time_limit
        if options.random_seed is not None:
            solver.parameters.random_seed = options.random_seed
        if options.num_search_workers is not None:
            solver.parameters.num_search_workers = options.num_search_workers
        return solver

    #state vars, like clock
    solve_started = time.monotonic() 
    total_wall_time = 0.0
    last_assignments: tuple[Assignment, ...] | None = None #if too long computing - return last best assignment
    coverage_gaps: tuple[CoverageGap, ...] = () 
    last_objective_value: float | None = None
    all_stages_optimal = True #flip if any stage isn't proven optimal
    last_status = "UNKNOWN"

    # Include a feasibility-only solve when no soft objectives are configured.
    stages: list[cp_model.LinearExpr | None] = list(objective_stages) #copy objective_stages so that we don't accidentally mutate and to allow None type
    if not stages:
        stages.append(None) #so that the loop still rund once for feasibility only
    for stage_index, objective in enumerate(stages):
        remaining_time = None  #block check if we were running too long and need to return (non-optimal)
        if options.max_time_in_seconds is not None:
            remaining_time = options.max_time_in_seconds - (
                time.monotonic() - solve_started
            )
            if remaining_time <= 0:
                all_stages_optimal = False
                break 

        if objective is not None: #minimize the penalty for constraint
            model.minimize(objective)
        solver = create_solver(remaining_time) #cap solver at remaining time
        status_code = solver.solve(model)
        total_wall_time += solver.wall_time
        last_status = solver.status_name(status_code)

        if status_code not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            all_stages_optimal = False
            break #abort remaining stages and flag suboptimal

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
        last_objective_value = solver.objective_value if objective is not None else None

        if status_code != cp_model.OPTIMAL:
            all_stages_optimal = False

        if objective is not None and stage_index < len(stages) - 1:
            model.add(objective == solver.value(objective))
            #locks in the best score for this constraint as a hard constraint so that we can move on to the next constraints

    if last_assignments is None: #couldn't produce even stage 1 - return failure
        return ScheduleResult(
            status=last_status,
            assignments=(),
            hours_by_employee={employee: 0 for employee in employees},
            required_slots=required_slots,
            objective_value=None,
            wall_time_seconds=total_wall_time,
        )

    hours_by_employee = { #js tally the hours
        employee: sum(
            1 for assignment in last_assignments if assignment.employee == employee
        )
        for employee in employees
    }
    return ScheduleResult( #return answer
        status="OPTIMAL" if all_stages_optimal else "FEASIBLE",
        assignments=last_assignments,
        hours_by_employee=hours_by_employee,
        required_slots=required_slots,
        objective_value=last_objective_value,
        wall_time_seconds=total_wall_time,
        coverage_gaps=coverage_gaps,
    )
