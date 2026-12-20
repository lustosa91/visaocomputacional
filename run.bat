@echo off
setlocal
set VENV_DIR=C:\VisaoData\.venv

if not exist "%VENV_DIR%\Scripts\activate.bat" (
    echo Virtualenv nao encontrado em %VENV_DIR%.
    echo Consulte o README.md para criar o ambiente antes de executar.
    exit /b 1
)

call "%VENV_DIR%\Scripts\activate.bat"
python -m app
