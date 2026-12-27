@echo off
setlocal
cd /d "%~dp0"
set "LOG=%~dp0postgres-verification.log"
set "DOCKER=docker"
where docker >nul 2>&1
if errorlevel 1 set "DOCKER=%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin\docker.exe"
if not exist .env (
    echo Missing .env. Restore the project's local configuration first.
    exit /b 1
)
if not exist .venv\Scripts\python.exe (
    echo Missing Python virtual environment.
    exit /b 1
)
echo Tomato Live PostgreSQL verification > "%LOG%"
echo Starting PostgreSQL and Redis. This may take a few minutes...
"%DOCKER%" compose up -d --wait db redis >> "%LOG%" 2>&1
if errorlevel 1 goto failed
echo Docker services ready. Applying migrations...
.venv\Scripts\python.exe manage.py migrate --noinput >> "%LOG%" 2>&1
if errorlevel 1 goto failed
.venv\Scripts\python.exe manage.py check >> "%LOG%" 2>&1
if errorlevel 1 goto failed
echo Running all PostgreSQL integration tests...
.venv\Scripts\python.exe -m pytest -q --tb=short >> "%LOG%" 2>&1
if errorlevel 1 goto failed
echo Verification completed successfully. >> "%LOG%"
type "%LOG%"
exit /b 0
:failed
echo Verification stopped because a command failed. >> "%LOG%"
type "%LOG%"
exit /b 1
