@echo off
setlocal
set "SUBTITLE_APP=%~dp0subtitle_downloader.py"
set "SUBTITLE_RUNTIME=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%SUBTITLE_RUNTIME%" (
    "%SUBTITLE_RUNTIME%" -B "%SUBTITLE_APP%"
    goto :finished
)
where py.exe >nul 2>&1
if not errorlevel 1 (
    py.exe -3 -B "%SUBTITLE_APP%"
    goto :finished
)
python.exe -B "%SUBTITLE_APP%"
:finished
if errorlevel 1 pause
