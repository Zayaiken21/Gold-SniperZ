# One-time setup for the Gold SniperZ backend on this Windows PC.
# Run from PowerShell inside the backend folder:  .\host\setup.ps1
$ErrorActionPreference = "Stop"
$backend = Split-Path -Parent $PSScriptRoot
Set-Location $backend

# 1. Python 3.11 must exist.
$py = $null
if (Get-Command py -ErrorAction SilentlyContinue) { $py = "py -3.11" }
if (-not $py -and (Get-Command python -ErrorAction SilentlyContinue)) { $py = "python" }
if (-not $py) { throw "Python 3.11 not found. Install it from python.org and tick 'Add Python to PATH'." }

# 2. Virtual environment and packages.
if (-not (Test-Path ".venv")) { Invoke-Expression "$py -m venv .venv" }
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv\Scripts\python.exe -m pip install -r requirements-mt5.txt

# 3. Config file, created from the template if missing.
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    $token = & .\.venv\Scripts\python.exe -c "import secrets;print(secrets.token_urlsafe(32))"
    (Get-Content ".env") -replace "^NT369_API_TOKEN=.*", "NT369_API_TOKEN=$token" | Set-Content ".env"
    Write-Host "Created backend\.env with a new NT369_API_TOKEN." -ForegroundColor Green
    Write-Host "Open backend\.env and set NT369_ALLOWED_LOGINS to your MT5 account number." -ForegroundColor Yellow
} else {
    Write-Host "backend\.env already exists; left unchanged." -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Setup done. Next: install Tailscale (see HOSTING.md), then run .\host\install-autostart.ps1" -ForegroundColor Green
