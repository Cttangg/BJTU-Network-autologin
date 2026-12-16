#!/usr/bin/env bash
# BJTU 校园网无线自动登录 V3 —— Linux / Raspberry Pi 安装脚本
# 用法: sudo bash install_pi.sh [--uninstall]
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVICE_NAME="bjtu-autologin"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
SCRIPT="${APP_DIR}/autologin_pi.py"
CRED_FILE="${APP_DIR}/credentials.json"
WPA_CONF="/etc/wpa_supplicant/wpa_supplicant.conf"
SSID="web.wlan.bjtu"

if [ "$(id -u)" -ne 0 ]; then
    echo "[X] 请用 root 运行: sudo bash $0"
    exit 1
fi

if [ "${1:-}" = "--uninstall" ]; then
    systemctl disable --now "$SERVICE_NAME" 2>/dev/null || true
    rm -f "$SERVICE_FILE"
    systemctl daemon-reload
    echo "[OK] 已卸载服务 ${SERVICE_NAME}（保留 credentials.json 与 WiFi 配置）"
    exit 0
fi

if [ ! -f "$SCRIPT" ]; then
    echo "[X] 找不到 ${SCRIPT}"
    exit 1
fi

PYTHON_BIN="$(command -v python3 || true)"
if [ -z "$PYTHON_BIN" ]; then
    echo "[X] 找不到 python3，请先执行: sudo apt-get install -y python3 python3-requests"
    exit 1
fi

if ! "$PYTHON_BIN" -c 'import requests' >/dev/null 2>&1; then
    echo "[*] 安装 python3-requests ..."
    if ! apt-get install -y python3-requests; then
        apt-get update
        apt-get install -y python3-requests
    fi
fi

# 1. 凭据
if [ ! -f "$CRED_FILE" ]; then
    ACCOUNT="${BJTU_USER_ACCOUNT:-}"
    PASSWORD="${BJTU_USER_PASSWORD:-}"
    if [ -z "$ACCOUNT" ] || [ -z "$PASSWORD" ]; then
        read -r -p "请输入学号/工号: " ACCOUNT
        read -r -s -p "请输入密码: " PASSWORD
        echo
    fi
    if [ -z "$ACCOUNT" ] || [ -z "$PASSWORD" ]; then
        echo "[X] 账号或密码为空，已退出"
        exit 1
    fi
    ACCOUNT="$ACCOUNT" PASSWORD="$PASSWORD" "$PYTHON_BIN" - "$CRED_FILE" <<'PY'
import json
import os
import sys

with open(sys.argv[1], 'w', encoding='utf-8') as output:
    json.dump({'user_account': os.environ['ACCOUNT'],
               'user_password': os.environ['PASSWORD']}, output,
              ensure_ascii=False, indent=2)
    output.write('\n')
PY
    chmod 600 "$CRED_FILE"
    echo "[OK] 凭据已保存到 ${CRED_FILE} (chmod 600)"
else
    echo "[OK] 检测到已有 credentials.json，保持不变"
fi

# 2. WiFi：确保 web.wlan.bjtu 已配置，开机由 wpa_supplicant + dhcpcd 自动连接
if [ ! -f "$WPA_CONF" ]; then
    mkdir -p /etc/wpa_supplicant
    cat > "$WPA_CONF" <<EOF
ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
update_config=1
country=CN
EOF
fi
cp -a "$WPA_CONF" "${WPA_CONF}.bak.$(date +%s)" 2>/dev/null || true
if grep -q '^country=' "$WPA_CONF"; then
    sed -i 's/^country=.*/country=CN/' "$WPA_CONF"
else
    sed -i '1i country=CN' "$WPA_CONF"
fi
if ! grep -q "ssid=\"${SSID}\"" "$WPA_CONF"; then
    cat >> "$WPA_CONF" <<EOF

network={
    ssid="${SSID}"
    key_mgmt=NONE
    priority=10
}
EOF
    echo "[OK] 已向 ${WPA_CONF} 添加 ${SSID}"
else
    echo "[OK] ${WPA_CONF} 已包含 ${SSID}"
fi
chmod 600 "$WPA_CONF"

if [ -x /usr/sbin/rfkill ]; then
    /usr/sbin/rfkill unblock wifi 2>/dev/null || true
    echo "[OK] 已解除 WiFi rfkill 软锁"
fi
systemctl enable dhcpcd >/dev/null 2>&1 || true

# 3. systemd 服务：开机自启 + 崩溃自动重启
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=BJTU campus network auto login (V3, ${SSID})
After=network.target
Wants=network.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
ExecStartPre=-/usr/sbin/rfkill unblock wifi
ExecStart=${PYTHON_BIN} ${SCRIPT}
Restart=always
RestartSec=10
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null 2>&1
systemctl restart "$SERVICE_NAME"
sleep 2

echo
echo "[OK] 服务 ${SERVICE_NAME} 已启用并启动"
echo "     脚本 : ${SCRIPT}"
echo "     日志 : ${APP_DIR}/autologin.log"
echo "     状态 : systemctl status ${SERVICE_NAME}"
echo "     卸载 : sudo bash $0 --uninstall"
echo "     提示 : 若 WiFi 配置有改动，重启后会自动连接 ${SSID} 并启动认证"
systemctl --no-pager --full status "$SERVICE_NAME" 2>/dev/null | head -15 || true
