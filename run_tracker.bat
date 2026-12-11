@echo off
rem Запуск демо «Система учета для небольшого производства» локально.
rem Двойной клик — откроется сервер на http://127.0.0.1:8000
cd /d "%~dp0"
echo Запуск сервера: http://127.0.0.1:8000  (Ctrl+C — остановить)
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
