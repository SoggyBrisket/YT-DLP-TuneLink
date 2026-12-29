@echo off
rem Measures the real Bluetooth speed between this PC and a paired phone. Installs nothing.
rem The packaged copy brings its own Python in the "python" folder; a source checkout uses py.
cd /d "%~dp0pc"
set PYTHONPATH=%~dp0pc\src
set PYTHONDONTWRITEBYTECODE=1
if exist "%~dp0python\python.exe" (
  "%~dp0python\python.exe" -m tunelink.bluetooth.speed
) else (
  py -3 -m tunelink.bluetooth.speed
)
if errorlevel 9000 echo Python was not found. Install Python 3.11 or newer from python.org.
pause
