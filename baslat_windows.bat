@echo off
chcp 65001 >nul
echo AL MUSIC kuruluyor ve baslatiliyor...

where python >nul 2>nul
if errorlevel 1 (
    echo HATA: Python bulunamadi. Lutfen python.org adresinden Python 3.10+ kurun.
    pause
    exit /b 1
)

if not exist ".venv" (
    python -m venv .venv
)

call .venv\Scripts\activate.bat
pip install -r requirements.txt
echo.
echo Tarayicinizda http://localhost:8000 adresini acin.
start "" "http://localhost:8000"
python server.py
pause
