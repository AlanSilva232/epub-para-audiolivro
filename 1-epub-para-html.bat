@echo off
chcp 65001 >nul
cd /d "%~dp0"

python -c "import bs4, lxml" 2>nul
if errorlevel 1 (
    echo Instalando dependencias ^(beautifulsoup4, lxml^)...
    python -m pip install -q beautifulsoup4 lxml
    if errorlevel 1 (
        echo Erro ao instalar dependencias.
        pause
        exit /b 1
    )
)

python epub_to_html.py
if errorlevel 1 pause
