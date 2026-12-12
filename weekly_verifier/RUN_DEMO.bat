@echo off
chcp 65001 >nul
cd /d "%~dp0"
python run_demo.py demo
if errorlevel 1 (
  pause
  exit /b 1
)
python run_demo.py evidence
if errorlevel 1 (
  pause
  exit /b 1
)
start "" "%~dp0outputs\evidence\report.html"
