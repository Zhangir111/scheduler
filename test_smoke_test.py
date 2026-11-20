"""Run with: python3 smoke_test.py [--output-dir DIRECTORY]."""

import argparse
from collections import Counter
from dataclasses import replace
from pathlib import Path

from schedule_output import (
    export_schedule_csv,
    export_schedule_json,
    export_schedule_xlsx,
    format_schedule_report,
)
from schedule_types import Gym, ScheduleInput, ScheduleResult, SolverOptions
from shift_scheduler import solve_schedule


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the gym scheduling smoke test.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="also export the demonstrated schedule as CSV, JSON, and Excel into this directory",
    )
    return parser.parse_args()


def verify_hard_constraints(data: ScheduleInput, result: ScheduleResult) -> None:
    assert result.status in ("OPTIMAL", "FEASIBLE")

    by_gym_slot = Counter(
        (assignment.gym, assignment.slot) for assignment in result.assignments
    )
    gaps_by_gym_slot = {
        (gap.gym, gap.slot): gap.unfilled_workers for gap in result.coverage_gaps
    }
    for gym in data.gyms:
        for slot in data.slots:
            expected = gym.workers_per_slot if slot in gym.open_slots else 0
            assert (
                by_gym_slot[gym.name, slot]
                + gaps_by_gym_slot.get((gym.name, slot), 0)
                == expected
            )

    by_employee_slot = Counter(
        (assignment.employee, assignment.slot)
        for assignment in result.assignments
    )
    assert all(count <= 1 for count in by_employee_slot.values())

    for assignment in result.assignments:
        assert assignment.slot in data.availability[assignment.employee]

    assert all(
        hours <= data.max_hours for hours in result.hours_by_employee.values()
    )
    assert sum(gaps_by_gym_slot.values()) + len(result.assignments) == (
        result.required_slots
    )
    assert result.coverage_complete == (not result.coverage_gaps)


def main() -> None:
    args = parse_args()
    fair_data = ScheduleInput(
        employees=("A", "B"),
        gyms=(
            Gym(
                name="North",
                open_slots=("Mon-7", "Mon-8", "Mon-9", "Mon-10"),
                workers_per_slot=1,
            ),
        ),
        slots=("Mon-7", "Mon-8", "Mon-9", "Mon-10"),
        availability={
            "A": ("Mon-7", "Mon-8", "Mon-9", "Mon-10"),
            "B": ("Mon-7", "Mon-8"),
        },
        max_hours=4,
        use_fairness=True,
        solver_options=SolverOptions(random_seed=7, num_search_workers=1),
    )
    unweighted_data = replace(fair_data, use_fairness=False)

    fair_result = solve_schedule(fair_data)
    unweighted_result = solve_schedule(unweighted_data)
    verify_hard_constraints(fair_data, fair_result)
    verify_hard_constraints(unweighted_data, unweighted_result)

    assert fair_result.status == "OPTIMAL"
    assert fair_result.hours_by_employee == {"A": 3, "B": 1}
    assert unweighted_result.objective_value is None

    unavailable_data = ScheduleInput(
        employees=("A",),
        gyms=(Gym("North", ("Mon-7",), 1),),
        slots=("Mon-7",),
        availability={"A": ()},
    )
    unavailable_result = solve_schedule(unavailable_data, fallback_to_partial=False)
    assert unavailable_result.status == "INFEASIBLE"
    assert unavailable_result.assignments == ()

    insufficient_data = ScheduleInput(
        employees=("A",),
        gyms=(Gym("North", ("Mon-7", "Mon-8"), 1),),
        slots=("Mon-7", "Mon-8"),
        availability={"A": ("Mon-7",)},
    )
    insufficient_result = solve_schedule(insufficient_data, fallback_to_partial=False)
    assert insufficient_result.status == "INFEASIBLE"

    empty_data = ScheduleInput(
        employees=("A",),
        gyms=(Gym("North", (), 1),),
        slots=(),
        availability={"A": ()},
    )
    empty_result = solve_schedule(empty_data)
    assert empty_result.status == "OPTIMAL"
    assert empty_result.required_slots == 0

    different_gyms_data = ScheduleInput(
        employees=("A", "B", "C"),
        gyms=(
            Gym("Main", ("Mon-7", "Mon-8", "Mon-9", "Mon-10"), 2),
            Gym("Secondary", ("Mon-7", "Mon-8"), 1),
        ),
        slots=("Mon-7", "Mon-8", "Mon-9", "Mon-10"),
        availability={
            "A": ("Mon-7", "Mon-8", "Mon-9", "Mon-10"),
            "B": ("Mon-7", "Mon-8", "Mon-9", "Mon-10"),
            "C": ("Mon-7", "Mon-8"),
        },
        max_hours=4,
    )
    different_gyms_result = solve_schedule(different_gyms_data)
    verify_hard_constraints(different_gyms_data, different_gyms_result)
    assert different_gyms_result.required_slots == 10
    assert not any(
        assignment.gym == "Secondary" and assignment.slot in ("Mon-9", "Mon-10")
        for assignment in different_gyms_result.assignments
    )

    preference_data = ScheduleInput(
        employees=("A", "B", "C"),
        gyms=(
            Gym("G1", ("s1", "s2"), 1),
            Gym("G2", ("s1",), 1),
        ),
        slots=("s1", "s2"),
        availability={
            "A": ("s1", "s2"),
            "B": ("s1", "s2"),
            "C": ("s1",),
        },
        max_hours=2,
        gym_preferences={"A": ("G1",), "B": ("G2",), "C": ("G2",)},
        solver_options=SolverOptions(random_seed=7, num_search_workers=1),
    )
    preference_result = solve_schedule(preference_data)
    verify_hard_constraints(preference_data, preference_result)
    assert preference_result.hours_by_employee == {"A": 2, "B": 1, "C": 0}

    fairness_only_data = replace(preference_data, gym_preferences={})
    fairness_only_result = solve_schedule(fairness_only_data)
    verify_hard_constraints(fairness_only_data, fairness_only_result)
    assert fairness_only_result.hours_by_employee == {"A": 1, "B": 1, "C": 1}

    priority_slots = ("t1", "t2")
    distinguished_time_data = ScheduleInput(
        employees=("distinguished", "regular"),
        gyms=(Gym("Main", priority_slots, 1),),
        slots=priority_slots,
        availability={
            "distinguished": priority_slots,
            "regular": priority_slots,
        },
        distinguished_employees=("distinguished",),
        time_preferences={
            "distinguished": ("t1",),
            "regular": ("t1",),
        },
        solver_options=SolverOptions(random_seed=7, num_search_workers=1),
    )
    distinguished_time_result = solve_schedule(distinguished_time_data)
    verify_hard_constraints(distinguished_time_data, distinguished_time_result)
    assert any(
        assignment.employee == "distinguished" and assignment.slot == "t1"
        for assignment in distinguished_time_result.assignments
    )
    assert any(
        assignment.employee == "regular" and assignment.slot == "t2"
        for assignment in distinguished_time_result.assignments
    )

    distinguished_gym_data = ScheduleInput(
        employees=("distinguished", "regular"),
        gyms=(Gym("Preferred", ("t1",), 1), Gym("Other", ("t1",), 1)),
        slots=("t1",),
        availability={"distinguished": ("t1",), "regular": ("t1",)},
        distinguished_employees=("distinguished",),
        gym_preferences={
            "distinguished": ("Preferred",),
            "regular": ("Preferred",),
        },
        solver_options=SolverOptions(random_seed=7, num_search_workers=1),
    )
    distinguished_gym_result = solve_schedule(distinguished_gym_data)
    verify_hard_constraints(distinguished_gym_data, distinguished_gym_result)
    assert any(
        assignment.employee == "distinguished" and assignment.gym == "Preferred"
        for assignment in distinguished_gym_result.assignments
    )
    assert any(
        assignment.employee == "regular" and assignment.gym == "Other"
        for assignment in distinguished_gym_result.assignments
    )

    partial_data = ScheduleInput(
        employees=("A",),
        gyms=(Gym("Main", ("t1",), 1), Gym("Secondary", ("t1",), 1)),
        slots=("t1",),
        availability={"A": ("t1",)},
        max_hours=1,
        gym_preferences={"A": ("Main",)},
    )
    strict_partial_attempt = solve_schedule(partial_data, fallback_to_partial=False)
    assert strict_partial_attempt.status == "INFEASIBLE"
    assert strict_partial_attempt.assignments == ()

    partial_result = solve_schedule(partial_data, fallback_to_partial=True)
    verify_hard_constraints(partial_data, partial_result)
    assert partial_result.status == "OPTIMAL"
    assert partial_result.exact_status == "INFEASIBLE"
    assert partial_result.coverage_ratio == 0.5
    assert not partial_result.coverage_complete
    assert partial_result.coverage_gaps[0].gym == "Secondary"
    assert partial_result.coverage_gaps[0].unfilled_workers == 1
    assert partial_result.objective_value == 0.0

    complete_fallback_attempt = solve_schedule(fair_data, fallback_to_partial=True)
    assert complete_fallback_attempt.exact_status is None
    assert complete_fallback_attempt.coverage_complete
    assert complete_fallback_attempt.coverage_ratio == 1.0

    print("Fairness enabled:  ", dict(fair_result.hours_by_employee))
    print("Fairness disabled: ", dict(unweighted_result.hours_by_employee))
    print("Both schedules satisfy coverage, availability, single-location, and cap.")
    print("The non-fair solve has no balancing objective; its allocation is not guaranteed.")
    print("Zero and insufficient availability are correctly INFEASIBLE.")
    print("Gym ranking takes priority over fairness when selecting a valid schedule.")
    print("Distinguished workers' time and gym preferences are prioritized.")
    print("Infeasible exact coverage falls back to a partial schedule with explicit gaps.")
    print()
    print(format_schedule_report(fair_result, fair_data))
    if args.output_dir is not None:
        csv_paths = export_schedule_csv(fair_result, args.output_dir)
        json_path = export_schedule_json(fair_result, args.output_dir)
        xlsx_path = export_schedule_xlsx(fair_result, args.output_dir, fair_data)
        print()
        print(f"CSV output: {', '.join(str(path) for path in csv_paths)}")
        print(f"JSON output: {json_path}")
        print(f"Excel output: {xlsx_path}")


if __name__ == "__main__":
    main()
