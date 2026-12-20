@echo off
chcp 65001 >nul
cd /d "%~dp0"
set EE_DATA_DIR=C:\Users\zzq\Documents\Trae-CN\temp_20261213_02\data
echo ============================================
echo   英语试卷讲评平台 启动中...
echo ============================================
echo 本机访问：       http://127.0.0.1:8000
echo 同一 WiFi/内网： http://10.43.149.117:8000
echo （同学打不开内网地址，先跑一次"放行防火墙8000-管理员.bat"；
echo   若本机 IP 变了，运行 ipconfig 看 WLAN 的 IPv4 地址替换上面的 10.43.149.117）
echo.
echo 关闭本窗口即停止平台。
echo ============================================
"%~dp0.venv\Scripts\python.exe" -m uvicorn app:app --host 0.0.0.0 --port 8000
pause
