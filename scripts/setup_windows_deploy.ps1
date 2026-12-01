# Run as Administrator on Windows to deploy SmartPrint Kiosk for LAN Mobile QR + Boot Auto-Start
param(
    [int]$Port = 8000,
    [string]$TaskName = "SmartPrintKioskServer"
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
$StartScript = Join-Path $RootDir "scripts\start_kiosk.ps1"

Write-Host "1. Adding Windows Firewall inbound rule for TCP port $Port (Private profile)..."
netsh advfirewall firewall delete rule name="SmartPrint Kiosk Port $Port" 2>$null | Out-Null
netsh advfirewall firewall add rule name="SmartPrint Kiosk Port $Port" dir=in action=allow protocol=TCP localport=$Port profile=private | Out-Null

Write-Host "2. Registering Windows Scheduled Task '$TaskName' to start at boot..."
$Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$StartScript`""
$Trigger = New-ScheduledTaskTrigger -AtStartup
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -User "SYSTEM" -RunLevel Highest -Force | Out-Null

Write-Host "Deployment configured!"
Write-Host "- Backend auto-starts on boot as SYSTEM on 0.0.0.0:$Port"
Write-Host "- Next: Configure Windows Assigned Access (Edge --kiosk http://127.0.0.1:$Port/) per docs\WINDOWS_DEPLOYMENT.md"
