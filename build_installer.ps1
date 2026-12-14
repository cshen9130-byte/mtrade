# Build dist\mom-live-setup.exe from the current source.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$isccCandidates = @(
  (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
  (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
  (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
)
$iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
  throw "Inno Setup compiler not found. Looked in:`n$($isccCandidates -join "`n")"
}

$iss = Join-Path $root "installer\mom-live.iss"
$bytes = [System.IO.File]::ReadAllBytes($iss)
if ($bytes.Length -lt 3 -or $bytes[0] -ne 0xEF -or $bytes[1] -ne 0xBB -or $bytes[2] -ne 0xBF) {
  $text = [System.IO.File]::ReadAllText($iss)
  $utf8 = New-Object System.Text.UTF8Encoding $true
  [System.IO.File]::WriteAllText($iss, $text, $utf8)
}

Write-Output "Packing the desk..."
$pyLauncher = Join-Path $env:LOCALAPPDATA "Programs\Python\Launcher\py.exe"
if (Get-Command python -ErrorAction SilentlyContinue) {
  $pyCmd = @("python")
} elseif (Test-Path $pyLauncher) {
  $pyCmd = @($pyLauncher, "-3")
} else {
  throw "Python was not found. Install Python, or the py launcher, and run this again."
}
$pyArgs = @()
if ($pyCmd.Length -gt 1) { $pyArgs = @($pyCmd[1..($pyCmd.Length - 1)]) }
& $pyCmd[0] @($pyArgs + @("-m", "PyInstaller", "--noconfirm", "--clean", (Join-Path $root "MomLive.spec")))
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit $LASTEXITCODE" }

$exe = Join-Path $root "dist\MomLive\MomLive.exe"
$versionFile = Join-Path $root "dist\MomLive\_internal\version.json"
$logo = Join-Path $root "dist\MomLive\_internal\assets\logo.png"
if (-not (Test-Path $exe)) { throw "Missing $exe" }
if (-not (Test-Path $versionFile)) { throw "version.json was not packaged" }
if (-not (Test-Path $logo)) { throw "logo was not packaged" }

$meta = Get-Content (Join-Path $root "version.json") -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Output "Building installer $($meta.versionName)..."
& $iscc "/DMyAppVersion=$($meta.versionName)" $iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed with exit $LASTEXITCODE" }

$setup = Join-Path $root "dist\mom-live-setup.exe"
if (-not (Test-Path $setup)) { throw "Missing $setup" }
$item = Get-Item $setup
Write-Output ("Built {0}  {1:N1} MB" -f $item.FullName, ($item.Length / 1MB))
