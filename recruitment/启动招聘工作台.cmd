@echo off
cd /d "%~dp0"
python -X utf8 interview_audio.py --open
if errorlevel 1 pause
