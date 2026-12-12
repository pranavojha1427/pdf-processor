param(
    [int]$Port = 8000,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$PyExe = Join-Path $Root "backend\.venv\Scripts\python.exe"
if (-not (Test-Path $PyExe)) {
    Write-Host "Creating virtual environment with pre-installed packages..." -ForegroundColor Cyan
    python -m venv --system-site-packages "backend\.venv"
}

$Url = "http://127.0.0.1:$Port"
Write-Host ""
Write-Host "Starting FreePDF Studio at $Url" -ForegroundColor Green
Write-Host "Press Ctrl+C to stop the server." -ForegroundColor DarkGray
Write-Host ""

if (-not $NoBrowser) {
    Start-Job -ScriptBlock {
        param($TargetUrl)
        Start-Sleep -Seconds 2
        Start-Process $TargetUrl
    } -ArgumentList $Url | Out-Null
}

& $PyExe -m uvicorn backend.app.main:app --host 127.0.0.1 --port $Port
