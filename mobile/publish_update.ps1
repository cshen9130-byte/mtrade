# Publish the phone APK to https://8.154.33.143/app/mobile/
# Run this after version.json has been raised and the APK has been built.
param(
  [string]$Apk = "",
  [string]$Notes = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$versionFile = Join-Path $root "version.json"
if (-not $Apk) { $Apk = Join-Path $root "dist\mom-quant.apk" }
$key = Join-Path $env:USERPROFILE ".ssh\id_ed25519_server"
$server = "root@8.154.33.143"
$remoteDir = "/root/new_market_project/public/app/mobile"
$webDir = "/var/www/market_dashboard_website/app/mobile"
$packageUrl = "https://8.154.33.143/app/mobile/mom-quant.apk"

if (-not (Test-Path $Apk)) { throw "Missing APK: $Apk" }
if (-not (Test-Path $versionFile)) { throw "Missing $versionFile. Set versionCode and versionName before building." }
if (-not (Test-Path $key)) { throw "Missing SSH key: $key" }

$meta = Get-Content $versionFile -Raw -Encoding UTF8 | ConvertFrom-Json
$code = [int]$meta.versionCode
$versionName = [string]$meta.versionName
if ($code -lt 1 -or [string]::IsNullOrWhiteSpace($versionName)) {
  throw "version.json needs versionCode >= 1 and versionName"
}

$remoteCode = 0
try {
  $remote = Invoke-RestMethod -Uri "https://8.154.33.143/app/mobile/version.json" -TimeoutSec 20
  if ($remote.versionCode) { $remoteCode = [int]$remote.versionCode }
} catch {
  $response = $_.Exception.Response
  $status = $null
  if ($response) { $status = [int]$response.StatusCode }
  if ($status -ne 404) { throw "Cannot read the live version list: $($_.Exception.Message)" }
}
if ($code -le $remoteCode) {
  throw "version.json is $versionName ($code), but the server is already at $remoteCode. Raise versionCode, rebuild the APK, then publish again."
}

$hash = (Get-FileHash -Algorithm SHA256 $Apk).Hash.ToLower()
$size = (Get-Item $Apk).Length
if ($size -lt 1) { throw "APK is empty" }

$manifestPath = Join-Path $env:TEMP "mom-live-mobile-version.json"
$env:MOBILE_VERSION_CODE = "$code"
$env:MOBILE_VERSION_NAME = $versionName
$env:MOBILE_NOTES = $Notes
$env:MOBILE_SHA = $hash
$env:MOBILE_SIZE = "$size"
$env:MOBILE_URL = $packageUrl
$env:MOBILE_MANIFEST = $manifestPath
python -c "import json,os,pathlib; doc={'versionCode':int(os.environ['MOBILE_VERSION_CODE']),'versionName':os.environ['MOBILE_VERSION_NAME'],'notes':os.environ.get('MOBILE_NOTES',''),'url':os.environ['MOBILE_URL'],'size':int(os.environ['MOBILE_SIZE']),'sha256':os.environ['MOBILE_SHA']}; pathlib.Path(os.environ['MOBILE_MANIFEST']).write_text(json.dumps(doc, ensure_ascii=False, indent=2)+chr(10), encoding='utf-8')"
if (-not (Test-Path $manifestPath)) { throw "Could not write version manifest" }

Write-Output "Publishing $versionName ($code)  $size bytes"
ssh -i $key -o BatchMode=yes $server "mkdir -p '$remoteDir' '$webDir'"
scp -i $key -o BatchMode=yes $Apk "${server}:${remoteDir}/mom-quant.apk"
scp -i $key -o BatchMode=yes $manifestPath "${server}:${remoteDir}/version.json"
ssh -i $key -o BatchMode=yes $server "cp -f '$remoteDir/mom-quant.apk' '$remoteDir/version.json' '$webDir/' && chmod a+r '$webDir/mom-quant.apk' '$webDir/version.json'"

Write-Output "Published $packageUrl"
Write-Output "Published https://8.154.33.143/app/mobile/version.json"
