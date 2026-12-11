@echo off
cd /d "%~dp0"
python wave_radio.py
if errorlevel 1 pause
