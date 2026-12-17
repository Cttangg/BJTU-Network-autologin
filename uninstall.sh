#!/usr/bin/env bash
# BJTU 校园网自动登录 V4 —— Linux / Raspberry Pi 卸载脚本
# 用法: sudo bash uninstall.sh
set -euo pipefail

SERVICE_NAME="bjtu-autologin"
SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"

if [ "$(id -u)" -ne 0 ]; then
    echo "[X] 请用 root 运行: sudo bash $0"
    exit 1
fi

systemctl disable --now "$SERVICE_NAME" 2>/dev/null || true
rm -f "$SERVICE_FILE"
systemctl daemon-reload

echo "[OK] 已停止并移除服务 ${SERVICE_NAME}（保留 credentials.json 与 WiFi 配置）"
