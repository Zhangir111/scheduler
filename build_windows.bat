@echo off
setlocal
cd /d "%~dp0"

if not exist ".build-venv\Scripts\python.exe" (
    py -3.10 -m venv .build-venv
    if errorlevel 1 goto failed
)

".build-venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto failed
".build-venv\Scripts\python.exe" -m pip install -r requirements-build.txt
if errorlevel 1 goto failed
".build-venv\Scripts\python.exe" -m PyInstaller --clean --noconfirm --onefile --windowed --name CollegeGymScheduler --collect-all ortools scheduler_app.py
if errorlevel 1 goto failed

echo.
echo Build complete: dist\CollegeGymScheduler.exe
exit /b 0

:failed
echo.
echo Build failed. Review the error above.
exit /b 1
