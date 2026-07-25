@echo off
cd /d %~dp0
if not exist .venv\Scripts\python.exe (
  echo Chua cai dat. Dang chay install.bat...
  call install.bat
  if errorlevel 1 exit /b 1
)
call .venv\Scripts\activate.bat
start "" http://127.0.0.1:8000
python -m uvicorn server:app --host 127.0.0.1 --port 8000
pause
