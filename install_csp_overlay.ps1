param([string]$GameRoot="")
$ErrorActionPreference='Stop'
$ExpectedVersion='5.9.0'
$src=Join-Path $PSScriptRoot 'csp\AI_Race_Instructor'
foreach($f in @('manifest.ini','AI_Race_Instructor.lua','icon.png')){if(-not (Test-Path (Join-Path $src $f))){throw "CSP overlay package is missing: $f"}}
$directGames=@(); if($GameRoot){$directGames+=$GameRoot}
foreach($uninst in @(
  'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Steam App 244210',
  'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Steam App 244210'
)){
  try{
    $loc=(Get-ItemProperty $uninst -ErrorAction Stop).InstallLocation
    if($loc){$directGames+=$loc}
  }catch{}
}
$roots=@()
try{$roots+=(Get-ItemProperty 'HKCU:\Software\Valve\Steam' -ErrorAction Stop).SteamPath}catch{}
try{$roots+=(Get-ItemProperty 'HKLM:\SOFTWARE\WOW6432Node\Valve\Steam' -ErrorAction Stop).InstallPath}catch{}
try{$roots+=(Get-ItemProperty 'HKLM:\SOFTWARE\Valve\Steam' -ErrorAction Stop).InstallPath}catch{}
$roots+='C:\Program Files (x86)\Steam','C:\Program Files\Steam','D:\SteamLibrary','E:\SteamLibrary'
$libraries=@()
foreach($r in ($roots|Where-Object{$_}|Select-Object -Unique)){
  if(Test-Path $r){$libraries+=$r}
  $vdf=Join-Path $r 'steamapps\libraryfolders.vdf'
  if(Test-Path $vdf){
    $txt=Get-Content $vdf -Raw
    [regex]::Matches($txt,'"path"\s+"([^"]+)"')|%{$libraries+=($_.Groups[1].Value -replace '\\\\','\')}
    [regex]::Matches($txt,'"\d+"\s+"([A-Za-z]:[^"]+)"')|%{$libraries+=($_.Groups[1].Value -replace '\\\\','\')}
  }
}
$game=$null
foreach($candidate in ($directGames|Where-Object{$_}|Select-Object -Unique)){
  if(Test-Path (Join-Path $candidate 'acs.exe')){$game=$candidate;break}
}
if(-not $game){
  foreach($lib in ($libraries|Where-Object{$_}|Select-Object -Unique)){
    $candidate=Join-Path $lib 'steamapps\common\assettocorsa'
    if(Test-Path (Join-Path $candidate 'acs.exe')){$game=$candidate;break}
  }
}
if(-not $game){
  foreach($drv in (Get-PSDrive -PSProvider FileSystem)){
    foreach($sub in @('SteamLibrary','Steam','Games\Steam','Games\SteamLibrary')){
      $candidate=Join-Path $drv.Root (Join-Path $sub 'steamapps\common\assettocorsa')
      if(Test-Path (Join-Path $candidate 'acs.exe')){$game=$candidate;break}
    }
    if($game){break}
  }
}
if(-not $game){throw 'Assetto Corsa installation was not found. Run this script with -GameRoot "C:\path\to\assettocorsa".'}
$dest=Join-Path $game 'apps\lua\AI_Race_Instructor'
if(-not (Test-Path $dest)){New-Item -ItemType Directory -Force -Path $dest|Out-Null}
Copy-Item -Path (Join-Path $src '*') -Destination $dest -Recurse -Force
foreach($f in @('manifest.ini','AI_Race_Instructor.lua','icon.png')){if(-not (Test-Path (Join-Path $dest $f))){throw "CSP overlay verification failed: $f"}}
$manifest=Get-Content (Join-Path $dest 'manifest.ini') -Raw
if($manifest -notmatch '\[WINDOW_\.\.\.\]'){throw 'CSP overlay verification failed: invalid window manifest section.'}
if($manifest -notmatch '\[UI_CALLBACKS\]'){throw 'CSP overlay verification failed: missing in-game UI callback.'}
if($manifest -notmatch 'VERSION\s*=\s*5\.9\.0'){throw 'CSP overlay verification failed: manifest version mismatch.'}
$lua=Get-Content (Join-Path $dest 'AI_Race_Instructor.lua') -Raw
if($lua -notmatch "APP_VERSION\s*=\s*'5\.9\.0'"){throw 'CSP overlay verification failed: Lua script version mismatch.'}
$marker=Join-Path $dest 'INSTALL_OK.txt'
"AI Race Instructor CSP overlay $ExpectedVersion installed $(Get-Date -Format s)" | Set-Content $marker -Encoding UTF8
Write-Host "CSP overlay installed and verified: $dest" -ForegroundColor Green
Write-Host "IMPORTANT: fully exit and restart Assetto Corsa/Content Manager so CSP rescans Lua apps." -ForegroundColor Yellow
