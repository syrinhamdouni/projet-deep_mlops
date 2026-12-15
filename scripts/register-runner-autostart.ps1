<#
.SYNOPSIS
  Starts the self-hosted GitHub Actions runner automatically at Windows sign-in.

.DESCRIPTION
  The CD workflow deploys Staging/Production on the self-hosted runner (labels
  self-hosted, Windows, X64). When the runner is started by hand with run.cmd it
  stops after every reboot or crash and deploy jobs stay "Waiting for a runner".

  This registers a scheduled task that runs run.cmd at sign-in of the current user.
  A user task (not a Windows service) is used on purpose: Docker Desktop and the
  project's venv belong to this user, and a service running as NETWORK SERVICE
  cannot reach them.

  Docker Desktop must also start at sign-in (Docker Desktop > Settings > General >
  "Start Docker Desktop when you sign in").

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\register-runner-autostart.ps1
  powershell -ExecutionPolicy Bypass -File scripts\register-runner-autostart.ps1 -Unregister
#>
param(
    [string]$RunnerDir = "C:\actions-runner",
    [string]$TaskName = "GitHub Actions Runner (FarmPulse)",
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Scheduled task '$TaskName' removed."
    return
}

$runCmd = Join-Path $RunnerDir "run.cmd"
if (-not (Test-Path $runCmd)) { throw "Runner not found: $runCmd" }
if (-not (Test-Path (Join-Path $RunnerDir ".runner"))) { throw "Runner in $RunnerDir is not configured (.runner missing)." }

$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $runCmd -WorkingDirectory $RunnerDir
# Delay so Docker Desktop and the network are up before jobs are accepted.
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = "PT1M"
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal `
    -Description "Starts the FarmPulse self-hosted GitHub Actions runner ($RunnerDir) at sign-in." -Force | Out-Null

Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State
Write-Host "Registered. The runner will start at next sign-in; start it now with: Start-ScheduledTask -TaskName '$TaskName'"
