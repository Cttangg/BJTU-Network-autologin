import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import autologin_v4 as m
import bjtu
from bjtu_config import DEFAULTS, Store, atomic_json, parse_option
from bjtu_runtime import Reporter, status


class Backend(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix="BJTU 交大's ")
        self.addCleanup(d.cleanup)
        self.store = Store(d.name)
        for p in [patch.dict(os.environ, {k:v for k,v in os.environ.items() if not k.startswith('BJTU_')},
                             clear=True), patch.dict(m.OPTIONS, clear=True),
                  patch.multiple(m, USER_ACCOUNT='', USER_PASSWORD='', PROBE_INTERVAL=60,
                                 TARGET_SSID='web.wlan.bjtu', WLAN_IFACE_ENV='', WIRED_IFACE_ENV='',
                                 log=Mock(), singleton=Mock(return_value=True))]:
            p.start()
            self.addCleanup(p.stop)

    def test_default_and_validation(self):
        self.assertEqual(self.store.settings(), DEFAULTS)
        self.store.save_settings({'mode': 'wired'})
        for bad in [{'mode': 'both'}, {'prefer_wired': 'yes'}, {'probe_interval': True},
                    {'probe_interval': 0}, {'ssid': '测'*11}, {'ssid': ''}, {'force': True}]:
            with self.assertRaises(ValueError):
                self.store.save_settings(bad)
            self.assertEqual(self.store.settings()['mode'], 'wired')
        self.assertTrue(parse_option('auto_connect_wifi','yes'))
        self.assertEqual(parse_option('probe_interval','30'),30)
        with patch.dict(os.environ, BJTU_MODE='wireless', BJTU_ALLOW_LOGOUT='1'):
            self.assertEqual(self.store.settings(True)['mode'], 'wireless')
            self.assertTrue(self.store.settings(True)['allow_logout'])
            self.assertFalse(self.store.settings()['allow_logout'])

    def test_atomic_failure_preserves_file(self):
        self.store.save_settings({'mode':'wired'})
        with patch('os.replace', side_effect=OSError):
            with self.assertRaises(OSError):
                self.store.save_settings({})
        self.assertEqual(self.store.settings()['mode'], 'wired')
        self.assertEqual(set(self.store.home.iterdir()), {self.store.config,self.store.lock})

    def test_stale_config_update_fails_without_overwriting(self):
        base = self.store.settings()
        self.store.save_settings({'mode':'wired'},expected=base)
        with self.assertRaises(ValueError):
            self.store.save_settings({'mode':'wireless'},expected=base)
        self.assertEqual(self.store.settings()['mode'],'wired')

    def test_mode_change_during_release_keeps_verification(self):
        self.store.save_credentials('test', 'fake')
        app = m.AutoLogin()
        app.refresh(self.store)
        path = dict(kind='wired', iface='eth0', ip='172.20.1.5')
        app.choose_path = Mock(return_value=path)
        app.other_online = Mock(return_value=None)
        app.check_access = Mock(return_value=(m.State.CAPTIVE, {}))
        with patch.object(m, 'login_wired') as login, patch.object(m.sys, 'argv', ['client', '--once']):
            self.assertEqual(app.run(self.store), 4)
            self.assertEqual(status(self.store)['state'], 'pending')
            self.store.save_settings({'mode': 'wired'})
            self.assertEqual(app.run(self.store), 4)
            self.assertEqual(status(self.store)['state'], 'pending')
            app.check_access.return_value = (m.State.ONLINE, None)
            self.assertEqual(app.run(self.store), 0)
            self.assertTrue(status(self.store)['login_verified'])
            self.store.save_settings({'mode': 'auto'})
            self.assertEqual(app.run(self.store), 0)
            self.assertTrue(status(self.store)['login_verified'])
            app.choose_path.return_value = dict(path, ip='172.20.1.6')
            self.assertEqual(app.run(self.store), 0)
            self.assertFalse(status(self.store)['login_verified'])
            login.assert_called_once()

    def test_reload_never_transfers_login_proof(self):
        path = dict(kind='wireless', iface='wlan0', ip='10.1.2.3')
        for change in ('ssid', 'credentials', 'mode', 'wlan_iface', 'ip', 'expired', 'same'):
            with self.subTest(change=change):
                self.store.save_settings({})
                self.store.save_credentials('test', 'fake')
                app = m.AutoLogin()
                app.refresh(self.store)
                started = time.monotonic()
                if change == 'expired':
                    started -= m.VERIFY_DELAYS[-1] + m.CHECK_INTERVAL + 1
                app.pending[m.path_key(path)] = started
                settings = {'mode': 'wireless'}
                if change == 'credentials':
                    self.store.save_credentials('test', 'changed')
                elif change in ('ssid', 'wlan_iface', 'mode'):
                    settings[change] = 'wired' if change == 'mode' else 'different'
                self.store.save_settings(settings)
                app.refresh(self.store)
                app.check_access = Mock(return_value=(m.State.ONLINE, None))
                new_path = dict(path, ip='10.1.2.4') if change == 'ip' else path
                self.assertEqual(app.probe_and_auth(new_path), m.State.ONLINE)
                self.assertEqual(app.login_verified, change == 'same')

    def test_inflight_login_does_not_race_reloaded_interface(self):
        self.store.save_credentials('test','fake')
        app = m.AutoLogin()
        app.refresh(self.store)
        app.pending[('wireless', 'wlan0', '10.1.2.3')] = time.monotonic()
        self.store.save_settings({'wlan_iface':'wlan1'})
        app.refresh(self.store)
        app.check_access = Mock(return_value=(m.State.CAPTIVE, {}))
        with patch.object(m, 'login_wireless') as login:
            p = dict(kind='wireless',iface='wlan1',ip='10.1.2.3')
            self.assertEqual(app.probe_and_auth(p),m.State.COOLDOWN)
            app.check_access.assert_called_once_with(p)
            login.assert_not_called()

    def test_credentials(self):
        self.store.save_credentials('example-user', ' 复杂!pass ')
        self.assertEqual(self.store.load_credentials(), ('example-user',' 复杂!pass '))
        if os.name == 'nt':
            data = self.store.credentials.read_text()
            self.assertNotIn('example-user', data)
            self.assertNotIn('pass', data)
            atomic_json(self.store.credentials, {'dpapi':'YWFh'})
        else:
            self.assertEqual(self.store.credentials.stat().st_mode & 0o777, 0o600)
            self.store.credentials.chmod(0o644)
        with self.assertRaises(ValueError):
            self.store.load_credentials()

    def test_reload_and_auth_pause(self):
        app = m.AutoLogin()
        self.store.save_credentials('example', 'password')
        app.refresh(self.store)
        app.auth_pause = float('inf')
        self.store.save_settings(dict(mode='wired',probe_interval=75,force_wifi=True))
        app.refresh(self.store)
        self.assertEqual(app.mode,'wired')
        self.assertEqual(m.PROBE_INTERVAL,75)
        self.assertTrue(m.flag('force_wifi'))
        self.assertEqual(app.auth_pause,float('inf'))
        self.store.save_credentials('example','changed')
        app.refresh(self.store)
        self.assertEqual(app.auth_pause,0)
        self.assertEqual(m.USER_PASSWORD,'changed')

    def test_reload_clears_only_obsolete_state(self):
        self.store.save_credentials('test','fake')
        app = m.AutoLogin()
        app.refresh(self.store)
        app.auth_pause = float('inf')
        app.pending[('wireless', 'wlan0', '10.1.2.3')] = 10
        app.managed_wifi = 'wlan0'
        app.wifi_request = ('wlan0', 100)
        app.return_key = 'old'
        app.wired_retry['old'] = 1000
        self.store.save_settings(dict(probe_interval=30))
        app.refresh(self.store)
        self.assertTrue(app.pending)
        self.assertEqual(app.managed_wifi,'wlan0')
        self.store.save_settings(dict(wlan_iface='wlan1'))
        app.refresh(self.store)
        self.assertFalse(app.pending or app.wired_retry)
        self.assertIsNone(app.managed_wifi)
        self.assertIsNone(app.wifi_request)
        self.assertIsNone(app.return_key)
        self.assertEqual(app.auth_pause,float('inf'))
        app.pending[('wireless', 'wlan0', '10.1.2.3')] = 11
        self.store.save_credentials('test','updated')
        app.refresh(self.store)
        self.assertFalse(app.pending)
        self.assertEqual(app.auth_pause,0)

    def test_wired_prefixes_only_select_candidates(self):
        app = m.AutoLogin()
        self.store.save_credentials('test','fake')
        self.store.save_settings({'wired_prefixes':parse_option('wired_prefixes','172.,10.2.')})
        app.refresh(self.store)
        candidates = []
        for ip in ('10.20.1.1','10.2.1.1','192.168.1.1'):
            app.consider_wired(dict(kind='wired',iface='eth0',ip=ip),candidates,{})
        self.assertEqual([p['ip'] for p in candidates],['10.2.1.1'])
        for bad in ([],[''],['10'], ['999.'],['01.2.'],['10.0.0.1.']):
            with self.assertRaises(ValueError):
                self.store.save_settings({'wired_prefixes':bad})

    def test_snapshot_and_request(self):
        self.assertFalse(status(self.store)['running'])
        r = Reporter(self.store)
        r.publish('online', dict(kind='wired',iface='eth0',ip='172.20.1.5', password='ignored'), checked=True)
        data = status(self.store)
        self.assertTrue(data['running'])
        self.assertNotIn('ignored',str(data))
        self.assertEqual(data['interface'],'eth0')
        bjtu.request_check(self.store)
        self.assertTrue(r.requested())
        self.assertFalse(r.requested())
        atomic_json(self.store.status, dict(data, updated=time.time()-150))
        self.assertEqual(status(self.store)['state'],'stale')
        atomic_json(self.store.status, dict(data, started='reused'))
        self.assertFalse(status(self.store)['running'])

    def test_loop_never_probes_with_invalid_config(self):
        self.store.save_credentials('example', 'password')
        self.store.config.write_bytes(b'{')
        app = m.AutoLogin()
        with patch.object(app, 'choose_path') as choose, patch.object(m.sys, 'argv', ['client','--once']):
            self.assertEqual(app.run(self.store),2)
            choose.assert_not_called()
        self.assertEqual(status(self.store)['state'],'invalid_config')

    def test_probe_reports_online(self):
        self.store.save_credentials('example', 'password')
        app = m.AutoLogin()
        app.choose_path = Mock(return_value=dict(kind='wired',iface='eth0',ip='172.20.1.2'))
        app.check_access = Mock(return_value=(m.State.ONLINE,None))
        with patch.object(m.sys, 'argv', ['client','--once']):
            self.assertEqual(app.run(self.store),0)
        self.assertEqual(status(self.store)['state'],'online')
        self.assertFalse(status(self.store)['login_verified'])
        self.assertNotIn('example', self.store.status.read_text())

    def test_purge_checks_every_path_before_deleting(self):
        self.store.save_credentials('example','password')
        self.store.log.parent.mkdir(exist_ok=True)
        self.store.log.mkdir()
        with self.assertRaises(ValueError):
            bjtu.purge(self.store)
        self.assertTrue(self.store.credentials.exists())

    def test_purge_scoped(self):
        self.store.save_settings({})
        self.store.save_credentials('example','password')
        note = self.store.home / 'notes.txt'
        note.touch()
        bjtu.purge(self.store)
        self.assertEqual(list(self.store.home.iterdir()),[note])
