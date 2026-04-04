@echo off
title AI Trader Daily Scan
echo ========================================================
echo Running AI Market Scanners...
echo ========================================================
echo.

:: Ensure we are perfectly inside the working directory
cd /d "c:\Alok\AI\Antigravity\AI_trader"

echo [1/2] Scanning Unusual Options Data...
python ai_options_scanner.py
echo.

echo [2/2] Running Main Swing Trader Sentiment...
python trading_app.py --file my_tickers.txt
echo.

echo ========================================================
echo Scans Complete!
echo You may close this window.
echo ========================================================
pause
