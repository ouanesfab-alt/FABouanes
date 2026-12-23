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

%PY_CMD% -c "import sys, os, socket, importlib.util; from pathlib import Path; exec('''def _rd(p):\n d={}\n if not p.exists(): return d\n for ln in p.read_text(encoding='utf-8', errors='ignore').splitlines():\n  ln=ln.strip()\n  if ln and not ln.startswith('#') and '=' in ln:\n   k,v=ln.split('=',1); d[k.strip()]=v.strip().strip(chr(34)+chr(39))\n return d'''); local_env=Path('.env'); app_env=Path(os.environ.get('LOCALAPPDATA',''))/'FABOuanes'/'.env'; env_file=local_env if (local_env.exists() and _rd(local_env).get('DATABASE_URL')) else app_env; env_vals=_rd(env_file); port=int(env_vals.get('FAB_PORT') or os.environ.get('FAB_PORT') or '5000'); db_url=env_vals.get('DATABASE_URL') or os.environ.get('DATABASE_URL',''); print(' 1. Version Python      :', sys.version.split()[0], '(OK)' if sys.version_info >= (3,11) else '(3.11+ REQUIS)'); print(' 2. Certificat SSL      :', 'ACTIF (HTTPS)' if (Path('cert.pem').exists() and Path('key.pem').exists()) else 'NON GENERE (HTTP)'); print(' 3. Fichier .env        :', ('OK -> '+str(env_file)) if db_url else ('VIDE/INCOMPLET -> '+str(env_file) if env_file.exists() else 'ABSENT')); print(' 4. Icone & Splash      :', 'OK' if (Path('static/FABOuanes.ico').exists() and Path('static/icon-192.png').exists()) else 'MANQUANT'); print(' 5. PyWebView (Desktop) :', 'INSTALLE' if importlib.util.find_spec('webview') else 'ABSENT (fallback navigateur)'); print(' 6. OpenPyXL (Excel)    :', 'INSTALLE' if importlib.util.find_spec('openpyxl') else 'ABSENT'); print(' 7. python-dotenv       :', 'INSTALLE' if importlib.util.find_spec('dotenv') else 'ABSENT'); print(' 8. greenlet (asyncio)  :', 'INSTALLE' if importlib.util.find_spec('greenlet') else 'ABSENT'); print(' 9. PostgreSQL          :', end=' ', flush=True); exec('''try:\n if not db_url: raise RuntimeError('DATABASE_URL manquant')\n from app.core.database import pool_manager\n c=pool_manager.connect_database(db_url); c.close(); print('CONNECTEE AVEC SUCCES')\nexcept Exception as e:\n print('ERREUR ->', e)'''); s=socket.socket(socket.AF_INET,socket.SOCK_STREAM); res=s.connect_ex(('127.0.0.1',port)); s.close(); print(f'10. Port {port:<14} :', 'DISPONIBLE' if res!=0 else 'EN COURS D UTILISATION (SERVEUR ACTIF)'); print('===========================================================')"

echo.
pause
endlocal
