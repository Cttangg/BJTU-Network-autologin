import re
import tempfile
import unittest
from unittest.mock import patch

from bjtu_config import Store
from bjtu_runtime import Reporter
from bjtu_terminal import fit, safe, width, wrap
from bjtu_tui import Manager, TABS

ANSI = re.compile(r'\x1b\[[0-9;]*m')


class TuiTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(folder.name)
        self.ui = Manager(self.store, demo=True)

    def keys(self, *keys):
        for key in keys:
            self.ui.key(key)

    def screen(self, w=80, h=24):
        return ANSI.sub('', '\n'.join(self.ui.render(w,h)))

    def test_demo_does_not_access_real_backend(self):
        with patch('bjtu.service') as service, patch('bjtu.request_check') as check:
            self.ui = Manager(None, demo=True)
            self.keys('r','p','y','p','y','3','enter','5','end','enter','y')
            self.assertFalse(self.ui.edit)
            self.assertFalse(self.ui.data['running'])
            service.assert_not_called()
            check.assert_not_called()
        self.assertEqual(list(self.store.home.iterdir()), [])

    def test_dialog_navigation_and_safe_cancel(self):
        self.keys('enter','enter')
        self.assertIn('选择连接模式', self.screen())
        self.keys('down','tab','enter')
        self.assertEqual(self.ui.values['mode'],'auto')
        self.keys('enter','down','enter','tab','enter')
        self.assertEqual(self.ui.base['mode'],'wired')
        self.keys('esc','p','enter')
        self.assertTrue(self.ui.data['running'])
        self.keys('p','left','enter')
        self.assertFalse(self.ui.data['running'])

    def test_checkbox_markers(self):
        self.ui = Manager(self.store)
        self.keys('2', 'down')
        for w, h in [(80, 24), (48, 16)]:
            self.assertIn('[*] 自动连接校园 WiFi', self.screen(w, h))
            self.assertNotIn('[x]', self.screen(w, h))
        self.keys('enter')
        self.assertIn('[ ] 自动连接校园 WiFi', self.screen())
        self.keys('enter')
        self.assertIn('[*] 自动连接校园 WiFi', self.screen())

    def test_prefix_editor(self):
        self.keys('2','end','up','up','enter','clear',*'172.,10.20.','enter','s')
        self.assertEqual(self.ui.base['wired_prefixes'],['172.','10.20.'])

    def test_layout(self):
        for w,h in [(45,15), (50,17), (80,24), (140,49)]:
            for i in range(len(TABS)):
                self.keys(str(i+1))
                rows = self.screen(w,h).splitlines()
                self.assertLess(len(rows),h)
                for row in rows:
                    self.assertLess(sum(map(width,row)),w)
        self.assertIn('放大',self.screen(30,10))
        self.assertEqual(fit('网卡',3),'网 ')
        self.assertEqual(''.join(wrap('有线1中文2',5)), '有线1中文2')
        self.assertNotIn('\x1b',safe('line\x1b[2J'))

    def test_change_mode_and_interval(self):
        self.keys('enter','enter','up','enter','down','down','down','enter','clear','3','0','enter','s','1')
        self.assertEqual(self.ui.base['probe_interval'],30)
        self.assertIn('无线校园网',self.screen())
        self.keys('l','esc','3')
        self.assertEqual(self.ui.page,2)

    def test_unsaved_and_risky_settings(self):
        self.keys('2','end','enter','n')
        self.assertFalse(self.ui.values['allow_logout'])
        self.keys('enter','y','right')
        self.assertEqual(self.ui.page,1)
        self.assertTrue(self.ui.dirty)
        self.keys('esc')
        self.assertFalse(self.ui.values['allow_logout'])
        self.keys('up','enter','y','q','n')
        self.assertFalse(self.ui.done)

    def test_status_and_recheck(self):
        reporter = Reporter(self.store)
        reporter.publish('online',dict(kind='wired',iface='eth0',ip='172.20.0.2'),checked=True)
        self.ui = Manager(self.store)
        self.assertIn('eth0',self.screen())
        self.keys('r')
        self.assertTrue(reporter.requested())
        reporter.publish('waiting')
        self.ui.refresh()
        self.assertNotIn('eth0',self.screen())

    def test_credentials_hidden_and_cancelled(self):
        self.ui = Manager(self.store)
        self.keys('3','enter',*'student43','enter',*'private-pass')
        view = self.screen()
        self.assertNotIn('private-pass',view)
        self.assertNotIn('student43',view)
        self.keys('esc')
        self.assertFalse(self.store.credentials.exists())
        self.keys('enter',*'student43','enter',*'private-pass','enter')
        self.assertEqual(self.store.load_credentials(),('student43','private-pass'))
        self.assertEqual((self.ui.account, self.ui.buffer), ('',''))

    def test_real_settings_reject_conflicting_edits(self):
        self.ui = Manager(self.store)
        self.keys('2','enter','down','enter')
        self.store.save_settings({'probe_interval': 120})
        with self.assertRaises(ValueError):
            self.keys('s')
        self.assertEqual(self.store.settings()['probe_interval'],120)

    def test_log_wrap_scroll_and_terminal_escape(self):
        self.ui = Manager(self.store)
        self.store.log.parent.mkdir()
        self.store.log.write_text('\n'.join(str(i)+' 日志测试'*8 for i in range(20)) +
                                  '\n\x1b[2J LAST', encoding='utf8')
        self.ui.refresh()
        self.keys('l')
        self.assertIn('LAST',self.screen(48,16))
        self.assertNotIn('\x1b',self.screen())
        self.keys('home')
        self.assertNotIn('LAST',self.screen())
        self.keys('end')
        self.assertIn('LAST',self.screen())

    def test_cancel_uninstall(self):
        self.ui = Manager(self.store)
        with patch('bjtu.service') as service, patch('bjtu.purge') as purge:
            self.keys('5','end','enter','esc')
            service.assert_not_called()
            purge.assert_not_called()
