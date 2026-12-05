@echo off
title WeLearn Auto_WeLearn
cd /d "%~dp0"
set "PYEXE=C:\Users\ASUS\Desktop\Auto_WeLearn-1.0b\.venv\Scripts\python.exe"
if not exist "%PYEXE%" (
    echo [ERROR] interpreter not found: %PYEXE%
    pause
    exit /b 1
)
"%PYEXE%" main.py
if errorlevel 1 (
    echo.
    echo [ERROR] exit code %errorlevel%
    pause
)
