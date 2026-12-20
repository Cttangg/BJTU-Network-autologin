"""Run only the Linux dependency preflight with a temporary PATH and fake apt."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux installer')
class Dependencies(unittest.TestCase):
    def preflight(self, commands=(), wifi=False, manager=False, keep=False, apt='ok'):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / 'ca.crt').write_text('placeholder')
            if wifi:
                (folder / 'wireless').mkdir()
            if manager:
                (folder / 'nmcli').symlink_to('/bin/true')
            for cmd in commands:
                (folder / cmd).symlink_to(sys.executable if cmd == 'python3' else '/bin/true')

            def mock(cmd, body):
                f = folder / cmd
                f.write_text('#!/bin/bash\n' + body, encoding='utf8')
                f.chmod(0o700)

            mock('systemctl', 'exit ' + ('0' if manager else '1'))
            if apt != 'missing':
                mock('apt-get', """
echo "apt $*"
if [[ $1 == update ]]; then [[ $APT != stale ]]; exit; fi
if [[ $APT == fail ]]; then exit 1; fi
for pkg in "$@"; do
    case "$pkg" in
        python3) /bin/ln -s "$PYTHON" python3 ;;
        iproute2) /bin/ln -s /bin/true ip ;;
        wpasupplicant) /bin/ln -s /bin/true wpa_cli ;;
    esac
done
""")
            script = (ROOT / 'install.sh').read_text(encoding='utf8')
            part = script[script.index('has_cmd()'):script.index('# Never run')]
            part = part.replace('/run/systemd/system', tmp).replace('/sys/class/net/*/', tmp + '/')
            part = part.replace('/etc/ssl/certs/ca-certificates.crt', tmp + '/ca.crt')
            env = dict(PATH=tmp, SOURCE_DIR=str(ROOT), PYTHON=sys.executable,
                       BJTU_KEEP_NETWORK=str(int(keep)), APT=apt)
            return subprocess.run(['/bin/bash', '-euc', part + 'echo "wpa=$configure_wpa nm=$configure_nm"'],
                                  cwd=tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  encoding='utf8')

    def test_bare_wired_machine(self):
        p = self.preflight()
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn('python3 iproute2', p.stdout)
        self.assertNotIn('wpasupplicant', p.stdout)

    def test_wireless_cache_and_fallback(self):
        p = self.preflight(wifi=True, apt='stale')
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual(p.stdout.count('apt update'), 1)
        self.assertIn('wpasupplicant', p.stdout)
        self.assertIn('wpa=1', p.stdout)
        self.assertIn('DHCP', p.stdout)

    def test_keep_network_and_networkmanager(self):
        for keep, manager in ((False, True), (True, True), (True, False)):
            p = self.preflight(('python3', 'ip'), wifi=True, keep=keep, manager=manager)
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertNotIn('apt update', p.stdout)
            self.assertIn('wpa=0 nm=' + str(int(manager and not keep)), p.stdout)

    def test_nm_profile_is_manual_and_existing_ssid_is_preserved(self):
        script = (ROOT / 'install.sh').read_text(encoding='utf8')
        part = script[script.index('configure_nm_wifi()'):script.index('if (( configure_nm ));')]
        mock = """
SSID=web.wlan.bjtu
nmcli() {
    case "$1" in
        -t) echo id:802-11-wireless ;;
        -g) echo "$EXISTING" ;;
        connection) echo "$*" ;;
    esac
}
"""
        for existing in ('home', 'web.wlan.bjtu'):
            result = subprocess.check_output(['/bin/bash', '-euc', mock + part + 'configure_nm_wifi'],
                                             env={'EXISTING': existing}, encoding='utf8')
            if existing == 'home':
                self.assertIn('ssid web.wlan.bjtu connection.autoconnect no', result)
            else:
                self.assertNotIn('connection add', result)

    def test_no_required_tools_stops_install(self):
        for apt in ('missing', 'fail'):
            p = self.preflight(apt=apt)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn('wpa=', p.stdout)

    def test_optional_wifi_missing_does_not_break_wired(self):
        p = self.preflight(('python3', 'ip'), wifi=True, apt='fail')
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn('wpa=0', p.stdout)
