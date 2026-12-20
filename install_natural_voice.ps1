$ErrorActionPreference='Stop'
python -m pip install --upgrade edge-tts
if($LASTEXITCODE -ne 0){throw 'Could not install edge-tts. The application will continue to support the Windows voice fallback.'}
Write-Host 'Natural Neural voice support installed and ready.' -ForegroundColor Green
