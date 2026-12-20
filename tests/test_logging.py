import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import autologin_v4 as m


class LogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'campus.log'
        self.journal = io.StringIO()
        for mock in (
            patch.multiple(m, IS_WINDOWS=False, LOG=self.path, USER_PASSWORD='secret-word',
                           USER_ACCOUNT='student-id'),
            patch.object(m.sys, 'stdout', self.journal),
            patch.dict(os.environ, JOURNAL_STREAM='1:2'),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def test_file_and_journal_redact_and_normalize(self):
        m.log('student-id\r\nsecret-word\nrejected')
        for line in (self.path.read_text(encoding='utf8'), self.journal.getvalue()):
            self.assertEqual(len(line.splitlines()), 1)
            self.assertNotIn('secret-word', line)
            self.assertNotIn('student-id', line)
            self.assertIn('rejected', line)

    def test_windows_remains_silent_and_rotates(self):
        self.path.write_bytes(b'x' * (1024 ** 2 + 1))
        with patch.object(m, 'IS_WINDOWS', True):
            m.log('next')
        self.assertTrue(self.path.with_suffix('.log.old').is_file())
        self.assertIn('next', self.path.read_text(encoding='utf8'))
        self.assertEqual(self.journal.getvalue(), '')

    def test_file_failure_still_reaches_journal(self):
        with patch.object(m, 'LOG', self.path.parent):
            m.log('fallback')
        self.assertIn('fallback', self.journal.getvalue())

    def test_rate_limit_is_per_event(self):
        with patch.object(m, 'IS_WINDOWS', True):
            app = m.AutoLogin()
        with patch.object(m.time, 'monotonic', return_value=100) as clock:
            app.notice('wifi', 'wifi')
            app.notice('loop', 'loop')
            clock.return_value += 299
            app.notice('wifi', 'wifi')
            clock.return_value += 1
            app.notice('wifi', 'wifi')
        self.assertEqual(self.journal.getvalue().splitlines(), ['wifi', 'loop', 'wifi'])

    def test_wireless_rejection_does_not_copy_server_text(self):
        with patch.object(m, 'IS_WINDOWS', True):
            a = m.AutoLogin()
        a.other_online = Mock(return_value=None)
        info = dict(ip='10.0.0.1', mac='112233445566', ac='10.0.0.2', query='')
        a.check_access = Mock(return_value=(m.State.CAPTIVE, info))
        p = dict(kind='wireless', iface='WLAN', ip=info['ip'])
        with patch.object(m, 'http_request', return_value=Mock(status_code=200)), patch.object(
                m, 'parse_result', return_value={'result': 0, 'msg': 'server-supplied-text'}):
            self.assertEqual(a.probe_and_auth(p), m.State.REJECTED)
        self.assertNotIn('server-supplied-text', self.journal.getvalue())
        self.assertNotIn('server-supplied-text', self.path.read_text(encoding='utf8'))
