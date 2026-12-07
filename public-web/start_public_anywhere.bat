@echo off
cd /d "%~dp0"
set CF=%~dp0..\india-day-trader-skill\tools\cloudflared.exe
if not exist "%CF%" (
  echo cloudflared.exe missing: india-day-trader-skill\tools\cloudflared.exe
  pause
  exit /b 1
)

echo Starting India Skills Public Web on http://127.0.0.1:8080
start "IndiaSkillsWeb" cmd /c "py -3 -m pip install -r requirements.txt -q & py -3 -m uvicorn app:app --host 127.0.0.1 --port 8080"
timeout /t 4 /nobreak >nul

echo.
echo Opening temporary public HTTPS link...
echo Leave BOTH windows open. Link changes each restart.
echo Anyone with the link can open the site while it runs.
echo.

"%CF%" tunnel --url http://127.0.0.1:8080
pause
