@echo off
rem Double-click: start the AITown3 server and the Bevy client (see scripts\play.ps1 for options).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\play.ps1" %*
if errorlevel 1 pause
