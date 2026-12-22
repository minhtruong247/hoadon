@echo off
cd /d "%~dp0"
echo Dang khoi dong ung dung Chuan Hoa Hoa Don GTGT...
start "" "http://127.0.0.1:8765"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8765
pause
