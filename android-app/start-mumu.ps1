param([string]$Device='127.0.0.1:16384',[string]$Adb='D:\Program Files\Netease\MuMu\nx_main\adb.exe')
$ErrorActionPreference='Stop'
if ($Device -notmatch '^127\.0\.0\.1:\d+$') { throw 'Expected local emulator address' }
if (!(Test-Path $Adb)) { $Adb=(Get-Command adb.exe).Source }
function Invoke-Device([string[]]$Arguments) {
    & $Adb -s $Device @Arguments
    if ($LASTEXITCODE) { throw 'MuMu unavailable. Start MuMu and check the ADB port.' }
}
& $Adb connect $Device
Invoke-Device @('get-state')
$ports=Invoke-Device @('reverse','--list')
if ($ports -match ' tcp:8788 (?!tcp:8788$)') {throw 'Port already forwarded to another service'}
try {Invoke-RestMethod 'http://127.0.0.1:8788/api/v1/features' -TimeoutSec 3 | Out-Null}
catch {throw 'Please launch start-web.ps1 before connecting MuMu.'}
Invoke-Device @('reverse','tcp:8788','tcp:8788')
if(Test-Path "$PSScriptRoot\LocalClipScribe-MuMu.apk"){
    Invoke-Device @('install','--no-incremental','-r',"$PSScriptRoot\LocalClipScribe-MuMu.apk")
}
Invoke-Device @('shell','am','start','-W','-n','tech.xinstar.lcs.local/.Main')
