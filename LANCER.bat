@echo off
setlocal EnableExtensions
title FABOuanes ERP - Application Desktop Windows
cd /d "%~dp0"

set "PY_CMD=python"
set "PY_EXE="
py -3 --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"

for /f "delims=" %%I in ('%PY_CMD% -c "import sys; print(sys.executable)" 2^>nul') do set "PY_EXE=%%I"
set "PYW_EXE="
if defined PY_EXE (
    for %%D in ("%PY_EXE%") do (
        if exist "%%~dpDpythonw.exe" set "PYW_EXE=%%~dpDpythonw.exe"
    )
)

rem Auto-generation du fichier .env si absent et absent dans LocalAppData
if not exist ".env" if not exist "%LOCALAPPDATA%\FABOuanes\.env" (
    echo [INFO] Generation automatique de la configuration .env...
    if exist ".env.tmp" del /f /q ".env.tmp" >nul 2>&1
    %PY_CMD% -c "import secrets; bad={'0000','1111','2222','3333','4444','5555','6666','7777','8888','9999','1234','4321','1230','0123','9876','7508'}; pin=next(p for p in (f'{secrets.randbelow(9000)+1000:04d}' for _ in range(100)) if p not in bad); print('FASTAPI_ENV=production\nDATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/fabouanes\nSECRET_KEY=' + secrets.token_hex(32) + '\nFAB_HOST=127.0.0.1\nFAB_PORT=5000\nFAB_HTTPS=0\nDEFAULT_ADMIN_USERNAME=admin\nDEFAULT_ADMIN_PASSWORD=' + pin + '\nFAB_PASSWORD_MODE=pin')" > .env.tmp
    if errorlevel 1 (
        if exist ".env.tmp" del /f /q ".env.tmp" >nul 2>&1
        echo [ERREUR] Echec de la generation de .env ^(verifiez Python 3.11+^).
    ) else (
        for %%A in (".env.tmp") do if %%~zA GTR 0 (
            move /y ".env.tmp" ".env" >nul
        ) else (
            del /f /q ".env.tmp" >nul 2>&1
            echo [ERREUR] Fichier .env genere vide ^(verifiez Python 3.11+^).
        )
    )
)

rem Conserver la console uniquement en mode serveur / diagnostic
set "KEEP_CONSOLE=0"
for %%A in (%*) do (
    if /i "%%~A"=="--server" set "KEEP_CONSOLE=1"
    if /i "%%~A"=="--server-only" set "KEEP_CONSOLE=1"
    if /i "%%~A"=="--network-server" set "KEEP_CONSOLE=1"
    if /i "%%~A"=="--bootstrap-only" set "KEEP_CONSOLE=1"
    if /i "%%~A"=="--console" set "KEEP_CONSOLE=1"
    if /i "%%~A"=="--debug" set "KEEP_CONSOLE=1"
)

if "%KEEP_CONSOLE%"=="0" if defined PYW_EXE (
    start "" "%PYW_EXE%" launcher.py %*
    exit /b 0
)

rem Lancement console (mode serveur / diagnostic / fallback si pythonw absent)
color 0B
echo FABOuanes - Demarrage...
%PY_CMD% launcher.py %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERREUR] Le lancement a echoue (code %EXIT_CODE%^).
    echo Lancez DIAGNOSTIC.bat pour verifier la configuration Windows.
    pause
)

endlocal
