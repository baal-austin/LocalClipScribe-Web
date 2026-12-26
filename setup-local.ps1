# New Windows CPU installations only. Never migrate an existing user profile.
param([string]$Python = "python", [switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$profileRoot = Join-Path $env:LOCALAPPDATA LocalClipScribeWeb
$pg = if ($env:PG_BIN) { $env:PG_BIN } else { 'C:\Program Files\PostgreSQL\18\bin' }
foreach ($command in @($Python, 'node.exe','npm.cmd','ffprobe.exe','ffmpeg.exe')) {
    Get-Command $command -ErrorAction Stop | Out-Null
}
foreach ($binary in @('initdb.exe','pg_ctl.exe')) {
    if (!(Test-Path -LiteralPath (Join-Path $pg $binary))) {throw "Set PG_BIN to the PostgreSQL 18 bin directory."}
}
& $Python -c "import sys;sys.exit(not ((3,11)<=sys.version_info[:2]<(3,15)))"
if ($LASTEXITCODE) {throw 'Python 3.11 to 3.14 required'}
& node.exe -e "const [m,n]=process.versions.node.split('.').map(Number);process.exit(m>22 || (m===22 && n>=12) ? 0 : 1)"
if ($LASTEXITCODE) {throw 'Install Node.js 22.12 or newer and restart PowerShell.'}
if ($CheckOnly) {Write-Output 'Prerequisites located.';return}
if (Test-Path -LiteralPath "$profileRoot\postgres") {throw 'Existing database detected. Setup did not change it.'}
if (Test-Path -LiteralPath 'backend\.venv') {throw 'Use a fresh clone or follow the manual steps.'}
& $Python -m venv backend\.venv
if ($LASTEXITCODE) {throw 'Virtual environment creation failed.'}
& .\backend\.venv\Scripts\python.exe -m pip install -e '.\backend[postgres-test,local-share]'
if ($LASTEXITCODE) {throw 'Backend installation failed.'}
& .\start-web.ps1 -Build -InstallV1
if ($LASTEXITCODE) {throw 'Web installation failed.'}
