@echo off
setlocal EnableExtensions
title FABOuanes - Diagnostic Systeme Windows
cd /d "%~dp0"
echo.
echo  ===========================================================
echo         FABOUANES ERP - DIAGNOSTIC SYSTEME WINDOWS
echo  ===========================================================
echo.

set "PY_CMD=python"
py -3 --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"

%PY_CMD% -c "import sys, os, socket, importlib.util; from pathlib import Path; from dotenv import dotenv_values; local_env = Path('.env'); app_env = Path(os.environ.get('LOCALAPPDATA', '')) / 'FABOuanes' / '.env'; env_file = app_env if (app_env.exists() and dotenv_values(app_env).get('DATABASE_URL')) else local_env; env_vals = dotenv_values(env_file) if env_file.exists() else {}; port = int((env_vals.get('FAB_PORT') or os.environ.get('FAB_PORT') or '5000')); print(' 1. Version Python      :', sys.version.split()[0], '(OK)' if sys.version_info >= (3, 11) else '(3.11+ REQUIS)'); print(' 2. Certificat SSL      :', 'ACTIF (HTTPS)' if (Path('cert.pem').exists() and Path('key.pem').exists()) else 'NON GENERE (HTTP)'); print(' 3. Fichier .env        :', ('OK -> ' + str(env_file)) if env_vals.get('DATABASE_URL') else ('VIDE/INCOMPLET -> ' + str(env_file) if env_file.exists() else 'ABSENT')); print(' 4. Icone & Splash      :', 'OK' if (Path('static/FABOuanes.ico').exists() and Path('static/icon-192.png').exists()) else 'MANQUANT'); print(' 5. PyWebView (Desktop) :', 'INSTALLE' if importlib.util.find_spec('webview') else 'ABSENT (fallback navigateur)'); print(' 6. OpenPyXL (Excel)    :', 'INSTALLE' if importlib.util.find_spec('openpyxl') else 'ABSENT'); print(' 7. PostgreSQL          :', end=' ', flush=True); exec('''try:\n from app.core.config import settings\n from app.core.database import db_manager\n c = db_manager.connect_database(settings.database_url); c.close()\n print('CONNECTEE AVEC SUCCES')\nexcept Exception as e:\n print('ERREUR ->', e)'''); s = socket.socket(socket.AF_INET, socket.SOCK_STREAM); res = s.connect_ex(('127.0.0.1', port)); s.close(); print(f' 8. Port {port:<14} :', 'DISPONIBLE' if res != 0 else 'EN COURS D UTILISATION (SERVEUR ACTIF)'); print('===========================================================')"

echo.
pause
endlocal
