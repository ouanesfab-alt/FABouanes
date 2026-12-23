@echo off
setlocal EnableExtensions
title FABOuanes ERP - Application Desktop Windows
cd /d "%~dp0"
color 0B

echo.
echo  ===========================================================
echo         FABOUANES ERP - APPLICATION DESKTOP WINDOWS
echo  ===========================================================
echo  Lancement de l'environnement natif Windows 10 / 11...
echo.

set "PY_CMD=python"
py -3 --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"

rem Auto-generation du fichier .env si absent et absent dans LocalAppData
if not exist ".env" if not exist "%LOCALAPPDATA%\FABOuanes\.env" (
    echo [INFO] Generation automatique de la configuration .env...
    %PY_CMD% -c "import secrets; bad={'0000','1111','2222','3333','4444','5555','6666','7777','8888','9999','1234','4321','1230','0123','9876','7508'}; pin=next(p for p in (f'{secrets.randbelow(9000)+1000:04d}' for _ in range(100)) if p not in bad); print('FASTAPI_ENV=production\nDATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/fabouanes\nSECRET_KEY=' + secrets.token_hex(32) + '\nFAB_HOST=127.0.0.1\nFAB_PORT=5000\nFAB_HTTPS=0\nDEFAULT_ADMIN_USERNAME=admin\nDEFAULT_ADMIN_PASSWORD=' + pin + '\nFAB_PASSWORD_MODE=pin')" > .env
)

rem Lancement en mode Fenetre Desktop Windows
%PY_CMD% launcher.py %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERREUR] Le lancement a echoue (code %EXIT_CODE%^).
    echo Lancez DIAGNOSTIC.bat pour verifier la configuration Windows.
    pause
)

endlocal
