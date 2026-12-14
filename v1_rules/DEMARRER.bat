@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Assistant d'import Cegid - demarrage ===
if not exist .venv\ (
  echo Creation de l'environnement Python...
  python -m venv .venv
)
call .venv\Scripts\activate
echo Installation des dependances (hors-ligne, depuis wheels\)...
pip install --no-index --find-links wheels fastapi uvicorn rapidfuzz python-multipart python-dotenv >nul 2>&1
if errorlevel 1 (
  echo ERREUR d'installation. Verifie que le dossier wheels\ contient les .whl.
  pause
  exit /b 1
)
echo.
echo Serveur demarre : ouvre http://localhost:8000
echo (Ctrl+C pour arreter)
echo.
python rest_api.py
pause
