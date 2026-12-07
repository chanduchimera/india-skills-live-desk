@echo off
cd /d "%~dp0"

set PY=..\research-engine\.venv\Scripts\python.exe
if not exist "%PY%" set PY=py -3

echo.
echo  India Phone Desk
echo  ----------------
echo  1. Leave this window open on your PC.
echo  2. On phone (same Wi-Fi), open the Network URL shown below.
echo  3. Or from Cursor on phone, just chat - no need for this app.
echo.

set STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
"%PY%" -m streamlit run phone_desk\app.py --server.headless true --server.address 0.0.0.0 --server.port 8502 --browser.gatherUsageStats false

pause
