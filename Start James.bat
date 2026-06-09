@echo off
REM ============================================================
REM  James v3.0 - Desktop launcher for KAI Automation Systems
REM  Opens two terminals: Foundry Local (model) and James API.
REM  Self-elevates to Administrator for reliable NPU/service access.
REM ============================================================

REM --- Self-elevate to Administrator ---
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator privileges...
    powershell -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

title James Launcher
cd /d "%~dp0"

echo.
echo [1/4] Stopping any previous James API on port 8080 (so the new ui/index.html is loaded)...
powershell -NoProfile -Command "$pids = @(); try { $pids = Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction Stop | Select-Object -ExpandProperty OwningProcess -Unique } catch {}; foreach ($p in $pids) { try { Stop-Process -Id $p -Force -ErrorAction Stop; Write-Host ('  killed PID ' + $p) } catch {} }"
timeout /t 2 /nobreak >nul

echo [2/4] Starting Microsoft Foundry Local and loading the model...
start "Foundry Local" cmd /k "foundry model run qwen2.5-7b-instruct-qnn-npu:2"

echo [3/4] Waiting 12 seconds for Foundry to initialise (dynamic port)...
timeout /t 12 /nobreak >nul

echo [4/4] Starting James API (auto-detects the Foundry port)...
start "James API" cmd /k "cd /d "%~dp0" && call .venv\Scripts\activate.bat && python -m api.main"

echo Waiting for James API to come online...
set /a "ATTEMPTS=0"
:WAIT_LOOP
timeout /t 2 /nobreak >nul
set /a "ATTEMPTS+=1"
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8080/status' -UseBasicParsing -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }"
if %errorlevel% equ 0 goto ONLINE
if %ATTEMPTS% geq 45 goto TIMEOUT
goto WAIT_LOOP

:ONLINE
echo James is online. Opening browser...
REM Use explorer.exe so the URL opens in the standard user context, not elevated.
start "" explorer.exe "http://127.0.0.1:8080/ui/"
goto DONE

:TIMEOUT
echo James did not come online within 90 seconds.
echo Open http://127.0.0.1:8080/ui/ manually once the James API window is ready.

:DONE
echo.
echo James is running. You can close this launcher window.
timeout /t 4 /nobreak >nul
exit /b
