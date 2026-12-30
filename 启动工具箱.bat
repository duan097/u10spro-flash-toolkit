@echo off
set "PYTHONIOENCODING="
set "PYTHONUTF8=0"
set "PYTHONPATH="
set "PYTHONDONTWRITEBYTECODE="
title 中兴U10SPro_刷机包_便携版
cd /d "%~dp0"

rem ---- 已有服务在跑？直接开浏览器，不重复启动 ----
netstat -ano | findstr /c:":8199" | findstr /c:"LISTENING" >nul 2>nul
if %errorlevel%==0 (
    start "" http://127.0.0.1:8199
    exit /b
)

rem ---- 驱动/USB 操作需要管理员权限：无权限则提权重启自身 ----
net session >nul 2>nul
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

rem ---- 无黑窗后台启动服务 ----
if not exist "%~dp0app\runtime\pythonw.exe" (
    echo [X] 缺少 app\runtime，部署包不完整
    pause
    exit /b 1
)
start "" "%~dp0app\runtime\pythonw.exe" "%~dp0app\supertool.py"

rem ---- 等服务就绪（最多 15 秒），然后自动打开浏览器 ----
set /a tries=0
:waitloop
timeout /t 1 /nobreak >nul
netstat -ano | findstr /c:":8199" | findstr /c:"LISTENING" >nul 2>nul
if %errorlevel%==0 goto ready
set /a tries+=1
if %tries% lss 15 goto waitloop
echo [X] 服务 15 秒内未就绪，请把本窗口截图反馈
pause
exit /b 1
:ready
start "" http://127.0.0.1:8199
exit /b
