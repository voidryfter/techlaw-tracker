@echo off
title Tech Law Tracker
cd /d "%~dp0"
echo Running a quick test on the 25 most relevant bills.
echo Leave this window open. The report opens in your browser when it finishes.
echo.
where python >nul 2>nul
if %errorlevel%==0 (python techlaw_tracker.py --max-bills 25) else (py techlaw_tracker.py --max-bills 25)
echo.
echo Finished. If you see an error above, copy the text before closing this window.
pause
