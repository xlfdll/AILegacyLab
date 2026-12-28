@echo off
rem Runs labctl with the lab's own Python (the venv folder in the lab's data
rem folder, made with "uv venv"), or with the python on the PATH without one.
setlocal
if not defined AILAB_HOME if exist "%~dp0.env" for /f "usebackq eol=# tokens=1,* delims==" %%a in ("%~dp0.env") do if /i "%%a"=="AILAB_HOME" set "AILAB_HOME=%%~b"
set "LABPY=python"
if defined AILAB_HOME if exist "%AILAB_HOME%\venv\Scripts\python.exe" set "LABPY=%AILAB_HOME%\venv\Scripts\python.exe"
"%LABPY%" -I "%~dp0labctl\labctl.py" %*
