@echo off
chcp 65001 >nul
title 学习通作业助手
cd /d "%~dp0"

set "PY="
if exist "C:\Windows\py.exe" set "PY=C:\Windows\py.exe"
if not defined PY (
  py --version >nul 2>nul && set "PY=py"
)
if not defined PY (
  for /f "delims=" %%P in ('where python 2^>nul') do (
    echo(%%P| findstr /i "WindowsApps" >nul || set "PY=%%P"
  )
)
if not defined PY (
  echo 未检测到 Python，正在自动安装（约 1-3 分钟，需要联网）...
  winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
  if exist "C:\Windows\py.exe" set "PY=C:\Windows\py.exe"
)
if not defined PY (
  if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
)
if not defined PY (
  echo.
  echo [失败] 无法自动安装 Python。
  echo 请手动安装 Python 3.12：https://www.python.org/downloads/
  echo 安装时务必勾选 "Add python.exe to PATH"，装完后再双击本文件。
  echo.
  pause
  exit /b 1
)

"%PY%" -c "import uiautomation, pyautogui, pyperclip, PIL" >nul 2>nul
if errorlevel 1 (
  echo 首次运行：正在安装必要组件，请耐心等待...
  "%PY%" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
  if errorlevel 1 (
    echo.
    echo [失败] 组件安装失败，请检查网络后重新双击本文件。
    echo.
    pause
    exit /b 1
  )
)

"%PY%" chaoxing_homework.py run %*
echo.
pause
