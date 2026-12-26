param([switch]$Emulator, [string]$Site)
$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
$base="$PSScriptRoot\..\..\tools\v1-alpha-frontend"
if(Test-Path "$base\jdk-17.0.21.1+2\bin\javac.exe"){$env:JAVA_HOME="$base\jdk-17.0.21.1+2"}
$env:Path="$env:JAVA_HOME\bin;$env:Path"
$sdk=if($env:ANDROID_HOME){$env:ANDROID_HOME}else{"$base\android-sdk"}
$jar=(Get-ChildItem "$sdk\platforms\*35*\android.jar" | Select-Object -First 1).FullName
$bt=(Get-ChildItem "$sdk\build-tools\*\aapt2.exe" | Select-Object -First 1).DirectoryName
if(!$bt -or !$jar){throw 'Install Android SDK Platform 35 and build-tools 35'}
function Invoke-BuildStep($exe,[string[]]$params) {
    & $exe @params
    if($LASTEXITCODE){throw "Failed: $exe"}
}
$out=if($Emulator){'LocalClipScribe-MuMu.apk'}else{'LocalClipScribe.apk'}
$dir=Join-Path $env:TEMP ("lcs-android-"+[guid]::NewGuid())
New-Item -ItemType Directory -Path "$dir\classes" | Out-Null
$manifest=Get-Content AndroidManifest.xml -Raw -Encoding utf8
$src=Get-Content src/Main.java -Raw -Encoding utf8
if($Emulator){
    $manifest=$manifest.Replace('tech.xinstar.lcs','tech.xinstar.lcs.local').Replace('LocalClipScribe','LCS MuMu').Replace('usesCleartextTraffic="false"','usesCleartextTraffic="true"')
    $src=$src.Replace('package tech.xinstar.lcs;', 'package tech.xinstar.lcs.local;').Replace('https://localclipscribe.invalid','http://127.0.0.1:8788')
} else {
    if ($Site -cnotmatch '^https://[a-z0-9.-]+(:[0-9]{1,5})?$') {throw 'Specify -Site https://your-host without trailing slash'}
    $src=$src.Replace('https://localclipscribe.invalid',$Site)
}
$utf=New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText("$dir\AndroidManifest.xml",$manifest,$utf)
[IO.File]::WriteAllText("$dir\Main.java",$src,$utf)
Invoke-BuildStep "$bt\aapt2.exe" @('compile','--dir','res','-o',"$dir\r.zip")
Invoke-BuildStep "$bt\aapt2.exe" @('link','-I',$jar,'--manifest',"$dir\AndroidManifest.xml",'-o',"$dir\base.apk","$dir\r.zip")
Invoke-BuildStep javac @('-encoding','UTF-8','-source','8','-target','8','-classpath',$jar,'-d',"$dir\classes","$dir\Main.java")
Invoke-BuildStep jar @('cf',"$dir\classes.jar",'-C',"$dir\classes",'.')
Invoke-BuildStep "$bt\d8.bat" @('--min-api','29','--lib',$jar,'--output',$dir,"$dir\classes.jar")
Invoke-BuildStep jar @('uf',"$dir\base.apk",'-C',$dir,'classes.dex')
Invoke-BuildStep "$bt\zipalign.exe" @('-f','4',"$dir\base.apk","$dir\aligned.apk")
$keyDir="$env:LOCALAPPDATA\LocalClipScribeAndroid"
New-Item -ItemType Directory -Force $keyDir | Out-Null
$key="$keyDir\signing.p12"
if(!(Test-Path $key)){
    $secret=[guid]::NewGuid().ToString('N')
    ConvertFrom-SecureString (ConvertTo-SecureString $secret -AsPlainText -Force) | Set-Content "$keyDir\signing.dpapi"
}else{
    $secure=Get-Content "$keyDir\signing.dpapi" | ConvertTo-SecureString
    $secret=([pscredential]::new("local",$secure)).GetNetworkCredential().Password
}
$env:LCS_SIGN=$secret
try {
    if(!(Test-Path $key)){
        Invoke-BuildStep keytool @('-genkeypair','-keystore',$key,'-storepass:env','LCS_SIGN','-alias','lcs','-keyalg','RSA','-keysize','3072','-validity','10000','-dname','CN=LocalClipScribe')
    }
    Invoke-BuildStep "$bt\apksigner.bat" @('sign','--ks',$key,'--ks-pass','env:LCS_SIGN','--out',$out,"$dir\aligned.apk")
    Invoke-BuildStep "$bt\apksigner.bat" @('verify','--verbose',$out)
} finally {Remove-Item Env:LCS_SIGN}
Get-FileHash $out
