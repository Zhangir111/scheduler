"""Windows-friendly desktop interface for building gym shift schedules."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from schedule_csv import create_csv_templates, load_schedule_csv
from schedule_output import (
    export_schedule_csv,
    export_schedule_json,
    export_schedule_xlsx,
    format_schedule_report,
)
from schedule_types import SolverOptions
from shift_scheduler import solve_schedule


@dataclass(frozen=True)
class _AppSuccess:
    report: str
    paths: tuple[Path, ...]
    status: str


@dataclass(frozen=True)
class _AppFailure:
    message: str


def main() -> None:
    """Launch the desktop window; Tkinter is only needed when the app is run."""
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class SchedulerApp:
        def __init__(self, root: tk.Tk) -> None:
            self.root = root
            self.root.title("College Gym Scheduler")
            self.root.geometry("840x720")
            self.root.minsize(720, 600)
            self.results: queue.Queue[_AppSuccess | _AppFailure] = queue.Queue()

            self.employee_csv = tk.StringVar()
            self.gym_csv = tk.StringVar()
            self.output_dir = tk.StringVar(
                value=str(Path.home() / "Documents" / "GymSchedulerOutput")
            )
            self.max_hours = tk.StringVar(value="20")
            self.time_limit = tk.StringVar(value="60")
            self.use_fairness = tk.BooleanVar(value=True)
            self.use_partial_fallback = tk.BooleanVar(value=True)
            self.status = tk.StringVar(value="Choose input files to get started.")

            self._build_form()

        def _build_form(self) -> None:
            outer = ttk.Frame(self.root, padding=18)
            outer.pack(fill="both", expand=True)
            ttk.Label(
                outer,
                text="College Gym Scheduler",
                font=("Segoe UI", 18, "bold"),
            ).pack(anchor="w")
            ttk.Label(
                outer,
                text=(
                    "Select the employee and gym CSV files, then generate a schedule. "
                    "Availability is required; preference columns are optional."
                ),
                wraplength=780,
            ).pack(anchor="w", pady=(4, 14))

            files = ttk.LabelFrame(outer, text="Schedule files", padding=12)
            files.pack(fill="x")
            self._file_row(
                files, 0, "Employees CSV", self.employee_csv, self._choose_employee
            )
            self._file_row(files, 1, "Gyms CSV", self.gym_csv, self._choose_gyms)
            self._file_row(
                files, 2, "Save exports to", self.output_dir, self._choose_output
            )
            ttk.Button(
                files,
                text="Create example CSV templates...",
                command=self._create_templates,
            ).grid(row=3, column=1, sticky="w", pady=(10, 0))
            ttk.Label(
                files,
                text=(
                    "Use semicolons between slot or gym names in a CSV cell, "
                    "for example: Mon-7;Mon-8."
                ),
                wraplength=700,
            ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 0))

            options = ttk.LabelFrame(outer, text="Scheduling options", padding=12)
            options.pack(fill="x", pady=(12, 0))
            ttk.Label(options, text="Maximum hours per worker").grid(
                row=0, column=0, sticky="w"
            )
            ttk.Spinbox(
                options, from_=0, to=168, textvariable=self.max_hours, width=8
            ).grid(row=0, column=1, sticky="w", padx=(8, 20))
            ttk.Label(options, text="Solver time limit (seconds)").grid(
                row=0, column=2, sticky="w"
            )
            ttk.Spinbox(
                options, from_=1, to=3600, textvariable=self.time_limit, width=8
            ).grid(row=0, column=3, sticky="w", padx=(8, 0))
            ttk.Checkbutton(
                options,
                text="Balance hours fairly when exact coverage is possible",
                variable=self.use_fairness,
            ).grid(row=1, column=0, columnspan=4, sticky="w", pady=(10, 0))
            ttk.Checkbutton(
                options,
                text="If full coverage is impossible, return the best partial schedule",
                variable=self.use_partial_fallback,
            ).grid(row=2, column=0, columnspan=4, sticky="w", pady=(4, 0))

            controls = ttk.Frame(outer)
            controls.pack(fill="x", pady=12)
            self.generate_button = ttk.Button(
                controls,
                text="Generate schedule",
                command=self._generate,
            )
            self.generate_button.pack(side="left")
            self.progress = ttk.Progressbar(
                controls, mode="indeterminate", length=180
            )
            self.progress.pack(side="left", padx=12)
            ttk.Label(controls, textvariable=self.status).pack(
                side="left", fill="x", expand=True
            )

            report_frame = ttk.LabelFrame(outer, text="Schedule report", padding=8)
            report_frame.pack(fill="both", expand=True)
            self.report = tk.Text(
                report_frame,
                wrap="word",
                font=("Consolas", 10),
                state="disabled",
            )
            scrollbar = ttk.Scrollbar(
                report_frame, orient="vertical", command=self.report.yview
            )
            self.report.configure(yscrollcommand=scrollbar.set)
            self.report.pack(side="left", fill="both", expand=True)
            scrollbar.pack(side="right", fill="y")

        @staticmethod
        def _file_row(
            parent: ttk.LabelFrame,
            row: int,
            label: str,
            variable: tk.StringVar,
            command: Callable[[], None],
        ) -> None:
            ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(parent, textvariable=variable).grid(
                row=row, column=1, sticky="ew", padx=8
            )
            ttk.Button(parent, text="Browse...", command=command).grid(
                row=row, column=2
            )
            parent.columnconfigure(1, weight=1)

        def _choose_employee(self) -> None:
            self._choose_csv(self.employee_csv, "Select employees CSV")

        def _choose_gyms(self) -> None:
            self._choose_csv(self.gym_csv, "Select gyms CSV")

        @staticmethod
        def _choose_csv(variable: tk.StringVar, title: str) -> None:
            path = filedialog.askopenfilename(
                title=title,
                filetypes=(("CSV files", "*.csv"), ("All files", "*.*")),
            )
            if path:
                variable.set(path)

        def _choose_output(self) -> None:
            path = filedialog.askdirectory(title="Choose where to save schedule exports")
            if path:
                self.output_dir.set(path)

        def _create_templates(self) -> None:
            directory = filedialog.askdirectory(
                title="Choose a folder for the example CSV files"
            )
            if not directory:
                return
            try:
                employee_path, gym_path = create_csv_templates(directory)
            except (OSError, ValueError) as exc:
                messagebox.showerror("Could not create templates", str(exc))
                return
            self.employee_csv.set(str(employee_path))
            self.gym_csv.set(str(gym_path))
            messagebox.showinfo(
                "Templates created",
                "Edit these files in Excel, then return here to generate a schedule:\n\n"
                f"{employee_path}\n{gym_path}",
            )

        def _generate(self) -> None:
            employee_path = Path(self.employee_csv.get().strip())
            gym_path = Path(self.gym_csv.get().strip())
            output_text = self.output_dir.get().strip()
            if not output_text:
                messagebox.showerror("Output folder required", "Choose an output folder.")
                return
            destination = Path(output_text)
            if not employee_path.is_file() or not gym_path.is_file():
                messagebox.showerror(
                    "Input files required",
                    "Choose existing employee and gym CSV files, or create the example templates.",
                )
                return
            try:
                max_hours = int(self.max_hours.get())
                time_limit = int(self.time_limit.get())
            except (ValueError, OSError) as exc:
                messagebox.showerror(
                    "Check scheduling options",
                    f"Maximum hours and time limit must be whole numbers.\n\n{exc}",
                )
                return
            if max_hours < 0 or time_limit <= 0:
                messagebox.showerror(
                    "Check scheduling options",
                    "Maximum hours cannot be negative, and the time limit must be greater than zero.",
                )
                return
            try:
                data = load_schedule_csv(
                    employee_path,
                    gym_path,
                    max_hours=max_hours,
                    use_fairness=self.use_fairness.get(),
                )
            except (ValueError, OSError) as exc:
                messagebox.showerror("Check the schedule inputs", str(exc))
                return

            output_files = (
                destination / "schedule.csv",
                destination / "coverage_gaps.csv",
                destination / "schedule.json",
                destination / "schedule.xlsx",
            )
            existing = [path.name for path in output_files if path.exists()]
            if existing and not messagebox.askyesno(
                "Replace existing exports?",
                "These files already exist and will be replaced:\n"
                + "\n".join(existing),
            ):
                return

            data = replace(
                data,
                solver_options=SolverOptions(max_time_in_seconds=float(time_limit)),
            )
            fallback_to_partial = self.use_partial_fallback.get()
            self.generate_button.configure(state="disabled")
            self.progress.start(12)
            self.status.set("Generating schedule and exports...")

            def work() -> None:
                try:
                    result = solve_schedule(data, fallback_to_partial=fallback_to_partial)
                    report = format_schedule_report(result, data)
                    csv_paths = export_schedule_csv(result, destination)
                    json_path = export_schedule_json(result, destination)
                    xlsx_path = export_schedule_xlsx(result, destination, data)
                    paths = (*csv_paths, json_path, xlsx_path)
                    self.results.put(_AppSuccess(report, paths, result.status))
                except Exception as exc:
                    logging.exception("Schedule generation failed")
                    self.results.put(_AppFailure(str(exc)))

            threading.Thread(target=work, daemon=True).start()
            self.root.after(100, self._check_result)

        def _check_result(self) -> None:
            try:
                outcome = self.results.get_nowait()
            except queue.Empty:
                self.root.after(100, self._check_result)
                return

            self.progress.stop()
            self.generate_button.configure(state="normal")
            if isinstance(outcome, _AppFailure):
                self.status.set("Schedule generation failed.")
                messagebox.showerror("Could not generate schedule", outcome.message)
                return

            self.report.configure(state="normal")
            self.report.delete("1.0", "end")
            self.report.insert("1.0", outcome.report)
            self.report.configure(state="disabled")
            self.status.set(
                f"Finished ({outcome.status}); exports saved to {self.output_dir.get()}."
            )
            messagebox.showinfo(
                "Schedule ready",
                "The schedule report is shown in the app.\n\nSaved files:\n"
                + "\n".join(str(path) for path in outcome.paths),
            )

    root = tk.Tk()
    SchedulerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
