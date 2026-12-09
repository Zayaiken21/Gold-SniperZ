# One-time setup for the Gold SniperZ backend on this Windows PC.
# Run from PowerShell:  powershell -ExecutionPolicy Bypass -File .\host\setup.ps1
$ErrorActionPreference = "Stop"
$backend = Split-Path -Parent $PSScriptRoot
Set-Location $backend

# Runs a program and stops the script if it fails. (PowerShell does not stop on
# failures from native programs by itself, which is why this check is needed.)
function Invoke-Checked {
    param([string]$Exe, [string[]]$ArgList)
    & $Exe @ArgList
    if ($LASTEXITCODE -ne 0) { throw "Failed ($LASTEXITCODE): $Exe $($ArgList -join ' ')" }
}

# 1. Find Python 3.11.
if (Get-Command py -ErrorAction SilentlyContinue) {
    $pyExe = "py"; $pyArgs = @("-3.11")
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $pyExe = "python"; $pyArgs = @()
} else {
    throw "Python 3.11 not found. Install it from python.org and tick 'Add Python to PATH'."
}

# 2. Virtual environment. Recreated if it exists but has no working pip.
$venvPython = Join-Path $backend ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Invoke-Checked $pyExe ($pyArgs + @("-m", "venv", ".venv"))
}
& $venvPython -m pip --version *> $null
if ($LASTEXITCODE -ne 0) {
    Invoke-Checked $venvPython @("-m", "ensurepip", "--upgrade")
}

# 3. Packages. Any failure stops the script here.
Invoke-Checked $venvPython @("-m", "pip", "install", "--upgrade", "pip")
Invoke-Checked $venvPython @("-m", "pip", "install", "-r", "requirements.txt")
Invoke-Checked $venvPython @("-m", "pip", "install", "-r", "requirements-mt5.txt")

# 4. Config file, created from the template if missing.
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    $token = (& $venvPython -c "import secrets;print(secrets.token_urlsafe(32))").Trim()
    (Get-Content ".env") -replace "^NT369_API_TOKEN=.*", "NT369_API_TOKEN=$token" | Set-Content ".env" -Encoding ascii
    Write-Host "Created backend\.env with a new NT369_API_TOKEN." -ForegroundColor Green
    Write-Host "Open backend\.env and set NT369_ALLOWED_LOGINS to your MT5 account number." -ForegroundColor Yellow
} else {
    Write-Host "backend\.env already exists; left unchanged." -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Setup done. Next: install Tailscale (see HOSTING.md), then run .\host\install-autostart.ps1" -ForegroundColor Green
