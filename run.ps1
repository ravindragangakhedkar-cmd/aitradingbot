$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

if (-not (Test-Path ".venv\\Scripts\\python.exe")) {
    Write-Host "Creating Python virtual environment..."
    py -3 -m venv .venv
}
$Python = Join-Path $ProjectRoot ".venv\\Scripts\\python.exe"
Write-Host "Installing project dependencies..."
& $Python -m pip install --upgrade pip
& $Python -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }

if (-not $env:FYERS_CLIENT_ID) { $env:FYERS_CLIENT_ID = Read-Host "FYERS App ID" }
if (-not $env:FYERS_SECRET_KEY) {
    $secure = Read-Host "FYERS App Secret" -AsSecureString
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { $env:FYERS_SECRET_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}
if (-not $env:FYERS_REDIRECT_URI) {
    $env:FYERS_REDIRECT_URI = Read-Host "Exact FYERS registered redirect URI"
}
if (-not $env:APP_SECRET_KEY) {
    $env:APP_SECRET_KEY = (& $Python -c "import secrets; print(secrets.token_urlsafe(48))").Trim()
}
if (-not $env:LIVE_ORDERS_ENABLED) { $env:LIVE_ORDERS_ENABLED = "false" }

Write-Host "Starting AI Trading Bot on http://127.0.0.1:8000"
& $Python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
