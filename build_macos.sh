#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")"
PYTHON="${PYTHON:-python3.10}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "Python 3.10 was not found. Install it or set PYTHON to its executable path."
    exit 1
fi

if ! "$PYTHON" -c 'import sys, tkinter; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
    echo "The selected Python must be 3.10+ and include Tkinter."
    echo "With Homebrew Python 3.10, install Tkinter using: brew install python-tk@3.10"
    exit 1
fi

if [[ ! -x ".build-venv-macos/bin/python" ]]; then
    "$PYTHON" -m venv .build-venv-macos
fi

".build-venv-macos/bin/python" -m pip install --upgrade pip
".build-venv-macos/bin/python" -m pip install -r requirements-build.txt
".build-venv-macos/bin/python" -m PyInstaller \
    --clean \
    --noconfirm \
    --onedir \
    --windowed \
    --name CollegeGymScheduler \
    --osx-bundle-identifier com.collegegymscheduler.app \
    --collect-all ortools \
    scheduler_app.py

echo
echo "Build complete: dist/CollegeGymScheduler.app"
echo "The app is not signed or notarized; macOS may ask you to confirm it on first launch."
