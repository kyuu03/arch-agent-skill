@echo off
setlocal
set "APP=%~dp0walk\launch.py"
where py >nul 2>nul
if errorlevel 1 (
  python "%APP%"
) else (
  py -3 "%APP%"
)
if errorlevel 1 (
  pause
  exit /b 1
)
