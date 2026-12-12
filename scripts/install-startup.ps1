<#
.SYNOPSIS
  Start Minuit at login, and restart it if it stops (docs/design.md, Startup).

.DESCRIPTION
  Registers a Task Scheduler task named "Minuit" that runs `uv run minuit` in
  this repo when you log on, under your own account, so bd sees your PATH,
  configuration and repos, with no window. The task runs
  scripts\run-minuit.ps1, which keeps uv and every process it starts in one
  job, so stopping the task (Stop-ScheduledTask -TaskName Minuit) stops Minuit
  too, and which starts Minuit again if it exits. Run this again after changing it; it
  replaces the task. Run it yourself in PowerShell. A first install needs no
  administrator rights, and the task always runs as you without them; but if
  the task was first created from an administrator window, replacing it must
  be done from one too (otherwise: "Access is denied", 0x80070005):

      powershell -ExecutionPolicy Bypass -File scripts\install-startup.ps1

  To remove the task:

      powershell -ExecutionPolicy Bypass -File scripts\install-startup.ps1 -Remove
#>
param([switch]$Remove)

$ErrorActionPreference = "Stop"
$name = "Minuit"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    Write-Host "Removed the $name task."
    return
}

$repo = Split-Path -Parent $PSScriptRoot
$null = (Get-Command uv -ErrorAction Stop)  # the launcher needs uv on PATH
$launcher = Join-Path $PSScriptRoot "run-minuit.ps1"
$powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
# conhost --headless gives PowerShell a console with no window. Without it,
# Windows 11 opens console programs in Windows Terminal, which ignores
# -WindowStyle Hidden, and closing that window ended Minuit.
$conhost = Join-Path $env:SystemRoot "System32\conhost.exe"
$user = "$env:USERDOMAIN\$env:USERNAME"

$action = New-ScheduledTaskAction -Execute $conhost `
    -Argument "--headless `"$powershell`" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$launcher`"" `
    -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew -Hidden
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Minuit: live read-only view of beads trackers ($repo)" -Force | Out-Null
Write-Host "Registered the $name task: runs '$launcher' (uv run minuit) in $repo at logon."
Write-Host "Start it now with: Start-ScheduledTask -TaskName $name"
