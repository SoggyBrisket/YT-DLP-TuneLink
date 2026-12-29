@echo off
rem Puts TuneLink on a Wear OS watch over Wi-Fi. Needed once: later the app on the watch updates itself.
rem It gets Google's adb and the newest watch app from GitHub, or takes a TuneLink-watch-*.apk beside this file.
title TuneLink for your watch
set "TUNELINK_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText($env:TUNELINK_SELF); & ([ScriptBlock]::Create($t.Substring($t.LastIndexOf('#' + 'BEGIN'))))"
set "TUNELINK_CODE=%errorlevel%"
if not defined TUNELINK_NO_PAUSE pause
exit /b %TUNELINK_CODE%

#BEGIN
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$work = Join-Path $env:TEMP 'TuneLink-watch'
New-Item -ItemType Directory -Force $work | Out-Null

function Say($text) { Write-Host ''; Write-Host $text }
function Stop-Here($text) { Write-Host ''; Write-Host $text -ForegroundColor Yellow; exit 1 }

# Native programs write notes to the error stream, which must not end this script.
function Adb {
    $ErrorActionPreference = 'Continue'
    $said = & $global:AdbTool @args 2>&1 | ForEach-Object { "$_" } | Out-String
    $global:AdbCode = $LASTEXITCODE
    $said.Trim()
}

function Ask($question, $pattern, $wrong) {
    while ($true) {
        $answer = Read-Host $question
        if ($null -eq $answer) { Stop-Here 'Nothing was typed.' }
        $answer = $answer -replace '\s', ''
        if ($answer -match $pattern) { return $answer }
        Write-Host $wrong
    }
}

# The phone may be connected to this PC too, and the watch can show up twice, so look for watches.
function Find-Watch {
    foreach ($line in (Adb devices) -split "`n") {
        if ($line -match '^(.+?)\s+device\s*$') {
            $serial = $Matches[1]
            if ((Adb -s $serial shell getprop ro.build.characteristics) -match 'watch') { return $serial }
        }
    }
}

try {
    $global:AdbTool = $env:TUNELINK_ADB
    if (-not $AdbTool) {
        $global:AdbTool = Join-Path $work 'platform-tools\adb.exe'
        if (-not (Test-Path $AdbTool)) {
            Say 'Getting the install tool from Google...'
            $zip = Join-Path $work 'platform-tools.zip'
            Invoke-WebRequest -UseBasicParsing 'https://dl.google.com/android/repository/platform-tools-latest-windows.zip' -OutFile $zip
            Expand-Archive $zip $work -Force
            Remove-Item $zip
        }
    }

    $beside = Get-ChildItem (Split-Path $env:TUNELINK_SELF) -Filter 'TuneLink-watch-*.apk' | Sort-Object LastWriteTime | Select-Object -Last 1
    if ($beside) {
        $apk = $beside.FullName
    } else {
        Say 'Getting the newest TuneLink for the watch from GitHub...'
        $releases = Invoke-RestMethod -UseBasicParsing 'https://api.github.com/repos/SoggyBrisket/YT-DLP-TuneLink/releases?per_page=30' -Headers @{ 'User-Agent' = 'TuneLink' }
        $file = $releases | Where-Object { -not $_.draft -and -not $_.prerelease } | ForEach-Object { $_.assets } |
            Where-Object { $_.name -match '^TuneLink-watch-[0-9.]+\.apk$' } | Select-Object -First 1
        if (-not $file) { Stop-Here 'There is no watch app on GitHub yet.' }
        $apk = Join-Path $work $file.name
        Invoke-WebRequest -UseBasicParsing $file.browser_download_url -OutFile $apk
        if ($file.digest -and $file.digest -ne ('sha256:' + (Get-FileHash $apk -Algorithm SHA256).Hash.ToLower())) {
            Remove-Item $apk
            Stop-Here 'The download is damaged. Please try again.'
        }
    }

    $watch = Find-Watch
    if (-not $watch) {
        Say 'On the watch, on the same Wi-Fi as this PC:'
        Write-Host '  1. Settings > System > About > Versions: press "Build number" seven times.'
        Write-Host '  2. Settings > Developer options: turn on "ADB debugging" and "Wireless debugging".'
        Write-Host '  3. Open "Wireless debugging" and press "Pair new device". Leave that page open.'
        Write-Host ''
        $address = '^\d{1,3}(\.\d{1,3}){3}:\d{1,5}$'
        $like = 'It looks like 192.168.1.23:41234, with the number after the colon.'
        while ($true) {
            $where = Ask 'The address and port on that page' $address $like
            $code = Ask 'The pairing code' '^\d{6}$' 'It has 6 digits.'
            $said = Adb pair $where $code
            if ($said -match 'Successfully paired') { break }
            Write-Host "That didn't work: $said"
            Write-Host 'Press "Pair new device" on the watch again: it shows a new code and port each time.'
        }
        Say 'Paired. Looking for the watch...'
        for ($i = 0; $i -lt 8 -and -not $watch; $i++) { Start-Sleep 1; $watch = Find-Watch }
        while (-not $watch) {
            Say 'Go back one page on the watch, to "Wireless debugging". It shows another port there.'
            $said = Adb connect (Ask 'The address and port on that page' $address $like)
            $watch = Find-Watch
            if (-not $watch) { Write-Host "That didn't work: $said" }
        }
    }

    Say 'Installing. This takes a minute...'
    $said = Adb -s $watch install -r $apk
    if ($AdbCode -ne 0 -or $said -notmatch 'Success') {
        if ($said -match 'UPDATE_INCOMPATIBLE') { $said = 'Another TuneLink is on the watch. Uninstall it there first.' }
        Stop-Here "The watch refused it: $said"
    }
    Say 'Done. TuneLink is among the apps on the watch. It needs TuneLink 0.6.0 or newer on the phone.'
    Write-Host 'Now turn "Wireless debugging" off again on the watch.'
} catch {
    Stop-Here "Something went wrong: $($_.Exception.Message)"
} finally {
    if ($AdbTool -and -not $env:TUNELINK_ADB -and (Test-Path $AdbTool)) { Adb kill-server | Out-Null }
}
