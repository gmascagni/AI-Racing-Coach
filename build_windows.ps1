# Build helper for a Windows machine with Python and PyInstaller.
$ErrorActionPreference='Stop'
python -m pip install --upgrade pyinstaller
if($LASTEXITCODE -ne 0){throw 'PyInstaller installation failed.'}
python -m PyInstaller --noconfirm --clean --onefile --windowed --name 'AIRaceInstructor' app.py
if($LASTEXITCODE -ne 0){throw 'PyInstaller build failed.'}
Write-Host 'Built dist\AIRaceInstructor.exe' -ForegroundColor Green
