# College Gym Scheduler App

The desktop app lets a manager load employee and gym CSV files, generate a
schedule, review any uncovered positions, and save CSV, JSON, and Excel exports.
Availability is a hard constraint. Preferences are optional.

## Run from Python

On Windows, install Python 3.10 or later, then run `scheduler_app.py`. The
project dependencies are listed in `requirements.txt`.

## Build a standalone Windows app

On a Windows computer with Python 3.10 installed, double-click
`build_windows.bat` or run it from Command Prompt. The build downloads the
requirements and creates `dist\CollegeGymScheduler.exe`. The manager can run
that executable without installing Python.

Build the executable on Windows; PyInstaller does not cross-compile Windows
apps from macOS.

## Build a macOS app

On a Mac with Python 3.10+ and Tkinter available, run `./build_macos.sh`.
For Homebrew Python 3.10, install the matching Tkinter support first with
`brew install python-tk@3.10`. The script creates
`dist/CollegeGymScheduler.app`.

Build the app on macOS; PyInstaller does not cross-compile macOS apps from
Windows. The app bundle is not signed or notarized, so macOS may require
right-clicking the app and choosing **Open** the first time. Build separately
on Apple Silicon and Intel Macs if both architectures are needed.

## Input CSV files

Use the **Create example CSV templates...** button in the app, then edit the
generated files in Excel. Keep the headers unchanged.

`employees.csv` columns:

| Column | Meaning |
| --- | --- |
| `employee` | Unique worker name or ID |
| `distinguished` | `true` or `false` |
| `available_slots` | Hard availability, separated with semicolons |
| `preferred_slots` | Optional ordered slot ranking, best first |
| `preferred_gyms` | Optional ordered gym ranking, best first |

`gyms.csv` columns:

| Column | Meaning |
| --- | --- |
| `gym` | Unique gym name |
| `workers_per_slot` | Required staffing for each listed open slot |
| `open_slots` | Gym operating slots, separated with semicolons |

Slot labels must match between employee and gym files. For example,
`Mon-7;Mon-8;Tue-7`. Blank preferences are allowed. A preference ranking must
only list slots the employee marked available or gyms present in `gyms.csv`.
The app's maximum-hours option applies to every worker.

## Outputs

The app writes `schedule.csv`, `schedule.json`, and `schedule.xlsx` into the
selected output folder. If partial coverage is needed, the Excel and JSON
outputs also include coverage gaps; the CSV exporter creates
`coverage_gaps.csv`.
