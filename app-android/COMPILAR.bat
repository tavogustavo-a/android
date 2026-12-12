@echo off
cd /d "%~dp0"
title Compilar tupremium androids
echo.
echo Preparando dominio...
py -3 scripts\prepare-branding.py
if errorlevel 1 goto fin
echo.
echo Probando que el panel responda...
py -3 scripts\probar-respuesta.py
if errorlevel 1 (
  echo El panel no respondio. Revisa que este encendido o la URL de DOMINIO.txt
  goto fin
)
echo.
where java >nul 2>&1
if errorlevel 1 (
  echo No hay JDK en este equipo. La prueba del panel si respondio.
  echo Cuando instales Android Studio, vuelve a ejecutar COMPILAR.bat para el APK.
  goto fin
)
if not exist "gradlew.bat" (
  echo Falta gradlew.bat
  goto fin
)
echo Compilando APK debug...
call gradlew.bat :app:assembleDebug --no-daemon
if errorlevel 1 (
  echo LA COMPILACION FALLO.
  goto fin
)
echo COMPILACION CORRECTA
echo APK: %CD%\app\build\outputs\apk\debug\app-debug.apk
:fin
echo.
pause
