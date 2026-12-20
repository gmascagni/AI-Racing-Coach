@echo off
setlocal
cd /d "%~dp0"
echo ==============================================
echo AI Race Instructor V5.9.0 - HD Pro Cockpit
echo ==============================================
if not exist "%~dp0app.py" (echo ERROR: app.py is missing from this package.&pause&exit /b 1)
if not exist "%~dp0cockpit_ui\index.html" (echo ERROR: cockpit_ui\index.html is missing.&pause&exit /b 1)
echo Starting AI Race Instructor with HD Pro Cockpit...
python app.py --cockpit
if errorlevel 1 echo AI Race Instructor exited with an error.
pause
