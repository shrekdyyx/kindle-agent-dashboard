@echo off
rem Stop the dashboard server using logs\server.pid.
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -Command "$f='%~dp0logs\server.pid'; $p=Get-Content -Raw $f -ErrorAction SilentlyContinue; if ($p) { Stop-Process -Id ([int]$p.Trim()) -Force -ErrorAction SilentlyContinue; Remove-Item $f -ErrorAction SilentlyContinue; 'dashboard stopped (pid ' + $p.Trim() + ')' } else { 'no pid file: server not running?' }"
