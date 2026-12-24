@echo off
rem ---------------------------------------------------------------------------
rem Build CQMotion.exe  (standalone GUI) with PyInstaller.
rem Output: dist\CQMotion.exe   (single file; ~150-250 MB, cold start ~10 s)
rem
rem The .exe still needs, on the target machine:
rem   * a local ImageJ install with the MuscleMotion macro in plugins\
rem   * a local Fiji  (ImageJ-win64.exe)
rem   both are pointed at from the app's Setup tab.
rem
rem Run the .exe from a writable folder: config.json, metadata.csv, the generated
rem musclemotion_auto.ijm and output\ are written next to it.
rem
rem For the Foo Lab icon:  save the logo as  assets\foo_lab.png  then run
rem   python make_icon.py         (needs Pillow:  python -m pip install pillow)
rem ---------------------------------------------------------------------------
cd /d "%~dp0"

rem PyInstaller as a module - the Windows-Store Python puts the "pyinstaller"
rem launcher in a Scripts folder that is not on PATH.
python -m PyInstaller --version >nul 2>&1 || python -m pip install pyinstaller || goto :err

rem Icon: run  python make_logo.py  (built-in CQMotion mark)  or  python make_icon.py
rem (convert your own image) first. PyInstaller --icon wants .ico or .png.
set "ICON="
if exist "assets\cqmotion.ico" set "ICON=--icon assets\cqmotion.ico"
if not defined ICON if exist "assets\foo_lab.ico" set "ICON=--icon assets\foo_lab.ico"
if not defined ICON if exist "assets\logo.png" set "ICON=--icon assets\logo.png"

set "VERINFO="
if exist "version_info.txt" set "VERINFO=--version-file version_info.txt"

set "ASSETS="
if exist "assets" set "ASSETS=--add-data assets;assets"

python -m PyInstaller --noconfirm --onefile --windowed --name CQMotion ^
  %ICON% %VERINFO% ^
  --add-data "macros\tif_to_avi.ijm;macros" ^
  --add-data "macros\avi_to_stack.ijm;macros" ^
  %ASSETS% ^
  --hidden-import mm_patch ^
  --hidden-import pipeline ^
  --hidden-import appinfo ^
  --hidden-import plot_style ^
  --hidden-import stats_utils ^
  --hidden-import scipy.stats ^
  --collect-data matplotlib ^
  gui.py || goto :err

echo.
echo   built  dist\CQMotion.exe
echo   (drop --windowed for a console build that shows startup errors)
pause
exit /b 0

:err
echo.
echo   BUILD FAILED
pause
exit /b 1
