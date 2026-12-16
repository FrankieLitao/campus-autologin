@echo off
rem ============================================================
rem  Build both exes  --  needs only csc.exe (ships with Windows)
rem
rem    ..\campus.exe       console launcher   (scripts / scheduler)
rem    ..\CampusAuth.exe   GUI application    (double-click)
rem
rem  Usage:  build.cmd
rem ============================================================
setlocal
cd /d "%~dp0"

set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo [x] Cannot find csc.exe ^(.NET Framework compiler^).
  exit /b 1
)

rem ---- icon (optional; skipped if Pillow is missing) ----
set "ICO="
set "RES="
set "PY=%CAMPUS_PYTHON%"
if not defined PY (
  for /f "delims=" %%i in ('where python 2^>nul') do if not defined PY set "PY=%%i"
)
if defined PY (
  "%PY%" make_icon.py >nul 2>nul
)
if exist campus.ico (
  set "ICO=/win32icon:campus.ico"
  set "RES=/resource:campus.ico,CampusIcon.ico"
) else (
  echo [!] campus.ico not found - building without icon
)

set "REFS=/reference:System.dll,System.Drawing.dll,System.Windows.Forms.dll,System.Web.Extensions.dll"

rem ---- UI images (embedded resources) ----
set "UI_RES=/resource:assets\bg.jpg,CampusBg.jpg /resource:assets\tray.jpg,CampusTray.jpg /resource:assets\offline.jpg,CampusOffline.jpg /resource:assets\watermark.jpg,CampusWatermark.jpg"

echo [1/2] console launcher -^> campus.exe
"%CSC%" /nologo /target:exe /codepage:65001 /optimize+ /platform:anycpu ^
  /out:"..\campus.exe" %ICO% ^
  CampusCore.cs campus_launcher.cs AssemblyInfo.cs
if errorlevel 1 (
  echo [x] console build failed.
  exit /b 1
)

echo [2/2] GUI application -^> CampusAuth.exe
"%CSC%" /nologo /target:winexe /codepage:65001 /optimize+ /platform:anycpu ^
  /win32manifest:app.manifest ^
  /out:"..\CampusAuth.exe" %ICO% %RES% %UI_RES% %REFS% ^
  CampusCore.cs CampusGui.cs SettingsDialog.cs AssemblyInfo.cs
if errorlevel 1 (
  echo [x] GUI build failed.
  exit /b 1
)

echo.
echo [ok] %~dp0..\campus.exe      ^(console^)
for %%f in ("..\campus.exe") do echo      %%~zf bytes
echo [ok] %~dp0..\CampusAuth.exe  ^(GUI^)
for %%f in ("..\CampusAuth.exe") do echo      %%~zf bytes
exit /b 0
