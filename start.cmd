@echo off
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
        "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -m venv .venv || goto fail
    ) else (
        py -3.12 -m venv .venv || goto fail
    )
)
"%PY%" -m pip install -r requirements.txt || goto fail
"%PY%" -m scripts.configure || goto fail
"%PY%" -m scripts.download || goto fail
echo Open http://127.0.0.1:8000 once ready. Your admin token is in .env.
"%PY%" run.py %1
if errorlevel 1 goto fail
exit /b 0
:fail
echo Setup failed. Check the message above and confirm Python 3.12 x64 is installed.
pause
exit /b 1
