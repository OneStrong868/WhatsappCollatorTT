<#
.SYNOPSIS
    Portable setup script for Antigravity WhatsApp Bridge & Web Control Panel (Windows).
.DESCRIPTION
    Checks prerequisites (Python 3.10+, agy CLI, .venv, requirements.txt, .env),
    offers to install missing items from the internet, and lets the user skip any step.
#>

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

function Ask-Step {
    param(
        [string]$Title,
        [string]$Prompt = "Proceed with this step?"
    )
    Write-Host ""
    Write-Host "=== $Title ===" -ForegroundColor Cyan
    while ($true) {
        $ans = Read-Host "$Prompt [Y]es / [S]kip / [Q]uit (default: Y)"
        if ([string]::IsNullOrWhiteSpace($ans) -or $ans -match '^(y|yes)$') { return "yes" }
        if ($ans -match '^(s|skip)$') {
            Write-Host "  -> Skipped by user." -ForegroundColor Yellow
            return "skip"
        }
        if ($ans -match '^(q|quit)$') {
            Write-Host "Setup aborted." -ForegroundColor Red
            exit 0
        }
    }
}

Write-Host "Antigravity WhatsApp Bridge - Portable Windows Setup" -ForegroundColor Green
Write-Host "Working directory: $PSScriptRoot"

# --- Step 1: Python 3.10+ ---
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
$pythonOk = $false
if ($pythonCmd) {
    try {
        $verOut = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}'); sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "[OK] Python $verOut found at $($pythonCmd.Source)" -ForegroundColor Green
            $pythonOk = $true
        } else {
            Write-Host "[WARN] Python $verOut found, but 3.10+ is recommended." -ForegroundColor Yellow
        }
    } catch {}
}

if (-not $pythonOk) {
    $choice = Ask-Step "Step 1: Install Python 3.13" "Python 3.10+ is missing. Install Python 3.13 via winget?"
    if ($choice -eq "yes") {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            winget install -e --id Python.Python.3.13 --accept-package-agreements --accept-source-agreements
            Write-Host "Refresh your terminal PATH if python is not immediately recognized." -ForegroundColor Yellow
        } else {
            Write-Host "winget not found. Opening https://www.python.org/downloads/windows/ ..." -ForegroundColor Yellow
            Start-Process "https://www.python.org/downloads/windows/"
            Read-Host "Press Enter after installing Python (or Ctrl+C to abort)"
        }
    }
}

# --- Step 2: ffmpeg & ffprobe ---
$ffmpegDir = Join-Path $PSScriptRoot "offline_packages\ffmpeg"
$hasFfmpeg = (Get-Command ffmpeg -ErrorAction SilentlyContinue) -and (Get-Command ffprobe -ErrorAction SilentlyContinue)
if (-not $hasFfmpeg -and (Test-Path (Join-Path $ffmpegDir "ffmpeg.exe")) -and (Test-Path (Join-Path $ffmpegDir "ffprobe.exe"))) {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($userPath -notlike "*$ffmpegDir*") {
        [Environment]::SetEnvironmentVariable("Path", "$ffmpegDir;$userPath", "User")
    }
    $env:PATH = "$ffmpegDir;$env:PATH"
    $hasFfmpeg = $true
}
if ($hasFfmpeg) {
    Write-Host "[OK] ffmpeg and ffprobe are available on PATH." -ForegroundColor Green
} else {
    $choice = Ask-Step "Step 2: Install ffmpeg & ffprobe" "ffmpeg/ffprobe not found on PATH. Download Windows binaries into offline_packages\ffmpeg?"
    if ($choice -eq "yes") {
        New-Item -ItemType Directory -Force -Path $ffmpegDir | Out-Null
        $zipPath = Join-Path $PSScriptRoot "offline_packages\ffmpeg.zip"
        $tmpDir = Join-Path $PSScriptRoot "offline_packages\ffmpeg_tmp"
        Invoke-WebRequest -Uri "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $zipPath -UseBasicParsing
        Expand-Archive -Path $zipPath -DestinationPath $tmpDir -Force
        Get-ChildItem -Path $tmpDir -Recurse -Include "ffmpeg.exe","ffprobe.exe" | ForEach-Object {
            Copy-Item $_.FullName -Destination $ffmpegDir -Force
        }
        Remove-Item -Recurse -Force $tmpDir, $zipPath
        $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
        if ($userPath -notlike "*$ffmpegDir*") {
            [Environment]::SetEnvironmentVariable("Path", "$ffmpegDir;$userPath", "User")
        }
        $env:PATH = "$ffmpegDir;$env:PATH"
        Write-Host "[OK] Installed ffmpeg.exe & ffprobe.exe and added to User PATH." -ForegroundColor Green
    }
}

# --- Step 3: Recreate .venv & install requirements ---
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$needVenv = $true
if (Test-Path $venvPython) {
    try {
        & $venvPython -c "import fastapi, neonize, qrcode" 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "[OK] Existing .venv is healthy and dependencies are installed." -ForegroundColor Green
            $needVenv = $false
        }
    } catch {}
}

if ($needVenv) {
    $choice = Ask-Step "Step 3: Python Virtual Environment (.venv)" "Create/rebuild .venv and install packages from requirements.txt?"
    if ($choice -eq "yes") {
        if (Test-Path (Join-Path $PSScriptRoot ".venv")) {
            Write-Host "Removing stale .venv from previous machine..." -ForegroundColor Yellow
            Remove-Item -Recurse -Force (Join-Path $PSScriptRoot ".venv")
        }
        & python -m venv .venv
        & $venvPython -m pip install --upgrade pip
        & (Join-Path $PSScriptRoot ".venv\Scripts\pip.exe") install -r requirements.txt
        Write-Host "[OK] Dependencies installed in .venv." -ForegroundColor Green
    }
}

# --- Step 4: .env configuration ---
$envFile = Join-Path $PSScriptRoot ".env"
$envExample = Join-Path $PSScriptRoot ".env.example"
if (Test-Path $envFile) {
    Write-Host "[OK] .env already exists." -ForegroundColor Green
} elseif (Test-Path $envExample) {
    $choice = Ask-Step "Step 4: Environment File (.env)" "Create .env from .env.example?"
    if ($choice -eq "yes") {
        Copy-Item $envExample $envFile
        $allowed = Read-Host "Optional: enter ALLOWED_SENDERS phone (e.g. 15551234567) or press Enter to skip"
        if (-not [string]::IsNullOrWhiteSpace($allowed)) {
            (Get-Content $envFile) -replace '^ALLOWED_SENDERS=.*', "ALLOWED_SENDERS=$allowed" | Set-Content $envFile
        }
        Write-Host "[OK] Created .env." -ForegroundColor Green
    }
}

# --- Step 5: WhatsApp SQLite database check (populated vs fresh) ---
$waDb = Join-Path $PSScriptRoot "whatsapp_local.sqlite3"
if (Test-Path $waDb) {
    $dbPopulated = $false
    $dbSize = (Get-Item $waDb).Length
    if ($dbSize -gt 0 -and (Get-Command python -ErrorAction SilentlyContinue)) {
        try {
            $hasRows = & python -c "import sqlite3, sys; conn=sqlite3.connect(r'$waDb'); tbls=[r[0] for r in conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\")]; populated=any(conn.execute(f'SELECT 1 FROM \"{t}\" LIMIT 1').fetchone() is not None for t in tbls); print('1' if populated else '0')" 2>$null
            if ($hasRows -eq "1") { $dbPopulated = $true }
        } catch {
            $dbPopulated = $true
        }
    } elseif ($dbSize -gt 0) {
        $dbPopulated = $true
    }

    if ($dbPopulated) {
        Write-Host ""
        Write-Host "=== Step 5: Existing WhatsApp Database ===" -ForegroundColor Cyan
        Write-Host "Found populated WhatsApp session database: $waDb ($dbSize bytes)." -ForegroundColor Yellow
        while ($true) {
            $dbChoice = Read-Host "[C]ontinue with existing / [B]ackup & start new / [S]kip (default: C)"
            if ([string]::IsNullOrWhiteSpace($dbChoice) -or $dbChoice -match '^(c|continue)$') {
                Write-Host "  -> Continuing with existing WhatsApp database." -ForegroundColor Green
                break
            }
            if ($dbChoice -match '^(b|backup)$') {
                $stamp = Get-Date -Format "yyyyMMdd_HHmmss"
                $backupPath = "$waDb.bak.$stamp"
                Move-Item -Path $waDb -Destination $backupPath
                Write-Host "  -> Backed up to $backupPath. A fresh database will be created on QR link." -ForegroundColor Green
                break
            }
            if ($dbChoice -match '^(s|skip)$') {
                Write-Host "  -> Skipped by user." -ForegroundColor Yellow
                break
            }
        }
    } else {
        Write-Host "[OK] Empty WhatsApp database file present; ready for new QR link." -ForegroundColor Green
    }
}

# --- Step 6: Launch server ---
$choice = Ask-Step "Step 6: Start Web Control Panel" "Start server.py and open http://127.0.0.1:8000 in your browser?"
if ($choice -eq "yes") {
    Start-Process "http://127.0.0.1:8000"
    & $venvPython (Join-Path $PSScriptRoot "server.py")
} else {
    Write-Host ""
    Write-Host "Setup complete! Start anytime with: .\.venv\Scripts\python.exe server.py" -ForegroundColor Green
}
