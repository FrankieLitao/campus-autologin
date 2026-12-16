@echo off
rem ============================================================
rem  campus_auth launcher  --  usage:  campus <command> [options]
rem    campus recon     scan the portal (run this while OFFLINE)
rem    campus login     authenticate once
rem    campus watch     daemon: auto re-authenticate when dropped
rem    campus status    connectivity only
rem    campus logout    log out once
rem    campus init      regenerate config.ini
rem
rem  Python lookup order -- identical to the two .exe launchers
rem  (see launcher/CampusCore.cs):
rem    1) %CAMPUS_PYTHON%
rem    2) .\python\python.exe        <- portable build uses this
rem    3) %USERPROFILE%\.dsh\dsh-runtimes\*\dependencies\python
rem    4) py / python on PATH
rem
rem  KEEP THIS FILE PURE ASCII. cmd.exe reads .cmd in the OEM
rem  codepage (GBK on zh-CN), so UTF-8 Chinese here turns into
rem  garbage command lines and the whole launcher breaks.
rem  Never hardcode an absolute path either: it would not run on
rem  anyone else's machine.
rem ============================================================
setlocal
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

set "PY="

rem ---- 1) explicit ----
if defined CAMPUS_PYTHON if exist "%CAMPUS_PYTHON%" set "PY=%CAMPUS_PYTHON%"
if defined PY goto :run

rem ---- 2) portable python shipped next to this script ----
if exist "%~dp0python\python.exe" set "PY=%~dp0python\python.exe"
if defined PY goto :run

rem ---- 3) DSH bundled runtime (path built from env, not hardcoded) ----
if not defined PY for /d %%d in ("%USERPROFILE%\.dsh\dsh-runtimes\*") do (
  if not defined PY if exist "%%d\dependencies\python\python.exe" set "PY=%%d\dependencies\python\python.exe"
)
if defined PY goto :run

rem ---- 4) PATH ----
if not defined PY for %%i in (py.exe) do set "PY=%%~$PATH:i"
if not defined PY for %%i in (python.exe) do set "PY=%%~$PATH:i"

rem  Skip the Microsoft Store stub: it only opens the Store page and
rem  never actually runs anything. CampusCore.cs skips it for the same
rem  reason -- keep the two in sync.
if defined PY echo "%PY%"| findstr /i /c:"WindowsApps" >nul && set "PY="

:run
if not defined PY (
  echo.
  echo  [x] Python not found.
  echo      A portable release ships its own python\ folder - if that is
  echo      missing, re-extract the complete package.
  echo      You can also set CAMPUS_PYTHON to your python.exe.
  echo.
  exit /b 1
)

"%PY%" "%~dp0campus_auth.py" %*
exit /b %ERRORLEVEL%
