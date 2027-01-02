# tools/alerts_watch/install.ps1 — install the private M3 alerts watcher on THIS Windows device.
#
#   powershell -ExecutionPolicy Bypass -File tools\alerts_watch\install.ps1
#
# 1. Copies watch.py to %LOCALAPPDATA%\forecast_tool_alerts (independent of the repo folder)
# 2. Creates a small venv there with psycopg + keyring
# 3. Asks for this device's read-only DSN (stored in Windows Credential Manager)
# 4. Registers a Task Scheduler job for the current user: every 15 minutes while logged on
#
# Uninstall: powershell -ExecutionPolicy Bypass -File tools\alerts_watch\install.ps1 -Uninstall

param([switch]$Uninstall)
$ErrorActionPreference = 'Stop'
$Home_ = Join-Path $env:LOCALAPPDATA 'forecast_tool_alerts'
$Task = 'ForecastToolAlerts'
$Venv = Join-Path $Home_ 'venv'

if ($Uninstall) {
    if (Test-Path "$Venv\Scripts\python.exe") { & "$Venv\Scripts\python.exe" "$Home_\watch.py" forget }
    Unregister-ScheduledTask -TaskName $Task -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force $Home_ -ErrorAction SilentlyContinue
    Write-Host "Uninstalled."
    exit 0
}

New-Item -ItemType Directory -Force $Home_ | Out-Null
Copy-Item (Join-Path $PSScriptRoot 'watch.py') $Home_ -Force
Copy-Item (Join-Path $PSScriptRoot 'requirements.txt') $Home_ -Force

$py = (Get-Command py -ErrorAction SilentlyContinue)
if ($py) { & py -3 -m venv $Venv } else { & python -m venv $Venv }
& "$Venv\Scripts\python.exe" -m pip install -q --upgrade pip
& "$Venv\Scripts\python.exe" -m pip install -q -r "$Home_\requirements.txt"

& "$Venv\Scripts\python.exe" "$Home_\watch.py" setup
if ($LASTEXITCODE -ne 0) { throw "setup failed" }

$action = New-ScheduledTaskAction -Execute "$Venv\Scripts\pythonw.exe" -Argument "`"$Home_\watch.py`" poll" -WorkingDirectory $Home_
$every = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
$logon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries `
            -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $Task -Action $action -Trigger $every, $logon -Settings $settings `
    -Principal $principal -Description 'Private M3 paper-trading alerts (read-only)' -Force | Out-Null

& "$Venv\Scripts\python.exe" "$Home_\watch.py" test
Write-Host "Installed. Alerts are polled every 15 minutes while you are logged on. Log: $Home_\alerts.log"
