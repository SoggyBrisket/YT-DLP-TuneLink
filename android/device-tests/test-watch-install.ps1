# Runs watch-install.bat on Windows with a pretended adb and watch, and once for real as far as it goes without one.
$ErrorActionPreference = 'Stop'
$root = Resolve-Path "$PSScriptRoot\..\.."
$here = Join-Path $env:RUNNER_TEMP "it's a folder"
New-Item -ItemType Directory -Force $here | Out-Null
Copy-Item "$root\watch-install.bat" $here
Set-Content "$here\TuneLink-watch-0.6.0.apk" 'app'
$log = Join-Path $here 'log.txt'
$env:TUNELINK_NO_PAUSE = '1'
$env:FAKE = $here

# The watch is paired with code 123456, and is reached at port 2222 only.
Set-Content "$here\adb.bat" @'
@echo off
echo %*>>"%FAKE%\log.txt"
if "%1"=="pair" if "%3"=="123456" (echo x>"%FAKE%\paired" & echo Successfully paired to %2) else (echo Failed: wrong code 1>&2 & exit /b 1)
if "%1"=="connect" (echo x>"%FAKE%\connected" & echo connected to %2)
if "%1"=="devices" (echo List of devices attached& echo PHONE1	device& if exist "%FAKE%\connected" echo 10.0.0.5:2222	device)
if "%3"=="shell" (if "%2"=="PHONE1" (echo nosdcard) else (echo nosdcard,watch))
if "%3"=="install" echo Performing Streamed Install& if "%3"=="install" echo Success
'@
$env:TUNELINK_ADB = "$here\adb.bat"
$typed = "nonsense`n10.0.0.5:1111`n12`n654321`n10.0.0.5:1112`n123456`n10.0.0.5:2222`n"
$said = $typed | & cmd /c "`"$here\watch-install.bat`"" 2>&1 | Out-String
Write-Host $said
Get-Content $log | Write-Host
if ($LASTEXITCODE -ne 0 -or $said -notmatch 'Done\.') { throw 'it did not finish' }
$last = Get-Content $log | Where-Object { $_ -match ' install ' }
if ($last -notmatch '^-s 10\.0\.0\.5:2222 install -r ') { throw "installed on: $last" }

# For real: Google's adb and GitHub's releases. Without a watch app there, it has to say so.
Remove-Item Env:TUNELINK_ADB, "$here\TuneLink-watch-0.6.0.apk"
$said = '' | & cmd /c "`"$here\watch-install.bat`"" 2>&1 | Out-String
Write-Host $said
if (-not (Test-Path "$env:TEMP\TuneLink-watch\platform-tools\adb.exe")) { throw 'no adb' }
if ($said -notmatch 'no watch app on GitHub yet|Settings > Developer options') { throw 'unexpected end' }
