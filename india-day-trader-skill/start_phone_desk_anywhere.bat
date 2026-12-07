@echo off
cd /d "%~dp0"

set PY=..\research-engine\.venv\Scripts\python.exe
if not exist "%PY%" set PY=py -3
set CF=%~dp0tools\cloudflared.exe

if not exist "%CF%" (
  echo cloudflared.exe missing in tools\ — re-download portable file needed.
  pause
  exit /b 1
)

echo.
echo  India Trade Desk — ANY network (no admin install)
echo  -------------------------------------------------
echo  1) Starts desk on this PC
echo  2) Opens a temporary public HTTPS link via Cloudflare
echo  3) Open that link on your phone (any Wi-Fi / mobile data)
echo  4) Link changes each time you restart this script
echo  5) Leave BOTH windows open while using the phone
echo.
echo  Security: anyone with the link can open the desk while it runs.
echo  Stop this script when finished.
echo.

set STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

start "IndiaTradeDesk" cmd /c ""%PY%" -m streamlit run phone_desk\app.py --server.headless true --server.address 127.0.0.1 --server.port 8502 --browser.gatherUsageStats false"

timeout /t 5 /nobreak >nul

echo Starting public tunnel... look for https://....trycloudflare.com below
echo.

"%CF%" tunnel --url http://127.0.0.1:8502

pause
