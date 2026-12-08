# Registers the backend to start automatically every time you sign in to Windows.
# Run once from PowerShell inside the backend folder:  .\host\install-autostart.ps1
$ErrorActionPreference = "Stop"
$script = Join-Path $PSScriptRoot "start-backend.ps1"

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName "GoldSniperZ Host" -Action $action -Trigger $trigger `
    -Settings $settings -Description "Gold SniperZ backend and Tailscale Funnel" -Force | Out-Null
Start-ScheduledTask -TaskName "GoldSniperZ Host"
Write-Host "Installed. The backend now starts every time you sign in." -ForegroundColor Green
Write-Host "Log file: $(Join-Path $PSScriptRoot 'host.log')"
