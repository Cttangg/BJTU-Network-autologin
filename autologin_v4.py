#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BJTU campus network auto-login V4 (Windows / Linux, Python 3.7+, stdlib only).

Network policy:
  1. Prefer a wired connection to the BJTU campus "web" network when a physical
     Ethernet adapter is up and the campus portal is reachable through it.
  2. Otherwise make sure Wi-Fi SSID web.wlan.bjtu is connected (auto-connect
     when possible) and authenticate through the wireless eportal flow.

Core authentication is shared by both platforms: resolve www.baidu.com through
the campus DNS with a raw UDP query, probe the real page to detect a captive
portal redirect, parse wlan_user_ip / wlan_user_mac / wlan_ac_ip from the
redirect context and call the eportal login API (clearing an old session when
the portal reports "IP conflict").

Installers: install.sh / uninstall.sh (Linux), install.bat / uninstall.bat
(Windows).  Credentials come from credentials.json next to this script or the
BJTU_USER_ACCOUNT / BJTU_USER_PASSWORD environment variables.
"""

import ast
import html
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit

IS_WINDOWS = os.name == 'nt'
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes
else:
    import fcntl

CREDENTIALS_FILE = Path(__file__).with_name('credentials.json')
PORTALS = ('10.10.42.3', '10.10.43.3')
CAMPUS_DNS = ('202.112.144.246', '202.112.144.236')
PORTAL_MARKERS = ('Dr.COM', 'drcom', 'login.bjtu.edu.cn', 'eportal')
TARGET_SSID = os.environ.get('BJTU_SSID', 'web.wlan.bjtu')
LOG = Path(os.environ.get('BJTU_LOG', str(Path(__file__).with_name('autologin.log'))))
LOCK_PATH = os.environ.get('BJTU_LOCK', '/run/bjtu-autologin.lock')
WLAN_IFACE_ENV = os.environ.get('BJTU_WLAN_IFACE', '')
LINUX_BIN_DIRS = ('/sbin', '/usr/sbin', '/usr/bin', '/bin', '/usr/local/sbin', '/usr/local/bin')

CHECK_INTERVAL = 5
ERROR_INTERVAL = 15
HEARTBEAT_INTERVAL = 1800
PROBE_INTERVAL = 60
PROBE_RETRY_INTERVAL = 30
HIJACK_RETRY_INTERVAL = 5
LOGIN_COOLDOWN = 60
WIFI_CONNECT_COOLDOWN = 20
HTTP_TIMEOUT = 8
DNS_TIMEOUT = 3
MAX_BODY = 65536

_LOCK_HANDLE = None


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


def log(message):
    try:
        if LOG.exists() and LOG.stat().st_size > 1024 * 1024:
            LOG.replace(LOG.with_suffix('.log.old'))
        with LOG.open('a', encoding='utf-8') as stream:
            stream.write(time.strftime('%Y-%m-%d %H:%M:%S ') + message + '\n')
    except OSError:
        pass


def run_command(args, timeout=8):
    try:
        proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    data = proc.stdout
    for encoding in ('utf-8', 'mbcs', 'gbk'):
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode('utf-8', 'replace')


def find_exe(name, dirs=()):
    path = shutil.which(name)
    if path:
        return path
    for directory in dirs:
        candidate = os.path.join(directory, name)
        if os.path.exists(candidate):
            return candidate
    return ''


def singleton():
    global _LOCK_HANDLE
    if IS_WINDOWS:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel.CreateMutexW(None, False, 'Global\\BJTU_AUTOLOGIN_V4')
        if not handle or ctypes.get_last_error() == 183:
            return False
        _LOCK_HANDLE = handle
        return True
    handle = None
    for path in (LOCK_PATH, '/tmp/bjtu-autologin.lock'):
        try:
            handle = open(path, 'a+')
            break
        except OSError:
            handle = None
    if handle is None:
        return False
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
    _LOCK_HANDLE = handle
    return True


class NetError(Exception):
    pass


def apply_bind(sock, path):
    if not path:
        return
    try:
        if IS_WINDOWS:
            ifindex = path.get('ifindex')
            if ifindex:
                sock.setsockopt(socket.IPPROTO_IP, 31, struct.pack('!I', int(ifindex)))
        elif os.geteuid() == 0:
            iface = path.get('iface')
            if iface and hasattr(socket, 'SO_BINDTODEVICE'):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, iface.encode('utf-8') + b'\0')
    except (OSError, AttributeError, ValueError):
        pass


class BoundHTTPConnection(http.client.HTTPConnection):
    bind = None

    def connect(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if self.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(self.timeout)
            apply_bind(sock, self.bind)
            sock.connect((self.host, self.port))
        except Exception:
            sock.close()
            raise
        self.sock = sock


class BoundHTTPSConnection(http.client.HTTPSConnection):
    bind = None

    def connect(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if self.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(self.timeout)
            apply_bind(sock, self.bind)
            sock.connect((self.host, self.port))
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise


class Response:
    def __init__(self, status_code, headers, data):
        self.status_code = status_code
        self.headers = headers
        self.text = decode_body(data, headers)


def decode_body(data, headers):
    content_type = headers.get('Content-Type', '') if headers else ''
    match = re.search(r'charset=([A-Za-z0-9_\-]+)', content_type)
    encodings = []
    if match:
        encodings.append(match.group(1))
    encodings.extend(['utf-8', 'gbk', 'latin-1'])
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode('utf-8', 'replace')


def http_request(method, url, path=None, headers=None, timeout=HTTP_TIMEOUT, max_body=MAX_BODY):
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = parts.hostname
    port = parts.port or (443 if scheme == 'https' else 80)
    target = parts.path or '/'
    if parts.query:
        target += '?' + parts.query
    conn = None
    try:
        if scheme == 'https':
            conn = BoundHTTPSConnection(host, port, timeout=timeout,
                                        context=ssl._create_unverified_context())
        else:
            conn = BoundHTTPConnection(host, port, timeout=timeout)
        conn.bind = path
        request_headers = {'Connection': 'close', 'Accept-Encoding': 'identity',
                           'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
        if headers:
            request_headers.update(headers)
        conn.request(method, target, headers=request_headers)
        response = conn.getresponse()
        data = response.read(max_body)
        return Response(response.status, response.headers, data)
    except NetError:
        raise
    except Exception as exc:
        raise NetError(type(exc).__name__)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def skip_name(packet, offset):
    while True:
        length = packet[offset]
        if length & 0xC0 == 0xC0:
            return offset + 2
        offset += 1
        if length == 0:
            return offset
        offset += length


def resolve_host(hostname, path=None):
    transaction = os.urandom(2)
    name = b''.join(bytes([len(label)]) + label.encode('ascii') for label in hostname.split('.')) + b'\0'
    query = transaction + struct.pack('!5H', 0x100, 1, 0, 0, 0) + name + struct.pack('!HH', 1, 1)
    for server in CAMPUS_DNS:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.settimeout(DNS_TIMEOUT)
                apply_bind(sock, path)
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
    raise NetError('campus DNS query failed')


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


def mask_text(text):
    text = str(text)
    for secret in (USER_ACCOUNT, USER_PASSWORD):
        if secret:
            text = text.replace(secret, '[REDACTED]')
    return text


def log_result(kind, path, result, context=None):
    message = mask_text(result.get('msg', ''))
    if context:
        extra = 'ip=%s ac=%s' % (context['ip'], context['ac'])
    else:
        extra = 'iface=%s' % path['iface']
    log('eportal 认证(%s) %s result=%s msg=%s' %
        (kind, extra, result.get('result'), message[:200]))


def captive_context(response, own_ip):
    text = response.text
    candidates = [response.headers.get('Location', '')]
    candidates.extend(re.findall(r"""(?:location\.href\s*=\s*|href\s*=\s*)["']([^"']+)""", text, re.I))
    captive = False
    for candidate in candidates:
        if not candidate:
            continue
        parsed = urlsplit(html.unescape(candidate))
        if parsed.hostname not in ('login.bjtu.edu.cn',) + PORTALS:
            continue
        captive = True
        query = parse_qs(parsed.query)
        ip = query.get('userip', query.get('wlanuserip', ['']))[0]
        ac = query.get('nas-ip', query.get('wlanacip', ['']))[0]
        mac = query.get('usermac', [''])[0].replace('-', '').replace(':', '')
        if ip == own_ip and ac and re.fullmatch(r'[0-9a-fA-F]{12}', mac):
            try:
                socket.inet_aton(ac)
            except OSError:
                continue
            return {'captive': True, 'context': {'ip': ip, 'ac': ac, 'mac': mac, 'query': parsed.query}}
    if 'login.bjtu.edu.cn' in text or 'Authentication is required' in text:
        captive = True
    return {'captive': captive, 'context': None}


def login_context(path, context):
    params = {'callback': 'jsonpReturn', 'login_method': 1,
              'user_account': USER_ACCOUNT, 'user_password': USER_PASSWORD,
              'wlan_user_ip': context['ip'], 'wlan_user_ipv6': '',
              'wlan_user_mac': context['mac'], 'wlan_ac_ip': context['ac'],
              'wlan_ac_name': '', 'jsVersion': '4.1.3',
              'terminal_type': 1, 'lang': 'zh-cn'}
    headers = {'Host': 'login.bjtu.edu.cn',
               'Referer': 'https://login.bjtu.edu.cn/a79.htm?' + context['query']}
    for portal in PORTALS:
        api = 'https://' + portal + ':802/eportal/portal/login?' + urlencode(params)
        try:
            response = http_request('GET', api, path=path, headers=headers, timeout=6)
            result = parse_result(response)
            if 'IP conflict' in str(result.get('msg', '')):
                try:
                    cleared = http_request('GET', 'https://' + portal + '/drcom/logout?callback=jsonpReturn',
                                           path=path, headers={'Host': 'login.bjtu.edu.cn'}, timeout=5)
                    cleanup = parse_result(cleared)
                    log('无线认证 IP 冲突，清理当前 IP 旧会话 result=%s' % cleanup.get('result'))
                except Exception:
                    log('无线认证 IP 冲突，清理旧会话失败')
                time.sleep(3)
                response = http_request('GET', api, path=path, headers=headers, timeout=6)
                result = parse_result(response)
            log_result('WLAN上下文', path, result, context)
            return result.get('result') in (1, '1', 'ok')
        except NetError as exc:
            log('认证接口连接异常: %s' % exc)
        except Exception:
            log('认证响应解析失败')
    return False


def login_generic(path):
    params = {'callback': 'jsonpReturn', 'user_account': USER_ACCOUNT, 'user_password': USER_PASSWORD}
    query = urlencode(params)
    endpoints = [(portal, 802, 'login.bjtu.edu.cn') for portal in PORTALS]
    endpoints.append(('login.bjtu.edu.cn', 802, None))
    for host, port, host_header in endpoints:
        headers = {'Host': host_header} if host_header else None
        api = 'https://%s:%d/eportal/portal/login?%s' % (host, port, query)
        try:
            response = http_request('GET', api, path=path, headers=headers, timeout=6)
            result = parse_result(response)
            log_result('通用', path, result)
            if result.get('result') in (1, '1', 'ok'):
                return True
        except NetError as exc:
            log('认证接口连接异常: %s' % exc)
        except Exception:
            log('认证响应解析失败')
    return False


def linux_iface_ipv4(iface):
    ip_bin = find_exe('ip', LINUX_BIN_DIRS)
    if not ip_bin:
        return ''
    out = run_command([ip_bin, '-4', '-o', 'addr', 'show', 'dev', iface], timeout=4)
    match = re.search(r'inet (\d+\.\d+\.\d+\.\d+)/', out)
    return match.group(1) if match else ''


def linux_route_dev(target):
    ip_bin = find_exe('ip', LINUX_BIN_DIRS)
    if not ip_bin:
        return ''
    out = run_command([ip_bin, 'route', 'get', target], timeout=4)
    match = re.search(r'\bdev\s+(\S+)', out)
    return match.group(1) if match else ''


def valid_ipv4(address):
    return bool(address) and not address.startswith('169.254.')


def source_ip_for_path(path):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(3)
        apply_bind(sock, path)
        sock.connect((PORTALS[0], 80))
        address = sock.getsockname()[0]
        return address if valid_ipv4(address) else ''
    except OSError:
        return ''
    finally:
        sock.close()


class AutoLogin:
    def __init__(self):
        self.next_login = {}
        self.next_probe = 0.0
        self.next_wifi_attempt = 0.0
        self.heartbeat = {}
        self.dns_cache = {}
        self.current_key = None
        self.last_state = None
        self.adapters_cache = (0.0, None)
        self.wired_cache = {}
        self.can_bind = IS_WINDOWS or os.geteuid() == 0

    def set_state(self, state):
        if state != self.last_state:
            log(state)
            self.last_state = state

    def windows_adapters(self):
        now = time.monotonic()
        timestamp, adapters = self.adapters_cache
        if adapters is not None and now - timestamp < 15:
            return adapters
        command = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
            "Get-NetAdapter -Physical | ForEach-Object {"
            "[pscustomobject]@{ifIndex=$_.ifIndex;Name=$_.Name;"
            "Description=$_.InterfaceDescription;Status=[string]$_.Status;"
            "MediaType=[string]$_.PhysicalMediaType}} | ConvertTo-Json -Compress"
        )
        out = run_command(['powershell', '-NoProfile', '-NonInteractive', '-Command', command], timeout=15)
        parsed_adapters = []
        try:
            data = json.loads(out) if out.strip() else []
            if isinstance(data, dict):
                data = [data]
            for item in data:
                parsed_adapters.append({
                    'iface': str(item.get('Name', '')),
                    'ifindex': item.get('ifIndex'),
                    'description': str(item.get('Description', '')),
                    'status': str(item.get('Status', '')),
                    'media': str(item.get('MediaType', '')),
                })
        except ValueError:
            parsed_adapters = []
        self.adapters_cache = (now, parsed_adapters)
        return parsed_adapters

    @staticmethod
    def is_wireless_adapter(adapter):
        text = ' '.join((adapter.get('media', ''), adapter.get('description', ''),
                         adapter.get('iface', ''))).lower()
        return any(key in text for key in ('802.11', 'wireless', 'wi-fi', 'wlan', '无线'))

    def wired_candidates(self):
        candidates = []
        if IS_WINDOWS:
            for adapter in self.windows_adapters():
                if not adapter.get('iface') or adapter.get('status', '').lower() != 'up':
                    continue
                if self.is_wireless_adapter(adapter):
                    continue
                text = (adapter.get('description', '') + ' ' + adapter.get('iface', '')).lower()
                if any(key in text for key in ('virtual', 'tailscale', 'hyper-v', 'wsl', 'tap', 'tun',
                                               'loopback', 'bluetooth', 'wan miniport')):
                    continue
                path = {'kind': 'wired', 'iface': adapter['iface'],
                        'ifindex': adapter.get('ifindex'), 'ip': ''}
                address = source_ip_for_path(path)
                if not address:
                    continue
                path['ip'] = address
                candidates.append(path)
            return candidates
        base = '/sys/class/net'
        try:
            names = sorted(os.listdir(base))
        except OSError:
            return candidates
        for name in names:
            if name.startswith(('lo', 'wlan', 'tailscale', 'tun', 'tap', 'docker', 'veth', 'br-', 'virbr',
                                'wg', 'zt', 'mihomo', 'clash', 'meta')):
                continue
            iface_dir = os.path.join(base, name)
            if not os.path.isdir(iface_dir):
                continue
            if not (os.path.exists(os.path.join(iface_dir, 'device')) or name.startswith(('eth', 'en'))):
                continue
            try:
                with open(os.path.join(iface_dir, 'operstate')) as stream:
                    state = stream.read().strip()
            except OSError:
                continue
            if state != 'up':
                continue
            path = {'kind': 'wired', 'iface': name, 'ifindex': None, 'ip': ''}
            if self.can_bind:
                path['ip'] = source_ip_for_path(path)
                if not path['ip']:
                    path['ip'] = linux_iface_ipv4(name)
            else:
                path['ip'] = linux_iface_ipv4(name)
                if path['ip'] and linux_route_dev(PORTALS[0]) != name:
                    continue
            if path['ip']:
                candidates.append(path)
        return candidates

    def wired_is_campus(self, path):
        key = (path['iface'], path['ip'])
        now = time.monotonic()
        cached = self.wired_cache.get(key)
        if cached and now - cached[1] < 60:
            return cached[0]
        ok = False
        for portal in PORTALS:
            try:
                response = http_request('GET', 'http://' + portal + '/', path=path, timeout=4)
            except NetError:
                continue
            if response.status_code == 200 and any(marker in response.text for marker in PORTAL_MARKERS):
                ok = True
                break
        self.wired_cache[key] = (ok, now)
        return ok

    def wireless_iface(self):
        if IS_WINDOWS:
            for adapter in self.windows_adapters():
                if adapter.get('iface') and self.is_wireless_adapter(adapter):
                    return {'iface': adapter['iface'], 'ifindex': adapter.get('ifindex')}
            return None
        if WLAN_IFACE_ENV:
            return {'iface': WLAN_IFACE_ENV, 'ifindex': None}
        try:
            names = sorted(name for name in os.listdir('/sys/class/net') if name.startswith('wlan'))
        except OSError:
            names = []
        return {'iface': names[0], 'ifindex': None} if names else None

    def current_ssid(self, iface):
        if IS_WINDOWS:
            out = run_command(['netsh', 'wlan', 'show', 'interfaces'], timeout=8)
            match = re.search(r'^\s*SSID\s*:\s*(.+?)\s*$', out, re.M)
            return match.group(1).strip() if match else ''
        for path in ('/sbin/iwgetid', '/usr/sbin/iwgetid', '/usr/bin/iwgetid'):
            if os.path.exists(path):
                out = run_command([path, iface, '-r'], timeout=6).strip()
                if out:
                    return out.splitlines()[0].strip()
        for path in ('/sbin/iw', '/usr/sbin/iw', '/usr/bin/iw'):
            if os.path.exists(path):
                out = run_command([path, 'dev', iface, 'link'], timeout=6)
                match = re.search(r'^\s*SSID:\s*(.+)$', out, re.M)
                if match:
                    return match.group(1).strip()
        for path in ('/sbin/wpa_cli', '/usr/sbin/wpa_cli', '/usr/bin/wpa_cli'):
            if os.path.exists(path):
                out = run_command([path, '-i', iface, 'status'], timeout=6)
                match = re.search(r'^ssid=(.*)$', out, re.M)
                if match and match.group(1).strip():
                    return match.group(1).strip()
        return ''

    def connect_wifi(self, iface):
        if IS_WINDOWS:
            run_command(['netsh', 'wlan', 'connect', 'name=' + TARGET_SSID], timeout=12)
            return
        if os.geteuid() != 0:
            return
        ip_bin = find_exe('ip', LINUX_BIN_DIRS)
        rfkill_bin = find_exe('rfkill', LINUX_BIN_DIRS)
        if rfkill_bin:
            run_command([rfkill_bin, 'unblock', 'wifi'], timeout=6)
        if ip_bin:
            run_command([ip_bin, 'link', 'set', iface, 'up'], timeout=6)
        wpa_cli = find_exe('wpa_cli', LINUX_BIN_DIRS)
        if wpa_cli:
            run_command([wpa_cli, '-i', iface, 'reconfigure'], timeout=8)
        dhcpcd_bin = find_exe('dhcpcd', LINUX_BIN_DIRS)
        if dhcpcd_bin:
            run_command([dhcpcd_bin, iface], timeout=10)

    def choose_path(self):
        for candidate in self.wired_candidates():
            if self.wired_is_campus(candidate):
                return candidate
        wlan = self.wireless_iface()
        if not wlan:
            self.set_state('等待网络：未检测到有线校园网或无线网卡')
            return None
        iface = wlan.get('iface')
        ssid = self.current_ssid(iface)
        if ssid != TARGET_SSID:
            now = time.monotonic()
            if now >= self.next_wifi_attempt:
                self.next_wifi_attempt = now + WIFI_CONNECT_COOLDOWN
                log('尝试自动连接无线 %s（当前 SSID=%s）' % (TARGET_SSID, ssid or '未连接'))
                self.connect_wifi(iface)
                self.next_probe = 0.0
            self.set_state('等待连接 %s' % TARGET_SSID)
            return None
        path = {'kind': 'wireless', 'iface': iface, 'ifindex': wlan.get('ifindex'), 'ip': ''}
        if self.can_bind:
            path['ip'] = source_ip_for_path(path)
            if not path['ip']:
                path['ip'] = linux_iface_ipv4(iface)
        else:
            if linux_route_dev(PORTALS[0]) != iface:
                self.set_state('默认路由不在 %s；请用 root 运行以绑定无线网卡' % iface)
                return None
            path['ip'] = linux_iface_ipv4(iface)
        if not path['ip']:
            self.set_state('已连接 %s，等待获取 IPv4 地址' % TARGET_SSID)
            if not IS_WINDOWS and time.monotonic() >= self.next_wifi_attempt:
                self.next_wifi_attempt = time.monotonic() + WIFI_CONNECT_COOLDOWN
                self.connect_wifi(iface)
            return None
        return path


    def probe_and_auth(self, path):
        key = (path['kind'], path['iface'])
        now = time.monotonic()
        dns_ip = ''
        cached = self.dns_cache.get(path['iface'])
        if cached and now - cached[1] < 300:
            dns_ip = cached[0]
        if not dns_ip:
            dns_ip = resolve_host('www.baidu.com', path)
            self.dns_cache[path['iface']] = (dns_ip, now)
        response = http_request('GET', 'http://' + dns_ip + '/', path=path,
                                headers={'Host': 'www.baidu.com'}, timeout=HTTP_TIMEOUT, max_body=8192)
        location = response.headers.get('Location', '')
        if response.status_code == 200 and 'baidu.com' in response.text.lower():
            self.on_healthy(path, now)
            return
        if response.status_code in (301, 302, 303, 307, 308) and 'baidu.com' in location.lower():
            self.on_healthy(path, now)
            return
        info = captive_context(response, path['ip'])
        if info['captive']:
            ac_part = (' ac=' + info['context']['ac']) if info['context'] else ''
            log('外网仍被校园网网关拦截 ip=%s%s' % (path['ip'], ac_part))
            if now >= self.next_login.get(key, 0.0):
                self.next_login[key] = now + LOGIN_COOLDOWN
                context = info['context']
                if context:
                    if not login_context(path, context):
                        log('WLAN 上下文认证未成功，尝试通用 eportal 认证')
                        login_generic(path)
                else:
                    log('未解析到 WLAN 上下文，尝试通用 eportal 认证')
                    login_generic(path)
            self.next_probe = time.monotonic() + HIJACK_RETRY_INTERVAL
        else:
            log('外网响应暂无法判断 HTTP=%s，保留现有认证会话' % response.status_code)
            self.next_probe = time.monotonic() + PROBE_RETRY_INTERVAL

    def on_healthy(self, path, now):
        key = (path['kind'], path['iface'])
        if now - self.heartbeat.get(key, 0.0) >= HEARTBEAT_INTERVAL:
            log('外网直连验证通过（百度真实页面） %s iface=%s ip=%s' %
                ('有线' if path['kind'] == 'wired' else '无线', path['iface'], path['ip']))
            self.heartbeat[key] = now
        self.next_probe = time.monotonic() + PROBE_INTERVAL

    def run(self):
        if not singleton():
            log('统一认证脚本已有实例，本次退出')
            return
        if not USER_ACCOUNT or not USER_PASSWORD:
            log('未配置账号密码：请设置环境变量 BJTU_USER_ACCOUNT/BJTU_USER_PASSWORD 或创建 credentials.json')
            return
        once = '--once' in sys.argv
        user = os.environ.get('USER', os.environ.get('USERNAME', '?'))
        log('BJTU 自动登录 V4 启动 PID=%s user=%s os=%s；优先有线，其次自动连接无线 %s' %
            (os.getpid(), user, 'windows' if IS_WINDOWS else 'linux', TARGET_SSID))
        while True:
            try:
                path = self.choose_path()
                if not path:
                    self.current_key = None
                    if once:
                        return
                    time.sleep(CHECK_INTERVAL)
                    continue
                key = (path['kind'], path['iface'], path['ip'])
                if key != self.current_key:
                    self.current_key = key
                    self.next_probe = 0.0
                    self.last_state = None
                    if path['kind'] == 'wired':
                        log('优先使用有线校园网 iface=%s ip=%s' % (path['iface'], path['ip']))
                    else:
                        log('检测到无线网页认证网络 ip=' + path['ip'])
                current = time.monotonic()
                if current < self.next_probe:
                    if once:
                        return
                    time.sleep(CHECK_INTERVAL)
                    continue
                self.probe_and_auth(path)
                if once:
                    return
                time.sleep(CHECK_INTERVAL)
            except Exception as exc:
                log('网络检测异常: %s；不主动注销，稍后重试' % type(exc).__name__)
                self.dns_cache = {}
                self.current_key = None
                if once:
                    raise
                time.sleep(ERROR_INTERVAL)


if __name__ == '__main__':
    AutoLogin().run()



