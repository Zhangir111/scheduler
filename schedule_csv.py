"""Read manager-friendly CSV files into the scheduler's typed input contract."""

from __future__ import annotations

import csv
from pathlib import Path

from schedule_types import Gym, ScheduleInput


EMPLOYEE_HEADERS = (
    "employee",
    "distinguished",
    "available_slots",
    "preferred_slots",
    "preferred_gyms",
)
GYM_HEADERS = ("gym", "workers_per_slot", "open_slots")


def _read_rows(path: str | Path, required_headers: tuple[str, ...]) -> list[dict[str, str]]:
    source = Path(path)
    with source.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None:
            raise ValueError(f"{source.name} is empty; it needs a header row.")

        headers = [header.strip() for header in reader.fieldnames]
        if len(set(headers)) != len(headers):
            raise ValueError(f"{source.name} contains duplicate column names.")
        reader.fieldnames = headers

        missing = set(required_headers) - set(headers)
        if missing:
            raise ValueError(
                f"{source.name} is missing required columns: "
                f"{', '.join(sorted(missing))}."
            )

        rows = []
        for line_number, row in enumerate(reader, start=2):
            if None in row:
                raise ValueError(
                    f"{source.name}, row {line_number}: too many values for its columns."
                )
            cleaned = {
                key: (value or "").strip()
                for key, value in row.items()
                if key is not None
            }
            if any(cleaned.values()):
                rows.append(cleaned)
        return rows


def _split_list(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(";") if item.strip())


def _parse_boolean(value: str, *, filename: str, row_number: int) -> bool:
    normalized = value.strip().lower()
    if normalized in ("true", "yes", "1"):
        return True
    if normalized in ("false", "no", "0", ""):
        return False
    raise ValueError(
        f"{filename}, row {row_number}: distinguished must be true or false."
    )


def load_schedule_csv(
    employee_csv: str | Path,
    gym_csv: str | Path,
    *,
    max_hours: int = 20,
    use_fairness: bool = True,
) -> ScheduleInput:
    """Load employee and gym CSVs.

    Slot lists are semicolon-separated. Availability is hard; preferred slot
    and gym lists are optional, ordered most preferred first.
    """
    employee_path = Path(employee_csv)
    gym_path = Path(gym_csv)
    employee_rows = _read_rows(employee_path, EMPLOYEE_HEADERS)
    gym_rows = _read_rows(gym_path, GYM_HEADERS)
    if not employee_rows:
        raise ValueError(f"{employee_path.name} has no employee rows.")
    if not gym_rows:
        raise ValueError(f"{gym_path.name} has no gym rows.")

    employees: list[str] = []
    availability: dict[str, tuple[str, ...]] = {}
    distinguished: list[str] = []
    time_preferences: dict[str, tuple[str, ...]] = {}
    gym_preferences: dict[str, tuple[str, ...]] = {}
    ordered_slots: dict[str, None] = {}

    for row_number, row in enumerate(employee_rows, start=2):
        employee = row["employee"]
        if not employee:
            raise ValueError(f"{employee_path.name}, row {row_number}: employee is required.")
        if employee in availability:
            raise ValueError(
                f"{employee_path.name}, row {row_number}: duplicate employee {employee!r}."
            )

        available_slots = _split_list(row["available_slots"])
        preferred_slots = _split_list(row["preferred_slots"])
        employees.append(employee)
        availability[employee] = available_slots
        if _parse_boolean(
            row["distinguished"], filename=employee_path.name, row_number=row_number
        ):
            distinguished.append(employee)
        if preferred_slots:
            time_preferences[employee] = preferred_slots
        if row["preferred_gyms"]:
            gym_preferences[employee] = _split_list(row["preferred_gyms"])

        for slot in (*available_slots, *preferred_slots):
            ordered_slots.setdefault(slot, None)

    gyms: list[Gym] = []
    gym_names: set[str] = set()
    for row_number, row in enumerate(gym_rows, start=2):
        name = row["gym"]
        if not name:
            raise ValueError(f"{gym_path.name}, row {row_number}: gym is required.")
        if name in gym_names:
            raise ValueError(
                f"{gym_path.name}, row {row_number}: duplicate gym {name!r}."
            )
        try:
            workers_per_slot = int(row["workers_per_slot"])
        except ValueError as exc:
            raise ValueError(
                f"{gym_path.name}, row {row_number}: workers_per_slot must be an integer."
            ) from exc
        open_slots = _split_list(row["open_slots"])
        gyms.append(Gym(name, open_slots, workers_per_slot))
        gym_names.add(name)
        for slot in open_slots:
            ordered_slots.setdefault(slot, None)

    return ScheduleInput(
        employees=tuple(employees),
        gyms=tuple(gyms),
        slots=tuple(ordered_slots),
        availability=availability,
        max_hours=max_hours,
        use_fairness=use_fairness,
        distinguished_employees=tuple(distinguished),
        time_preferences=time_preferences,
        gym_preferences=gym_preferences,
    )


def create_csv_templates(directory: str | Path) -> tuple[Path, Path]:
    """Create example employee and gym CSVs without overwriting existing files."""
    destination = Path(directory)
    destination.mkdir(parents=True, exist_ok=True)
    employee_path = destination / "employees.csv"
    gym_path = destination / "gyms.csv"
    existing = [path.name for path in (employee_path, gym_path) if path.exists()]
    if existing:
        raise FileExistsError(
            "Template files already exist and were not changed: "
            + ", ".join(existing)
        )

    with employee_path.open("x", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(EMPLOYEE_HEADERS)
        writer.writerow(
            ("Worker 1", "false", "Mon-7;Mon-8;Tue-7", "Mon-7;Mon-8", "Main")
        )
        writer.writerow(("Worker 2", "false", "Mon-7;Mon-8;Tue-7", "", ""))

    with gym_path.open("x", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(GYM_HEADERS)
        writer.writerow(("Main", 2, "Mon-7;Mon-8;Tue-7"))

    return employee_path, gym_path
