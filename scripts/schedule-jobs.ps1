<#
.SYNOPSIS
  Registers the Ops Agent nightly job (M5) in Windows Task Scheduler, for the local-first POC.

.DESCRIPTION
  Runs `uv run opsagent jobs run drift-nightly` from this repo every night at 02:00 local
  time: the drift and compliance scan (one GitHub issue per finding), then fix runs for the
  findings the policy lets the agent fix on its own. "Run as soon as possible after a missed
  start" is on, so a night the PC was off runs when it next starts. Docker Desktop must be
  running (the scan and fix runs use the sandbox container). Output goes to
  .opsagent/logs/drift-nightly-<date>.log.

  Remove it with:  Unregister-ScheduledTask -TaskName "Ops Agent drift-nightly"

.EXAMPLE
  pwsh scripts/schedule-jobs.ps1              # 02:00
  pwsh scripts/schedule-jobs.ps1 -At 03:30
#>
param(
  [string]$At = "02:00",
  [string]$TaskName = "Ops Agent drift-nightly"
)
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$uv = (Get-Command uv -ErrorAction Stop).Source
New-Item -ItemType Directory -Force (Join-Path $repo ".opsagent\logs") | Out-Null

$command = "Set-Location '$repo'; " +
  "`$log = '.opsagent\logs\drift-nightly-' + (Get-Date -Format yyyyMMdd) + '.log'; " +
  "& '$uv' run opsagent jobs run drift-nightly *> `$log"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -Command `"$command`"" `
  -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 3) `
  -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
  -Description "Ops Agent: nightly drift and compliance scan, then fix runs (M5)" -Force | Out-Null
Write-Host "Registered '$TaskName' daily at $At (runs late if the PC was off). Logs: $repo\.opsagent\logs"
