@echo off
setlocal EnableExtensions
title FABOuanes ERP - Installateur Tout-en-Un Windows
color 0B

echo.
echo  FABOuanes ERP - Telechargement et installation automatique...
echo  (Python, PostgreSQL, application, raccourci Bureau et lancement)
echo.

if exist "%~dp0setup_windows.ps1" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_windows.ps1"
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "irm 'https://raw.githubusercontent.com/ouanesfab-alt/FABouanes/main/setup_windows.ps1' | iex"
)

if errorlevel 1 (
    echo.
    echo [ERREUR] L'installation a rencontre un probleme.
    pause
    exit /b 1
)

endlocal
