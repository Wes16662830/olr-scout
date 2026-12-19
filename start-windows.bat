@echo off
rem OLR Scout: double-click to start. Leave this window open while you use the app.
setlocal
cd /d "%~dp0backend"

rem A finished install leaves .venv\installed.ok (a copy of requirements.txt). If the window
rem was closed half-way, the marker is missing and the install simply runs again. If an update
rem changed requirements.txt, only the packages are brought up to date.
rem The .venv copy of Python points at the Python it was made from. If that Python was removed
rem or replaced (e.g. 3.12 uninstalled after installing 3.13), .venv no longer starts - rebuild it.
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "pass" >nul 2>&1 || goto :rebuild
)
if exist ".venv\installed.ok" (
  "%SystemRoot%\System32\fc.exe" /b requirements.txt ".venv\installed.ok" >nul 2>&1 && goto :screens
  if exist ".venv\Scripts\python.exe" goto :packages
)
goto :fresh

:rebuild
echo The Python that OLR Scout was set up with is no longer on this PC (removed or updated).
echo Setting OLR Scout's Python packages up again with the Python that is installed now.
echo Your settings, lots and results are not affected.

:fresh
echo First run: setting up Python packages. This takes a few minutes - do not close this window.
if exist .venv rmdir /s /q .venv
if exist .venv (
  echo ERROR: could not remove the old backend\.venv folder - close every OLR Scout window and try again.
  pause
  exit /b 1
)

rem Use Python 3.13, 3.12 or 3.11. Brand-new versions such as 3.15 often lack
rem ready-made packages on Windows and then fail asking for C++ Build Tools.
set "PYCMD="
py -3.13 -c "pass" >nul 2>&1 && set "PYCMD=py -3.13"
if not defined PYCMD py -V:3.13 -c "pass" >nul 2>&1 && set "PYCMD=py -V:3.13"
if not defined PYCMD python3.13 -c "pass" >nul 2>&1 && set "PYCMD=python3.13"
if not defined PYCMD py -3.12 -c "pass" >nul 2>&1 && set "PYCMD=py -3.12"
if not defined PYCMD python3.12 -c "pass" >nul 2>&1 && set "PYCMD=python3.12"
if not defined PYCMD py -3.11 -c "pass" >nul 2>&1 && set "PYCMD=py -3.11"
rem 3.14 last: newest supported, used only when none of the above is installed.
if not defined PYCMD py -3.14 -c "pass" >nul 2>&1 && set "PYCMD=py -3.14"
if not defined PYCMD python3.14 -c "pass" >nul 2>&1 && set "PYCMD=python3.14"
if not defined PYCMD goto :wrongpython

echo Using: %PYCMD%
%PYCMD% --version
%PYCMD% -m venv .venv
if not exist ".venv\Scripts\python.exe" goto :wrongpython
".venv\Scripts\python.exe" -m pip install --upgrade pip

:packages
echo Installing / updating Python packages...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :pipfail
copy /y requirements.txt ".venv\installed.ok" >nul

:screens
if exist "..\frontend\dist\index.html" goto :run
echo Building the app screens...
pushd ..\frontend
call npm install
if errorlevel 1 goto :npmfail
call npm run build
if errorlevel 1 goto :npmfail
popd

:run
rem Already running in another window (perhaps minimised)? Then just open it in the browser.
"%SystemRoot%\System32\curl.exe" -s -m 3 http://127.0.0.1:8000/healthz 2>nul | "%SystemRoot%\System32\findstr.exe" /c:"ok" >nul && goto :already
rem Something else holding port 8000? Say so instead of failing with error 10048.
"%SystemRoot%\System32\netstat.exe" -ano | "%SystemRoot%\System32\findstr.exe" /c:":8000 " | "%SystemRoot%\System32\findstr.exe" /c:"LISTENING" >nul && goto :portbusy

echo.
echo OLR Scout is starting - your browser opens http://localhost:8000 automatically.
echo Close this window to stop it.
echo.
set "OLR_SCOUT_OPEN_BROWSER=1"
rem Use SQLAlchemy without its compiled speed-ups: Windows Smart App Control / Application
rem Control policies can block those files ("DLL load failed ... _processors_cy"). Barely slower.
set "DISABLE_SQLALCHEMY_CEXT_RUNTIME=1"
".venv\Scripts\python.exe" -m uvicorn olr_scout.main:app --host 127.0.0.1 --port 8000
echo.
echo OLR Scout stopped. If you did not stop it yourself, the error is shown above.
pause
exit /b

:already
echo.
echo OLR Scout is already running in another window - opening it in your browser.
echo (To restart it, close that other black window first, then run this file again.)
start "" http://localhost:8000
"%SystemRoot%\System32\timeout.exe" /t 8 >nul
exit /b

:portbusy
echo.
echo ERROR: another program is using port 8000, so OLR Scout cannot start.
echo Close every other OLR Scout window. If none is open, an earlier copy is still running
echo without a window: open Task Manager (Ctrl+Shift+Esc) and end "Python", then run this file again.
echo The program holding the port - the last number is its process id (PID):
"%SystemRoot%\System32\netstat.exe" -ano | "%SystemRoot%\System32\findstr.exe" /c:":8000 " | "%SystemRoot%\System32\findstr.exe" /c:"LISTENING"
echo To end it from Command Prompt, type:  taskkill /PID the-number /F
pause
exit /b 1

:wrongpython
echo.
echo ERROR: OLR Scout needs Python 3.13 - 3.14, 3.12 or 3.11 also work.
echo Newer versions such as 3.15 are too new for some packages on Windows.
echo Install 3.13 next to it: open Command Prompt and type
echo     py install 3.13
echo If that command is not recognised, download Python 3.13 from python.org instead.
echo Then double-click this file again.
pause
exit /b 1

:pipfail
echo.
echo ERROR: installing Python packages failed - see the messages above.
echo Check the internet connection and run this file again.
pause
exit /b 1

:npmfail
popd
echo.
echo ERROR: building the app screens failed - see the messages above.
echo Is Node.js installed? Run this file again after installing it.
pause
exit /b 1
