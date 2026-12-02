@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

:: 不需要管理员权限。以管理员身份运行时，Microsoft Store 版 Python 会启动失败。
fltmc >nul 2>&1
if not errorlevel 1 (
  echo [!] 本程序不需要管理员权限，请直接双击 start.bat 运行。
  echo     右键“以管理员身份运行”时，Microsoft Store 版 Python 会启动失败。
  echo.
  pause
  exit /b 1
)

set "PYCMD="
where py >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"
if not defined PYCMD (
  where python >nul 2>nul
  if not errorlevel 1 set "PYCMD=python"
)
if not defined PYCMD (
  echo [!] 没有找到 Python，请先安装 Python 3.10+：
  echo     https://www.python.org/downloads/
  pause
  exit /b 1
)

echo CP2077 Mod Manager 启动中（%PYCMD%），浏览器会自动打开界面...
%PYCMD% app.py %*
if errorlevel 1 (
  echo.
  echo [!] 启动失败，请把上面的报错信息发给开发者。
  pause
)
endlocal
