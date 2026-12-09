@echo off
setlocal
cd /d "%~dp0"

set "TASK_NAME=WhatsAppCollatorServer"
set "SERVER_BAT=%~dp0start_server.bat"

if /i "%~1"=="uninstall" goto :uninstall
if /i "%~1"=="/uninstall" goto :uninstall
if /i "%~1"=="--uninstall" goto :uninstall

if not exist "%SERVER_BAT%" (
    echo [ERROR] Could not find "%SERVER_BAT%".
    pause
    exit /b 1
)

net session >nul 2>&1
if %errorlevel%==0 (
    echo Running as Administrator: registering "%TASK_NAME%" to run at Windows boot (before logon^)...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
        "$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c \"\"%SERVER_BAT%\"\"' -WorkingDirectory '%~dp0';" ^
        "$trigger = New-ScheduledTaskTrigger -AtStartup;" ^
        "$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest;" ^
        "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable;" ^
        "Register-ScheduledTask -TaskName '%TASK_NAME%' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null"
) else (
    echo Registering "%TASK_NAME%" to run automatically at Windows logon...
    echo (Tip: Right-click this file and choose "Run as administrator" to start before logon.^)
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
        "$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c \"\"%SERVER_BAT%\"\"' -WorkingDirectory '%~dp0';" ^
        "$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME;" ^
        "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable;" ^
        "Register-ScheduledTask -TaskName '%TASK_NAME%' -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null"
)

if %errorlevel% neq 0 (
    echo [ERROR] Failed to register startup task "%TASK_NAME%".
    pause
    exit /b 1
)

echo.
echo [OK] Startup task "%TASK_NAME%" installed for "%SERVER_BAT%".
echo To remove it later, run: %~nx0 uninstall
pause
exit /b 0

:uninstall
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "Unregister-ScheduledTask -TaskName '%TASK_NAME%' -Confirm:$false -ErrorAction SilentlyContinue"
echo [OK] Startup task "%TASK_NAME%" removed (if it existed^).
pause
exit /b 0
