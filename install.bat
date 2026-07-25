@echo off
cd /d %~dp0
where python >nul 2>nul || (echo Can cai Python 3.11+ tu python.org & pause & exit /b 1)
where ffmpeg >nul 2>nul || echo CANH BAO: Chua co FFmpeg. Cai bang: winget install Gyan.FFmpeg
python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
copy /Y .env.example .env >nul
copy /Y .env.example .env.local >nul

echo.
echo Cai dat xong. Neu video khong co subtitle YouTube, chay:
echo .venv\Scripts\pip install -r requirements-whisper.txt
echo Sau do bam start.bat
pause
