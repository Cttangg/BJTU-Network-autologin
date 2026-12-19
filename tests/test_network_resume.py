"""Startup and resume decisions with simulated interfaces and clocks."""
import unittest
from unittest.mock import Mock, patch

import autologin_v4 as m


class NetworkResumeTests(unittest.TestCase):
    def setUp(self):
        self.now = Mock(return_value=100)
        self.clock = Mock(return_value=10)
        self.address = Mock(return_value='')
        self.lan = dict(iface='LAN', ifindex=19, status='Up')
        self.wifi = dict(iface='WLAN', ifindex=13, status='Disconnected')
        for mock in (
            patch.dict(m.os.environ, BJTU_MODE='auto', BJTU_AUTO_CONNECT_WIFI='1',
                       BJTU_FORCE_WIFI='0', BJTU_PREFER_WIRED='1'),
            patch.object(m.time, 'monotonic', self.now),
            patch.multiple(m, IS_WINDOWS=True, WIRED_IFACE_ENV='', WLAN_IFACE_ENV='',
                           log=Mock(), suspended_seconds=self.clock,
                           source_ip_for_path=self.address, http_request=Mock(),
                           run_command=Mock(side_effect=AssertionError)),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.a = m.AutoLogin()
        self.a.windows_adapters = lambda: [self.lan, self.wifi]
        self.a.current_ssid = Mock(return_value='')
        self.a.connect_wifi = Mock(return_value=False)
        self.a.check_resume(startup=True)

    def poll(self, seconds):
        self.now.return_value = 100 + seconds
        self.a.check_resume()
        return self.a.choose_path()

    def test_boot_dhcp_ready_before_deadline(self):
        self.a.wired_portal = Mock(return_value=(m.PORTALS[0], True))
        for sec, ip in [(0, ''), (5, '0.0.0.0'), (10, '169.254.1.1')]:
            self.address.return_value = ip
            self.assertIsNone(self.poll(sec))
        self.address.return_value = '172.20.1.2'
        self.assertEqual(self.poll(15)['kind'], 'wired')
        self.a.connect_wifi.assert_not_called()

    def test_connected_without_address_only_waits_once(self):
        for t in (0, 5, 10, 19):
            self.assertIsNone(self.poll(t))
        self.a.connect_wifi.assert_not_called()
        self.poll(20)
        self.a.connect_wifi.assert_called_once_with('WLAN')
        self.poll(25)
        self.a.connect_wifi.assert_called_once()

    def test_unplug_during_dhcp(self):
        self.poll(0)
        self.lan['status'] = 'Disconnected'
        self.poll(5)
        self.a.connect_wifi.assert_called_once_with('WLAN')

    def test_no_delay_on_unplug_after_wired_ready(self):
        self.address.return_value = '172.20.1.2'
        self.a.wired_portal = Mock(return_value=(m.PORTALS[0], True))
        self.assertEqual(self.poll(0)['kind'], 'wired')
        self.lan['status'] = 'Disconnected'
        self.poll(2)
        self.a.connect_wifi.assert_called_once_with('WLAN')

    def test_resume_without_link_waits_one_poll(self):
        self.lan['status'] = 'Disconnected'
        self.clock.return_value += 40
        self.poll(60)
        self.a.connect_wifi.assert_not_called()
        self.poll(65)
        self.a.connect_wifi.assert_called_once_with('WLAN')

    def test_resume_does_not_switch_to_wifi_while_lan_recovers(self):
        self.clock.return_value += 15
        self.lan['status'] = 'Disconnected'
        self.poll(45)
        self.lan['status'] = 'Up'
        self.poll(50)
        self.address.return_value = '172.20.1.2'
        self.a.wired_portal = Mock(return_value=(m.PORTALS[0], True))
        self.assertEqual(self.poll(55)['kind'], 'wired')
        self.a.connect_wifi.assert_not_called()

    def test_existing_wireless_path_available_during_dhcp(self):
        self.a.current_ssid.return_value = m.TARGET_SSID
        self.address.side_effect = lambda p: '10.1.1.2' if p['iface'] == 'WLAN' else ''
        self.assertEqual(self.poll(0)['kind'], 'wireless')
        self.a.connect_wifi.assert_not_called()

    def test_fast_retry_on_transient_portal_miss(self):
        self.address.return_value = '172.20.1.2'
        m.http_request.side_effect = [m.NetError(), m.NetError(),
                                      Mock(status_code=200, text='<title>注销页</title>Dr.COM')]
        self.assertIsNone(self.poll(0))
        self.assertEqual(self.poll(5)['kind'], 'wired')
        self.a.connect_wifi.assert_not_called()

    def test_resume_same_ip_preserves_login_protections(self):
        a = self.a
        key = ('wired', 'LAN', '172.20.1.2')
        a.next_probe = 158
        a.current_key = key
        a.wired_cache[key] = ((m.PORTALS[0], True), 99)
        a.dns_cache[key] = ('192.0.2.1', 98)
        a.adapters_cache = (150, [self.lan])
        a.auth_pause = float('inf')
        a.next_login[key] = 185
        a.pending[key] = 99
        a.wired_retry[key] = 400
        self.clock.return_value += 12
        a.check_resume()
        self.assertEqual(a.next_probe, 0)
        self.assertIsNone(a.current_key)
        self.assertEqual(a.adapters_cache, (0, None))
        self.assertFalse(a.wired_cache or a.dns_cache or a.wired_retry)
        self.assertEqual(a.auth_pause, float('inf'))
        self.assertEqual(a.next_login[key], 185)
        self.assertEqual(a.pending[key], 99)
        a.next_probe = 178
        a.check_resume()
        self.assertEqual(a.next_probe, 178)

    def test_slow_poll_and_missing_clock_do_not_trigger_resume(self):
        self.a.next_probe = 180
        self.now.return_value += 45
        for elapsed in (10.01, None, 10.02):
            self.clock.return_value = elapsed
            self.a.check_resume()
        self.assertEqual(self.a.next_probe, 180)

    def test_wlan_only_bypasses_ethernet_wait(self):
        self.a.mode = 'wireless'
        self.poll(0)
        self.a.connect_wifi.assert_called_once_with('WLAN')

    def test_no_auto_connection_when_home_gateway_appears(self):
        self.poll(0)
        self.lan['gateway'] = True
        self.address.return_value = '192.168.1.8'
        for t in (5, 30):
            self.poll(t)
        self.a.connect_wifi.assert_not_called()

    def test_negative_portal_cache_expires_across_startup_boundary(self):
        self.address.return_value = '172.20.1.2'
        m.http_request.side_effect = [m.NetError(), m.NetError(),
                                      Mock(status_code=200, text='<title>注销页</title>Dr.COM')]
        self.assertIsNone(self.poll(18))
        self.assertEqual(self.poll(23)['kind'], 'wired')

    def test_real_loop_rechecks_same_path_on_wake(self):
        a = self.a
        self.address.return_value = '172.20.1.2'
        a.wired_portal = Mock(return_value=(m.PORTALS[0], True))
        a.external_access = Mock(return_value=(m.State.ONLINE, None))
        self.clock.side_effect = [10, 10, 22]
        with patch.object(m, 'singleton', return_value=True), patch.object(m.sys, 'argv', ['test']), \
                patch.multiple(m, USER_ACCOUNT='test', USER_PASSWORD='test'), \
                patch.object(m.time, 'sleep', side_effect=[None, None, KeyboardInterrupt()]):
            with self.assertRaises(KeyboardInterrupt):
                a.run()
        self.assertEqual(a.external_access.call_count, 2)
        a.connect_wifi.assert_not_called()
