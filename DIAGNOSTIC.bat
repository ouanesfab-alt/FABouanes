@echo off
chcp 65001 >nul
setlocal EnableExtensions
title FABOuanes - Diagnostic Système Windows
cd /d "%~dp0"
echo.
echo  ===========================================================
echo         FABOUANES ERP - DIAGNOSTIC SYSTÈME WINDOWS
echo  ===========================================================
echo.

set "PY_CMD=python"
py -3 --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"

%PY_CMD% -c "import sys, os, socket, importlib.util; from pathlib import Path; from dotenv import load_dotenv; load_dotenv('.env'); port = int(os.environ.get('FAB_PORT', '5000') or 5000); print(' 1. Version Python      :', sys.version.split()[0], '(OK)' if sys.version_info >= (3, 11) else '(3.11+ REQUIS)'); print(' 2. Certificat SSL      :', 'ACTIF (HTTPS)' if (Path('cert.pem').exists() and Path('key.pem').exists()) else 'NON GENERE (HTTP)'); print(' 3. Fichier .env        :', 'PRESENT' if Path('.env').exists() else 'ABSENT'); print(' 4. Icone & Splash      :', 'OK' if (Path('static/FABOuanes.ico').exists() and Path('static/icon-192.png').exists()) else 'MANQUANT'); print(' 5. PyWebView (Desktop) :', 'INSTALLE' if importlib.util.find_spec('webview') else 'ABSENT (fallback navigateur)'); print(' 6. OpenPyXL (Excel)    :', 'INSTALLE' if importlib.util.find_spec('openpyxl') else 'ABSENT'); print(' 7. PostgreSQL          :', end=' ', flush=True); exec('''try:\n from app.core.config import settings\n from app.core.database import db_manager\n c = db_manager.connect_database(settings.database_url); c.close()\n print('CONNECTEE AVEC SUCCES')\nexcept Exception as e:\n print('ERREUR ->', e)'''); s = socket.socket(socket.AF_INET, socket.SOCK_STREAM); res = s.connect_ex(('127.0.0.1', port)); s.close(); print(f' 8. Port {port:<14} :', 'DISPONIBLE' if res != 0 else 'EN COURS D UTILISATION (SERVEUR ACTIF)'); print('===========================================================')"

echo.
pause
endlocal
