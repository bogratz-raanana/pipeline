<#
.SYNOPSIS
  Stops and removes the Task Scheduler task created by install_task.ps1.
#>
param([string]$TaskName = "ShiurPipeline")

$ErrorActionPreference = "Stop"

if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
    Write-Host "No task named '$TaskName'."
    exit 0
}
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Removed task '$TaskName'. Your data folder and database are untouched."
