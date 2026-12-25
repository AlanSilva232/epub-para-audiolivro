@echo off
chcp 65001 >nul
cd /d "%~dp0"

python -c "import edge_tts" 2>nul
if errorlevel 1 (
    echo Instalando edge-tts ^(so na primeira vez^)...
    python -m pip install -q edge-tts
    if errorlevel 1 (
        echo Erro ao instalar edge-tts. Verifique sua conexao com a internet.
        pause
        exit /b 1
    )
)

python html_to_mp3.py
if errorlevel 1 pause
