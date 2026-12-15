@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tester_tout.ps1" %*
exit /b %ERRORLEVEL%
