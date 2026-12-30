@echo off
set "PYTHONIOENCODING="
set "PYTHONUTF8=0"
set "PYTHONPATH="
set "PYTHONDONTWRITEBYTECODE="title 中兴U10SPro_刷机包_便携版 · 第2步 DL备份并刷固件
cd /d "%~dp0"
echo.
echo  ============================================================
echo    中兴U10SPro_刷机包_便携版 - 第2步 DL 备份并刷固件
echo    流程：短接接机 - 全分区备份(强制) - 刷6安全分区 - 重启
echo    短接窗口只有 2 秒：先运行本程序进入等待，再短接插线
echo    固件二选一请用网页界面；本窗口默认「带短信屏显」版
echo  ============================================================
echo.
"%~dp0runtime\python.exe" "%~dp0dl_backup_flash.py"
echo.
pause
