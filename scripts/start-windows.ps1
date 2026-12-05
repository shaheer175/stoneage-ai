# Stoneage AI - start on a Windows computer, with a free public HTTPS link for WhatsApp.
# Run by double-clicking start-windows.bat in the project folder.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

function Say($msg) { Write-Host "`n== $msg" -ForegroundColor Cyan }

# 1. Python
$py = Get-Command py -ErrorAction SilentlyContinue
if (-not $py) {
    Write-Host "Python nahi mila. Install karein: https://www.python.org/downloads/ (install ke waqt 'Add to PATH' tick karein), phir dobara chalayein." -ForegroundColor Red
    Read-Host "Enter dabayein"; exit 1
}

# 2. Virtual environment + packages (first run only takes a few minutes)
if (-not (Test-Path ".venv")) {
    Say "Pehli dafa setup ho raha hai (2-3 minute)"
    py -3 -m venv .venv
}
& .\.venv\Scripts\python.exe -m pip install -q --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -q -e .

# 3. .env with an encryption key and a web password (created once, kept on this computer)
if (-not (Test-Path ".env")) {
    Say "Naya .env bana raha hoon"
    $key = & .\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    $admin = & .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(12))"
    @(
        "STONEAGE_SECRET_KEY=$key",
        "STONEAGE_ADMIN_TOKEN=$admin",
        "STONEAGE_ALLOW_LIVE=0",
        "STONEAGE_POLL_S=15",
        "STONEAGE_DATA_DIR=data"
    ) | Set-Content -Encoding ascii .env
    Write-Host "Web screen ka password: $admin" -ForegroundColor Yellow
    Write-Host "(Ye .env file mein bhi likha hai. Kisi ko na bhejein.)" -ForegroundColor Yellow
}
Get-Content .env | Where-Object { $_ -match "^\s*[^#].*=" } | ForEach-Object {
    $k, $v = $_ -split "=", 2
    [Environment]::SetEnvironmentVariable($k.Trim(), $v.Trim(), "Process")
}

# 4. Cloudflare quick tunnel (free, no account). Downloaded once from Cloudflare's GitHub releases.
New-Item -ItemType Directory -Force tools | Out-Null
$cf = "tools\cloudflared.exe"
if (-not (Test-Path $cf)) {
    Say "Cloudflare tunnel download ho raha hai"
    Invoke-WebRequest -UseBasicParsing -OutFile $cf `
        "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
}

# 5. Start the app and the tunnel
Say "Stoneage AI start ho raha hai"
$app = Start-Process -PassThru -NoNewWindow .\.venv\Scripts\python.exe `
    -ArgumentList "-m","uvicorn","stoneage_ai.app.main:app","--host","127.0.0.1","--port","8000","--proxy-headers","--forwarded-allow-ips","*"
$log = "tools\tunnel.log"
if (Test-Path $log) { Remove-Item $log }
$tun = Start-Process -PassThru -WindowStyle Hidden $cf -ArgumentList "tunnel","--no-autoupdate","--url","http://127.0.0.1:8000","--logfile",$log

$url = $null
for ($i = 0; $i -lt 40 -and -not $url; $i++) {
    Start-Sleep 1
    if (Test-Path $log) {
        $m = Select-String -Path $log -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" | Select-Object -First 1
        if ($m) { $url = $m.Matches[0].Value }
    }
}

if ($url) {
    Write-Host ""
    Write-Host "Chat screen:       $url" -ForegroundColor Green
    Write-Host "Setup page:        $url/setup" -ForegroundColor Green
    Write-Host "WhatsApp webhook:  $url/whatsapp/webhook" -ForegroundColor Green
    Write-Host ""
    Write-Host "Note: ye link har dafa script chalane pe badal jata hai. Badle to Meta mein webhook URL update karein."
    Start-Process $url
} else {
    Write-Host "Public link nahi bana. Local screen phir bhi chalegi: http://127.0.0.1:8000" -ForegroundColor Yellow
    Start-Process "http://127.0.0.1:8000"
}

Write-Host "`nBand karne ke liye ye window band kar dein ya Ctrl+C dabayein."
try { Wait-Process -Id $app.Id } finally {
    if (-not $tun.HasExited) { Stop-Process -Id $tun.Id -Force }
}
