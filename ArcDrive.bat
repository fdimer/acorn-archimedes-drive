@echo off
rem Starts ArcDrive with administrator rights (needed to read a real drive).
cd /d "%~dp0"
net session >nul 2>&1 || (powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs" & exit /b)
python arcdrive.py
if errorlevel 1 pause
