# -*- coding: utf-8 -*-
"""BJTU web.wlan.bjtu Portal authentication, using the physical WLAN interface."""
import ast
import ctypes
from ctypes import wintypes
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

sys.path.insert(0, str(Path(__file__).with_name('_vendor')))

import requests
from requests.adapters import HTTPAdapter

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
LOG = Path(__file__).with_name('autologin.log')
PORTALS = ('10.10.42.3', '10.10.43.3')
DNS_SERVERS = ('202.112.144.246', '202.112.144.236')
MUTEX = None


def log(message):
    try:
        if LOG.exists() and LOG.stat().st_size > 1024 * 1024:
            LOG.replace(LOG.with_suffix('.log.old'))
        with LOG.open('a', encoding='utf-8') as stream:
            stream.write(time.strftime('%Y-%m-%d %H:%M:%S ') + message + '\n')
    except OSError:
        pass


def singleton():
    global MUTEX
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    MUTEX = kernel.CreateMutexW(None, False, 'Global\\BJTU_WEB_PORTAL_V2')
    return bool(MUTEX) and ctypes.get_last_error() != 183


def interface_index():
    library = ctypes.WinDLL('iphlpapi')
    luid, index = ctypes.c_ulonglong(), wintypes.ULONG()
    library.ConvertInterfaceAliasToLuid.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_ulonglong)]
    library.ConvertInterfaceLuidToIndex.argtypes = [ctypes.POINTER(ctypes.c_ulonglong), ctypes.POINTER(wintypes.ULONG)]
    if library.ConvertInterfaceAliasToLuid('WLAN', ctypes.byref(luid)) or library.ConvertInterfaceLuidToIndex(ctypes.byref(luid), ctypes.byref(index)):
        raise OSError('Cannot find WLAN interface')
    return index.value


def direct_socket(index):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.IPPROTO_IP, 31, struct.pack('!I', index))  # IP_UNICAST_IF
        sock.settimeout(3)
        return sock
    except Exception:
        sock.close()
        raise


def local_ip(index):
    with direct_socket(index) as sock:
        sock.connect((PORTALS[0], 80))
        return sock.getsockname()[0]


class WLANAdapter(HTTPAdapter):
    def __init__(self, index):
        self.index = index
        super().__init__(max_retries=0)

    def init_poolmanager(self, connections, maxsize, block=False, **kwargs):
        kwargs['socket_options'] = [(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),
                                   (socket.IPPROTO_IP, 31, struct.pack('!I', self.index))]
        super().init_poolmanager(connections, maxsize, block, **kwargs)


def skip_name(packet, offset):
    while True:
        length = packet[offset]
        if length & 0xC0 == 0xC0:
            return offset + 2
        offset += 1
        if length == 0:
            return offset
        offset += length


def resolve_baidu(index):
    transaction = os.urandom(2)
    name = b''.join(bytes([len(label)]) + label.encode('ascii') for label in 'www.baidu.com'.split('.')) + b'\0'
    query = transaction + struct.pack('!5H', 0x100, 1, 0, 0, 0) + name + struct.pack('!HH', 1, 1)
    for server in DNS_SERVERS:
        try:
            with direct_socket(index) as sock:
                sock.connect((server, 53))
                sock.send(query)
                packet = sock.recv(4096)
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
                    if not address.startswith(('198.18.', '198.19.', '10.', '127.')):
                        return address
                offset += length
        except (OSError, IndexError, struct.error):
            continue
    raise OSError('Campus DNS query failed on physical WLAN')


def current_ssid():
    result = subprocess.run(['netsh', 'wlan', 'show', 'interfaces'],
                            capture_output=True, timeout=6,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    text = result.stdout.decode('gbk', errors='replace')
    match = re.search(r'^\s*SSID\s*:\s*(.+)$', text, re.M)
    return match.group(1).strip() if match else ''


def captive_context(response, own_ip):
    text = response.text
    candidates = [response.headers.get('Location', '')]
    candidates.extend(re.findall(r'(?:location\.href\s*=\s*|href\s*=\s*)[\"\x27]([^\"\x27]+)', text, re.I))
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
                # Only clear this source IP's old session after a verified captive redirect.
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
                message = message.replace(secret, '[REDACTED]')
            log('无线网关认证 ip=%s ac=%s result=%s msg=%s' %
                (context['ip'], context['ac'], result.get('result'), message[:200]))
            return result.get('result') in (1, '1', 'ok')
        except requests.RequestException as exc:
            log('认证接口连接异常: ' + type(exc).__name__)
    return False


def main():
    requests.packages.urllib3.disable_warnings()
    if not singleton():
        log('统一认证脚本已有实例，本次退出')
        return
    if not USER_ACCOUNT or not USER_PASSWORD:
        log('未配置账号密码：请设置环境变量 BJTU_USER_ACCOUNT/BJTU_USER_PASSWORD 或创建 credentials.json')
        return
    log('无线 Portal 脚本 V2 启动 PID=%s user=%s；认证与探测固定走物理 WLAN' %
        (os.getpid(), os.environ.get('USERNAME', '')))
    session, index, last_ip, dns_ip = None, None, None, None
    dns_time, next_probe, next_login, heartbeat = 0, 0, 0, 0
    once = '--once' in sys.argv
    while True:
        try:
            ssid = current_ssid()
            if ssid != 'web.wlan.bjtu':
                if last_ip is not None:
                    log('离开 web.wlan.bjtu，暂停门户认证；当前 SSID=' + ssid)
                last_ip = None
                next_probe = 0
                if once:
                    return
                time.sleep(5)
                continue
            now = time.monotonic()
            if session is None:
                index = interface_index()
                session = requests.Session()
                session.trust_env = False
                session.headers['User-Agent'] = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'
                session.mount('http://', WLANAdapter(index))
                session.mount('https://', WLANAdapter(index))
            ip = local_ip(index)
            if ip != last_ip:
                log('检测到无线网页认证网络 ip=' + ip)
                last_ip, dns_ip, next_probe, next_login = ip, None, 0, 0
            if now < next_probe:
                time.sleep(5)
                continue
            if not dns_ip or now - dns_time > 300:
                dns_ip, dns_time = resolve_baidu(index), now
            response = session.get('http://' + dns_ip + '/', headers={'Host': 'www.baidu.com'},
                                   timeout=(3, 5), allow_redirects=False)
            context = captive_context(response, ip)
            if context:
                log('外网仍被校园网网关拦截 ip=%s ac=%s' % (ip, context['ac']))
                if now >= next_login:
                    next_login = now + 60
                    login(session, context)
                next_probe = time.monotonic() + 5
            elif response.status_code == 200 and 'baidu.com' in response.text:
                if now - heartbeat >= 1800:
                    log('外网直连验证通过（百度真实页面） ip=' + ip)
                    heartbeat = now
                next_probe = now + 60
            else:
                log('外网响应暂无法判断 HTTP=%s，保留现有认证会话' % response.status_code)
                next_probe = now + 30
            if once:
                return
        except Exception as exc:
            # Avoid logging request URLs, which can contain credentials.
            log('网络检测异常: %s；不主动注销，稍后重试' % type(exc).__name__)
            dns_ip = None
            if once:
                raise
            time.sleep(15)


if __name__ == '__main__':
    main()
