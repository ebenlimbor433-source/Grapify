@echo off
REM ============================================================================
REM  install.bat - Install graphify 0.9.8 (with cpp-deep) from the bundled wheel.
REM               Auto-detects uv vs pip and uses the right command.
REM
REM  Usage:
REM    install.bat                  Install from the wheel next to this script.
REM    install.bat MIRROR_URL       Also pass a pip index URL (internal mirror).
REM
REM  Example:
REM    install.bat http://af.hikvision.com.cn/artifactory/api/pypi/pypi/simple/
REM ============================================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "MIRROR=%~1"

REM --- detect installer: uv pip or plain pip ---
set "USE_UV="
where uv >nul 2>&1
if %errorlevel% equ 0 (
  for /f "tokens=*" %%v in ('uv --version 2^>^&1') do set "UV_VER=%%v"
  echo [info] uv detected ^(!UV_VER!^) - using uv pip install.
  set "USE_UV=1"
)

REM --- locate the wheel (prefer dist\, else script dir) ---
set "WHEEL="
for %%F in ("dist\graphifyy-*.whl") do set "WHEEL=%%~fF"
if not defined WHEEL for %%F in ("graphifyy-*.whl") do set "WHEEL=%%~fF"
if not defined WHEEL (
  echo [ERROR] No graphifyy-*.whl found next to this script or in dist\.
  echo         Build it first:  build_wheel.bat
  exit /b 1
)
echo [1/4] Wheel: !WHEEL!

REM --- build pip/uv index args if a mirror was given ---
set "IDX="
if not "!MIRROR!"=="" (
  set "IDX=--index-url !MIRROR! --trusted-host af.hikvision.com.cn"
  echo [info] Using mirror: !MIRROR!
)

REM --- remove any old public build so imports resolve to this one ---
echo [2/4] Removing any previously installed graphifyy...
python -m pip uninstall graphifyy -y >nul 2>&1
uv tool uninstall graphifyy >nul 2>&1

REM --- install the wheel with the cpp extra ---
if defined USE_UV (
  echo [3/4] Installing graphify with [cpp] extra ^(uv pip^)...
  uv pip install --reinstall "!WHEEL![cpp]" !IDX!
  if errorlevel 1 (
    echo [WARN] Install with [cpp] failed ^(libclang may be unavailable^).
    echo        Retrying core-only ^(C/C++ deep pass falls back to tree-sitter^)...
    uv pip install --reinstall "!WHEEL!" !IDX!
  )
) else (
  echo [3/4] Installing graphify with [cpp] extra ^(pip^)...
  python -m pip install --force-reinstall "!WHEEL![cpp]" !IDX!
  if errorlevel 1 (
    echo [WARN] Install with [cpp] failed ^(libclang may be unavailable^).
    echo        Retrying core-only ^(C/C++ deep pass falls back to tree-sitter^)...
    python -m pip install --force-reinstall "!WHEEL!" !IDX!
  )
)

REM --- verify + sync skill docs ---
echo [4/4] Verifying...
python -c "import graphify.cpp_deep, graphify; print('  graphify at:', graphify.__file__)"
if errorlevel 1 (
  echo [ERROR] cpp_deep import failed - wrong version got installed.
  exit /b 1
)
for /f %%v in ('graphify --version 2^>nul') do set "VER=%%v"
echo   version: !VER!
python -c "ok,d=__import__('graphify.cpp_deep',fromlist=['libclang_status']).libclang_status(); print('  libclang:', 'AVAILABLE' if ok else 'MISSING -^> tree-sitter fallback ('+d+')')"

echo   Syncing skill docs ^(graphify install^)...
graphify install >nul 2>&1

echo.
echo [DONE] Installed. Try:  graphify extract ^<path^> --cpp-deep
endlocal
