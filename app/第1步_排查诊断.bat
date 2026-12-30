@echo off
set "PYTHONIOENCODING="
set "PYTHONUTF8=0"
set "PYTHONPATH="
set "PYTHONDONTWRITEBYTECODE="title 中兴U10SPro_刷机包_便携版 · 第1步 排查诊断
cd /d "%~dp0"
echo.
echo  ============================================================
echo    中兴U10SPro_刷机包_便携版 - 第1步 排查诊断
echo    检查包完整性(固件MD5/分区表) + 本机环境(USB库/磁盘)
echo    不插设备 / 不刷写，约 2 秒出结果
echo  ============================================================
echo.
"%~dp0runtime\python.exe" "%~dp0诊断.py"
echo.
pause
