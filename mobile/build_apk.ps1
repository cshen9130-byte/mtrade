# Build a sideloadable 事件视界 APK for Huawei / Android phones.
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Project = Split-Path -Parent $Root

function Find-JavaHome {
    $candidates = @()
    if ($env:JAVA_HOME) { $candidates += $env:JAVA_HOME }
    $candidates += @(
        "C:\Program Files\Microsoft\jdk-17.0.21.101-hotspot",
        "C:\Program Files\Microsoft\jdk-17.0.20.101-hotspot",
        "C:\Program Files\Android\Android Studio\jbr"
    )
    foreach ($root in @("C:\Program Files\Microsoft", "C:\Program Files\Java", "C:\Program Files\Eclipse Adoptium")) {
        if (Test-Path $root) {
            $candidates += @(Get-ChildItem $root -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending | ForEach-Object { $_.FullName })
        }
    }
    foreach ($javaHome in $candidates) {
        if ($javaHome -and (Test-Path (Join-Path $javaHome "bin\javac.exe"))) { return $javaHome }
    }
    throw "缺少 JDK。请安装 Microsoft OpenJDK 17，或设置 JAVA_HOME。"
}

function Find-Sdk {
    $candidates = @(
        $env:ANDROID_SDK_ROOT,
        $env:ANDROID_HOME,
        "C:\Android\Sdk",
        (Join-Path $env:LOCALAPPDATA "Android\Sdk"),
        "C:\Users\13904\Android\Sdk"
    )
    foreach ($sdk in $candidates) {
        if ($sdk -and (Test-Path (Join-Path $sdk "build-tools"))) { return $sdk }
    }
    throw "缺少 Android SDK。请安装 build-tools 和 platform，或设置 ANDROID_HOME。"
}

function Find-BuildTools([string]$Sdk) {
    $dir = Join-Path $Sdk "build-tools"
    $picked = Get-ChildItem $dir -Directory -ErrorAction SilentlyContinue |
        Where-Object { Test-Path (Join-Path $_.FullName "aapt2.exe") } |
        Sort-Object { try { [version]$_.Name } catch { [version]"0.0" } } -Descending |
        Select-Object -First 1
    if (-not $picked) { throw "缺少 Android build-tools: $dir" }
    return $picked.FullName
}

function Find-PlatformJar([string]$Sdk) {
    $dir = Join-Path $Sdk "platforms"
    $picked = Get-ChildItem $dir -Directory -ErrorAction SilentlyContinue |
        Where-Object { Test-Path (Join-Path $_.FullName "android.jar") } |
        Sort-Object Name -Descending |
        Select-Object -First 1
    if (-not $picked) { throw "缺少 Android platform: $dir" }
    return (Join-Path $picked.FullName "android.jar")
}

$JavaHome = Find-JavaHome
$Sdk = Find-Sdk
$BuildTools = Find-BuildTools $Sdk
$PlatformJar = Find-PlatformJar $Sdk

$Aapt2 = Join-Path $BuildTools "aapt2.exe"
$D8 = Join-Path $BuildTools "d8.bat"
$Zipalign = Join-Path $BuildTools "zipalign.exe"
$Apksigner = Join-Path $BuildTools "apksigner.bat"
$Javac = Join-Path $JavaHome "bin\javac.exe"
$Keytool = Join-Path $JavaHome "bin\keytool.exe"
$Jar = Join-Path $JavaHome "bin\jar.exe"

foreach ($path in @($Aapt2, $D8, $Zipalign, $Apksigner, $Javac, $Jar, $PlatformJar)) {
    if (-not (Test-Path $path)) { throw "缺少构建工具: $path" }
}

$Out = Join-Path $Root "build"
$Dist = Join-Path $Root "dist"
$Android = Join-Path $Root "android"
$Assets = Join-Path $Android "assets"
$Res = Join-Path $Android "res"
$Gen = Join-Path $Out "gen"
$Obj = Join-Path $Out "obj"
$Dex = Join-Path $Out "dex"
$CompiledRes = Join-Path $Out "res.zip"
$Unsigned = Join-Path $Out "unsigned.apk"
$Aligned = Join-Path $Out "aligned.apk"
$Apk = Join-Path $Dist "mom-quant.apk"
$Keystore = Join-Path $Root "quant.keystore"
$VersionFile = Join-Path $Root "version.json"

if (-not (Test-Path $VersionFile)) { throw "缺少 $VersionFile" }
$meta = Get-Content $VersionFile -Raw -Encoding UTF8 | ConvertFrom-Json
$versionCode = [int]$meta.versionCode
$versionName = [string]$meta.versionName
if ($versionCode -lt 1 -or [string]::IsNullOrWhiteSpace($versionName)) {
    throw "version.json 需要 versionCode >= 1 和 versionName"
}

$manifestPath = Join-Path $Android "AndroidManifest.xml"
$manifest = Get-Content $manifestPath -Raw -Encoding UTF8
$manifest = [regex]::Replace($manifest, 'android:versionCode="\d+"', "android:versionCode=`"$versionCode`"")
$manifest = [regex]::Replace($manifest, 'android:versionName="[^"]+"', "android:versionName=`"$versionName`"")
[System.IO.File]::WriteAllText($manifestPath, $manifest)

if (Test-Path $Out) { Remove-Item $Out -Recurse -Force }
New-Item -ItemType Directory -Force -Path $Out, $Dist, $Gen, $Obj, $Dex, (Join-Path $Res "mipmap-mdpi"), (Join-Path $Res "mipmap-hdpi"), (Join-Path $Res "mipmap-xhdpi"), (Join-Path $Res "mipmap-xxhdpi"), (Join-Path $Res "mipmap-xxxhdpi") | Out-Null

Copy-Item (Join-Path $Project "assets\logo.png") (Join-Path $Assets "logo.png") -Force
Copy-Item $VersionFile (Join-Path $Assets "version.json") -Force

py -c @"
from PIL import Image
from pathlib import Path
src = Image.open(r'$Project\assets\logo.png').convert('RGBA')
sizes = {
    'mipmap-mdpi': 48,
    'mipmap-hdpi': 72,
    'mipmap-xhdpi': 96,
    'mipmap-xxhdpi': 144,
    'mipmap-xxxhdpi': 192,
}
root = Path(r'$Res')
for folder, size in sizes.items():
    canvas = Image.new('RGBA', (size, size), (0, 0, 0, 255))
    fitted = src.copy()
    fitted.thumbnail((size, size), Image.Resampling.LANCZOS)
    canvas.paste(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2), fitted)
    canvas.save(root / folder / 'ic_launcher.png')
"@

Write-Host "compile resources"
& $Aapt2 compile --dir $Res -o $CompiledRes
if ($LASTEXITCODE -ne 0) { throw "aapt2 compile failed" }

Write-Host "link apk"
& $Aapt2 link -o $Unsigned -I $PlatformJar --manifest $manifestPath --java $Gen --min-sdk-version 24 --target-sdk-version 34 --auto-add-overlay -R $CompiledRes -A $Assets
if ($LASTEXITCODE -ne 0) { throw "aapt2 link failed" }

Write-Host "compile java"
$Sources = @(Get-ChildItem (Join-Path $Android "src") -Recurse -Filter *.java | ForEach-Object { $_.FullName })
$Sources += @(Get-ChildItem $Gen -Recurse -Filter *.java | ForEach-Object { $_.FullName })
& $Javac --release 11 -encoding UTF-8 -classpath $PlatformJar -d $Obj $Sources
if ($LASTEXITCODE -ne 0) { throw "javac failed" }

Write-Host "dex"
$Classes = @(Get-ChildItem $Obj -Recurse -Filter *.class | ForEach-Object { $_.FullName })
& $D8 --lib $PlatformJar --min-api 24 --output $Dex $Classes
if ($LASTEXITCODE -ne 0) { throw "d8 failed" }

Write-Host "pack classes.dex"
Push-Location $Dex
& $Jar uf $Unsigned classes.dex
if ($LASTEXITCODE -ne 0) { Pop-Location; throw "jar failed" }
Pop-Location

if (-not (Test-Path $Keystore)) {
    Write-Host "create signing key"
    & $Keytool -genkeypair -keystore $Keystore -alias momquant -keyalg RSA -keysize 2048 -validity 10000 -storepass momquant -keypass momquant -dname "CN=Mom Quant, OU=Mobile, O=MomLive, C=CN"
    if ($LASTEXITCODE -ne 0) { throw "keytool failed" }
}

Write-Host "zipalign"
& $Zipalign -f 4 $Unsigned $Aligned
if ($LASTEXITCODE -ne 0) { throw "zipalign failed" }

Write-Host "sign"
& $Apksigner sign --ks $Keystore --ks-key-alias momquant --ks-pass pass:momquant --key-pass pass:momquant --v1-signing-enabled true --v2-signing-enabled true --v3-signing-enabled true --out $Apk $Aligned
if ($LASTEXITCODE -ne 0) { throw "apksigner failed" }

& $Apksigner verify --verbose $Apk
if ($LASTEXITCODE -ne 0) { throw "apk verify failed" }

Write-Host "APK ready: $Apk"
Get-Item $Apk | Select-Object FullName, Length, LastWriteTime
