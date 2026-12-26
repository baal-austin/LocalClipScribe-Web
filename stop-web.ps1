param([switch]$StopDatabase)
$ErrorActionPreference = 'Stop'
$webHome = Join-Path $env:LOCALAPPDATA 'LocalClipScribeWeb'
if (!(Test-Path -LiteralPath $webHome -PathType Container)) { throw 'Local Web profile not found' }
function Test-PreviewListener {
    $client = [Net.Sockets.TcpClient]::new()
    try { $client.Connect('127.0.0.1', 8788); return $true }
    catch [Net.Sockets.SocketException] { return $false }
    finally { $client.Dispose() }
}
if (Test-PreviewListener) {
    $request = Join-Path $webHome 'stop-web.request'
    if (!(Test-Path -LiteralPath $request)) {
        [IO.File]::Open($request, [IO.FileMode]::CreateNew).Dispose()
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(75)
    while (Test-PreviewListener) {
        if ([DateTime]::UtcNow -gt $deadline) { throw 'No graceful exit. No process was killed.' }
        Start-Sleep -Milliseconds 500
    }
}
Write-Output 'Web listener stopped.'
if ($StopDatabase) {
    $bin = if ($env:PG_BIN) { $env:PG_BIN } else { 'C:\Program Files\PostgreSQL\18\bin' }
    $data = Join-Path $webHome 'postgres'
    $pidFile = Join-Path $data 'postmaster.pid'
    if (Test-Path -LiteralPath $pidFile) {
        $info = Get-Content -LiteralPath $pidFile
        if ($info[3] -ne '55438' -or !(Test-Path -LiteralPath (Join-Path $webHome 'web_owner'))) {
            throw 'Unexpected local database identity'
        }
        $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$([int]$info[0])"
        if ($owner.Name -ne 'postgres.exe' -or !$owner.CommandLine -or
            !($owner.CommandLine.Replace('/','\').Contains($data))) { throw 'Unverified database process' }
        & "$bin\pg_ctl.exe" stop -D $data -m smart -w -t 60
        if ($LASTEXITCODE -ne 0) { throw 'Database shutdown not confirmed. Check active sessions.' }
    }
}
