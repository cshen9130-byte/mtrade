# Issue or renew the Shanghai live-book HTTPS certificate.
$ErrorActionPreference = "Stop"
$Python = "C:\Program Files\Python312\python.exe"
$Certbot = "C:\Program Files\Python312\Scripts\certbot.exe"
$Root = "C:\mom_trading"
$CertDir = Join-Path $Root "certs"
$Acme = Join-Path $Root "acme"
$Config = Join-Path $Root "letsencrypt"
$Work = Join-Path $Root "letsencrypt-work"
$Logs = Join-Path $Root "letsencrypt-logs"
$Wheels = Join-Path $Root "certbot-wheels"
$Live = Join-Path $Config "live\ip-book"

New-Item -ItemType Directory -Force -Path $CertDir, $Acme, (Join-Path $Acme ".well-known\acme-challenge"), $Config, $Work, $Logs | Out-Null

$certbotReady = $false
try {
    & $Python -c "import certbot" | Out-Null
    if ($LASTEXITCODE -eq 0) { $certbotReady = $true }
} catch {
    $certbotReady = $false
}
if (-not $certbotReady) {
    if (-not (Test-Path $Wheels)) { throw "certbot is missing and $Wheels is missing" }
    & $Python -m pip install --no-index --find-links $Wheels "certbot>=5.4"
    if ($LASTEXITCODE -ne 0) { throw "certbot install failed" }
}

$common = @(
    "--non-interactive",
    "--agree-tos",
    "--register-unsafely-without-email",
    "--preferred-profile", "shortlived",
    "--config-dir", $Config,
    "--work-dir", $Work,
    "--logs-dir", $Logs
)

if (Test-Path (Join-Path $Live "fullchain.pem")) {
    & $Certbot renew @common --cert-name ip-book
    if ($LASTEXITCODE -ne 0) { throw "certbot renew failed" }
} else {
    & $Certbot certonly @common --webroot --webroot-path $Acme --ip-address 47.102.251.152 --cert-name ip-book
    if ($LASTEXITCODE -ne 0) { throw "certbot issue failed" }
}

Copy-Item (Join-Path $Live "fullchain.pem") (Join-Path $CertDir "fullchain.pem") -Force
Copy-Item (Join-Path $Live "privkey.pem") (Join-Path $CertDir "privkey.pem") -Force
Write-Output "certificate ready"
