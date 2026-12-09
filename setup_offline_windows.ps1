<#
.SYNOPSIS
    100% Offline Windows Installer for WhatsApp Collator & Web Control Panel.
.DESCRIPTION
    Installs Python (if missing), creates .venv from local offline_packages\wheels,
    configures ffmpeg/ffprobe on PATH, initializes .env, and checks WhatsApp SQLite DB.
#>

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$offlineDir = Join-Path $PSScriptRoot "offline_packages"
$wheelsDir = Join-Path $offlineDir "wheels"
$ffmpegDir = Join-Path $offlineDir "ffmpeg"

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

Write-Host "WhatsApp Collator - 100% Offline Windows Installer" -ForegroundColor Green
Write-Host "Working directory: $PSScriptRoot"

if (-not (Test-Path $wheelsDir)) {
    Write-Host "[ERROR] Missing offline wheels directory: $wheelsDir" -ForegroundColor Red
    exit 1
}

# --- Step 1: Python 3.10+ (offline installer) ---
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
$pythonOk = $false
if ($pythonCmd) {
    try {
        $verOut = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}'); sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "[OK] Python $verOut found at $($pythonCmd.Source)" -ForegroundColor Green
            $pythonOk = $true
        }
    } catch {}
}

if (-not $pythonOk) {
    $pyInstaller = Get-ChildItem -Path $offlineDir -Filter "python-*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    $choice = Ask-Step "Step 1: Install Python (Offline)" "Python 3.10+ not found. Install from $($pyInstaller.Name)?"
    if ($choice -eq "yes") {
        if (-not $pyInstaller) {
            Write-Host "[ERROR] No offline Python installer found in $offlineDir." -ForegroundColor Red
            exit 1
        }
        Start-Process -FilePath $pyInstaller.FullName -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_test=0" -Wait
        $env:PATH = "$env:LOCALAPPDATA\Programs\Python\Python313;$env:LOCALAPPDATA\Programs\Python\Python313\Scripts;$env:PATH"
        Write-Host "[OK] Python installed offline." -ForegroundColor Green
    }
}

# --- Step 2: Configure local ffmpeg & ffprobe on PATH ---
if ((Test-Path (Join-Path $ffmpegDir "ffmpeg.exe")) -and (Test-Path (Join-Path $ffmpegDir "ffprobe.exe"))) {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($userPath -notlike "*$ffmpegDir*") {
        [Environment]::SetEnvironmentVariable("Path", "$ffmpegDir;$userPath", "User")
    }
    $env:PATH = "$ffmpegDir;$env:PATH"
    Write-Host "[OK] Configured offline ffmpeg & ffprobe on User PATH ($ffmpegDir)." -ForegroundColor Green
} else {
    Write-Host "[WARN] offline_packages\ffmpeg\ffmpeg.exe or ffprobe.exe missing." -ForegroundColor Yellow
}

# --- Step 3: Create .venv & install wheels offline ---
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$choice = Ask-Step "Step 3: Offline Python Virtual Environment (.venv)" "Create/rebuild .venv and install all packages from offline_packages\wheels?"
if ($choice -eq "yes") {
    if (Test-Path (Join-Path $PSScriptRoot ".venv")) {
        Write-Host "Removing existing .venv..." -ForegroundColor Yellow
        Remove-Item -Recurse -Force (Join-Path $PSScriptRoot ".venv")
    }
    & python -m venv .venv
    & $venvPython -m pip install --no-index --find-links $wheelsDir --upgrade pip setuptools wheel
    & $venvPython -m pip install --no-index --find-links $wheelsDir -r requirements.txt
    Write-Host "[OK] All Python packages installed offline into .venv." -ForegroundColor Green
}

# --- Step 4: .env configuration ---
$envFile = Join-Path $PSScriptRoot ".env"
$envExample = Join-Path $PSScriptRoot ".env.example"
if (Test-Path $envFile) {
    Write-Host "[OK] .env already exists." -ForegroundColor Green
} elseif (Test-Path $envExample) {
    Copy-Item $envExample $envFile
    Write-Host "[OK] Created .env from .env.example." -ForegroundColor Green
}

# --- Step 5: Existing WhatsApp database check ---
$waDb = Join-Path $PSScriptRoot "whatsapp_local.sqlite3"
if (Test-Path $waDb) {
    Write-Host "[OK] Found existing WhatsApp session database: $waDb" -ForegroundColor Green
}

Write-Host ""
Write-Host "Offline setup complete! Start anytime using start_server.bat" -ForegroundColor Green
