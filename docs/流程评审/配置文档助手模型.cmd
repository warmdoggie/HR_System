@echo off
cd /d "%~dp0..\.."
python -X utf8 scripts\youlong_token.py
if errorlevel 1 pause
