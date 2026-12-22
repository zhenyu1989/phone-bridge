#!/data/data/com.termux/files/usr/bin/bash
# 在 Termux 里执行：bash setup.sh
set -e

echo "==> 1/3 装依赖（python + adb + termux-api）"
pkg update -y >/dev/null
pkg install -y python android-tools termux-api

echo "==> 2/3 申请存储与后台保活"
termux-setup-storage <<< "y" || true
termux-wake-lock || true

echo
echo "==> 3/3 现在配对无线调试（只做一次，重启手机后要重做）"
echo "    打开：设置 → 系统管理 → 开发者选项 → 无线调试 → 打开"
echo "    点『使用配对码配对设备』，屏幕上会显示 IP:端口 和 6 位码"
echo "    然后在本窗口执行（端口和码换成屏幕上的）："
echo
echo "        adb pair 127.0.0.1:配对端口      # 输入 6 位配对码"
echo "        adb connect 127.0.0.1:调试端口   # 端口在无线调试主页面显示"
echo "        adb devices                      # 看到 127.0.0.1:xxx  device 就成了"
echo
echo "    注意：如果无线调试是灰的（手机只有 4G 没连 Wi-Fi），"
echo "    先开『个人热点』，等 Wi-Fi 接口起来再回来看这个开关。"
echo
echo "    连上之后启动执行器："
echo "        python phone_agent.py --server https://你的域名 --token 你的token"
