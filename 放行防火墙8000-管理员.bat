@echo off
chcp 65001 >nul
netsh advfirewall firewall add rule name="EnglishExamPlatform-8000" dir=in action=allow protocol=TCP localport=8000
if %errorlevel%==0 (
  echo 已放行本机 8000 端口（TCP 入站）。
  echo 同一 WiFi/内网的同学可用 http://10.43.149.117:8000 打开。
  echo （若本机 IP 变了，运行 ipconfig 看 WLAN 的 IPv4 地址）
) else (
  echo 放行失败：请确认本脚本是"右键 - 以管理员身份运行"。
)
pause
