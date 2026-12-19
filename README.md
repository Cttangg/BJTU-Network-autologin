# BJTU-Network-autologin

北京交通大学校园网自动登录脚本，适用于有线网及 `web.wlan.bjtu` 无线网。 | Automatic login for the wired and wireless campus networks at Beijing Jiaotong University.

## 1.项目目的

电脑开机后，或是校园网掉线后，往往需要打开浏览器重新登录。对于放在宿舍的电脑、实验室的服务器和树莓派等设备，掉线后可能连远程登录都成了问题。

本脚本用来完成网页认证。第一次安装时填好学号（或工号）和密码，以后由脚本在后台检查网络，需要时自动登录。

本脚本不会收集上传使用者的个人信息。
## 2.网络情况

- 有线网。宿舍网口一般通过 DHCP 分配 `172.*` 的 IPv4 地址，登录页为 `10.10.42.3` 或 `10.10.43.3`。仅凭 IP 地址不能判断是否接入了校园网，还要检查登录页。
- 无线网。连接 `web.wlan.bjtu` 后，即使电脑显示 WiFi 已连接，也需要ePortal网页认证。有线和无线的登录方法不同。
- 其他网络。连上非校园网无线网络后，脚本默认保留当前连接。`192.168.*` 的有线地址不参与校园网认证。

## 3.使用教程

Windows 和 Linux 使用同一个 `autologin_v4.py`，需要 Python 3.7 或更高版本，无需另外安装 Python 包。请下载完整仓库，保留脚本同目录下的中间证书 `bjtu-intermediate.pem` 和 Windows 网卡模块 `bjtu_windows.py`。

从 V4.1 升级时，重新运行安装脚本即可。使用 V1～V3 的用户，请先停用原来的定时任务、启动项或服务，以免两个版本同时运行。

### 3.1 Windows

1. 安装 [Python](https://www.python.org/downloads/)，安装时勾选 `Add Python to PATH`。
2. 解压下载的文件，双击 `install.bat`，按提示输入学号（或工号）和密码。
3. 安装完成后脚本立即运行。以后登录 Windows 时由计划任务 `BJTU-Autologin` 调用 `pythonw.exe`，不显示命令行窗口。

在资源管理器地址栏输入 `%LOCALAPPDATA%\BJTU-Autologin` 可打开安装目录。双击 `uninstall.bat` 停止脚本并取消自启。

### 3.2 Linux 服务器及树莓派

适用于使用 systemd 的系统。以 Debian、Ubuntu 为例，先装好 Git，再执行

```shell
git clone https://github.com/Cttangg/BJTU-Network-autologin.git
cd BJTU-Network-autologin
sudo bash install.sh
```

按提示输入账号密码。安装脚本会尝试通过 apt 补齐缺少的 Python 3 和网络工具，并注册 `bjtu-autologin` 服务。以后开机即可运行，不需要登录桌面。

使用 NetworkManager 时，安装脚本会保留已有的校园 WiFi 配置。如果还没有，则添加一份由脚本按需连接的配置，安装时不切换网络。

如果树莓派已经配好无线网，或只打算使用有线网，可将上面的安装命令换成下面这条，保留已有的无线配置。

```shell
sudo BJTU_KEEP_NETWORK=1 bash install.sh
```

```shell
# 查看运行状态
systemctl status bjtu-autologin

# 查看日志
sudo journalctl -u bjtu-autologin -f

# 停止服务并取消开机自启
sudo bash uninstall.sh
```

### 3.3 修改账号密码

安装目录下的 `credentials.json` 以明文保存账号密码，请勿上传或分享。重复安装会保留原来的账号密码。修改 `user_account` 和 `user_password` 后，Windows 用户可注销并重新登录，Linux 用户执行 `sudo systemctl restart bjtu-autologin`。

卸载脚本会保留安装目录、凭据、日志及 WiFi 配置。转交设备前请自行清理。

## 4.处理逻辑

1. 脚本循环检查网卡及 IP 地址。正常联网时每隔约 60 秒检查一次外网，已联网就不重复登录。
2. 有线网：若校园网门户显示“上网登录页”，则通过 HTTPS 向 `/drcom/login` 提交认证。若显示“注销页”，则继续检查能否访问外网。
3. 无线网：从登录跳转地址中取得 IP、MAC 和 AC 地址，核对本机 IP 后通过 ePortal 认证。认证成功后再检查外网是否已经放行。
4. 拔掉网线后，如果没有连接其他 WiFi，脚本会尝试连接校园 WiFi。插回网线后，只有校园有线已登录且间隔至少 20 秒两次验证通过，才断开由脚本自动连接的校园 WiFi。
5. 开机时有线已连接但还没有拿到 IP，脚本会先等待 DHCP。电脑从休眠中唤醒后会重新检查联网状态。
6. 门户明确提示账号或密码错误时，脚本暂停认证。请查看安装目录下的 `autologin.log`，修改凭据后重启脚本。

## 5.高级功能

一般情况下不需要修改。使用多张网卡或需要自行管理网络时，可设置以下环境变量。

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `BJTU_MODE` | `auto` | `wired` 只认证有线网，`wireless` 只认证无线网 |
| `BJTU_WIRED_IFACE` | 自动选择 | 指定有线网卡，如 `以太网 2`、`eth0` |
| `BJTU_WLAN_IFACE` | 自动选择 | 指定无线网卡，如 `WLAN`、`wlan1` |
| `BJTU_AUTO_CONNECT_WIFI` | `1` | 设为 `0` 后只认证已连接的校园 WiFi |
| `BJTU_PREFER_WIRED` | `1` | 设为 `0` 后有线恢复时保留无线连接，适合通过无线 SSH 调试 |
| `BJTU_FORCE_WIFI` | `0` | 设为 `1` 允许主动从其他 WiFi 切换到校园 WiFi |
| `BJTU_ALLOW_LOGOUT` | `0` | 设为 `1` 后，仅在无线认证提示 IP 冲突且门户账号、IP 与本机一致时尝试注销该无线会话 |

脚本将认证和联网检查绑定到选定的物理网卡，减少 TUN、VPN 等虚拟网卡的影响。指定网卡时请填接口名称，找不到时不会改用同类的其他网卡。

Windows 用户可在“环境变量”中添加当前用户的变量，注销并重新登录后生效。

Linux 用户执行 `sudo systemctl edit bjtu-autologin`。例如，服务器只使用 `eth0` 认证，在编辑区写入

```ini
[Service]
Environment=BJTU_MODE=wired
Environment=BJTU_WIRED_IFACE=eth0
```

保存后执行 `sudo systemctl restart bjtu-autologin`。以上选项只控制脚本，不改变系统自身的联网策略。

## 6.更新日志

- V4.2　改用 Windows 原生接口读取网卡状态，增加有线 DHCP 等待和休眠唤醒检查。Linux 安装时按需补齐依赖，支持 NetworkManager 无线配置和 journalctl 查看日志。
- V4.1　有线和无线分别认证，增加外网检查、网卡选择及有线恢复后的自动切换，修复连接其他 WiFi 时反复尝试连接校园网的问题。
- V4　合并 Windows 和 Linux 版本，使用 Python 标准库，支持有线和无线网络。
- V3　增加 Linux 和树莓派无线认证，支持 systemd 开机自启。
- V2　增加 Windows 无线认证，支持后台运行。
- V1　通过判断登录页和注销页实现有线网自动登录。
