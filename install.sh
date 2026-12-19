#!/usr/bin/env bash
# BJTU 校园网自动登录 V4 —— Linux / Raspberry Pi 安装脚本（有线优先，无线兜底）
# 用法: sudo bash install.sh
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR=/opt/bjtu-autologin
SERVICE_NAME="bjtu-autologin"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
SCRIPT="${APP_DIR}/autologin_v4.py"
CRED_FILE="${APP_DIR}/credentials.json"
WPA_CONF="/etc/wpa_supplicant/wpa_supplicant.conf"
SSID="${BJTU_SSID:-web.wlan.bjtu}"

if [[ ! "$SSID" =~ ^[a-zA-Z0-9._-]{1,32}$ ]]; then
    echo "[X] 无效的 SSID"
    exit 1
fi

if [ "$(id -u)" -ne 0 ]; then
    echo "[X] 请用 root 运行: sudo bash $0"
    exit 1
fi

if [ ! -f "$SOURCE_DIR/autologin_v4.py" ] || [ ! -f "$SOURCE_DIR/bjtu-intermediate.pem" ]; then
    echo "[X] 缺少 V4 主程序或中间证书"
    exit 1
fi

PATH=/usr/sbin:/usr/bin:/sbin:/bin
# Install only missing tools. Preserve network managers and DHCP clients.
has_cmd() {
    command -v "$1" >/dev/null 2>&1
}

apt_checked=0
install_missing() {
    if ! has_cmd apt-get; then
        echo "[!] 未检测到 apt-get，请手动安装 $*" >&2
        return 1
    fi
    if (( ! apt_checked )); then
        apt_checked=1
        apt-get update || echo "[!] 软件源更新失败，尝试使用已有的包索引" >&2
    fi
    apt-get install -y --no-install-recommends "$@"
}

if ! has_cmd systemctl || [ ! -d /run/systemd/system ]; then
    echo "[X] 需要正在运行的 systemd，未修改服务" >&2
    exit 1
fi

required=()
has_cmd python3 || required+=(python3)
has_cmd ip || required+=(iproute2)
if [ ! -s /etc/ssl/certs/ca-certificates.crt ] && has_cmd apt-get; then
    required+=(ca-certificates)
fi
if (( ${#required[@]} )); then
    echo "[*] 补齐运行依赖 ${required[*]}"
    if ! install_missing "${required[@]}"; then
        echo "[X] 请检查软件源及网络，安装 ${required[*]} 后重试" >&2
        exit 1
    fi
fi
if ! has_cmd python3 || ! has_cmd ip; then
    echo "[X] 需要 python3 和 ip 命令，未修改服务" >&2
    exit 1
fi
PYTHON_BIN="$(command -v python3)"
if ! "$PYTHON_BIN" -I -c 'import sys, ssl; sys.exit(0 if sys.version_info >= (3, 7) else 1)'; then
    echo "[X] 需要支持 SSL 的 Python 3.7 或更高版本" >&2
    exit 1
fi
if ! "$PYTHON_BIN" -I -c 'import ssl, sys; ssl.create_default_context().load_verify_locations(sys.argv[1])' "$SOURCE_DIR/bjtu-intermediate.pem"; then
    echo "[X] 无法加载中间证书，未修改服务" >&2
    exit 1
fi

configure_nm=0
configure_wpa=0
if compgen -G '/sys/class/net/*/wireless' >/dev/null || compgen -G '/sys/class/net/*/phy80211' >/dev/null; then
    if systemctl is-active --quiet NetworkManager; then
        if ! has_cmd nmcli; then
            echo "[!] NetworkManager 已启动但找不到 nmcli，请检查无线配置" >&2
        elif [ "${BJTU_KEEP_NETWORK:-0}" != 1 ]; then
            configure_nm=1
        fi
    elif [ "${BJTU_KEEP_NETWORK:-0}" != 1 ]; then
        if ! has_cmd wpa_cli; then
            install_missing wpasupplicant || echo "[!] 无线工具安装失败，仍可使用有线认证" >&2
        fi
        if has_cmd wpa_cli; then
            configure_wpa=1
        else
            echo "[!] 找不到 wpa_cli，跳过无线配置" >&2
        fi
    elif ! has_cmd wpa_cli && ! has_cmd iw && ! has_cmd iwgetid; then
        echo "[!] 保留现有网络，需要无线认证时请安装 iw 或 wpa_cli" >&2
    fi
fi

umask 077
# Never run a root service directly from a writable checkout.
install -d -o root -g root -m 700 "$APP_DIR"
if [ "$SOURCE_DIR" != "$APP_DIR" ]; then
    install -o root -g root -m 600 "$SOURCE_DIR/autologin_v4.py" "$SCRIPT"
    install -o root -g root -m 600 "$SOURCE_DIR/bjtu-intermediate.pem" "$APP_DIR/"
    if [ ! -f "$CRED_FILE" ] && [ -f "$SOURCE_DIR/credentials.json" ] && [ ! -L "$SOURCE_DIR/credentials.json" ]; then
        install -o root -g root -m 600 "$SOURCE_DIR/credentials.json" "$CRED_FILE"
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
    echo "[OK] 凭据已保存到 ${CRED_FILE} (chmod 600)"
else
    echo "[OK] 检测到已有 credentials.json，保持不变"
fi

chown root:root "$CRED_FILE"
chmod 600 "$CRED_FILE"
# 2. WiFi：保留用户已有配置，不在安装时切换网络。
configure_nm_wifi() {
    local profiles uuid type existing
    profiles=$(nmcli -t -f UUID,TYPE connection show) || return 1
    while IFS=: read -r uuid type; do
        [[ "$type" == 802-11-wireless || "$type" == wifi ]] || continue
        existing=$(nmcli -g 802-11-wireless.ssid connection show uuid "$uuid") || return 1
        if [[ "$existing" == "$SSID" ]]; then
            echo "[OK] NetworkManager 已配置 $SSID，保持不变"
            return 0
        fi
    done <<< "$profiles"
    nmcli connection add type wifi ifname '*' con-name "BJTU-$SSID" ssid "$SSID" \
        connection.autoconnect no
}

if (( configure_nm )); then
    configure_nm_wifi || echo "[!] 无法添加 NetworkManager 无线配置，请检查 nmcli" >&2
fi
if (( configure_wpa )); then
    if [ ! -f "$WPA_CONF" ]; then
        mkdir -p /etc/wpa_supplicant
        cat > "$WPA_CONF" <<EOF
ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
update_config=1
country=CN
EOF
    else
        cp -a "$WPA_CONF" "${WPA_CONF}.bak.$(date +%s)"
    fi
    if ! grep -q '^country=' "$WPA_CONF"; then
        sed -i '1i country=CN' "$WPA_CONF"
    fi
    if ! grep -Fq "ssid=\"${SSID}\"" "$WPA_CONF"; then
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
fi

# 3. systemd 服务：开机自启 + 崩溃自动重启
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=BJTU campus network auto login (V4.2)
After=network.target
Wants=network.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
ExecStart=${PYTHON_BIN} -I "${SCRIPT}"
UMask=0077
Restart=always
RestartSec=10
Environment=BJTU_SSID=${SSID}

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null 2>&1
systemctl restart "$SERVICE_NAME"
sleep 2
if ! systemctl is-active --quiet "$SERVICE_NAME"; then
    echo "[X] 服务启动失败，请运行 journalctl -u $SERVICE_NAME -n 30" >&2
    exit 1
fi

echo
echo "[OK] 服务 ${SERVICE_NAME} 已启用并启动"
echo "     脚本 : ${SCRIPT}"
echo "     日志 : ${APP_DIR}/autologin.log"
echo "     状态 : systemctl status ${SERVICE_NAME}"
echo "     卸载 : sudo bash ${SOURCE_DIR}/uninstall.sh"
echo "     提示 : 有线可用时优先走有线；否则自动连接 ${SSID} 并认证"
systemctl --no-pager --full status "$SERVICE_NAME" 2>/dev/null | head -15 || true
