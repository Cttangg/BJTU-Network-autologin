#!/usr/bin/env bash
# BJTU 校园网自动登录 V4 —— Linux / Raspberry Pi 安装脚本（有线优先，无线兜底）
# 用法: sudo bash install.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVICE_NAME="bjtu-autologin"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
SCRIPT="${APP_DIR}/autologin_v4.py"
CRED_FILE="${APP_DIR}/credentials.json"
WPA_CONF="/etc/wpa_supplicant/wpa_supplicant.conf"
SSID="${BJTU_SSID:-web.wlan.bjtu}"

has_cmd() {
    command -v "$1" >/dev/null 2>&1 || [ -x "/sbin/$1" ] || [ -x "/usr/sbin/$1" ]
}

if [ "$(id -u)" -ne 0 ]; then
    echo "[X] 请用 root 运行: sudo bash $0"
    exit 1
fi

if [ ! -f "$SCRIPT" ]; then
    echo "[X] 找不到 ${SCRIPT}"
    exit 1
fi

PYTHON_BIN="$(command -v python3 || true)"
if [ -z "$PYTHON_BIN" ]; then
    echo "[X] 找不到 python3，请先安装 Python 3.7+（sudo apt-get install -y python3）"
    exit 1
fi
if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 7) else 1)'; then
    echo "[X] 需要 Python 3.7 或更高版本，当前: $("$PYTHON_BIN" --version 2>&1)"
    exit 1
fi

# 检查/补齐系统网络工具（无第三方 Python 包依赖）
missing=""
for tool in wpa_cli iwgetid rfkill ip; do
    has_cmd "$tool" || missing="${missing} ${tool}"
done
if [ -n "$missing" ]; then
    echo "[*] 缺少网络工具:${missing}"
    if command -v apt-get >/dev/null 2>&1; then
        apt-get update || true
        apt-get install -y wpasupplicant wireless-tools rfkill iproute2 || true
    fi
    for tool in wpa_cli iwgetid rfkill ip; do
        has_cmd "$tool" || echo "[!] 仍缺少 ${tool}，请手动安装"
    done
fi
if ! has_cmd dhcpcd && ! has_cmd nmcli; then
    echo "[!] 未检测到 dhcpcd 或 nmcli，无线获取地址可能失败"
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

# 2. WiFi：确保 web.wlan.bjtu 已配置，开机自动连接（有线存在时脚本会优先使用有线）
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
if systemctl list-unit-files 2>/dev/null | grep -q '^dhcpcd\.service'; then
    systemctl enable dhcpcd >/dev/null 2>&1 || true
fi

# 3. systemd 服务：开机自启 + 崩溃自动重启
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=BJTU campus network auto login (V4, wired first / ${SSID})
After=network.target
Wants=network.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
ExecStartPre=-/usr/sbin/rfkill unblock wifi
ExecStart=${PYTHON_BIN} "${SCRIPT}"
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
echo "     卸载 : sudo bash ${APP_DIR}/uninstall.sh"
echo "     提示 : 有线可用时优先走有线；否则自动连接 ${SSID} 并认证"
systemctl --no-pager --full status "$SERVICE_NAME" 2>/dev/null | head -15 || true
