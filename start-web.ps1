param([switch]$Build, [switch]$InstallV1)
$ErrorActionPreference = "Stop"
if ($Build -or !(Test-Path "$PSScriptRoot\frontend\dist\index.html")) {
    Push-Location "$PSScriptRoot\frontend"
    try {
        npm.cmd ci --no-audit --no-fund
        if ($LASTEXITCODE) { throw "npm ci failed" }
        npm.cmd run build
        if ($LASTEXITCODE) { throw "frontend build failed" }
    } finally { Pop-Location }
}
Write-Host "http://127.0.0.1:8788  |  invitation & mailbox: $env:LOCALAPPDATA\LocalClipScribeWeb"
$options = @()
if ($InstallV1) { $options += '--install-v1' }
& "$PSScriptRoot\backend\.venv\Scripts\python.exe" "$PSScriptRoot\backend\start_web.py" @options
exit $LASTEXITCODE
