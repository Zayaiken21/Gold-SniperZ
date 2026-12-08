# Starts the Gold SniperZ backend and publishes it through Tailscale Funnel.
# Started automatically at logon by install-autostart.ps1. Also safe to run by hand.
$ErrorActionPreference = "Continue"
$backend = Split-Path -Parent $PSScriptRoot
$log = Join-Path $PSScriptRoot "host.log"
function Log($msg) { "$(Get-Date -Format s) $msg" | Add-Content -Path $log }

Set-Location $backend
$python = Join-Path $backend ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { Log "No .venv found. Run host\setup.ps1 first."; exit 1 }

# Publish port 8000 through Funnel. Waits briefly for Tailscale to be ready after logon.
$tailscale = Join-Path $env:ProgramFiles "Tailscale\tailscale.exe"
if (Test-Path $tailscale) {
    Start-Sleep -Seconds 20
    Log "funnel: enabling public HTTPS for port 8000"
    & $tailscale funnel --bg 8000 *>> $log
} else {
    Log "Tailscale is not installed; the backend runs locally only."
}

# Run the backend and restart it if it stops.
while ($true) {
    Log "backend: starting"
    & $python -m uvicorn goldsniperz.app:get_app --factory --host 127.0.0.1 --port 8000 *>> $log
    Log "backend: stopped, restarting in 10 seconds"
    Start-Sleep -Seconds 10
}
