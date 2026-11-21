"""Console and file output for weekly gym schedules."""

from __future__ import annotations

import csv
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.worksheet.worksheet import Worksheet

from schedule_types import ScheduleInput, ScheduleResult

_WEEKDAY_ORDER = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tues": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}
_WEEKDAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
_WEEKDAY_PATTERN = re.compile(
    r"\b(" + "|".join(sorted(_WEEKDAY_ORDER, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
_TIME_PATTERN = re.compile(
    r"(?<!\d)(\d{1,2})(?::\d{2})?\s*([ap](?:m)?)?(?!\w)",
    re.IGNORECASE,
)


def _slot_sort_key(slot: object) -> tuple[int, tuple[tuple[int, int | str], ...]]:
    """Build a sortable key that orders recognized weekdays and numeric parts."""
    label = str(slot).casefold()
    weekday = next(
        (order for name, order in _WEEKDAY_ORDER.items() if label.startswith(name)),
        7,
    )
    parts = tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in re.findall(r"\d+|\D+", label)
    )
    return weekday, parts



def _ordered_slots(slots: set[object], data: ScheduleInput | None) -> list[object]:
    """Order slots by input sequence when available, otherwise by their labels."""
    if data is not None:
        order = {slot: index for index, slot in enumerate(data.slots)}
        return sorted(
            slots,
            key=lambda slot: (
                0 if slot in order else 1,
                order.get(slot, 0),
                _slot_sort_key(slot),
            ),
        )
    return sorted(slots, key=_slot_sort_key)


def _display_slot(slot: object) -> str:
    """Convert a slot value to the text used in reports and exports."""
    return str(slot)


def _json_value(value: object) -> Any:
    """Convert common non-JSON slot values into JSON-compatible values."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    return str(value)


def _parse_weekday(value: object) -> int | None:
    """Return a weekday index for a full/abbreviated name or 0-based integer."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if 0 <= value < len(_WEEKDAY_NAMES) else None
    return _WEEKDAY_ORDER.get(str(value).strip().casefold())


def _parse_hour(value: object) -> int | None:
    """Return a 0-23 hour for numeric, 24-hour, or AM/PM values."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value if 0 <= value < 24 else None

    match = _TIME_PATTERN.fullmatch(str(value).strip())
    if match is None:
        return None

    hour = int(match.group(1))
    suffix = (match.group(2) or "").casefold().rstrip("m")
    if suffix:
        if not 1 <= hour <= 12:
            return None
        if suffix == "a":
            return 0 if hour == 12 else hour
        return 12 if hour == 12 else hour + 12
    return hour if 0 <= hour < 24 else None


def _parse_slot_coordinates(slot: object) -> tuple[int, int] | None:
    """Parse a slot into ``(weekday_index, hour)`` when its format is recognized.

    Supports tuples such as ``("Tuesday", 9)`` and strings containing a
    weekday and time, such as ``"Mon-9"`` or ``"Monday 16:00"``.
    """
    if isinstance(slot, tuple) and len(slot) >= 2:
        day = _parse_weekday(slot[0])
        hour = _parse_hour(slot[1])
    else:
        label = str(slot)
        day_match = _WEEKDAY_PATTERN.search(label)
        time_match = _TIME_PATTERN.search(label)
        if day_match is None or time_match is None:
            return None
        day = _parse_weekday(day_match.group(1))
        hour = _parse_hour(time_match.group(0))

    if day is None or hour is None:
        return None
    return day, hour


def _hour_label(hour: int) -> str:
    """Format a 0-23 hour as a compact spreadsheet heading, such as ``4p``."""
    suffix = "a" if hour < 12 else "p"
    display_hour = hour % 12 or 12
    return f"{display_hour}{suffix}"


def format_schedule_report(
    result: ScheduleResult, data: ScheduleInput | None = None
) -> str:
    """Format solver diagnostics, coverage, assignments, and workload as text.

    Args:
        result: Solver output to summarize.
        data: Optional original input for employee ordering, availability, and
            weekly hour-cap details.

    Returns:
        A multiline console-ready report.
    """
    required = result.required_slots
    if required:
        coverage_percent = len(result.assignments) / required * 100
    else:
        coverage_percent = (
            100.0
            if result.status in ("OPTIMAL", "FEASIBLE") and not result.coverage_gaps
            else 0.0
        )

    stages_optimal = getattr(result, "all_stages_optimal", None)
    optimality_confirmed = (
        result.status == "OPTIMAL" if stages_optimal is None else stages_optimal
    )
    lines = [
        "GYM SHIFT SCHEDULE",
        "=" * 72,
        f"Solver status: {result.status}",
        f"Optimality confirmed: {'Yes' if optimality_confirmed else 'No'}",
        (
            f"Filled shifts: {len(result.assignments)} / {required} "
            f"({coverage_percent:.1f}%)"
        ),
        f"Solve time: {result.wall_time_seconds:.3f} seconds",
    ]
    if result.exact_status is not None:
        lines.append(f"Exact-coverage attempt: {result.exact_status}")

    if not result.assignments:
        if required == 0 and result.status in ("OPTIMAL", "FEASIBLE"):
            lines.extend(["", "No shifts were required; the empty schedule is valid."])
        elif result.status in ("INFEASIBLE", "UNKNOWN"):
            lines.extend(
                [
                    "",
                    f"No valid schedule could be generated (solver status: {result.status}).",
                ]
            )
        else:
            lines.extend(
                ["", f"No workers were assigned to the {required} required shifts."]
            )

    if result.coverage_gaps:
        lines.extend(["", "COVERAGE GAPS"])
        for gap in sorted(
            result.coverage_gaps,
            key=lambda item: (item.gym, _slot_sort_key(item.slot)),
        ):
            lines.append(
                f"  ALERT: {gap.gym} | {_display_slot(gap.slot)} - "
                f"{gap.unfilled_workers} worker(s) still needed"
            )

    if result.assignments:
        by_gym: dict[str, dict[object, list[str]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for assignment in result.assignments:
            by_gym[assignment.gym][assignment.slot].append(assignment.employee)

        gym_names = (
            [gym.name for gym in data.gyms if gym.name in by_gym]
            if data is not None
            else []
        )
        gym_names.extend(sorted(set(by_gym) - set(gym_names)))
        lines.extend(["", "MASTER SCHEDULE BY GYM"])
        for gym_name in gym_names:
            lines.append(f"  {gym_name}")
            for slot in _ordered_slots(set(by_gym[gym_name]), data):
                employees = ", ".join(sorted(by_gym[gym_name][slot]))
                lines.append(f"    {_display_slot(slot)}: {employees}")

    by_employee: dict[str, list[tuple[str, object]]] = defaultdict(list)
    for assignment in result.assignments:
        by_employee[assignment.employee].append((assignment.gym, assignment.slot))

    employee_names = set(result.hours_by_employee) | set(by_employee)
    if data is not None:
        employee_names.update(data.employees)
        ordered_employees = [
            employee for employee in data.employees if employee in employee_names
        ]
        ordered_employees.extend(sorted(employee_names - set(ordered_employees)))
    else:
        ordered_employees = sorted(employee_names)

    lines.extend(["", "INDIVIDUAL EMPLOYEE SCHEDULES"])
    for employee in ordered_employees:
        hours = result.hours_by_employee.get(employee, 0)
        lines.append(f"  {employee} - {hours} hour(s)")
        employee_shifts = by_employee.get(employee, [])
        if employee_shifts:
            ordered_employee_slots = _ordered_slots(
                {slot for _, slot in employee_shifts}, data
            )
            slot_order = {
                slot: index for index, slot in enumerate(ordered_employee_slots)
            }
            for gym, slot in sorted(
                employee_shifts, key=lambda shift: (slot_order[shift[1]], shift[0])
            ):
                lines.append(f"    {_display_slot(slot)} at {gym}")
        else:
            lines.append("    No shifts assigned")

    hours_by_employee = dict(result.hours_by_employee)
    if data is not None:
        for employee in data.employees:
            hours_by_employee.setdefault(employee, 0)
    lines.extend(["", "WORKLOAD & FAIRNESS"])
    lines.append("  Employee | Scheduled | Weekly max | Available")
    for employee, hours in sorted(
        hours_by_employee.items(), key=lambda item: (-item[1], item[0])
    ):
        max_hours = f"{data.max_hours} h" if data is not None else "-"
        available_hours = (
            f"{len(data.availability.get(employee, ()))} h" if data is not None else "-"
        )
        lines.append(f"  {employee} | {hours} h | {max_hours} | {available_hours}")

    return "\n".join(lines)


def export_schedule_csv(
    result: ScheduleResult, output_dir: str | Path
) -> tuple[Path, ...]:
    """Write assignment CSV and an optional CSV describing coverage gaps.

    Creates ``output_dir`` if needed. The returned paths include
    ``schedule.csv`` and include ``coverage_gaps.csv`` only when gaps exist.
    """
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)

    schedule_path = destination / "schedule.csv"
    with schedule_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(("Gym", "Day/Time Slot", "Employee"))
        for assignment in sorted(
            result.assignments,
            key=lambda item: (
                item.gym,
                _slot_sort_key(item.slot),
                item.employee,
            ),
        ):
            writer.writerow(
                (assignment.gym, _display_slot(assignment.slot), assignment.employee)
            )

    paths = [schedule_path]
    if result.coverage_gaps:
        gaps_path = destination / "coverage_gaps.csv"
        with gaps_path.open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(("Gym", "Day/Time Slot", "Unfilled Workers"))
            for gap in sorted(
                result.coverage_gaps,
                key=lambda item: (item.gym, _slot_sort_key(item.slot)),
            ):
                writer.writerow(
                    (gap.gym, _display_slot(gap.slot), gap.unfilled_workers)
                )
        paths.append(gaps_path)
    else:
        (destination / "coverage_gaps.csv").unlink(missing_ok=True)
    return tuple(paths)


def export_schedule_json(result: ScheduleResult, output_dir: str | Path) -> Path:
    """Serialize schedule metadata, assignments, hours, and gaps to JSON.

    Creates ``output_dir`` if needed and returns the path to ``schedule.json``.
    """
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "status": result.status,
        "assignments": [
            {
                "employee": assignment.employee,
                "gym": assignment.gym,
                "slot": _json_value(assignment.slot),
            }
            for assignment in result.assignments
        ],
        "hours_by_employee": dict(result.hours_by_employee),
        "required_slots": result.required_slots,
        "objective_value": result.objective_value,
        "wall_time_seconds": result.wall_time_seconds,
        "coverage_gaps": [
            {
                "gym": gap.gym,
                "slot": _json_value(gap.slot),
                "unfilled_workers": gap.unfilled_workers,
            }
            for gap in result.coverage_gaps
        ],
        "exact_status": result.exact_status,
        "coverage_complete": result.coverage_complete,
        "coverage_ratio": result.coverage_ratio,
    }
    stages_optimal = getattr(result, "all_stages_optimal", None)
    if stages_optimal is not None:
        payload["all_stages_optimal"] = stages_optimal

    json_path = destination / "schedule.json"
    with json_path.open("w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2, ensure_ascii=False)
        file.write("\n")
    return json_path


def _style_excel_sheet(
    sheet: Worksheet, widths: tuple[int, ...], table_name: str
) -> None:
    """Apply common header styling, column widths, and an Excel table."""
    sheet.freeze_panes = "A2"
    for column, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width

    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.alignment = Alignment(vertical="center")

    if sheet.max_row > 1:
        table = Table(
            displayName=table_name,
            ref=f"A1:{get_column_letter(sheet.max_column)}{sheet.max_row}",
        )
        table.tableStyleInfo = TableStyleInfo(
            name="TableStyleMedium2",
            showFirstColumn=False,
            showLastColumn=False,
            showRowStripes=True,
            showColumnStripes=False,
        )
        sheet.add_table(table)


def _unique_sheet_title(base: str, existing_titles: set[str]) -> str:
    """Sanitize a worksheet title and make it unique within a workbook."""
    title = re.sub(r"[\[\]:*?/\\]", "-", base).strip("'")[:31] or "Weekly Grid"
    candidate = title
    suffix_number = 2
    while candidate.casefold() in {name.casefold() for name in existing_titles}:
        suffix = f" ({suffix_number})"
        candidate = f"{title[: 31 - len(suffix)]}{suffix}"
        suffix_number += 1
    return candidate


def _style_weekly_grid(sheet: Worksheet, hour_count: int) -> None:
    """Style a calendar grid with fixed headers and filled/gap cell tints."""
    thin_border = Border(
        left=Side(style="thin", color="D9E2F3"),
        right=Side(style="thin", color="D9E2F3"),
        top=Side(style="thin", color="D9E2F3"),
        bottom=Side(style="thin", color="D9E2F3"),
    )
    filled_shift = PatternFill("solid", fgColor="E2F0D9")
    warning_shift = PatternFill("solid", fgColor="FCE4D6")
    blank_shift = PatternFill("solid", fgColor="F7F9FC")
    header_fill = PatternFill("solid", fgColor="1F4E78")
    day_fill = PatternFill("solid", fgColor="D9EAF7")

    sheet.freeze_panes = "B2"
    sheet.column_dimensions["A"].width = 15
    for column in range(2, hour_count + 2):
        sheet.column_dimensions[get_column_letter(column)].width = 18

    for row_index in range(1, len(_WEEKDAY_NAMES) + 2):
        max_lines = 1
        for column_index in range(1, hour_count + 2):
            cell = sheet.cell(row=row_index, column=column_index)
            cell.border = thin_border
            cell.alignment = Alignment(
                horizontal="center",
                vertical="center",
                wrap_text=True,
            )
            if row_index == 1:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = header_fill
            elif column_index == 1:
                cell.font = Font(bold=True)
                cell.fill = day_fill
            elif cell.value:
                cell.fill = (
                    warning_shift if "UNFILLED" in str(cell.value) else filled_shift
                )
                text_width = 13 if column_index == 1 else 16
                wrapped_lines = sum(
                    max(1, math.ceil(len(line) / text_width))
                    for line in str(cell.value).splitlines()
                )
                max_lines = max(max_lines, wrapped_lines)
            else:
                cell.fill = blank_shift

        sheet.row_dimensions[row_index].height = (
            26 if row_index == 1 else max(28, 18 * max_lines)
        )


def _add_weekly_grid_sheet(
    workbook: Workbook,
    title: str,
    gym_name: str,
    result: ScheduleResult,
    data: ScheduleInput | None,
) -> None:
    """Add one gym's Monday-to-Sunday grid using recognized slot coordinates.

    Assignment names share a cell when they work the same hour. Unfilled
    positions are appended as ``N UNFILLED``; unrecognized slots are exported
    separately by :func:`export_schedule_xlsx`.
    """
    if data is not None:
        slots = set(data.slots)
    else:
        slots = set()
    slots.update(
        assignment.slot
        for assignment in result.assignments
        if assignment.gym == gym_name
    )
    slots.update(gap.slot for gap in result.coverage_gaps if gap.gym == gym_name)

    hours: set[int] = set()
    for slot in slots:
        coordinates = _parse_slot_coordinates(slot)
        if coordinates is not None:
            hours.add(coordinates[1])
    ordered_hours = sorted(hours)
    hour_columns = {hour: index + 2 for index, hour in enumerate(ordered_hours)}

    employees_by_cell: dict[tuple[int, int], set[str]] = defaultdict(set)
    gaps_by_cell: dict[tuple[int, int], int] = defaultdict(int)
    for assignment in result.assignments:
        if assignment.gym != gym_name:
            continue
        coordinates = _parse_slot_coordinates(assignment.slot)
        if coordinates is not None:
            employees_by_cell[coordinates].add(assignment.employee)
    for gap in result.coverage_gaps:
        if gap.gym != gym_name:
            continue
        coordinates = _parse_slot_coordinates(gap.slot)
        if coordinates is not None:
            gaps_by_cell[coordinates] += gap.unfilled_workers

    sheet = workbook.create_sheet(title)
    sheet.append(("Day", *(_hour_label(hour) for hour in ordered_hours)))
    for day_index, day_name in enumerate(_WEEKDAY_NAMES):
        row: list[str] = [day_name] + [""] * len(ordered_hours)
        for hour in ordered_hours:
            coordinates = (day_index, hour)
            employees = sorted(employees_by_cell.get(coordinates, set()))
            unfilled = gaps_by_cell.get(coordinates, 0)
            cell_lines = employees
            if unfilled:
                cell_lines = [*cell_lines, f"{unfilled} UNFILLED"]
            if cell_lines:
                row[hour_columns[hour] - 1] = "\n".join(cell_lines)
        sheet.append(row)

    _style_weekly_grid(sheet, len(ordered_hours))


def export_schedule_xlsx(
    result: ScheduleResult,
    output_dir: str | Path,
    data: ScheduleInput | None = None,
) -> Path:
    """Create a formatted workbook with summary, assignment, and calendar sheets.

    Adds a weekly grid for each gym when its slot values contain recognizable
    weekday/time data. Unrecognized assignment and gap slots are preserved on
    an ``Unmapped Slots`` sheet rather than omitted.

    Args:
        result: Solver output to export.
        output_dir: Directory in which to create ``schedule.xlsx``.
        data: Optional original input used for gym order, available slot
            columns, employee hour caps, and availability totals.

    Returns:
        The path to the saved workbook.
    """
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    summary = workbook.active
    if summary is None:
        raise RuntimeError("Workbook did not create an active worksheet")
    summary.title = "Summary"
    summary.append(("Metric", "Value"))
    stages_optimal = getattr(result, "all_stages_optimal", None)
    optimality_confirmed = (
        result.status == "OPTIMAL" if stages_optimal is None else stages_optimal
    )
    coverage_percent = (
        len(result.assignments) / result.required_slots * 100
        if result.required_slots
        else (
            100.0
            if result.status in ("OPTIMAL", "FEASIBLE") and not result.coverage_gaps
            else 0.0
        )
    )
    summary_rows: tuple[tuple[str, object], ...] = (
        ("Solver status", result.status),
        ("Optimality confirmed", "Yes" if optimality_confirmed else "No"),
        ("Filled shifts", len(result.assignments)),
        ("Required shifts", result.required_slots),
        ("Coverage (%)", coverage_percent),
        ("Solve time (seconds)", result.wall_time_seconds),
        ("Objective value", result.objective_value),
        ("Coverage gaps", len(result.coverage_gaps)),
        ("Exact-coverage attempt", result.exact_status),
    )
    for row in summary_rows:
        summary.append(row)
    _style_excel_sheet(summary, (28, 24), "ScheduleSummary")

    schedule = workbook.create_sheet("Schedule")
    schedule.append(("Gym", "Day/Time Slot", "Employee"))
    for assignment in sorted(
        result.assignments,
        key=lambda item: (
            item.gym,
            _slot_sort_key(item.slot),
            item.employee,
        ),
    ):
        schedule.append(
            (
                assignment.gym,
                _display_slot(assignment.slot),
                assignment.employee,
            )
        )
    _style_excel_sheet(schedule, (24, 24, 24), "ScheduleAssignments")

    gaps = workbook.create_sheet("Coverage Gaps")
    gaps.append(("Gym", "Day/Time Slot", "Unfilled Workers"))
    for gap in sorted(
        result.coverage_gaps,
        key=lambda item: (item.gym, _slot_sort_key(item.slot)),
    ):
        gaps.append((gap.gym, _display_slot(gap.slot), gap.unfilled_workers))
    _style_excel_sheet(gaps, (24, 24, 20), "CoverageGaps")

    workload = workbook.create_sheet("Workload")
    workload.append(("Employee", "Scheduled Hours", "Weekly Max", "Available Hours"))
    hours_by_employee = dict(result.hours_by_employee)
    if data is not None:
        for employee in data.employees:
            hours_by_employee.setdefault(employee, 0)
    for employee, hours in sorted(
        hours_by_employee.items(), key=lambda item: (-item[1], item[0])
    ):
        workload.append(
            (
                employee,
                hours,
                data.max_hours if data is not None else None,
                len(data.availability.get(employee, ())) if data is not None else None,
            )
        )
    _style_excel_sheet(workload, (24, 20, 16, 20), "EmployeeWorkload")

    gym_names = [gym.name for gym in data.gyms] if data is not None else []
    scheduled_gym_names = {assignment.gym for assignment in result.assignments}
    scheduled_gym_names.update(gap.gym for gap in result.coverage_gaps)
    gym_names.extend(sorted(scheduled_gym_names - set(gym_names)))
    existing_titles = set(workbook.sheetnames)
    multiple_gyms = len(gym_names) > 1
    for gym_name in gym_names:
        base_title = f"Grid - {gym_name}" if multiple_gyms else "Weekly Grid"
        title = _unique_sheet_title(base_title, existing_titles)
        _add_weekly_grid_sheet(workbook, title, gym_name, result, data)
        existing_titles.add(title)

    unmapped_assignments = [
        assignment
        for assignment in result.assignments
        if _parse_slot_coordinates(assignment.slot) is None
    ]
    unmapped_gaps = [
        gap for gap in result.coverage_gaps if _parse_slot_coordinates(gap.slot) is None
    ]
    if unmapped_assignments or unmapped_gaps:
        unmapped = workbook.create_sheet("Unmapped Slots")
        unmapped.append(("Gym", "Day/Time Slot", "Employee", "Unfilled Workers"))
        for assignment in sorted(
            unmapped_assignments,
            key=lambda item: (item.gym, _slot_sort_key(item.slot), item.employee),
        ):
            unmapped.append(
                (
                    assignment.gym,
                    _display_slot(assignment.slot),
                    assignment.employee,
                    None,
                )
            )
        for gap in sorted(
            unmapped_gaps,
            key=lambda item: (item.gym, _slot_sort_key(item.slot)),
        ):
            unmapped.append(
                (gap.gym, _display_slot(gap.slot), None, gap.unfilled_workers)
            )
        _style_excel_sheet(unmapped, (24, 24, 24, 20), "UnmappedSlots")

    workbook_path = destination / "schedule.xlsx"
    workbook.save(workbook_path)
    return workbook_path
