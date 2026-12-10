# Starts the Gold SniperZ backend and publishes it through Tailscale Funnel.
# Started automatically at logon by install-autostart.ps1. Also safe to run by hand.
$ErrorActionPreference = "Continue"
$backend = Split-Path -Parent $PSScriptRoot
$log = Join-Path $PSScriptRoot "host.log"
function Log($msg) { "$(Get-Date -Format s) $msg" | Add-Content -Path $log }

Set-Location $backend
$python = Join-Path $backend ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { Log "No .venv found. Run host\setup.ps1 first."; exit 1 }

# Update the code from GitHub before starting. The repo holds the code only; backend\.env, the database and
# .venv are not in the repo, so a pull never touches them. If there is no network, the code already here runs.
$repo = Split-Path -Parent $backend
if (Test-Path (Join-Path $repo ".git")) {
    if (Get-Command git -ErrorAction SilentlyContinue) {
        $pull = & git -C $repo pull --ff-only 2>&1
        Log "git pull: $($pull -join ' ')"
    } else {
        Log "git is not installed, so the code on this PC is not updated. Install Git for Windows."
    }
} else {
    Log "C:\GoldSniperZ is not a git clone, so it is not updated from GitHub. See backend\HOSTING.md."
}
& $python -m pip install -q -r (Join-Path $backend "requirements.txt") *>> $log
Log "requirements: checked"

# Stop any backend left running from an earlier start. Ending the task stops this script but not
# the backend it started, and that leftover would keep port 8000 and block the new one.
Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
    Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue
    Log "stopped old backend process $($_.OwningProcess) that was using port 8000"
}
Start-Sleep -Seconds 2

# Publish port 8000 through Funnel. Waits briefly for Tailscale to be ready after logon.
$tailscale = Join-Path $env:ProgramFiles "Tailscale\tailscale.exe"
if (Test-Path $tailscale) {
    Start-Sleep -Seconds 20
    Log "funnel: enabling public HTTPS for port 8000"
    & $tailscale funnel --bg 8000 *>> $log
} else {
    Log "Tailscale is not installed; the backend runs locally only."
}

# Open MetaTrader 5 if it is not already running. MT5_PATH comes from backend\.env.
$envFile = Join-Path $backend ".env"
$mt5Path = $null
if (Test-Path $envFile) {
    $line = Select-String -Path $envFile -Pattern '^MT5_PATH=' | Select-Object -First 1
    if ($line) { $mt5Path = ($line.Line -replace '^MT5_PATH=', '').Trim().Trim('"') }
}
if ($mt5Path -and (Test-Path $mt5Path)) {
    if (Get-Process -Name terminal64 -ErrorAction SilentlyContinue) {
        Log "mt5: already running"
    } else {
        Start-Process -FilePath $mt5Path
        Log "mt5: opened $mt5Path (log in if the login window appears)"
    }
} else {
    Log "mt5: MT5_PATH is not set in backend\.env or the file was not found. Open MT5 by hand."
}

# Run the backend and restart it if it stops.
while ($true) {
    Log "backend: starting"
    & $python -m uvicorn goldsniperz.app:get_app --factory --host 127.0.0.1 --port 8000 *>> $log
    Log "backend: stopped, restarting in 10 seconds"
    Start-Sleep -Seconds 10
}
