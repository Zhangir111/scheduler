"""Tests for the manager-facing CSV input format."""

import csv
from pathlib import Path
import tempfile
import unittest

from schedule_csv import create_csv_templates, load_schedule_csv


class ScheduleCsvTests(unittest.TestCase):
    def test_example_templates_load_as_a_scheduler_input(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            employee_path, gym_path = create_csv_templates(directory)
            data = load_schedule_csv(employee_path, gym_path)

            self.assertEqual(data.employees, ("Worker 1", "Worker 2"))
            self.assertEqual(data.gyms[0].name, "Main")
            self.assertEqual(data.gyms[0].workers_per_slot, 2)
            self.assertEqual(data.gym_preferences["Worker 1"], ("Main",))
            self.assertEqual(
                data.time_preferences["Worker 1"], ("Mon-7", "Mon-8")
            )
            self.assertEqual(data.slots, ("Mon-7", "Mon-8", "Tue-7"))

    def test_template_creation_does_not_overwrite_existing_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            employee_path = Path(directory) / "employees.csv"
            employee_path.write_text("keep this file\n", encoding="utf-8")

            with self.assertRaises(FileExistsError):
                create_csv_templates(directory)

            self.assertEqual(employee_path.read_text(encoding="utf-8"), "keep this file\n")
            self.assertFalse((Path(directory) / "gyms.csv").exists())

    def test_invalid_distinguished_value_has_a_row_specific_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            employee_path = Path(directory) / "employees.csv"
            gym_path = Path(directory) / "gyms.csv"
            with employee_path.open("w", newline="", encoding="utf-8") as file:
                writer = csv.writer(file)
                writer.writerow(
                    (
                        "employee",
                        "distinguished",
                        "available_slots",
                        "preferred_slots",
                        "preferred_gyms",
                    )
                )
                writer.writerow(("Worker 1", "sometimes", "Mon-7", "", ""))
            with gym_path.open("w", newline="", encoding="utf-8") as file:
                writer = csv.writer(file)
                writer.writerow(("gym", "workers_per_slot", "open_slots"))
                writer.writerow(("Main", 1, "Mon-7"))

            with self.assertRaisesRegex(ValueError, "row 2.*true or false"):
                load_schedule_csv(employee_path, gym_path)


if __name__ == "__main__":
    unittest.main()
