@echo off
rem Startet den Frameo Uploader ohne sichtbares Konsolenfenster.
setlocal
cd /d "%~dp0"

where pythonw >nul 2>nul
if errorlevel 1 (
    echo Python wurde nicht gefunden.
    echo Bitte Python 3.10 oder neuer installieren: https://www.python.org/downloads/
    echo oder die fertige Datei "FrameoUploader.exe" verwenden.
    pause
    exit /b 1
)

start "" pythonw "%~dp0run.pyw"
