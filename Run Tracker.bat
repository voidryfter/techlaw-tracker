@echo off
title Tech Law Tracker
cd /d "%~dp0"
echo Running the full tracker. This usually takes 10 to 20 minutes.
echo Leave this window open. The report opens in your browser when it finishes.
echo.
where python >nul 2>nul
if %errorlevel%==0 (python techlaw_tracker.py) else (py techlaw_tracker.py)
echo.
echo Finished. If you see an error above, copy the text before closing this window.
pause
