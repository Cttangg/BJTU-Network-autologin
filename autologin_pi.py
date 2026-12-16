#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BJTU web.wlan.bjtu auto-login for Linux / Raspberry Pi (V3).

Linux port of the Windows V2 script.
- Python 3.7+ with the system requests package (python3-requests).
- Waits for SSID web.wlan.bjtu before authenticating.
- Resolves www.baidu.com through the campus DNS and probes the real page to
  detect a captive portal redirect (safe against the "online title but gateway
  still intercepts" zombie session).
- Parses wlan_user_ip / wlan_user_mac / wlan_ac_ip from the captive redirect
  context and calls the eportal login API, clearing the old session on
  "IP conflict".
- Never logs credentials or full login URLs.
"""

import ast
import fcntl
import html
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit

try:
    import requests
except ImportError:
    sys.stderr.write('missing requests: sudo apt-get install -y python3-requests\n')
    raise

CREDENTIALS_FILE = Path(__file__).with_name('credentials.json')


def load_credentials():
    account = os.environ.get('BJTU_USER_ACCOUNT', '')
    password = os.environ.get('BJTU_USER_PASSWORD', '')
    if not account or not password:
        try:
            data = json.loads(CREDENTIALS_FILE.read_text(encoding='utf-8'))
            account = account or str(data.get('user_account', ''))
            password = password or str(data.get('user_password', ''))
        except (OSError, ValueError):
            pass
    return account, password


USER_ACCOUNT, USER_PASSWORD = load_credentials()
IFACE = os.environ.get('BJTU_IFACE', 'wlan0')
TARGET_SSID = os.environ.get('BJTU_SSID', 'web.wlan.bjtu')
LOG = Path(os.environ.get('BJTU_LOG', str(Path(__file__).with_name('autologin.log'))))
LOCK_PATH = os.environ.get('BJTU_LOCK', '/run/bjtu-autologin.lock')
PORTALS = ('10.10.42.3', '10.10.43.3')
DNS_SERVERS = ('202.112.144.246', '202.112.144.236')

CHECK_INTERVAL = 5
ERROR_INTERVAL = 15
HEARTBEAT_INTERVAL = 1800
PROBE_INTERVAL = 60
PROBE_RETRY_INTERVAL = 30
HIJACK_RETRY_INTERVAL = 5
LOGIN_COOLDOWN = 60
TIMEOUT_HTTP = (3, 6)
TIMEOUT_DNS = 3

_LOCK = None


def log(message):
    try:
        if LOG.exists() and LOG.stat().st_size > 1024 * 1024:
            LOG.replace(LOG.with_suffix('.log.old'))
        with LOG.open('a', encoding='utf-8') as stream:
            stream.write(time.strftime('%Y-%m-%d %H:%M:%S ') + message + '\n')
    except OSError:
        pass


def run_command(args, timeout=6):
    try:
        proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    return proc.stdout.decode('utf-8', 'replace')


def singleton():
    global _LOCK
    path = LOCK_PATH
    try:
        handle = open(path, 'a+')
    except OSError:
        path = '/tmp/bjtu-autologin.lock'
        handle = open(path, 'a+')
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    try:
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
    except OSError:
        pass
    _LOCK = handle
    return True


def current_ssid():
    for path in ('/sbin/iwgetid', '/usr/sbin/iwgetid', '/usr/bin/iwgetid'):
        if not os.path.exists(path):
            continue
        out = run_command([path, IFACE, '-r'])
        ssid = out.strip().splitlines()[0].strip() if out.strip() else ''
        if ssid:
            return ssid
    for path in ('/sbin/iw', '/usr/sbin/iw', '/usr/bin/iw'):
        if not os.path.exists(path):
            continue
        out = run_command([path, 'dev', IFACE, 'link'])
        match = re.search(r'^\s*SSID:\s*(.+)$', out, re.M)
        if match:
            return match.group(1).strip()
    for path in ('/sbin/wpa_cli', '/usr/sbin/wpa_cli', '/usr/bin/wpa_cli'):
        if not os.path.exists(path):
            continue
        out = run_command([path, '-i', IFACE, 'status'])
        match = re.search(r'^ssid=(.*)$', out, re.M)
        if match and match.group(1).strip():
            return match.group(1).strip()
    return ''


def local_ip():
    for path in ('/sbin/ip', '/usr/sbin/ip', '/bin/ip', '/usr/bin/ip'):
        if not os.path.exists(path):
            continue
        out = run_command([path, '-4', '-o', 'addr', 'show', 'dev', IFACE])
        match = re.search(r'inet (\d+\.\d+\.\d+\.\d+)/', out)
        if match:
            return match.group(1)
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(3)
            sock.connect((PORTALS[0], 80))
            return sock.getsockname()[0]
        finally:
            sock.close()
    except OSError:
        pass
    raise OSError('cannot determine IPv4 address of ' + IFACE)


def skip_name(packet, offset):
    while True:
        length = packet[offset]
        if length & 0xC0 == 0xC0:
            return offset + 2
        offset += 1
        if length == 0:
            return offset
        offset += length


def resolve_baidu():
    transaction = os.urandom(2)
    name = b''.join(bytes([len(label)]) + label.encode('ascii') for label in 'www.baidu.com'.split('.')) + b'\0'
    query = transaction + struct.pack('!5H', 0x100, 1, 0, 0, 0) + name + struct.pack('!HH', 1, 1)
    for server in DNS_SERVERS:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.settimeout(TIMEOUT_DNS)
                sock.connect((server, 53))
                sock.send(query)
                packet = sock.recv(4096)
            finally:
                sock.close()
            ident, flags, questions, answers, _, _ = struct.unpack('!6H', packet[:12])
            if packet[:2] != transaction or not flags & 0x8000 or flags & 0xF:
                continue
            offset = 12
            for _ in range(questions):
                offset = skip_name(packet, offset) + 4
            for _ in range(answers):
                offset = skip_name(packet, offset)
                kind, klass, ttl, length = struct.unpack('!HHIH', packet[offset:offset + 10])
                offset += 10
                if kind == 1 and klass == 1 and length == 4:
                    address = socket.inet_ntoa(packet[offset:offset + 4])
                    if not address.startswith(('198.18.', '198.19.', '10.', '127.', '0.')):
                        return address
                offset += length
        except (OSError, IndexError, struct.error):
            continue
    raise OSError('campus DNS query failed on ' + IFACE)


def captive_context(response, own_ip):
    text = response.text
    candidates = [response.headers.get('Location', '')]
    candidates.extend(re.findall(r'(?:location\.href\s*=\s*|href\s*=\s*)["\x27]([^"\x27]+)', text, re.I))
    for candidate in candidates:
        parsed = urlsplit(html.unescape(candidate))
        if parsed.hostname != 'login.bjtu.edu.cn':
            continue
        query = parse_qs(parsed.query)
        ip = query.get('userip', query.get('wlanuserip', ['']))[0]
        ac = query.get('nas-ip', query.get('wlanacip', ['']))[0]
        mac = query.get('usermac', [''])[0].replace('-', '').replace(':', '')
        if ip == own_ip and ac and re.fullmatch(r'[0-9a-fA-F]{12}', mac):
            try:
                socket.inet_aton(ac)
            except OSError:
                continue
            return {'ip': ip, 'ac': ac, 'mac': mac, 'query': parsed.query}
    if 'login.bjtu.edu.cn' in text or 'Authentication is required' in text:
        raise ValueError('Captive portal did not provide matching WLAN context')
    return None


def parse_result(response):
    if response.status_code != 200:
        return {'result': 0, 'msg': 'HTTP ' + str(response.status_code)}
    match = re.search(r'\((\{.*\})\)', response.text, re.S)
    text = match.group(1) if match else response.text
    try:
        return json.loads(text)
    except ValueError:
        value = ast.literal_eval(text)
        if not isinstance(value, dict):
            raise ValueError('Invalid portal response')
        return value


def login(session, context):
    params = {'callback': 'jsonpReturn', 'login_method': 1,
              'user_account': USER_ACCOUNT, 'user_password': USER_PASSWORD,
              'wlan_user_ip': context['ip'], 'wlan_user_ipv6': '',
              'wlan_user_mac': context['mac'], 'wlan_ac_ip': context['ac'],
              'wlan_ac_name': '', 'jsVersion': '4.1.3',
              'terminal_type': 1, 'lang': 'zh-cn'}
    headers = {'Host': 'login.bjtu.edu.cn',
               'Referer': 'https://login.bjtu.edu.cn/a79.htm?' + context['query']}
    for portal in PORTALS:
        try:
            api = 'https://' + portal + ':802/eportal/portal/login'
            response = session.get(api, params=params, headers=headers, timeout=(3, 6),
                                   verify=False, allow_redirects=False)
            result = parse_result(response)
            if 'IP conflict' in str(result.get('msg', '')):
                cleared = session.get('https://' + portal + '/drcom/logout',
                                      params={'callback': 'jsonpReturn'}, timeout=(3, 4),
                                      verify=False, allow_redirects=False)
                cleanup = parse_result(cleared)
                log('无线认证 IP 冲突，清理当前 IP 旧会话 result=%s' % cleanup.get('result'))
                time.sleep(3)
                result = parse_result(session.get(api, params=params, headers=headers,
                                                  timeout=(3, 6), verify=False, allow_redirects=False))
            message = str(result.get('msg', ''))
            for secret in (USER_ACCOUNT, USER_PASSWORD):
                if secret:
                    message = message.replace(secret, '[REDACTED]')
            log('无线网关认证 ip=%s ac=%s result=%s msg=%s' %
                (context['ip'], context['ac'], result.get('result'), message[:200]))
            return result.get('result') in (1, '1', 'ok')
        except requests.RequestException as exc:
            log('认证接口连接异常: ' + type(exc).__name__)
    return False


def main():
    try:
        requests.packages.urllib3.disable_warnings()
    except Exception:
        pass
    if not singleton():
        log('统一认证脚本已有实例，本次退出')
        return
    if not USER_ACCOUNT or not USER_PASSWORD:
        log('未配置账号密码：请设置环境变量 BJTU_USER_ACCOUNT/BJTU_USER_PASSWORD 或创建 credentials.json')
        return

    once = '--once' in sys.argv
    log('无线 Portal 脚本 V3 Linux 启动 PID=%s user=%s iface=%s；认证与探测走默认路由' %
        (os.getpid(), os.environ.get('USER', str(os.getuid())), IFACE))
    session = None
    last_ssid = None
    last_ip = None
    dns_ip = None
    dns_time = 0.0
    next_probe = 0.0
    next_login = 0.0
    heartbeat = 0.0
    while True:
        try:
            ssid = current_ssid()
            if ssid != TARGET_SSID:
                state = ssid or '未连接'
                if state != last_ssid:
                    log('等待连接 %s（当前 SSID=%s），暂停门户认证' % (TARGET_SSID, state))
                    last_ssid = state
                last_ip = None
                next_probe = 0.0
                if once:
                    return
                time.sleep(5)
                continue
            last_ssid = ssid
            now = time.monotonic()
            if session is None:
                session = requests.Session()
                session.trust_env = False
                session.headers['User-Agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'
            ip = local_ip()
            if ip != last_ip:
                log('检测到无线网页认证网络 ip=' + ip)
                last_ip, dns_ip, next_probe, next_login = ip, None, 0.0, 0.0
            if now < next_probe:
                if once:
                    return
                time.sleep(5)
                continue
            if not dns_ip or now - dns_time > 300:
                try:
                    dns_ip = resolve_baidu()
                except OSError as exc:
                    log('校园 DNS 解析失败: %s；稍后重试' % type(exc).__name__)
                    if once:
                        return
                    time.sleep(ERROR_INTERVAL)
                    continue
                dns_time = now
            response = session.get('http://' + dns_ip + '/', headers={'Host': 'www.baidu.com'},
                                   timeout=TIMEOUT_HTTP, allow_redirects=False)
            context = captive_context(response, ip)
            if context:
                log('外网仍被校园网网关拦截 ip=%s ac=%s' % (ip, context['ac']))
                if now >= next_login:
                    next_login = now + LOGIN_COOLDOWN
                    login(session, context)
                next_probe = time.monotonic() + HIJACK_RETRY_INTERVAL
            elif response.status_code == 200 and 'baidu.com' in response.text:
                if now - heartbeat >= HEARTBEAT_INTERVAL:
                    log('外网直连验证通过（百度真实页面） ip=' + ip)
                    heartbeat = now
                next_probe = time.monotonic() + PROBE_INTERVAL
            else:
                log('外网响应暂无法判断 HTTP=%s，保留现有认证会话' % response.status_code)
                next_probe = time.monotonic() + PROBE_RETRY_INTERVAL
            if once:
                return
        except Exception as exc:
            log('网络检测异常: %s；不主动注销，稍后重试' % type(exc).__name__)
            dns_ip = None
            if once:
                raise
            time.sleep(ERROR_INTERVAL)


if __name__ == '__main__':
    main()
