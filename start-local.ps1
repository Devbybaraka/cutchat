# CutChat: set up and start the API, the render worker and the web UI locally.
# Usage:  powershell -ExecutionPolicy Bypass -File .\start-local.ps1
# or just double-click start-local.bat.

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

function Fail($message) {
    Write-Host ""
    Write-Host $message -ForegroundColor Red
    exit 1
}

# ---------------------------------------------------------------- Python + venv
$pythonExe = $null
$pythonArgs = @()
if (Get-Command python -ErrorAction SilentlyContinue) {
    $pythonExe = 'python'
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $pythonExe = 'py'
    $pythonArgs = @('-3')
}
if (-not $pythonExe) {
    Fail "Python 3.11+ was not found. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then run this again."
}

$venvDir = Join-Path $root 'backend\.venv'
$venvPython = Join-Path $venvDir 'Scripts\python.exe'
if (-not (Test-Path $venvPython)) {
    Write-Host "[setup] creating backend\.venv ..." -ForegroundColor Cyan
    & $pythonExe @pythonArgs -m venv $venvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPython)) {
        Fail "Could not create the virtual environment in backend\.venv."
    }
}

# ------------------------------------------------------------- Python packages
Write-Host "[setup] checking Python dependencies ..." -ForegroundColor Cyan
& $venvPython -c "import fastapi, uvicorn, sqlalchemy, aiosqlite, pydantic_settings, multipart, httpx" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[setup] installing backend/requirements.txt ..." -ForegroundColor Cyan
    & $venvPython -m pip install --disable-pip-version-check -r (Join-Path $root 'backend\requirements.txt')
    if ($LASTEXITCODE -ne 0) {
        Fail "pip install failed. Check your internet connection and that Python is 3.11 or newer."
    }
}

# ------------------------------------------------------------------- env files
& $venvPython (Join-Path $root 'backend\scripts\bootstrap_env.py')
if ($LASTEXITCODE -ne 0) { Fail "Could not create backend\.env / frontend\.env.local." }

# ---------------------------------------------------------------- Node + deps
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    Fail "Node.js 20+ was not found. Install it from https://nodejs.org, then run this again."
}
if (-not (Test-Path (Join-Path $root 'frontend\node_modules'))) {
    Write-Host "[setup] installing frontend packages (npm install) ..." -ForegroundColor Cyan
    Push-Location (Join-Path $root 'frontend')
    & npm install
    $npmExit = $LASTEXITCODE
    Pop-Location
    if ($npmExit -ne 0) { Fail "npm install failed." }
}

# -------------------------------------------------------------------- start up
$backend = Join-Path $root 'backend'
$frontend = Join-Path $root 'frontend'

Write-Host "[run] starting the API, the render worker and the web UI ..." -ForegroundColor Green
Start-Process -FilePath $venvPython `
    -ArgumentList '-m', 'uvicorn', 'app.main:app', '--reload', '--port', '8000' `
    -WorkingDirectory $backend | Out-Null
Start-Sleep -Milliseconds 800
Start-Process -FilePath $venvPython `
    -ArgumentList '-m', 'app.worker' `
    -WorkingDirectory $backend | Out-Null
Start-Process -FilePath 'npm.cmd' `
    -ArgumentList 'run', 'dev' `
    -WorkingDirectory $frontend | Out-Null

Write-Host ""
Write-Host "CutChat is starting in three windows:" -ForegroundColor Green
Write-Host "  API      http://127.0.0.1:8000/api/health   (interactive docs: /docs)"
Write-Host "  Web      http://localhost:3000"
Write-Host "  Worker   turns queued edits into MP4s"
Write-Host ""
Write-Host "Database: SQLite at backend\cutchat.db unless DATABASE_URL says otherwise."
Write-Host "Captions/filler removal need the optional extra (one-off, ~1 GB):"
Write-Host "  backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-optional.txt"
Write-Host ""
Write-Host "Close the three windows to stop everything."
