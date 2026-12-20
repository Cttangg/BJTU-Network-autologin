import ssl
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

import autologin_v4 as m


class NetworkTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(m.os.environ, BJTU_MODE='auto', BJTU_AUTO_CONNECT_WIFI='1', BJTU_FORCE_WIFI='0', BJTU_PREFER_WIRED='1')
        env.start()
        self.addCleanup(env.stop)
        mocks = patch.multiple(m, windows_native=None, WIRED_IFACE_ENV='', WLAN_IFACE_ENV='', log=Mock(), resolve_host=Mock(return_value='192.0.2.1'),
                               http_request=Mock(), USER_ACCOUNT='test', USER_PASSWORD='test')
        mocks.start()
        self.addCleanup(mocks.stop)
        self.app = m.AutoLogin()
        self.app.wired_candidates = lambda: []
        self.app.wireless_iface = lambda: None
        self.portal = self.response(200, '<title>上网登录页</title>Dr.COM')
        self.logout = self.response(200, '<title>注销页</title>Dr.COM')
        self.wlan_redirect = self.response(302, location='https://login.bjtu.edu.cn/?userip=10.1.1.2&usermac=112233445566&nas-ip=10.0.0.1')
        self.wifi = dict(kind='wireless', iface='WLAN', ip='10.1.1.2', ifindex=3)
        self.path = dict(kind='wired', iface='eth0', ip='10.0.0.2', ifindex=2)

    def response(self, code, text='', location=''):
        return SimpleNamespace(status_code=code, text=text, headers={'Location': location})

    def test_conflict_logout_is_opt_in_and_bound_to_matching_session(self):
        page = ("<title>注销页</title>uid='test';v4ip='10.1.1.2';// v4ip='192.168.100.100';\nauthlogoutport=801;"
                "authlogoutpath='/eportal/?c=ACSetting&a=Logout&ver=1.0';"
                "authlogoutparam='url=drappall';")
        conflict = self.response(200, '{"result":0,"msg":"IP conflict"}')
        context = m.captive_context(self.wlan_redirect, self.wifi['ip'])['context']
        for opt, body, count in [('0', page, 1), ('1', page.replace('test', 'other'), 2),
                                 ('1', page.replace('.2', '.20'), 2), ('1', page.replace('801', '802'), 2),
                                 ('1', page.replace('Logout', 'Other'), 2), ('1', page + "v4ip='1.2.3.4';", 2), ('1', page, 3)]:
            with self.subTest(opt=opt, count=count), patch.dict(m.os.environ, BJTU_ALLOW_LOGOUT=opt):
                m.http_request.reset_mock()
                m.http_request.side_effect = [conflict, self.response(200, body), self.response(200)]
                with self.assertRaises(m.AuthRejected):
                    m.login_wireless(self.wifi, context)
                self.assertEqual(m.http_request.call_count, count)
                for args, kwargs in m.http_request.call_args_list:
                    self.assertIs(kwargs['path'], self.wifi)
                if count == 3:
                    self.assertEqual(args[1], 'http://10.10.42.3:801/eportal/?c=ACSetting&a=Logout&ver=1.0&url=drappall')
                    self.assertEqual(kwargs['headers'], {'Host': 'login.bjtu.edu.cn:801'})

    def test_conflict_cleanup_never_touches_wired_or_other_hosts(self):
        with patch.dict(m.os.environ, BJTU_ALLOW_LOGOUT='1'):
            self.assertFalse(m.clear_wireless_conflict(self.path, m.PORTALS[0]))
            self.assertFalse(m.clear_wireless_conflict(self.wifi, 'example.com'))
            m.http_request.assert_not_called()

    def test_captive_precedes_baidu(self):
        portal = self.wlan_redirect.headers['Location'] + '&url=http://www.baidu.com'
        for response in [self.response(302, location=portal), self.response(200, portal)]:
            m.http_request.return_value = response
            with patch.object(m, 'login_wireless') as login:
                self.app.pending.clear()
                self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.PENDING)
                login.assert_called_once()

    def test_real_redirect(self):
        m.http_request.return_value = self.response(302, location='https://www.baidu.com/')
        self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.ONLINE)

    def test_html_redirect_variants_remain_bound_to_client(self):
        url = self.wlan_redirect.headers['Location']
        for frame in ["""<meta http-equiv="refresh" content="0; URL={}">""",
                      """<META content='2; url={}' HTTP-EQUIV='REFRESH'>""",
                      """<script>window.location.replace("{}")</script>"""]:
            def parse(target):
                return m.captive_context(self.response(200,frame.format(target)), self.wifi['ip'])
            self.assertEqual(parse(url.replace('&','&amp;'))['context']['ip'], self.wifi['ip'])
            self.assertFalse(parse(url.replace('login.bjtu.edu.cn','example.org'))['captive'])
            with self.assertRaises(m.NetError):
                parse(url.replace('10.1.1.2','10.1.1.3'))

    def test_wireless_5xx_uses_backup_once(self):
        ctx = m.captive_context(self.wlan_redirect,self.wifi['ip'])['context']
        m.http_request.side_effect = [self.response(502), self.response(200, '{"result":1}')]
        self.assertTrue(m.login_wireless(self.wifi, ctx))
        self.assertEqual([m.urlsplit(call[0][1]).hostname for call in m.http_request.call_args_list],
                         list(m.PORTALS))
        m.http_request.reset_mock()
        m.http_request.side_effect = [self.response(403)]
        with self.assertRaises(m.AuthRejected):
            m.login_wireless(self.wifi, ctx)
        self.assertEqual(m.http_request.call_count,1)

    def test_wired_5xx_rechecks_backup_without_immediate_resubmit(self):
        m.http_request.side_effect = [self.portal, self.response(503), self.portal]
        self.assertEqual(self.app.probe_and_auth(self.path), m.State.REJECTED)
        self.assertEqual(m.http_request.call_count, 2)
        self.assertEqual(self.app.wired_portal(self.path), (m.PORTALS[1],False))

    def test_explicit_credential_variants_only(self):
        for msg in ('用户不存在', '密码不正确。', '帐号或密码有误，请重试', 'Invalid username or password'):
            self.assertEqual(m.rejection_type(msg), 'credentials')
        for msg in ('密码验证服务暂不可用', '密码错误次数过多，已锁定', '账号状态异常'):
            self.assertNotEqual(m.rejection_type(msg), 'credentials')

    def test_wrong_ip(self):
        m.http_request.return_value = self.response(302, location='https://login.bjtu.edu.cn/?userip=10.0.0.9')
        self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.UNKNOWN)
        self.assertEqual(m.http_request.call_count, 1)

    def test_rejection_stops_other_gateways(self):
        portal = self.wlan_redirect
        m.http_request.side_effect = [portal, self.response(200, 'jsonpReturn({"result":0,"ret_code":1,"msg":"账号或密码错误，请检查!"})'), portal]
        self.app.probe_and_auth(self.wifi)
        self.app.next_login.clear()
        self.app.probe_and_auth(self.wifi)
        self.assertEqual(m.http_request.call_count, 3)
        self.assertEqual(self.app.auth_pause, float('inf'))

    def test_bind_failure(self):
        sock = Mock()
        sock.setsockopt.side_effect = OSError
        with patch.object(m, 'IS_WINDOWS', True), self.assertRaises(OSError):
            m.apply_bind(sock, self.path)
        sock.bind.assert_not_called()

    def test_tls(self):
        self.assertTrue(m.portal_tls().check_hostname)
        self.assertEqual(m.portal_tls().verify_mode, ssl.CERT_REQUIRED)

    def test_wired_cooldown(self):
        a = self.app
        a.wired_candidates = lambda: [self.path]
        a.wired_portal = lambda p: (m.PORTALS[0], True)
        a.wireless_iface = lambda: dict(iface='WLAN', ifindex=3)
        a.current_ssid = lambda iface: m.TARGET_SSID
        a.can_bind = True
        with patch.object(m.time, 'monotonic', return_value=100) as clock, patch.object(m, 'source_ip_for_path', return_value='10.1.1.1'):
            for _ in range(3):
                a.failed_probe(self.path)
            self.assertEqual(a.choose_path()['kind'], 'wireless')
            clock.return_value = 401
            self.assertEqual(a.choose_path()['kind'], 'wired')

    def test_linux_wireless(self):
        app = m.AutoLogin()
        with patch.object(m, 'IS_WINDOWS', False), patch.object(m,'WLAN_IFACE_ENV',''), patch.object(m.os, 'listdir', return_value=['wlp2s0']):
            self.assertEqual(app.wired_candidates(), [])
            self.assertEqual(app.wireless_iface()['iface'], 'wlp2s0')

    def test_respect_hotspot(self):
        a = self.app
        a.wired_candidates = lambda: []
        a.wireless_iface = lambda: dict(iface='WLAN')
        a.current_ssid = lambda iface: 'hotspot'
        a.connect_wifi = Mock()
        with patch.dict(m.os.environ, BJTU_FORCE_WIFI='0'):
            self.assertIsNone(a.choose_path())
        a.connect_wifi.assert_not_called()

    def test_delayed_release(self):
        m.http_request.side_effect = [self.portal, self.response(200, '{"result":1}'),
                                      self.portal, self.portal, self.logout, self.response(302, location='https://www.baidu.com/')]
        with patch.object(m.time, 'monotonic') as clock:
            for t in [100, 105, 110]:
                clock.return_value = t
                self.assertEqual(self.app.probe_and_auth(self.path), m.State.PENDING)
            clock.return_value = 120
            self.assertFalse(self.app.login_verified)
            self.assertEqual(self.app.probe_and_auth(self.path), m.State.ONLINE)
            self.assertTrue(self.app.login_verified)
        self.assertFalse(self.app.wired_retry)
        self.assertFalse(self.app.failures)
        self.assertEqual(m.http_request.call_count, 6)

    def test_pending_blocks_second_login_and_expires(self):
        self.app.check_access = Mock(return_value=(m.State.CAPTIVE, None))
        with patch.object(m, 'login_wired') as login, patch.object(m.time, 'monotonic') as clock:
            clock.return_value = 100
            self.app.probe_and_auth(self.path)
            clock.return_value = 110
            self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.COOLDOWN)
            clock.return_value = 130
            self.assertEqual(self.app.probe_and_auth(self.path), m.State.NETWORK_ERROR)
            self.assertEqual(self.app.probe_and_auth(self.path), m.State.COOLDOWN)
            login.assert_called_once()

    def test_transient_recovery(self):
        for failure in [self.response(503), self.response(200, '{"result":0,"msg":"password service busy"}'),
                        self.response(200, '<html>busy</html>')]:
            self.app.next_login.clear()
            self.app.pending.clear()
            self.app.rejections.clear()
            m.http_request.side_effect = [self.portal, failure, self.portal, self.portal,
                                          self.response(200, '{"result":1}')]
            with patch.object(m.time, 'monotonic') as clock:
                clock.return_value = 100
                self.assertEqual(self.app.probe_and_auth(self.path), m.State.REJECTED)
                self.assertEqual(self.app.probe_and_auth(self.path), m.State.COOLDOWN)
                clock.return_value = 130
                self.assertEqual(self.app.probe_and_auth(self.path), m.State.PENDING)

    def test_local_cooldown(self):
        m.http_request.side_effect = [self.portal, self.response(503), self.wlan_redirect,
                                      self.response(200, '{"result":1}')]
        self.app.probe_and_auth(self.path)
        self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.PENDING)

    def test_account_restricted(self):
        m.http_request.side_effect = [self.portal, self.response(200, '{"result":0,"msg":"账号已冻结"}'), self.wlan_redirect]
        self.app.probe_and_auth(self.path)
        self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.COOLDOWN)
        self.assertLess(self.app.auth_pause, float('inf'))

    def test_no_second_session(self):
        self.app.wifi_path = Mock(return_value=self.wifi)
        self.app.wired_candidates = lambda: [self.path]
        m.http_request.side_effect = [self.portal, self.response(302, location='https://www.baidu.com/')]
        with patch.object(m, 'login_wired') as login:
            self.assertEqual(self.app.probe_and_auth(self.path), m.State.COOLDOWN)
            self.assertEqual(self.app.choose_path(), self.wifi)
            login.assert_not_called()
        self.app.wifi_path.assert_called_with(connect=False)

    def test_unknown_ssid(self):
        self.app.wireless_iface = lambda: dict(iface='WLAN')
        self.app.connect_wifi = Mock()
        with patch.object(m, 'IS_WINDOWS', True), patch.object(m, 'run_command', return_value=''):
            self.assertIsNone(self.app.choose_path())
        self.app.connect_wifi.assert_not_called()

    def test_ambiguous_page(self):
        for text in ['Authentication is required', 'maintenance www.baidu.com', 'login.bjtu.edu.cn']:
            m.http_request.return_value = self.response(200, text)
            with patch.object(m, 'login_wireless') as login:
                self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.UNKNOWN)
                login.assert_not_called()

    def test_backup(self):
        m.http_request.side_effect = [m.NetError(), self.response(200, 'Microsoft Connect Test')]
        self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.ONLINE)

    def test_offline(self):
        m.http_request.side_effect = m.NetError()
        self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.NETWORK_ERROR)
        self.assertEqual(m.http_request.call_count, 2)

    def test_home_redirect_to_private_address(self):
        m.http_request.return_value = self.response(302, location='http://10.10.42.3/router/')
        self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.UNKNOWN)

    def test_same_ip_healthy_no_login(self):
        m.http_request.return_value = self.response(200, '<title>百度一下，你就知道</title>')
        with patch.object(m, 'login_wireless') as login:
            for _ in range(2):
                self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.ONLINE)
            login.assert_not_called()
        self.assertEqual(m.resolve_host.call_count, 1)

    def test_pending_does_not_bring_up_wifi(self):
        a = self.app
        a.pending[m.path_key(self.path)] = m.time.monotonic()
        a.wifi_path = Mock()
        self.assertIsNone(a.choose_path())
        a.wifi_path.assert_not_called()

    def test_wifi_stays_online_when_wired_returns(self):
        a = self.app
        a.on_healthy(self.wifi, 100)
        a.wifi_path = Mock(return_value=self.wifi)
        a.wired_candidates = lambda: [self.path]
        self.assertEqual(a.choose_path(), self.wifi)
        a.wifi_path.assert_called_once_with(connect=False)

    def test_windows_chinese_radio_switch(self):
        a = self.app
        a.wireless_iface = lambda: dict(iface='WLAN', ifindex=13)
        a.connect_wifi = Mock()
        with patch.object(m, 'IS_WINDOWS', True), patch.object(m, 'run_command') as cmd:
            for radio in ('硬件 开\r\n    软件 关', '硬件 关\r\n    软件 开', '软件关闭', '软件 关闭'):
                cmd.return_value = '名称 : WLAN\r\n状态 : 已断开连接\r\n无线电状态 : ' + radio
                self.assertIsNone(a.choose_path())
            a.connect_wifi.assert_not_called()
            cmd.return_value = '名称 : WLAN\r\n状态 : 已断开连接\r\n无线电状态 : 硬件 开\r\n    软件 开'
            a.choose_path()
            a.connect_wifi.assert_called_once_with('WLAN')

    def test_windows_disconnected(self):
        with patch.object(m, 'IS_WINDOWS', True), patch.object(m, 'run_command') as cmd:
            cmd.return_value = 'Name : WLAN\nState : disconnected\nRadio status : Hardware On'
            self.assertEqual(self.app.current_ssid('WLAN'), '')
            cmd.return_value = 'Name : WLAN\nState : disconnected\nRadio status : Hardware Off'
            self.assertIsNone(self.app.current_ssid('WLAN'))

    def test_wired_uses_original_drcom_form(self):
        from urllib.parse import urlsplit, parse_qs
        m.http_request.side_effect = [self.portal, self.response(200, 'dr123({"result":1})')]
        with patch.object(m, 'USER_PASSWORD', 'a+b&c=1'), patch.object(m.time, 'time', return_value=.123):
            self.assertEqual(self.app.probe_and_auth(self.path), m.State.PENDING)
        url = urlsplit(m.http_request.call_args[0][1])
        self.assertEqual((url.scheme, url.hostname, url.path), ('https', '10.10.42.3', '/drcom/login'))
        self.assertEqual(parse_qs(url.query, keep_blank_values=True), {
            'DDDDD': ['test'], 'upass': ['a+b&c=1'], 'callback': ['dr123'], '_': ['123'],
            '0MKKey': ['123456'], 'R1': ['0'], 'R3': ['0'], 'R6': ['0'], 'para': ['00'], 'v6ip': ['']})

    def test_no_wired_login_on_logout_page_or_unknown_title(self):
        for page in (self.logout, self.response(200, 'Dr.COM maintenance')):
            m.http_request.return_value = page
            with patch.object(m, 'login_wired') as login:
                self.app.wired_cache.clear()
                self.app.probe_and_auth(self.path)
                login.assert_not_called()

    def test_wireless_requires_context(self):
        m.http_request.return_value = self.response(302, location='http://10.10.43.3')
        self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.UNKNOWN)
        self.assertTrue(all('/login?' not in call[0][1] for call in m.http_request.call_args_list))

    def test_wireless_only_uses_eportal(self):
        m.http_request.side_effect = [self.wlan_redirect, self.response(200, '{"result":1}')]
        self.assertEqual(self.app.probe_and_auth(self.wifi), m.State.PENDING)
        url = m.http_request.call_args[0][1]
        self.assertIn(':802/eportal/portal/login?', url)
        self.assertIn('wlan_user_ip=10.1.1.2', url)
        self.assertNotIn('DDDDD', url)

    def test_linux_source_must_belong_to_interface(self):
        with patch.object(m, 'IS_WINDOWS', False), patch.object(m, 'apply_bind'), \
                patch.object(m.socket, 'socket') as socket, patch.object(m, 'find_exe', return_value='ip'), \
                patch.object(m, 'run_command') as command:
            socket.return_value.getsockname.return_value = ('172.29.84.231', 0)
            command.return_value = 'inet 192.168.137.2/24 inet 172.29.84.231/23'
            self.assertEqual(m.source_ip_for_path(self.path), '172.29.84.231')
            command.return_value = ''
            self.assertEqual(m.source_ip_for_path(self.wifi), '')

    def test_linux_waits_for_dhcp_without_reassociation(self):
        a = self.app
        a.can_bind = True
        a.wireless_iface = lambda: dict(iface='wlan0')
        a.current_ssid = lambda iface: m.TARGET_SSID
        a.connect_wifi = Mock()
        with patch.object(m, 'IS_WINDOWS', False), patch.object(m.time, 'monotonic') as clock, \
                patch.object(m, 'source_ip_for_path', side_effect=['', '', '10.60.1.1']):
            clock.return_value = 100
            self.assertIsNone(a.wifi_path(True))
            clock.return_value = 110
            self.assertIsNone(a.wifi_path(True))
            self.assertEqual(a.wifi_path(True)['ip'], '10.60.1.1')
            a.connect_wifi.assert_not_called()

    def test_wpa_supplicant_disconnect(self):
        def respond(args, **kwargs):
            return '3\tweb.wlan.bjtu\tany\t' if args[-1] == 'list_networks' else 'OK'
        with patch.object(m, 'IS_WINDOWS', False), patch.object(m.os, 'geteuid', create=True, return_value=0), \
                patch.object(m, 'find_exe', side_effect=lambda name, dirs: name if name == 'wpa_cli' else ''), \
                patch.object(m.Path, 'read_text', return_value='0x1003'), \
                patch.object(m, 'run_command', side_effect=respond) as command:
            self.app.connect_wifi('wlan0')
            command.assert_any_call(['wpa_cli', '-i', 'wlan0', 'reconnect'], timeout=6)

    def test_management_only_does_not_block_wifi(self):
        a = m.AutoLogin()
        a.windows_adapters = lambda: [dict(iface='Ethernet', ifindex=1, status='Up')]
        a.wireless_iface = lambda: dict(iface='WLAN')
        a.current_ssid = lambda iface: ''
        a.connect_wifi = Mock()
        with patch.object(m, 'IS_WINDOWS', True), patch.object(m, 'source_ip_for_path', return_value='192.168.137.2'):
            self.assertIsNone(a.choose_path())
        a.connect_wifi.assert_called_once_with('WLAN')
        m.http_request.assert_not_called()

    def test_home_gateway_does_not_trigger_wifi(self):
        a = m.AutoLogin()
        a.windows_adapters = lambda: [dict(iface='Ethernet', ifindex=1, status='Up', gateway=True)]
        a.wireless_iface = lambda: dict(iface='WLAN')
        a.current_ssid = lambda iface: ''
        a.connect_wifi = Mock()
        with patch.object(m, 'IS_WINDOWS', True), patch.object(m, 'source_ip_for_path', return_value='192.168.1.5'):
            self.assertIsNone(a.choose_path())
        a.connect_wifi.assert_not_called()
        m.http_request.assert_not_called()

    def test_static_172_warns_once_and_requires_portal(self):
        p = dict(self.path, ip='172.29.84.20')
        m.http_request.return_value = self.response(200, 'ordinary router')
        with patch.object(m, 'find_exe', return_value='ip'), patch.object(
                m, 'run_command', return_value='inet 172.29.84.20/23 scope global eth0 valid_lft forever'):
            for _ in range(2):
                candidates = []
                self.app.consider_wired(p, candidates)
                self.assertEqual(candidates, [p])
                self.assertIsNone(self.app.wired_portal(p))
        m.log.assert_called_once()

    def test_boot_first_success_logged(self):
        self.app.on_healthy(self.wifi, 25)
        self.app.on_healthy(self.wifi, 85)
        m.log.assert_called_once()

    def test_disabled_linux_link_stays_down(self):
        with patch.object(m, 'IS_WINDOWS', False), patch.object(m.os, 'geteuid', create=True, return_value=0), \
                patch.object(m.Path, 'read_text', return_value='0x1002'), patch.object(m, 'run_command') as cmd:
            self.app.connect_wifi('wlan0')
            cmd.assert_not_called()

    def test_windows_pinned_adapters(self):
        a = m.AutoLogin()
        a.windows_adapters = lambda: [dict(iface=name, ifindex=i, status='Up')
                                      for i, name in enumerate(['Wi-Fi', 'Wi-Fi 2', 'LAN', 'LAN 2'], 1)]
        with patch.multiple(m, IS_WINDOWS=True, WLAN_IFACE_ENV='wi-fi 2', WIRED_IFACE_ENV='lan 2'), \
                patch.object(m, 'source_ip_for_path', return_value='172.29.1.5') as source:
            self.assertEqual(a.wireless_iface()['ifindex'], 2)
            self.assertEqual([p['ifindex'] for p in a.wired_candidates()], [4])
            source.assert_called_once()
        with patch.multiple(m, IS_WINDOWS=True, WLAN_IFACE_ENV='missing', WIRED_IFACE_ENV='missing'):
            self.assertIsNone(a.wireless_iface())
            self.assertEqual(a.wired_candidates(), [])

    def test_linux_pinned_adapters(self):
        from unittest.mock import mock_open
        a = m.AutoLogin()
        a.can_bind = True
        with patch.multiple(m, IS_WINDOWS=False, WLAN_IFACE_ENV='wlan1', WIRED_IFACE_ENV='eth1'), \
                patch.object(m.os, 'listdir', return_value=['eth0', 'eth1', 'wlan0', 'wlan1']), \
                patch.object(m.os.path, 'isdir', side_effect=lambda p: p.endswith('eth1')), \
                patch.object(m.os.path, 'exists', return_value=False), patch('builtins.open', mock_open(read_data='up')), \
                patch.object(m, 'source_ip_for_path', return_value='172.29.1.5'), patch.object(m, 'find_exe', return_value=''):
            self.assertEqual(a.wireless_iface()['iface'], 'wlan1')
            self.assertEqual([p['iface'] for p in a.wired_candidates()], ['eth1'])
            with patch.object(m, 'WLAN_IFACE_ENV', 'missing'):
                self.assertIsNone(a.wireless_iface())

    def test_wired_only_never_touches_wifi(self):
        with patch.dict(m.os.environ, BJTU_MODE='wired'):
            a = m.AutoLogin()
        a.wireless_iface = Mock(side_effect=AssertionError)
        a.wired_candidates = lambda: []
        self.assertIsNone(a.choose_path())
        self.assertIsNone(a.other_online(self.path))
        a.wired_candidates = lambda: [self.path]
        a.wired_portal = lambda p: (m.PORTALS[0], False)
        self.assertEqual(a.choose_path(), self.path)

    def test_wireless_only_skips_wired_even_on_retry(self):
        with patch.dict(m.os.environ, BJTU_MODE='wireless'):
            a = m.AutoLogin()
        a.windows_adapters = Mock(side_effect=AssertionError)
        a.wifi_path = Mock(return_value=self.wifi)
        with patch.object(m.os, 'listdir', side_effect=AssertionError):
            self.assertEqual(a.choose_path(), self.wifi)
            self.assertIsNone(a.other_online(self.wifi))
            a.wifi_path.assert_called_once_with(connect=True)

    def test_invalid_mode_no_network(self):
        with patch.dict(m.os.environ, BJTU_MODE='typo'):
            a = m.AutoLogin()
        a.wireless_iface = a.windows_adapters = Mock(side_effect=AssertionError)
        self.assertIsNone(a.choose_path())

    def test_manual_wifi_allows_auth_but_never_reconnects(self):
        with patch.dict(m.os.environ, BJTU_AUTO_CONNECT_WIFI='0', BJTU_FORCE_WIFI='1'):
            a = m.AutoLogin()
            a.can_bind = True
            a.wireless_iface = lambda: dict(iface='WLAN', ifindex=3)
            a.connect_wifi = Mock()
            a.current_ssid = Mock(side_effect=['', 'hotspot', m.TARGET_SSID, m.TARGET_SSID])
            with patch.object(m, 'IS_WINDOWS', False), patch.object(m, 'source_ip_for_path', side_effect=['', self.wifi['ip']]):
                a.dhcp_wait = 1
                for _ in range(3):
                    self.assertIsNone(a.wifi_path(True))
                self.assertEqual(a.wifi_path(True), self.wifi)
            a.connect_wifi.assert_not_called()

    def test_cold_start_preserves_online_wifi(self):
        a = self.app
        a.wired_candidates = lambda: [self.path]
        a.wired_portal = lambda p, refresh=False: (m.PORTALS[0], False)
        a.wifi_path = Mock(return_value=self.wifi)
        a.external_access = Mock(return_value=(m.State.ONLINE, None))
        with patch.object(m, 'login_wired') as submit:
            self.assertEqual(a.probe_and_auth(a.choose_path()), m.State.COOLDOWN)
            submit.assert_not_called()
            self.assertEqual(a.choose_path(), self.wifi)

    def test_return_only_after_two_verified_checks(self):
        a = self.app
        wired = dict(self.path, ip='172.29.1.10')
        a.wireless_iface = lambda: dict(iface='WLAN')
        a.current_ssid = Mock(return_value='')
        a.connect_wifi = Mock(return_value=True)
        a.release_wifi = Mock(return_value=True)
        a.external_access = Mock(return_value=(m.State.ONLINE, None))
        m.http_request.return_value = self.logout
        with patch.object(m.time, 'monotonic', return_value=100) as clock:
            a.choose_path()
            a.current_ssid.return_value = m.TARGET_SSID
            a.wired_candidates = lambda: [wired]
            a.choose_path()
            clock.return_value = 119
            a.choose_path()
            a.release_wifi.assert_not_called()
            clock.return_value = 120
            self.assertEqual(a.choose_path(), wired)
            a.choose_path()
            a.release_wifi.assert_called_once_with('WLAN')
            self.assertEqual(a.external_access.call_count, 2)
            self.assertTrue(all(c[0][0] == 'GET' for c in m.http_request.call_args_list))
            self.assertEqual(sum(c[0][1].startswith('https://') for c in m.http_request.call_args_list), 2)

    def test_untrusted_wired_keeps_wifi(self):
        a = self.app
        a.managed_wifi = 'WLAN'
        a.current_ssid = lambda iface: m.TARGET_SSID
        a.release_wifi = Mock()
        a.external_access = Mock(return_value=(m.State.UNKNOWN, None))
        with patch.object(m.time, 'monotonic', return_value=100) as clock:
            for reply in (self.response(200, 'home'), self.portal, self.logout):
                m.http_request.return_value = reply
                for _ in range(2):
                    a.wired_return([dict(self.path, ip='172.18.0.3')])
                    clock.return_value += 61
            a.wired_return([dict(self.path, ip='192.168.1.2')])
            a.release_wifi.assert_not_called()
            self.assertEqual(a.managed_wifi, 'WLAN')

    def test_return_tls_failure_and_link_flap(self):
        a = self.app
        a.managed_wifi = 'WLAN'
        a.current_ssid = lambda iface: m.TARGET_SSID
        a.external_access = Mock(return_value=(m.State.ONLINE, None))
        a.release_wifi = Mock()
        wired = [dict(self.path, ip='172.20.1.2')]
        m.http_request.side_effect = [self.logout, self.logout, self.logout,
                                      ssl.SSLCertVerificationError(), self.logout, self.logout,
                                      self.logout, self.logout]
        with patch.object(m.time, 'monotonic', return_value=100) as clock:
            for t in (100, 120, 185, 205):
                clock.return_value = t
                if t == 205:
                    a.wired_return([])
                a.wired_return(wired)
            a.release_wifi.assert_not_called()

    def test_return_protects_manual_hotspot_and_opt_out(self):
        a = self.app
        a.verified_wired = Mock(side_effect=AssertionError)
        wired = [dict(self.path, ip='172.20.1.2')]
        a.current_ssid = Mock(return_value=m.TARGET_SSID)
        a.wired_return(wired)
        a.managed_wifi = 'WLAN'
        a.prefer_wired = False
        a.wired_return(wired)
        a.prefer_wired = True
        a.current_ssid.return_value = 'hotspot'
        a.wired_return(wired)
        self.assertIsNone(a.managed_wifi)
        with patch.object(m, 'IS_WINDOWS', True), patch.object(m, 'run_command') as cmd:
            self.assertFalse(a.release_wifi('WLAN'))
            cmd.assert_not_called()

    def test_failed_connect_does_not_claim_wifi(self):
        a = self.app
        a.wireless_iface = lambda: dict(iface='WLAN')
        a.current_ssid = lambda iface: ''
        a.connect_wifi = Mock(return_value=False)
        a.choose_path()
        self.assertIsNone(a.wifi_request)
        self.assertIsNone(a.managed_wifi)

    def test_disconnect_async_confirmation(self):
        self.app.current_ssid = Mock(side_effect=[m.TARGET_SSID, m.TARGET_SSID, None, ''])
        with patch.object(m, 'IS_WINDOWS', True), patch.object(m, 'run_command', return_value=True) as cmd, \
                patch.object(m.time, 'sleep'):
            self.assertTrue(self.app.release_wifi('WLAN'))
            cmd.assert_called_once_with(['netsh', 'wlan', 'disconnect', 'interface=WLAN'], success_only=True)

    def test_disconnect_does_not_repeat_or_claim_unknown(self):
        for result, state, reads in [(True, None, 5), (True, 'hotspot', 2),
                                     (True, m.TARGET_SSID, 5), (False, '', 1)]:
            self.app.current_ssid = Mock(side_effect=[m.TARGET_SSID] + [state] * 4)
            with patch.object(m, 'IS_WINDOWS', True), patch.object(m, 'run_command', return_value=result) as cmd, \
                    patch.object(m.time, 'sleep'), patch.object(m.time, 'monotonic', return_value=10):
                self.assertFalse(self.app.release_wifi('WLAN'))
                self.assertEqual(self.app.current_ssid.call_count, reads)
                cmd.assert_called_once()
