# Publish the desk installer to https://8.154.33.143/app/desk/
# Run this after version.json has been raised and the installer has been built.
param(
  [Parameter(Mandatory = $true)][string]$Installer,
  [string]$Notes = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$versionFile = Join-Path $root "version.json"
$websiteVersion = "D:\coding\market_website\public\app\desk\version.json"
$key = Join-Path $env:USERPROFILE ".ssh\id_ed25519_server"
$server = "root@8.154.33.143"
$remoteDir = "/root/new_market_project/public/app/desk"
$webDir = "/var/www/market_dashboard_website/app/desk"
$packageUrl = "https://8.154.33.143/app/desk/mom-live-setup.exe"

if (-not (Test-Path $Installer)) { throw "Missing installer: $Installer" }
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
  $remote = Invoke-RestMethod -Uri "https://8.154.33.143/app/desk/version.json" -TimeoutSec 20
  if ($remote.versionCode) { $remoteCode = [int]$remote.versionCode }
} catch {
  $response = $_.Exception.Response
  $status = $null
  if ($response) { $status = [int]$response.StatusCode }
  if ($status -ne 404) { throw "Cannot read the live version list: $($_.Exception.Message)" }
}
if ($code -le $remoteCode) {
  throw "version.json is $versionName ($code), but the server is already at $remoteCode. Raise versionCode, rebuild the installer, then publish again."
}

$hash = (Get-FileHash -Algorithm SHA256 $Installer).Hash.ToLower()
$size = (Get-Item $Installer).Length
if ($size -lt 1) { throw "Installer is empty" }

$manifestPath = Join-Path $env:TEMP "mom-live-desk-version.json"
$env:DESK_VERSION_CODE = "$code"
$env:DESK_VERSION_NAME = $versionName
$env:DESK_NOTES = $Notes
$env:DESK_SHA = $hash
$env:DESK_SIZE = "$size"
$env:DESK_URL = $packageUrl
$env:DESK_MANIFEST = $manifestPath
python -c "import json,os,pathlib; doc={'versionCode':int(os.environ['DESK_VERSION_CODE']),'versionName':os.environ['DESK_VERSION_NAME'],'notes':os.environ.get('DESK_NOTES',''),'url':os.environ['DESK_URL'],'size':int(os.environ['DESK_SIZE']),'sha256':os.environ['DESK_SHA']}; pathlib.Path(os.environ['DESK_MANIFEST']).write_text(json.dumps(doc, ensure_ascii=False, indent=2)+chr(10), encoding='utf-8')"
if (-not (Test-Path $manifestPath)) { throw "Could not write version manifest" }

Write-Output "Publishing $versionName ($code)  $size bytes"
ssh -i $key -o BatchMode=yes $server "mkdir -p '$remoteDir' '$webDir'"
scp -i $key -o BatchMode=yes $Installer "${server}:${remoteDir}/mom-live-setup.exe"
scp -i $key -o BatchMode=yes $manifestPath "${server}:${remoteDir}/version.json"
ssh -i $key -o BatchMode=yes $server "cp -f '$remoteDir/mom-live-setup.exe' '$remoteDir/version.json' '$webDir/' && chmod a+r '$webDir/mom-live-setup.exe' '$webDir/version.json'"

$destDir = Split-Path -Parent $websiteVersion
if (-not (Test-Path $destDir)) { New-Item -ItemType Directory -Path $destDir | Out-Null }
Copy-Item $manifestPath $websiteVersion -Force
Write-Output "Published $packageUrl"
Write-Output "Updated $websiteVersion"
Write-Output "Commit and push D:\coding\market_website so a later website deploy keeps this version list."
