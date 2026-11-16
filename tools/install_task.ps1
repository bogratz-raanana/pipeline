<#
.SYNOPSIS
  Registers a Task Scheduler task that runs `shiur service` at logon of the current user.

.DESCRIPTION
  - Starts at logon of this user (not as a Windows service: a service runs in session 0, where the
    user's credential store and toast notifications are not available).
  - Restarts after a failure every minute, up to 999 times.
  - No execution time limit; keeps running on battery.
  - Runs in the project's virtual environment (`uv sync` creates it) with pythonw.exe, so no
    console window stays open.
  Remove it again with tools\remove_task.ps1.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\install_task.ps1
  powershell -ExecutionPolicy Bypass -File tools\install_task.ps1 -ConfigPath C:\shiur\config.toml
#>
param(
    [string]$ProjectDir = (Split-Path -Parent $PSScriptRoot),
    [string]$ConfigPath = "",
    [string]$TaskName = "ShiurPipeline"
)

$ErrorActionPreference = "Stop"

$pythonw = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) {
    throw "No virtual environment at $pythonw. Run `uv sync` in $ProjectDir first."
}

$arguments = "-m shiur"
if ($ConfigPath) { $arguments += " --config `"$ConfigPath`"" }
$arguments += " service --production"

$action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $ProjectDir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force | Out-Null

Write-Host "Registered task '$TaskName'. It starts at your next logon."
Write-Host "Start it now with:  Start-ScheduledTask -TaskName $TaskName"
