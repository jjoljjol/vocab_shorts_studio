@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo Python 3가 필요합니다. https://www.python.org/downloads/ 에서 설치해 주세요.
  pause
  exit /b 1
)

if not exist ".venv" (
  echo [1/3] 가상환경을 만듭니다 (.venv)
  python -m venv .venv
)
call ".venv\Scripts\activate.bat"

echo [2/3] 필요한 패키지를 설치합니다 (처음 한 번만 오래 걸립니다)
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt

echo [3/3] 서버를 시작합니다 - 브라우저가 자동으로 열립니다
python server.py --open
pause
