@echo off
rem Launch CLUTCH. First run creates a Python environment in %USERPROFILE%\.venvs\clutch
rem (a short path: pip breaks on very long Windows paths).
cd /d "%~dp0"
set VENV=%USERPROFILE%\.venvs\clutch
if not exist "%VENV%\Scripts\pythonw.exe" (
  echo First run: setting up, this takes a minute...
  py -3 -m venv "%VENV%" 2>nul || python -m venv "%VENV%"
  "%VENV%\Scripts\python.exe" -m pip install -r requirements.txt
)
start "" "%VENV%\Scripts\pythonw.exe" app.py
