param(
    [string]$ListenHost = "0.0.0.0",
    [int]$Port = 8000
)

# Start SmartPrint Kiosk Backend (serves built frontend + API on LAN + localhost)
$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $RootDir "backend"
$PythonExe = Join-Path $BackendDir ".venv\Scripts\python.exe"

if (-not (Test-Path $PythonExe)) {
    Write-Error "Python virtual environment not found at $PythonExe. Run setup first."
}

Push-Location $BackendDir
try {
    & $PythonExe -m app.cli init-db
    & $PythonExe -m uvicorn app.main:app --host $ListenHost --port $Port
} finally {
    Pop-Location
}
