"""Tests for console and file output of schedules."""

import csv
import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from schedule_output import (
    export_schedule_csv,
    export_schedule_json,
    export_schedule_xlsx,
    format_schedule_report,
)
from schedule_types import (
    Assignment,
    CoverageGap,
    Gym,
    ScheduleInput,
    ScheduleResult,
)


class ScheduleOutputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.data = ScheduleInput(
            employees=("A", "B"),
            gyms=(),
            slots=("Mon-9", "Mon-10"),
            availability={"A": ("Mon-9", "Mon-10"), "B": ("Mon-9",)},
            max_hours=2,
        )
        self.result = ScheduleResult(
            status="OPTIMAL",
            assignments=(
                Assignment("B", "North", "Mon-9"),
                Assignment("A", "North", "Mon-10"),
            ),
            hours_by_employee={"A": 1, "B": 1},
            required_slots=2,
            objective_value=0.0,
            wall_time_seconds=0.25,
        )

    def test_report_lists_schedule_and_workload(self) -> None:
        report = format_schedule_report(self.result, self.data)

        self.assertIn("Solver status: OPTIMAL", report)
        self.assertIn("Optimality confirmed: Yes", report)
        self.assertIn("Filled shifts: 2 / 2 (100.0%)", report)
        self.assertLess(report.index("Mon-9: B"), report.index("Mon-10: A"))
        self.assertIn("A | 1 h | 2 h | 2 h", report)
        self.assertIn("B | 1 h | 2 h | 1 h", report)

    def test_exports_schedule_and_coverage_gaps(self) -> None:
        result = ScheduleResult(
            status="OPTIMAL",
            assignments=(Assignment("A", "North", "Mon-9"),),
            hours_by_employee={"A": 1},
            required_slots=2,
            objective_value=0.0,
            wall_time_seconds=0.1,
            coverage_gaps=(CoverageGap("South", "Tue-9", 1),),
        )
        report = format_schedule_report(result)
        self.assertIn(
            "ALERT: South | Tue-9 - 1 worker(s) still needed",
            report,
        )
        with tempfile.TemporaryDirectory() as directory:
            csv_paths = export_schedule_csv(result, directory)
            json_path = export_schedule_json(result, directory)
            xlsx_path = export_schedule_xlsx(result, directory, self.data)

            with csv_paths[0].open(newline="", encoding="utf-8") as file:
                self.assertEqual(
                    list(csv.reader(file)),
                    [
                        ["Gym", "Day/Time Slot", "Employee"],
                        ["North", "Mon-9", "A"],
                    ],
                )
            with csv_paths[1].open(newline="", encoding="utf-8") as file:
                self.assertEqual(
                    list(csv.reader(file)),
                    [
                        ["Gym", "Day/Time Slot", "Unfilled Workers"],
                        ["South", "Tue-9", "1"],
                    ],
                )

            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["assignments"][0]["slot"], "Mon-9")
            self.assertEqual(payload["hours_by_employee"], {"A": 1})
            self.assertEqual(payload["coverage_gaps"][0]["unfilled_workers"], 1)

            workbook = load_workbook(xlsx_path, read_only=False)
            self.assertEqual(
                workbook.sheetnames,
                [
                    "Summary",
                    "Schedule",
                    "Coverage Gaps",
                    "Workload",
                    "Grid - North",
                    "Grid - South",
                ],
            )
            self.assertEqual(
                list(workbook["Schedule"].values)[1],
                ("North", "Mon-9", "A"),
            )
            self.assertEqual(
                list(workbook["Coverage Gaps"].values)[1],
                ("South", "Tue-9", 1),
            )
            self.assertEqual(
                list(workbook["Workload"].values)[1],
                ("A", 1, 2, 2),
            )
            self.assertIn("ScheduleAssignments", workbook["Schedule"].tables)
            workbook.close()

    def test_complete_export_removes_stale_coverage_gaps_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            gap_path = Path(directory) / "coverage_gaps.csv"
            gap_path.write_text("stale gap\n", encoding="utf-8")

            paths = export_schedule_csv(self.result, directory)

            self.assertEqual(paths, (Path(directory) / "schedule.csv",))
            self.assertFalse(gap_path.exists())

    def test_weekly_grid_orders_days_and_hours_and_marks_staffing(self) -> None:
        slots = (
            "Mon-10",
            "Monday 16:00",
            ("Tuesday", 9),
            "Mon-9",
            "Mon-12am",
            "Mon-12pm",
        )
        data = ScheduleInput(
            employees=("Alice", "Bob", "Cara", "Dan"),
            gyms=(Gym("North", slots, 2),),
            slots=slots,
            availability={
                employee: slots for employee in ("Alice", "Bob", "Cara", "Dan")
            },
        )
        result = ScheduleResult(
            status="OPTIMAL",
            assignments=(
                Assignment("Alice", "North", "Mon-9"),
                Assignment("Bob", "North", "Mon-9"),
                Assignment("Cara", "North", "Monday 16:00"),
                Assignment("Dan", "North", ("Tuesday", 9)),
            ),
            hours_by_employee={"Alice": 1, "Bob": 1, "Cara": 1, "Dan": 1},
            required_slots=5,
            objective_value=0.0,
            wall_time_seconds=0.1,
            coverage_gaps=(CoverageGap("North", "Mon-9", 1),),
        )

        with tempfile.TemporaryDirectory() as directory:
            path = export_schedule_xlsx(result, directory, data)
            workbook = load_workbook(path)
            grid = workbook["Weekly Grid"]

            self.assertEqual(
                [grid.cell(row=row, column=1).value for row in range(2, 9)],
                [
                    "Monday",
                    "Tuesday",
                    "Wednesday",
                    "Thursday",
                    "Friday",
                    "Saturday",
                    "Sunday",
                ],
            )
            self.assertEqual(
                [cell.value for cell in grid[1]],
                ["Day", "12a", "9a", "10a", "12p", "4p"],
            )
            self.assertEqual(grid["C2"].value, "Alice\nBob\n1 UNFILLED")
            self.assertEqual(grid["C3"].value, "Dan")
            self.assertEqual(grid["F2"].value, "Cara")
            self.assertTrue(grid["B1"].font.bold)
            self.assertEqual(grid.freeze_panes, "B2")
            self.assertTrue(grid["C2"].alignment.wrap_text)
            self.assertEqual(grid["C2"].alignment.horizontal, "center")
            self.assertTrue(grid["C2"].fill.fgColor.rgb.endswith("FCE4D6"))
            self.assertGreater(grid.row_dimensions[2].height, 28)
            workbook.close()

    def test_unparseable_slots_remain_visible_in_workbook(self) -> None:
        result = ScheduleResult(
            status="OPTIMAL",
            assignments=(Assignment("Alice", "North", "s1"),),
            hours_by_employee={"Alice": 1},
            required_slots=1,
            objective_value=0.0,
            wall_time_seconds=0.1,
        )

        with tempfile.TemporaryDirectory() as directory:
            path = export_schedule_xlsx(result, directory)
            workbook = load_workbook(path)
            self.assertEqual(
                list(workbook["Unmapped Slots"].values),
                [
                    ("Gym", "Day/Time Slot", "Employee", "Unfilled Workers"),
                    ("North", "s1", "Alice", None),
                ],
            )
            workbook.close()

    def test_empty_infeasible_schedule_reports_diagnostic_and_exports(self) -> None:
        result = ScheduleResult(
            status="INFEASIBLE",
            assignments=(),
            hours_by_employee={"A": 0},
            required_slots=1,
            objective_value=None,
            wall_time_seconds=0.05,
        )

        report = format_schedule_report(result, self.data)
        self.assertIn("No valid schedule could be generated", report)
        self.assertIn("A | 0 h | 2 h | 2 h", report)

        with tempfile.TemporaryDirectory() as directory:
            paths = export_schedule_csv(result, directory)
            xlsx_path = export_schedule_xlsx(result, directory, self.data)
            self.assertEqual(len(paths), 1)
            with paths[0].open(newline="", encoding="utf-8") as file:
                self.assertEqual(
                    list(csv.reader(file)),
                    [["Gym", "Day/Time Slot", "Employee"]],
                )
            self.assertTrue(Path(directory, "schedule.csv").exists())
            workbook = load_workbook(xlsx_path, read_only=False)
            self.assertEqual(workbook["Schedule"].max_row, 1)
            self.assertEqual(workbook["Summary"]["B2"].value, "INFEASIBLE")
            workbook.close()

    def test_empty_valid_schedule_is_reported_as_no_shifts_required(self) -> None:
        result = ScheduleResult(
            status="OPTIMAL",
            assignments=(),
            hours_by_employee={"A": 0},
            required_slots=0,
            objective_value=0.0,
            wall_time_seconds=0.01,
        )

        self.assertIn(
            "No shifts were required; the empty schedule is valid.",
            format_schedule_report(result),
        )


if __name__ == "__main__":
    unittest.main()
