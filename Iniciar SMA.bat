@echo off
rem Doble clic: arranca el panel y el sistema, preguntando el modo.
rem El panel queda en su propia ventana y sigue mostrando la ultima corrida
rem cuando el sistema termina (D2: el panel no depende del sistema).
chcp 65001 >nul
title SMA Bazurto
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo No encuentro .venv. Crea el entorno primero:
    echo   py -3.14 -m venv .venv
    echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
    pause
    exit /b 1
)

echo.
echo   SMA Bazurto
echo   ===========
echo   [R] Modo real      camara, microfono, altavoces y correo
echo   [S] Modo simulado  corrida guionizada, sin hardware
echo.
choice /c RS /n /m "  Elige R o S: "
if errorlevel 2 (set "MODO=") else (set "MODO=--real")

rem El panel solo se arranca si no hay ya uno escuchando en el 8000.
netstat -ano | findstr /r /c:"127.0.0.1:8000 .*LISTENING" >nul
if errorlevel 1 (
    start "Panel SMA Bazurto" /min .venv\Scripts\python.exe -m sma.panel
    timeout /t 3 /nobreak >nul
) else (
    echo   El panel ya estaba en marcha.
)
start "" http://127.0.0.1:8000

echo.
if defined MODO (
    echo   Arrancando en modo REAL. Pulsa q en la ventana de la camara para parar.
) else (
    echo   Arrancando en modo SIMULADO. Termina solo.
)
echo.
.venv\Scripts\python.exe main.py %MODO%

echo.
echo   El sistema termino. El panel sigue abierto con la ultima corrida;
echo   cierra su ventana "Panel SMA Bazurto" cuando ya no lo necesites.
pause
