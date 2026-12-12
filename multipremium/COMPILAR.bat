@echo off
cd /d "%~dp0"
set PY=..\panel\.venv\Scripts\python.exe
if not exist "%PY%" (
  echo Falta el entorno del panel.
  exit /b 1
)
"%PY%" -m pip install pyinstaller
"%PY%" -m PyInstaller --noconsole --onefile --name multipremium --distpath dist --workpath build --specpath build boot.py
copy /Y dist\multipremium.exe multipremium.exe
echo Listo: multipremium.exe
