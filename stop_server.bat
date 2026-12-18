@echo off
setlocal
cd /d "%~dp0"

:menu
cls
echo ============================================
echo   WhatsApp Collator - Stop Server Utility
echo ============================================
echo.
echo   1. Stop process listening on port 8000
echo   2. Stop all server.py Python processes
echo   3. Stop Scheduled Task (WhatsAppCollatorServer)
echo   4. Run ALL of the above
echo   5. Exit
echo.
set /p choice=Choose an option [1-5] (default: 4): 
set "choice=%choice: =%"
if "%choice%"=="" set "choice=4"

if "%choice%"=="1" goto :by_port
if "%choice%"=="2" goto :by_cmdline
if "%choice%"=="3" goto :by_task
if "%choice%"=="4" goto :all
if "%choice%"=="5" exit /b 0

echo Invalid choice. Please enter 1-5.
pause
goto :menu

:by_port
echo.
echo Stopping process(es) listening on port 8000...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$conns = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; " ^
    "if (-not $conns) { Write-Host 'No process listening on port 8000.' } " ^
    "else { $conns | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { Write-Host \"Killing PID $_...\"; Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue } }"
goto :done

:by_cmdline
echo.
echo Stopping server.py Python process(es)...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$procs = Get-CimInstance Win32_Process -Filter \"CommandLine LIKE '%%server.py%%'\" -ErrorAction SilentlyContinue; " ^
    "if (-not $procs) { Write-Host 'No server.py process found.' } " ^
    "else { $procs | ForEach-Object { Write-Host \"Killing PID $($_.ProcessId)...\"; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } }"
goto :done

:by_task
echo.
echo Stopping Scheduled Task "WhatsAppCollatorServer"...
schtasks /End /TN "WhatsAppCollatorServer" 2>nul
if %errorlevel%==0 (
    echo [OK] Scheduled task stopped.
) else (
    echo Scheduled task was not running or is not installed.
)
goto :done

:all
echo.
echo Running all stop methods...
schtasks /End /TN "WhatsAppCollatorServer" 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$killed = $false; " ^
    "Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { Write-Host \"Killing port 8000 PID $_...\"; Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue; $killed = $true }; " ^
    "Get-CimInstance Win32_Process -Filter \"CommandLine LIKE '%%server.py%%'\" -ErrorAction SilentlyContinue | ForEach-Object { Write-Host \"Killing server.py PID $($_.ProcessId)...\"; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $killed = $true }; " ^
    "if (-not $killed) { Write-Host 'No active server.py or port 8000 process found.' }"

:done
echo.
echo Done.
pause
exit /b 0
