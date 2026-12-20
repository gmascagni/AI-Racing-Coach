@echo off
setlocal
cd /d "%~dp0"
echo ==============================================
echo AI Race Instructor V5.9.0
echo ==============================================
if not exist "%~dp0app.py" (echo ERROR: app.py is missing from this package.&pause&exit /b 1)
if not exist "%~dp0csp\AI_Race_Instructor\manifest.ini" (echo ERROR: CSP overlay files are missing from this package.&pause&exit /b 1)
echo Checking Natural Neural voice support...
python -c "import edge_tts" >nul 2>&1
if errorlevel 1 (
  echo Installing Microsoft Edge Neural TTS support...
  python -m pip install --disable-pip-version-check --upgrade edge-tts
  if errorlevel 1 echo WARNING: Natural Neural install failed; the app will report the reason and use Windows fallback.
)
echo Installing/repairing CSP overlay...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_csp_overlay.ps1"
if errorlevel 1 (
  echo.
  echo WARNING: CSP overlay installation failed. See the message above.
  echo.
)
python app.py
if errorlevel 1 echo AI Race Instructor exited with an error.
pause
