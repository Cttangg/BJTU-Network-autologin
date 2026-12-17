# BJTU-Network-autologin
北京交通大学校园网自动登录脚本，适用于local.bjtu.edu.cn和web.bjtu.edu.cn。| Beijing Jiaotong University EDU network automatic login script for local.bjtu.edu.cn and web.bjtu.edu.cn.

## 1.工作原理

- 使用while循环语句，控制脚本始终在运行；
- 每次while循环都会发送请求访问`10.10.42.3`登录页，判断当前页面是否为"注销页"。若是"注销页"，说明账号已成功登录，联网正常，则等待5秒后结束本次循环；若不是"注销页"，说明当前未登录或已掉线，则立即发送请求登录账号联网。



## 2.PC使用教程

创建目录并克隆本仓库代码

```shell
mkdir -p /home/bjtu  # 递归创建目录
cd /home/bjtu/  # 进入目录
git clone https://github.com/Allenpandas/BJTU-Network-autologin
```

打开autologin.py文件，在user处填写学号（或工号）、在password处填写密码，然后保存autologin.py文件。

```python
# 校园网登录页
schoolWebURL = 'http://10.10.42.3'  # 10.10.43.3或者10.10.42.3
# 校园网登录的账号（一般是学号或者工号）
user = ''
# 校园网登录的密码
password = ''
```

执行python脚本

```shell
# 执行python脚本
python3 autologin.py
```



## 3.服务器持久化教程

将`check_login.sh`文件放在服务器的/home/bjtu/目录下

```
mv ./check_login.sh /home/bjtu/check_login.sh
```

编辑定时任务

```shell
crontab -e
```

设置定时任务，1分钟检查1次脚本执行情况

```shell
*/1 * * * * bash /home/bjtu/check_login.sh
```



## 4. Windows 无线认证 V2（web.wlan.bjtu）

`autologin.pyw` 是针对无线 `web.wlan.bjtu` 的 Windows 版脚本，解决“门户显示注销页但网关仍拦截流量”的假在线问题。

特点：
- 仅当 SSID 为 `web.wlan.bjtu` 时工作，其他网络自动暂停；
- 通过 `IP_UNICAST_IF` 把认证和探测绑定到物理 WLAN 网卡，绕过 Clash/VPN 等 TUN 与系统代理干扰；
- 使用原始 UDP 向校园 DNS（`202.112.144.246` / `202.112.144.236`）解析 `www.baidu.com`，直接请求百度真实页面判断是否被 Portal 劫持；
- 被劫持时从重定向地址解析 `wlan_user_ip`、`wlan_user_mac`、`wlan_ac_ip`，调用 eportal 接口完成无线网关认证（含 IP conflict 时清理旧会话）；
- 认证失败或探测异常不会主动注销账号，写入 `autologin.log` 后稍后重试；
- `_vendor/` 内置 requests 等依赖，无需额外 `pip install`。

### 配置凭据

不要直接修改脚本写死账号密码。任选一种方式：

1. 在脚本同目录创建 `credentials.json`（已加入 `.gitignore`）：

```json
{
  "user_account": "你的学号或工号",
  "user_password": "你的密码"
}
```

2. 或设置环境变量 `BJTU_USER_ACCOUNT` / `BJTU_USER_PASSWORD`（优先级高于 `credentials.json`）。

### 运行与自启

```powershell
# 前台运行（调试用，日志同时写入 autologin.log）
python autologin.pyw

# 注册登录时自启的计划任务（需管理员 PowerShell）
powershell -ExecutionPolicy Bypass -File .\install_task.ps1

# 移除计划任务
powershell -ExecutionPolicy Bypass -File .\install_task.ps1 -Uninstall
```

`test.bat` 可用 `python.exe` 启动脚本并把控制台输出写入 `worker-console.log`。



## 5. Linux / 树莓派认证 V3（web.wlan.bjtu）

`autologin_pi.py` 是面向树莓派 / Debian 的 Linux 版脚本（V3），逻辑与 V2 一致，但去掉了所有 Windows 专用 API（`iphlpapi`、`IP_UNICAST_IF`、`netsh`、`CREATE_NO_WINDOW`），直接使用系统自带 Python 3.7+ 与 `python3-requests`（不依赖仓库里的 `_vendor/`，因为其中的 requests 需要 Python 3.10+）。

- 仅当 `wlan0` 的 SSID 为 `web.wlan.bjtu` 时工作（`iwgetid` / `wpa_cli` 检测）；
- 通过原始 UDP 向校园 DNS 解析百度 IP，直连探测真实页面，识别“门户注销页但网关仍劫持”的假在线；
- 解析重定向中的 `wlan_user_ip` / `wlan_user_mac` / `wlan_ac_ip`，调用 eportal 接口完成认证（含 IP conflict 清理旧会话）；
- `session.trust_env = False`，不受系统 `http_proxy` 等环境变量影响；
- `flock` 单实例；异常不主动注销、退避重试；日志写入 `autologin.log`（自动轮转）。

### 树莓派部署（上电自启动 + 自动连 WiFi）

先让树莓派有本仓库代码（拷贝目录或 `git clone` 到如 `/home/usr/BJTU-Network-autologin`），然后：

```bash
cd /home/usr/BJTU-Network-autologin
sudo bash install_pi.sh
```

安装脚本会：
1. 若没有 `credentials.json`，交互式输入学号/密码并写入（`chmod 600`）；
2. 在 `/etc/wpa_supplicant/wpa_supplicant.conf` 中确保存在开放的 `web.wlan.bjtu` 网络配置，`country=CN`，并 `rfkill unblock wifi`；
3. 生成并启用 systemd 服务 `bjtu-autologin`（`Restart=always`），`systemctl enable` 实现开机自启；同时确保 `dhcpcd` 开机启用，由系统自带的 `wpa_supplicant` + `dhcpcd` 在上电后自动连接 WiFi。

常用命令：

```bash
# 单次探测/认证（调试用）
sudo python3 autologin_pi.py --once
# 查看日志
tail -f autologin.log
# 服务状态 / 重启
systemctl status bjtu-autologin
sudo systemctl restart bjtu-autologin
# 卸载服务
sudo bash install_pi.sh --uninstall
```

注意：树莓派上电后必须能直接接入校园网（`wlan0` 连 `web.wlan.bjtu`），认证才会作用于树莓派自身；如果只是接在别的电脑的 ICS/代理后面，是没法给树莓派自己完成 Portal 认证的。



## 6. V4 跨平台统一版（Windows + Linux，推荐）

`autologin_v4.py` 是 Windows / Linux 共用的重写版：**只依赖 Python 3.7+ 标准库**（不需要 `requests`、不需要 `_vendor/`、不需要 `pip install`），默认策略为 **有线优先、无线兜底**。

### 运行逻辑

1. 每一轮先检测物理有线网卡（Linux `/sys/class/net/eth*`，Windows `Get-NetAdapter -Physical`）：网卡 UP 且带 IPv4，并且经该网卡能访问校园门户 `10.10.42.3` / `10.10.43.3` → 视为“有线连接校园 web”，**优先使用有线**；
2. 有线可用时：原始 UDP 向校园 DNS 查询 `www.baidu.com` 真实 IP，直连百度页面判断是否被 Portal 劫持；劫持则调用 eportal 登录（若重定向带 `wlan_user_ip/mac/ac` 上下文则一并携带，否则走通用账号密码登录；`IP conflict` 先清理旧会话再重试）；
3. 有线不可用 / 未接校园网时进入无线模式：若未连接 `web.wlan.bjtu`，尝试自动连接（Linux：`rfkill unblock wifi` + `ip link set wlan0 up` + `wpa_cli reconfigure` + `dhcpcd wlan0`；Windows：`netsh wlan connect name=web.wlan.bjtu`）；连上后同样做真实外网探测，劫持时解析 WLAN 上下文并认证；
4. 网卡绑定：Windows 用 `IP_UNICAST_IF` 绑定所选网卡；Linux root 用 `SO_BINDTODEVICE`（非 root 仅在默认路由所在网卡上工作，建议用 root/systemd）；
5. 定时策略：探测正常 60s、劫持后 5s（登录冷却 60s）、异常 15s、心跳 30min；异常只记录类型、不主动注销；日志写入同目录 `autologin.log`（自动轮转）。

### Windows 使用（需 Python 3.7+，暂无免 Python exe 兜底）

1. 安装 Python 3.7 或更高版本（安装时勾选 Add Python to PATH）；
2. 右键 `install.bat` 运行（会自动请求管理员权限）：
   - 自动寻找 `pythonw.exe`（`BJTU_PYTHONW` → PATH → `py -3` → 注册表 PythonCore → 常见安装目录）；
   - 若无 `credentials.json`，交互输入学号/密码并写入（限制为当前用户可读）；也支持预先放好 `credentials.json`；
   - 通过 `netsh wlan add profile` 添加开放的 `web.wlan.bjtu` WiFi 配置（自动连接）；
   - 注册计划任务 `BJTU-Autologin`（当前用户登录时启动，失败自动重启；注册失败回退启动文件夹快捷方式），并立即启动；
3. 卸载：右键运行 `uninstall.bat`（停止 V4 进程并移除任务/快捷方式，保留凭据与 WiFi 配置）；
4. 调试：`python autologin_v4.py --once`，日志见同目录 `autologin.log`。

### Linux / 树莓派使用

```bash
sudo bash install.sh      # 安装并启用 systemd 服务 bjtu-autologin（开机自启）
sudo bash uninstall.sh    # 停止并移除服务
sudo python3 autologin_v4.py --once   # 单次调试
```

`install.sh` 仅检查 Python 3.7+ 与系统网络工具（`wpa_cli/iwgetid/rfkill/ip/dhcpcd`），写入/保留 `credentials.json`，确保 `/etc/wpa_supplicant/wpa_supplicant.conf` 含 `web.wlan.bjtu` 且 `country=CN`，`rfkill unblock wifi`，生成 `bjtu-autologin.service`。

### 环境变量（可选）

| 变量 | 说明 |
|---|---|
| `BJTU_USER_ACCOUNT` / `BJTU_USER_PASSWORD` | 覆盖 `credentials.json` 的凭据 |
| `BJTU_SSID` | 目标无线 SSID，默认 `web.wlan.bjtu` |
| `BJTU_WLAN_IFACE` | Linux 指定无线网卡（默认自动找 `wlan*`） |
| `BJTU_LOG` / `BJTU_LOCK` | 调试用日志/锁文件路径覆盖 |

> 之前装过 V2/V3 的用户请先卸载旧的自启项（旧启动快捷方式、旧计划任务/`bjtu-autologin.service`）再安装 V4，避免两个实例同时运行。

