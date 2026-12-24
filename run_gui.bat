@echo off
rem Launch the Organoid contraction pipeline GUI (needs Python + numpy/pandas/matplotlib).
cd /d "%~dp0"
python gui.py
if errorlevel 1 pause
