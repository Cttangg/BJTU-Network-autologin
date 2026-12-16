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

