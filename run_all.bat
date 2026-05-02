@echo off
title AI Trader Master Execution
echo ========================================================
echo Executing All Scripts in AI Trader Project
echo ========================================================
echo.

:: Ensure we are perfectly inside the working directory
cd /d "c:\Alok\AI\Antigravity\AI_trader"

echo [1/5] Running Standard Options_Scanner.py..
python options_scanner.py
echo.

echo [2/5] Running Internet_Options_Scanner.py..
python internet_options_scanner.py
echo.

echo [3/5] Running AI_Options_Scanner.py..
python ai_options_scanner.py
echo.

echo [4/5] Running Trading_App.py Sentiment Scan...
python trading_app.py --file custom_tickers.txt
echo.

echo [5/5] Running Paper_Trader.py..
python paper_trader.py
echo.

echo ========================================================
echo All Executions Complete!
echo You may close this window.
echo ========================================================
pause
