<#
.SYNOPSIS
  Registers the Ops Agent feedback loop jobs (M5) in Windows Task Scheduler, for the
  local-first POC.

.DESCRIPTION
  Two tasks, each running `uv run opsagent jobs run <job>` from this repo:
    Ops Agent drift-nightly  daily at 02:00 local time: the drift and compliance scan (one
                             GitHub issue per finding), then fix runs for the findings the
                             policy lets the agent fix on its own.
    Ops Agent alert-triage   every 10 minutes: fired Azure Monitor alerts on workload
                             resource groups become issues with a triage comment, and a fix
                             run when the cause is in the workload's Bicep (dev and test).
  "Run as soon as possible after a missed start" is on, so a night the PC was off runs when
  it next starts; alerts wait in Resource Graph for 30 days. Docker Desktop must be running
  (the scan and fix runs use the sandbox container). Output goes to
  .opsagent/logs/<job>-<date>.log.

  Remove them with:  Unregister-ScheduledTask -TaskName "Ops Agent *"

.EXAMPLE
  pwsh scripts/schedule-jobs.ps1                       # both jobs
  pwsh scripts/schedule-jobs.ps1 -At 03:30 -AlertEveryMinutes 15
  pwsh scripts/schedule-jobs.ps1 -Jobs drift-nightly
#>
param(
  [string]$At = "02:00",
  [int]$AlertEveryMinutes = 10,
  [string[]]$Jobs = @("drift-nightly", "alert-triage")
)
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$uv = (Get-Command uv -ErrorAction Stop).Source
New-Item -ItemType Directory -Force (Join-Path $repo ".opsagent\logs") | Out-Null

function Register-Job([string]$Job, $Trigger, [int]$LimitHours) {
  $command = "Set-Location '$repo'; " +
    "`$log = '.opsagent\logs\$Job-' + (Get-Date -Format yyyyMMdd) + '.log'; " +
    "& '$uv' run opsagent jobs run $Job *>> `$log"
  $action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -Command `"$command`"" `
    -WorkingDirectory $repo
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours $LimitHours) -MultipleInstances IgnoreNew
  Register-ScheduledTask -TaskName "Ops Agent $Job" -Action $action -Trigger $Trigger `
    -Settings $settings -Description "Ops Agent feedback loop (M5): opsagent jobs run $Job" `
    -Force | Out-Null
  Write-Host "Registered 'Ops Agent $Job'"
}

if ($Jobs -contains "drift-nightly") {
  Register-Job "drift-nightly" (New-ScheduledTaskTrigger -Daily -At $At) 3
}
if ($Jobs -contains "alert-triage") {
  $every = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $AlertEveryMinutes)
  Register-Job "alert-triage" $every 2
}
Write-Host "Logs: $repo\.opsagent\logs"
