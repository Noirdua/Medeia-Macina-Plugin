@echo off
setlocal
set "HERE=%~dp0"
set "PY="
if exist "%HERE%..\..\.venv\Scripts\pythonw.exe" set "PY=%HERE%..\..\.venv\Scripts\pythonw.exe"
if not defined PY if exist "%HERE%..\..\.venv\Scripts\python.exe" set "PY=%HERE%..\..\.venv\Scripts\python.exe"
if not defined PY if exist "%HERE%..\..\venv\Scripts\pythonw.exe" set "PY=%HERE%..\..\venv\Scripts\pythonw.exe"
if not defined PY (
  where pythonw >nul 2>&1 && set "PY=pythonw"
)
if not defined PY set "PY=python"
"%PY%" "%HERE%launch.py" %*
exit /b %ERRORLEVEL%
