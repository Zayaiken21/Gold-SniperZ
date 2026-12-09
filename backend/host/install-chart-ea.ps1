# Installs and compiles the MT5 chart controller EA in your MT5 data folder.
# Run it once, and again after each update of GoldSniperZ_Chart.mq5. It only writes inside
# your MT5 data folder (under %APPDATA%\MetaQuotes\Terminal) and the backend folder.
param([string]$DataDir = "")
$ErrorActionPreference = "Stop"
$backend = Split-Path -Parent $PSScriptRoot

# 1. Read MT5_PATH from backend\.env to find the terminal and MetaEditor.
$envFile = Join-Path $backend ".env"
$mt5Path = $null
if (Test-Path $envFile) {
    $line = Select-String -Path $envFile -Pattern '^MT5_PATH=' | Select-Object -First 1
    if ($line) { $mt5Path = ($line.Line -replace '^MT5_PATH=', '').Trim().Trim('"') }
}
if (-not $mt5Path -or -not (Test-Path $mt5Path)) {
    throw "MT5_PATH in backend\.env must point to terminal64.exe (for example C:\Program Files\MetaTrader 5\terminal64.exe)."
}
$mt5Dir = Split-Path -Parent $mt5Path
$metaeditor = Join-Path $mt5Dir "metaeditor64.exe"
if (-not (Test-Path $metaeditor)) { throw "MetaEditor was not found next to the terminal: $metaeditor" }

# 2. Find this terminal's data folder. If the search misses it, pass it with -DataDir.
if (-not $DataDir) {
    $root = Join-Path $env:APPDATA "MetaQuotes\Terminal"
    $match = Get-ChildItem $root -Directory -ErrorAction SilentlyContinue | Where-Object {
        $origin = Join-Path $_.FullName "origin.txt"
        (Test-Path $origin) -and ((Get-Content $origin -Raw).Trim() -ieq $mt5Dir.Trim())
    } | Select-Object -First 1
    if ($match) { $DataDir = $match.FullName }
}
if (-not $DataDir -or -not (Test-Path (Join-Path $DataDir "MQL5"))) {
    throw "Could not find the MT5 data folder. In MT5 choose File > Open Data Folder, then run: powershell -ExecutionPolicy Bypass -File .\host\install-chart-ea.ps1 -DataDir `"<that folder>`""
}
Write-Host "MT5 data folder: $DataDir"

# 3. Copy the EA into MQL5\Experts and remove the Windows 'downloaded from internet' block.
$experts = Join-Path $DataDir "MQL5\Experts"
New-Item -ItemType Directory -Force -Path $experts | Out-Null
$src = Join-Path $backend "ea\GoldSniperZ_Chart.mq5"
$dest = Join-Path $experts "GoldSniperZ_Chart.mq5"
Copy-Item $src $dest -Force
Unblock-File $dest
Write-Host "Copied EA to $dest"

# 4. Compile it with MetaEditor and check the log.
$log = Join-Path $PSScriptRoot "chart-ea-compile.log"
& $metaeditor "/compile:`"$dest`"" "/log:`"$log`"" | Out-Null
$ex5 = [System.IO.Path]::ChangeExtension($dest, ".ex5")
if (-not (Test-Path $ex5)) {
    Write-Host "Compile failed. Errors are in $log" -ForegroundColor Red
    exit 1
}
Write-Host "Compiled: $ex5" -ForegroundColor Green

# 5. Optional default template: new charts open with the EA attached.
$tpl = Join-Path $backend "ea\GoldSniperZ_default.tpl"
if (Test-Path $tpl) {
    $templates = Join-Path $DataDir "MQL5\Profiles\Templates"
    New-Item -ItemType Directory -Force -Path $templates | Out-Null
    Copy-Item $tpl (Join-Path $templates "default.tpl") -Force
    Write-Host "Installed default template. New charts will load the EA."
}
Write-Host "Restart MT5 once. Then attach the EA to a chart if it is not already there."
