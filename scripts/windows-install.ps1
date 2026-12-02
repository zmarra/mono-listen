# Set up the Mono-Listen server on Windows (run from an admin PowerShell, or over SSH as an admin).
#  - starts at boot (scheduled task, runs whether or not you're signed in), restarts if it crashes
#  - opens port 8737 only to Tailscale addresses
#  - never sleeps on the charger, even with the lid closed
$ErrorActionPreference = "Stop"
$app = Split-Path -Parent $PSScriptRoot
$py = Join-Path $app ".venv\Scripts\python.exe"
$dataLine = Get-Content (Join-Path $app ".env") | Where-Object { $_ -like "MONOLISTEN_DATA=*" } | Select-Object -First 1
$data = if ($dataLine) { $dataLine.Substring(16) } else { Join-Path $env:USERPROFILE "MonoListen-data" }
New-Item -ItemType Directory -Force $data | Out-Null
$log = Join-Path $data "task.log"

$action = New-ScheduledTaskAction -Execute "cmd.exe" `
  -Argument "/c `"`"$py`" -m monolisten.server >> `"$log`" 2>&1`"" -WorkingDirectory $app
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId (whoami) -LogonType S4U -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
Register-ScheduledTask -TaskName "Mono-Listen server" -Action $action -Trigger $trigger `
  -Principal $principal -Settings $settings -Force | Out-Null

if (-not (Get-NetFirewallRule -DisplayName "Mono-Listen (Tailscale only)" -ErrorAction SilentlyContinue)) {
  New-NetFirewallRule -DisplayName "Mono-Listen (Tailscale only)" -Direction Inbound -Protocol TCP `
    -LocalPort 8737 -RemoteAddress 100.64.0.0/10 -Action Allow | Out-Null
}

powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0   # lid closed on AC: do nothing
powercfg /setactive SCHEME_CURRENT

Start-ScheduledTask -TaskName "Mono-Listen server"
"Installed. Log: $log"
