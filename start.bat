@echo off
rem Start the dashboard server in the background (no console window).
setlocal
set "DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath 'pythonw.exe' -ArgumentList '\"%DIR%server.py\"','--port','8765' -WorkingDirectory '%DIR%' -WindowStyle Hidden"
echo Kindle dashboard starting: http://localhost:8765/dashboard.png
