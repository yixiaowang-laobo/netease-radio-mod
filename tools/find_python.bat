@echo off
chcp 936 >nul
rem ============================================================
rem  Find a usable Python 3.8+ interpreter, or download & install one.
rem
rem  On success sets PYEXE to the full path of python.exe.
rem  Returns 0 = found/installed, 1 = not found and auto-install failed.
rem
rem  Usage:
rem    call find_python.bat          -> find only, never download
rem    call find_python.bat /auto    -> find; if missing, auto-download+install
rem
rem  File is GBK-encoded (chcp 936 at top); keep it GBK + CRLF, do not save as UTF-8.
rem ============================================================
set "PYEXE="
set "PY_AUTOINSTALL="
if /i "%~1"=="/auto" set "PY_AUTOINSTALL=1"

rem ---- A) try to locate an existing interpreter -------------------
call :DETECT
if defined PYEXE exit /b 0

rem ---- B) optional auto-install -----------------------------------
if not defined PY_AUTOINSTALL exit /b 1
call :INSTALL
if errorlevel 1 exit /b 1

rem  After installing, give the new install a moment and detect again.
call :DETECT
if defined PYEXE exit /b 0
exit /b 1

rem ============================================================
rem  DETECT: set PYEXE if a 3.8+ interpreter exists
rem ============================================================
:DETECT
set "PYEXE="

rem 1) the "py" launcher (most reliable, shipped by python.org)
py -3 -c "import sys;assert sys.version_info>=(3,8)" >nul 2>&1
if not errorlevel 1 (
  for /f "delims=" %%I in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%I"
  if defined PYEXE exit /b 0
)

rem 2) plain "python" on PATH, VERIFIED by running code.
rem    The Microsoft Store stub (WindowsApps\python.exe) exits 49 and
rem    prints nothing, so it fails this check automatically.
rem    Never use "where python": it happily returns the Store stub.
python -c "import sys;assert sys.version_info>=(3,8)" >nul 2>&1
if not errorlevel 1 (
  for /f "delims=" %%I in ('python -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%I"
  if defined PYEXE exit /b 0
)

rem 3) registry (python.org installer records InstallPath)
call :REG_TRY "HKCU\SOFTWARE\Python\PythonCore\3.16\InstallPath"
call :REG_TRY "HKCU\SOFTWARE\Python\PythonCore\3.15\InstallPath"
call :REG_TRY "HKCU\SOFTWARE\Python\PythonCore\3.14\InstallPath"
call :REG_TRY "HKCU\SOFTWARE\Python\PythonCore\3.13\InstallPath"
call :REG_TRY "HKCU\SOFTWARE\Python\PythonCore\3.12\InstallPath"
call :REG_TRY "HKCU\SOFTWARE\Python\PythonCore\3.11\InstallPath"
call :REG_TRY "HKCU\SOFTWARE\Python\PythonCore\3.10\InstallPath"
call :REG_TRY "HKCU\SOFTWARE\Python\PythonCore\3.9\InstallPath"
call :REG_TRY "HKLM\SOFTWARE\Python\PythonCore\3.16\InstallPath"
call :REG_TRY "HKLM\SOFTWARE\Python\PythonCore\3.15\InstallPath"
call :REG_TRY "HKLM\SOFTWARE\Python\PythonCore\3.14\InstallPath"
call :REG_TRY "HKLM\SOFTWARE\Python\PythonCore\3.13\InstallPath"
call :REG_TRY "HKLM\SOFTWARE\Python\PythonCore\3.12\InstallPath"
call :REG_TRY "HKLM\SOFTWARE\Python\PythonCore\3.11\InstallPath"
call :REG_TRY "HKLM\SOFTWARE\Python\PythonCore\3.10\InstallPath"
call :REG_TRY "HKLM\SOFTWARE\Python\PythonCore\3.9\InstallPath"
if defined PYEXE exit /b 0

rem 4) common install locations
call :EXE_TRY "%LOCALAPPDATA%\Programs\Python\Python316\python.exe"
call :EXE_TRY "%LOCALAPPDATA%\Programs\Python\Python315\python.exe"
call :EXE_TRY "%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
call :EXE_TRY "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
call :EXE_TRY "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
call :EXE_TRY "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
call :EXE_TRY "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
call :EXE_TRY "%LOCALAPPDATA%\Programs\Python\Python39\python.exe"
call :EXE_TRY "C:\Python316\python.exe"
call :EXE_TRY "C:\Python315\python.exe"
call :EXE_TRY "C:\Python314\python.exe"
call :EXE_TRY "C:\Python313\python.exe"
call :EXE_TRY "C:\Python312\python.exe"
call :EXE_TRY "C:\Python311\python.exe"
call :EXE_TRY "C:\Python310\python.exe"
call :EXE_TRY "C:\Program Files\Python316\python.exe"
call :EXE_TRY "C:\Program Files\Python315\python.exe"
call :EXE_TRY "C:\Program Files\Python314\python.exe"
call :EXE_TRY "C:\Program Files\Python313\python.exe"
call :EXE_TRY "C:\Program Files\Python312\python.exe"
call :EXE_TRY "C:\Program Files\Python311\python.exe"
call :EXE_TRY "C:\Program Files\Python310\python.exe"
exit /b 0

rem ============================================================
rem  INSTALL: download and silently install Python (per-user)
rem ============================================================
:INSTALL
set "PYVER=3.12.10"
set "PYURL=https://www.python.org/ftp/python/%PYVER%/python-%PYVER%-amd64.exe"
set "PYTMP=%TEMP%\python-%PYVER%-amd64.exe"
rem  SHA256 of python-3.12.10-amd64.exe (26,964,224 bytes; MD5 5eddb0b6f12c852725de071ae681dde4
rem  matches the python.org release page). The downloaded file MUST match before we run it.
set "PY_SHA256=67b5635e80ea51072b87941312d00ec8927c4db9ba18938f7ad2d27b328b95fb"

echo.
echo   [自动安装] 未检测到 Python，准备自动下载安装 Python %PYVER%
echo     来源: %PYURL%
echo     这是官方安装包（python.org），只装给当前用户，不需要管理员权限。
echo.

rem  32-bit Windows cannot run the amd64 installer
if /i not "%PROCESSOR_ARCHITECTURE%"=="AMD64" (
  if /i not "%PROCESSOR_ARCHITEW6432%"=="AMD64" (
    echo   [失败] 当前系统不是 64 位 Windows，无法使用 amd64 安装包。
    exit /b 1
  )
)

rem  local mirrors first (much faster inside mainland China), then the official URL
set "PY_TRY_1=https://mirrors.huaweicloud.com/python/%PYVER%/python-%PYVER%-amd64.exe"
set "PY_TRY_2=https://registry.npmmirror.com/-/binary/python/%PYVER%/python-%PYVER%-amd64.exe"
set "PY_TRY_3=%PYURL%"

del /f /q "%PYTMP%" >nul 2>&1
set "PY_GOT="
for %%U in ("%PY_TRY_1%" "%PY_TRY_2%" "%PY_TRY_3%") do (
  if not defined PY_GOT call :DOWNLOAD %%~U
)
if not defined PY_GOT (
  echo   [失败] 三个下载源都失败了，请检查网络后重试。
  exit /b 1
)

rem  sanity check: a real installer is > 20 MB, and SHA256 must match the pinned hash
call :VERIFY
if errorlevel 1 (
  del /f /q "%PYTMP%" >nul 2>&1
  exit /b 1
)

echo.
echo   [自动安装] 开始静默安装（1-3 分钟，请勿关闭窗口）...
rem  /quiet 静默, InstallAllUsers=0 只装当前用户（免管理员）,
rem  PrependPath=1 自动加 PATH, Include_pip=1 带 pip
"%PYTMP%" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0 Include_launcher=1
if errorlevel 1 (
  rem  Some antivirus/UAC setups reject silent mode; fall back to the GUI.
  echo   [提示] 静默安装未成功，改为打开图形安装界面，请手动点 Install。
  "%PYTMP%"
)

del /f /q "%PYTMP%" >nul 2>&1
echo   [自动安装] 安装流程结束，正在重新检测...
exit /b 0

rem ------------------------------------------------------------
:DOWNLOAD
rem %1 = url. Sets PY_GOT=1 when the file downloads AND passes size + SHA256 check.
set "DLURL=%~1"
rem  curl ships with Windows 10 1803+; fall back to the PS downloader if absent
if exist "%SystemRoot%\System32\curl.exe" (
  "%SystemRoot%\System32\curl.exe" -L --fail --connect-timeout 15 --max-time 900 --retry 2 -o "%PYTMP%" "%DLURL%" >nul 2>&1
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "try{Invoke-WebRequest -Uri '%DLURL%' -OutFile '%PYTMP%' -UseBasicParsing -TimeoutSec 900}catch{exit 1}" >nul 2>&1
)
if errorlevel 1 exit /b 0
if not exist "%PYTMP%" exit /b 0
rem  a mirror could return a truncated / wrong file: verify here, delete + try next source on mismatch
call :VERIFY
if errorlevel 1 (
  echo   [警告] 下载的文件校验没通过，删掉换下一个源: %DLURL%
  del /f /q "%PYTMP%" >nul 2>&1
  exit /b 0
)
set "PY_GOT=1"
exit /b 0

rem ------------------------------------------------------------
:VERIFY
rem  Checks %PYTMP%: size > 20 MB AND SHA256 == %PY_SHA256%. Returns 1 on any failure.
for %%S in ("%PYTMP%") do set "PYSIZE=%%~zS"
if not defined PYSIZE set "PYSIZE=0"
if %PYSIZE% LSS 20000000 (
  echo   [失败] 下载的文件太小（%PYSIZE% 字节），可能不是完整安装包。
  exit /b 1
)
set "PY_HASH="
rem  certutil prints a header line, then the hash on line 2, then a trailer (locale-independent)
for /f "skip=1 tokens=*" %%H in ('certutil -hashfile "%PYTMP%" SHA256') do if not defined PY_HASH set "PY_HASH=%%H"
if not defined PY_HASH (
  echo   [失败] 无法计算下载文件的 SHA256（certutil 不可用）。
  exit /b 1
)
set "PY_HASH=%PY_HASH: =%"
if /i not "%PY_HASH%"=="%PY_SHA256%" (
  echo   [失败] 下载文件的 SHA256 不匹配，可能被篡改或下载不完整。
  echo     期望: %PY_SHA256%
  echo     实际: %PY_HASH%
  exit /b 1
)
exit /b 0

rem ------------------------------------------------------------
:REG_TRY
rem %1 = registry key (quoted). Reads the default value = InstallPath
reg query %1 /ve >nul 2>&1
if errorlevel 1 exit /b 0
for /f "tokens=2,*" %%A in ('reg query %1 /ve 2^>nul ^| findstr /i "REG_SZ"') do call :EXE_TRY "%%Bpython.exe"
exit /b 0

rem ------------------------------------------------------------
:EXE_TRY
rem %1 = candidate path (quoted). Accepts only a working 3.8+.
if not exist %1 exit /b 0
%1 -c "import sys;assert sys.version_info>=(3,8)" >nul 2>&1
if errorlevel 1 exit /b 0
set "PYEXE=%~1"
exit /b 0
