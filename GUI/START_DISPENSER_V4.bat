@echo off
chcp 65001 >nul
cd /d "%~dp0"
title TEA LAB Automatic Beverage Dispenser V4
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -m GUI.main
) else (
  python -m GUI.main
)
pause
