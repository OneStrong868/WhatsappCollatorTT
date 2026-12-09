@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0offline_packages\ffmpeg" set "PATH=%~dp0offline_packages\ffmpeg;%PATH%"
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment not found at .venv\Scripts\python.exe
    echo Run setup_windows.ps1 first to create the environment.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" server.py %*
