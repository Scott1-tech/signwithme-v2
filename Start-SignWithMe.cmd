@echo off
setlocal
cd /d "%~dp0" || exit /b 1
where docker >nul 2>&1 || goto :docker_missing
docker compose version >nul 2>&1 || goto :docker_missing
docker info >nul 2>&1 || goto :docker_missing
rem First run: create .env (random secrets, this PC's office address, sign-up
rem off). Every run: open port 3000 for the office network when run as
rem administrator. An existing .env is never changed.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows\start.ps1" -Prepare
if errorlevel 1 goto :failed
docker compose -p signwithme-local up --build -d
if errorlevel 1 goto :failed
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows\start.ps1" -Addresses
pause
exit /b 0
:docker_missing
echo Start Docker Desktop with Linux containers and Docker Compose, then try again.
:failed
pause
exit /b 1
