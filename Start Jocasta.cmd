@echo off
rem OpenJocasta Windows launcher (the counterpart of scripts/start-jocasta.sh).
rem
rem   Start Jocasta.cmd            Ollama (if needed) + API server + HUD, then open the HUD
rem   Start Jocasta.cmd --desktop  the background tray app instead (tray icon near the
rem                               clock + floating orb + "Jocasta" wake word); it starts
rem                               the server and HUD itself
rem
rem Each service runs in its own minimized window; close that window to stop it.
rem Overrides: JOCASTA_HOST, JOCASTA_PORT, JOCASTA_HUD_PORT, OLLAMA_HOST.
setlocal EnableExtensions
cd /d "%~dp0"
set "ROOT=%~dp0"
set "PY=%ROOT%.venv\Scripts\python.exe"
set "VITE=%ROOT%frontend\node_modules\.bin\vite.cmd"
set "STATE=%USERPROFILE%\.openjarvis"
if not defined JOCASTA_HOST set "JOCASTA_HOST=127.0.0.1"
if not defined JOCASTA_PORT set "JOCASTA_PORT=8000"
if not defined JOCASTA_HUD_PORT set "JOCASTA_HUD_PORT=5173"
if not defined OLLAMA_HOST set "OLLAMA_HOST=http://127.0.0.1:11434"
set "API_URL=http://%JOCASTA_HOST%:%JOCASTA_PORT%"
set "HUD_URL=http://127.0.0.1:%JOCASTA_HUD_PORT%/jocasta"

if /i "%~1"=="--desktop" (
    if not exist "%ROOT%.venv\Scripts\pythonw.exe" goto no_venv
    start "" "%ROOT%.venv\Scripts\pythonw.exe" -m jocasta.jocasta_desktop --open
    exit /b 0
)
if /i "%~1"=="--help" goto usage
if /i "%~1"=="-h" goto usage

if not exist "%PY%" goto no_venv
if not exist "%VITE%" (
    echo [OpenJocasta] Error: frontend dependencies are not installed.
    echo Run: cd frontend ^&^& npm install --engine-strict=false
    pause
    exit /b 1
)
if not exist "%STATE%" mkdir "%STATE%"

rem Optional keys file (KEY=value lines, # comments). Values are never printed.
if exist "%STATE%\cloud-keys.env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%STATE%\cloud-keys.env") do (
        if not "%%B"=="" set "%%A=%%B"
    )
)

rem 1. Ollama
curl.exe -fsS --max-time 2 "%OLLAMA_HOST%/api/tags" >nul 2>&1
if not errorlevel 1 (
    echo [OpenJocasta] Ollama is already running at %OLLAMA_HOST%
    goto start_api
)
where ollama >nul 2>&1
if errorlevel 1 (
    echo [OpenJocasta] Warning: 'ollama' not found on PATH; continuing without local Ollama.
    goto start_api
)
echo [OpenJocasta] Starting Ollama...
start "OpenJocasta Ollama" /min ollama serve
set /a TRIES=0
:wait_ollama
curl.exe -fsS --max-time 1 "%OLLAMA_HOST%/api/tags" >nul 2>&1
if not errorlevel 1 (
    echo [OpenJocasta] Ollama ready at %OLLAMA_HOST%
    goto start_api
)
set /a TRIES+=1
if %TRIES% geq 30 (
    echo [OpenJocasta] Warning: Ollama did not answer in time; continuing.
    goto start_api
)
ping -n 2 127.0.0.1 >nul
goto wait_ollama

rem 2. Backend API server
:start_api
curl.exe -fsS --max-time 1 "%API_URL%/health" >nul 2>&1
if not errorlevel 1 (
    echo [OpenJocasta] Backend API server is already running at %API_URL%
    goto start_hud
)
echo [OpenJocasta] Starting backend API server on %API_URL%...
start "OpenJocasta API" /min "%PY%" -m jocasta.cli serve --host %JOCASTA_HOST% --port %JOCASTA_PORT%
set /a TRIES=0
:wait_api
curl.exe -fsS --max-time 1 "%API_URL%/health" >nul 2>&1
if not errorlevel 1 (
    echo [OpenJocasta] Backend API server is healthy.
    goto start_hud
)
set /a TRIES+=1
if %TRIES% geq 40 (
    echo [OpenJocasta] Warning: the API server is not healthy yet; check the "OpenJocasta API" window.
    goto start_hud
)
ping -n 2 127.0.0.1 >nul
goto wait_api

rem 3. Frontend HUD (Vite)
:start_hud
echo [OpenJocasta] Starting frontend HUD at %HUD_URL%...
set "OPENJARVIS_VITE_PROXY_TARGET=%API_URL%"
start "OpenJocasta HUD" /min /d "%ROOT%frontend" "%VITE%" --host 127.0.0.1 --port %JOCASTA_HUD_PORT%
set /a TRIES=0
:wait_hud
curl.exe -fsS --max-time 1 "http://127.0.0.1:%JOCASTA_HUD_PORT%/" >nul 2>&1
if not errorlevel 1 goto open_hud
set /a TRIES+=1
if %TRIES% geq 30 goto open_hud
ping -n 2 127.0.0.1 >nul
goto wait_hud

:open_hud
start "" "%HUD_URL%"
echo [OpenJocasta] Running. HUD: %HUD_URL% ^| API: %API_URL%
echo [OpenJocasta] Close the "OpenJocasta API" and "OpenJocasta HUD" windows to stop.
exit /b 0

:no_venv
echo [OpenJocasta] Error: Python virtualenv not found at "%ROOT%.venv".
echo Run: uv sync --python 3.12 --extra server --extra desktop --extra jocasta-desktop --extra browser
pause
exit /b 1

:usage
echo Usage: "Start Jocasta.cmd" [--desktop]
echo.
echo   (no option)  Start Ollama if needed, the API server (%API_URL%)
echo                and the HUD (%HUD_URL%), then open the HUD
echo   --desktop    Start the background tray app with the "Jocasta" wake word
exit /b 0
