@echo off
cd /d "%~dp0"
if not exist venv (
    echo Creating virtual environment...
    python -m venv venv
    call venv\Scripts\activate.bat
    echo Installing dependencies (first run may take a few minutes)...
    pip install -r requirements.txt
) else (
    call venv\Scripts\activate.bat
)
echo Starting PaperLens at http://127.0.0.1:7860
python app.py
pause
