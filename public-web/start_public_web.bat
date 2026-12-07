@echo off
cd /d "%~dp0"
echo Starting India Skills Public Web on http://127.0.0.1:8080
py -3 -m pip install -r requirements.txt -q
py -3 -m uvicorn app:app --host 0.0.0.0 --port 8080
pause
