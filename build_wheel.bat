@echo off
REM ============================================================================
REM  build_wheel.bat - One-shot: clean, build, and verify the graphify wheel.
REM
REM  Produces dist\graphifyy-<version>-py3-none-any.whl and checks it actually
REM  contains the cpp_deep package + the [cpp] extra before declaring success.
REM
REM  Usage:  build_wheel.bat
REM ============================================================================
setlocal
cd /d "%~dp0"

echo [1/4] Cleaning old build artifacts...
if exist dist rmdir /s /q dist
if exist build rmdir /s /q build
for /d %%D in (*.egg-info) do rmdir /s /q "%%D"
for /d %%D in (graphify\*.egg-info) do rmdir /s /q "%%D"

echo [2/4] Ensuring the 'build' backend is available...
python -c "import build" >nul 2>&1 || python -m pip install build -q

echo [3/4] Building wheel...
python -m build --wheel
if errorlevel 1 (
  echo [ERROR] wheel build failed.
  exit /b 1
)

echo [4/4] Verifying wheel contents...
python -c "import glob,os,sys,zipfile; whls=sorted(glob.glob('dist/graphifyy-*.whl'));_=sys.exit('no wheel') if not whls else None; whl=whls[-1]; zf=zipfile.ZipFile(whl); names=zf.namelist(); cpp=[n for n in names if n.startswith('graphify/cpp_deep/') and n.endswith('.py')]; meta=zf.read([n for n in names if n.endswith('METADATA')][0]).decode('utf-8','replace'); skills=[n for n in names if n.endswith('skill.md') or '/skills/' in n]; checks=[('cpp_deep modules', len(cpp)>=10, str(len(cpp))+' py'),('[cpp] extra libclang','libclang' in meta,''),('skill docs',len(skills)>=1,str(len(skills))),('resolver.py','graphify/cpp_deep/resolver.py' in names,'')]; [print('  [%s] %s %s'%('OK ' if c else 'FAIL',l,d)) for l,c,d in checks]; bad=[l for l,c,d in checks if not c]; sys.exit('INCOMPLETE wheel: '+', '.join(bad)) if bad else print('\n[DONE] '+whl); print('  Copy this wheel + install.bat to the target machine.')"
if errorlevel 1 (
  echo [ERROR] wheel verification failed - do not distribute.
  exit /b 1
)
endlocal
