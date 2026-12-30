# Uses the window of watch-install.bat on Windows with a pretended adb and watch, and once for real as far as it goes without one.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing
$root = Resolve-Path "$PSScriptRoot\..\.."
$here = Join-Path $env:RUNNER_TEMP "it's a folder"
New-Item -ItemType Directory -Force $here | Out-Null
Copy-Item "$root\watch-install.bat" $here
Set-Content "$here\TuneLink-watch-0.7.0.apk" 'app'
$log = Join-Path $here 'log.txt'
$env:FAKE = $here
$A = [Windows.Automation.AutomationElement]

# The watch is paired with code 123456, and is reached at port 2222 only.
Set-Content "$here\adb.bat" @'
@echo off
echo %*>>"%FAKE%\log.txt"
if "%1"=="pair" if "%3"=="123456" (echo Successfully paired to %2) else (echo Failed: wrong code 1>&2 & exit /b 1)
if "%1"=="connect" if "%2"=="10.0.0.5:2222" (echo x>"%FAKE%\connected" & echo connected to %2) else (echo cannot connect to %2)
if "%1"=="devices" (echo List of devices attached& echo PHONE1	device& if exist "%FAKE%\connected" echo 10.0.0.5:2222	device)
if "%3"=="shell" if "%4"=="getprop" (if "%~2"=="PHONE1" (echo nosdcard) else (echo nosdcard,watch))
if "%3"=="install" ping -n 3 127.0.0.1 >nul & echo Performing Streamed Install& echo Success
'@

function Wait-For($what, [scriptblock]$look, $seconds = 60) {
    $end = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $end) { $found = & $look; if ($found) { return $found }; Start-Sleep -Milliseconds 200 }
    Save-Picture 'problem'
    throw "waited for: $what"
}
function Save-Picture($name) {
    Start-Sleep 1
    $all = [Windows.Forms.Screen]::PrimaryScreen.Bounds
    $picture = New-Object Drawing.Bitmap $all.Width, $all.Height
    [Drawing.Graphics]::FromImage($picture).CopyFromScreen(0, 0, 0, 0, $all.Size)
    $out = New-Object IO.MemoryStream
    $picture.Save($out, [Drawing.Imaging.ImageFormat]::Png)
    Write-Output "@@picture setup-$name" | Out-Host
    Write-Output ([Convert]::ToBase64String($out.ToArray())) | Out-Host
}
function Open-It {
    & cmd /c "`"$here\watch-install.bat`""
    $script:window = Wait-For 'the window' { $A::RootElement.FindFirst('Children', (New-Object Windows.Automation.PropertyCondition $A::NameProperty, 'TuneLink for your watch')) }
}
function Part($id) { $window.FindFirst('Descendants', (New-Object Windows.Automation.PropertyCondition $A::AutomationIdProperty, $id)) }
function Says($id) { $p = Part $id; if ($p) { $p.Current.Name } }
function Type-In($id, $text) { (Part $id).GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern).SetValue($text) }
function Press-Go { (Part 'Go').GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke() }
function Close-It { $window.GetCurrentPattern([Windows.Automation.WindowPattern]::Pattern).Close(); Start-Sleep 2 }

$env:TUNELINK_ADB = "$here\adb.bat"
Open-It
Wait-For 'the steps' { (Says 'Status') -match '^Ready' } | Out-Null
Save-Picture 'steps'
Type-In 'Address' 'nonsense'; Type-In 'Code' '654321'
Start-Sleep 1
if ((Part 'Go').Current.IsEnabled) { throw 'it takes nonsense' }
Type-In 'Address' ' 10.0.0.5:1111 '
Wait-For 'the button' { (Part 'Go').Current.IsEnabled } | Out-Null
Press-Go
Wait-For 'the wrong code' { (Says 'Problem') -match 'wrong code' } | Out-Null
Save-Picture 'wrong'
Type-In 'Address' '10.0.0.5:1112'; Type-In 'Code' '123 456'
Wait-For 'the button' { (Part 'Go').Current.IsEnabled } | Out-Null
Press-Go
Wait-For 'the other port' { (Says 'Status') -match 'One more number' } | Out-Null
Save-Picture 'port'
Type-In 'Address' '10.0.0.5:2222'
Wait-For 'the button' { (Part 'Go').Current.IsEnabled } | Out-Null
Press-Go
Wait-For 'the installing' { (Says 'Status') -match '^Installing' } | Out-Null
Wait-For 'the end' { (Says 'Status') -match 'is on your watch' } | Out-Null
Save-Picture 'done'
Get-Content $log | Write-Host
$last = Get-Content $log | Where-Object { $_ -match ' install ' }
if ($last -notmatch '^-s "10\.0\.0\.5:2222" install -r ".*TuneLink-watch-0\.7\.0\.apk"') { throw "installed on: $last" }
Close-It

# For real: Google's adb and GitHub's releases.
Remove-Item Env:TUNELINK_ADB, "$here\TuneLink-watch-0.7.0.apk"
Open-It
Wait-For 'the downloads' { Write-Host (Says 'Status'); (Says 'Status') -match '^Ready' } 240 | Out-Null
if (-not (Test-Path "$env:TEMP\TuneLink-watch\platform-tools\adb.exe")) { throw 'no adb' }
if (-not (Get-ChildItem "$env:TEMP\TuneLink-watch\TuneLink-watch-*.apk")) { throw 'no app' }
Close-It
Start-Sleep 3
if (Get-Process adb -ErrorAction SilentlyContinue) { throw 'adb is still running' }
Write-Host 'Everything worked.'
