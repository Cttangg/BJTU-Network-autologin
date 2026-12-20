"""Installer messages, explicit maintenance choices and an offline Windows scheduler fixture."""
import contextlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import bjtu


class Setup(unittest.TestCase):
    def describe(self, state, **extra):
        data = dict(version=bjtu.VERSION, ready=True, running=True, state=state)
        data.update(extra)
        output = io.StringIO()
        with patch.object(bjtu, 'status', return_value=data), contextlib.redirect_stdout(output):
            bjtu.describe_install(None, timeout=0)
        return output.getvalue()

    def test_network_is_not_proof_of_credentials(self):
        self.assertIn('未重新登录', self.describe('online'))
        self.assertIn('已认证', self.describe('online', login_verified=True))
        self.assertIn('等待校园网', self.describe('waiting'))
        self.assertIn('已暂停', self.describe('rejected', last_error='credentials'))
        self.assertIn('受限', self.describe('cooldown', last_error='account'))
        self.assertIn('暂未确认', self.describe('pending'))

    def test_missing_daemon_is_not_success(self):
        for overrides in (dict(ready=False), dict(version='old'), dict(running=False)):
            with self.assertRaises(ValueError):
                self.describe('starting', **overrides)
        with self.assertRaises(ValueError):
            self.describe('invalid_config')

    def test_menu_requires_explicit_choices(self):
        with patch.object(bjtu, 'service') as service, patch.object(bjtu, 'purge') as purge, \
                contextlib.redirect_stdout(io.StringIO()):
            for answers, rc in [(['1'], 10), (['0'], 0), (['4', ''], 0)]:
                with patch('builtins.input', side_effect=answers):
                    self.assertEqual(bjtu.maintenance(None), rc)
            service.assert_not_called()
            purge.assert_not_called()
            with patch('builtins.input', side_effect=['4', 'PURGE']):
                bjtu.maintenance(None)
            service.assert_called_once_with(None, 'uninstall')
            purge.assert_called_once_with(None)


# Substitute every scheduler command in the temporary copy. No scheduled task or WLAN changes.
FAKES = r"""
function Get-FixtureTask { return $script:fixture }
function New-FixtureTaskAction { return [pscustomobject]@{Execute='pythonw.exe'} }
function New-FixtureTaskTrigger {}
function New-FixtureTaskPrincipal {}
function New-FixtureTaskSettingsSet {}
function Register-FixtureTask {
    $script:fixture = [pscustomobject]@{State='Ready';Actions=@($job);Principal=@{RunLevel='Limited'}}
    $job | Add-Member NoteProperty Arguments $TaskArgs
    $job | Add-Member NoteProperty WorkingDirectory $AppDir
    Write-Host FIX_REGISTER
}
function Unregister-FixtureTask { Write-Host FIX_REMOVE }
function Stop-FixtureTask {
    $script:fixture.State='Ready'
    $script:exitPending=2
    Write-Host FIX_STOP
}
function Get-CimInstance {
    if ($script:exitPending -gt 0) {
        $script:exitPending--
        return [pscustomobject]@{CommandLine='pythonw.exe ' + $TaskArgs}
    }
    return [pscustomobject]@{CommandLine='pythonw.exe -I -B "D:\other\autologin_v4.py"'}
}
function Set-FixtureTask { Write-Host FIX_REPLACE }
function Start-FixtureTask {
    if ($script:exitPending -gt 0) { throw 'old process still holds the mutex' }
    Write-Host FIX_START
    $script:fixture.State='Running'
    if ($env:FIX_FAIL -eq 'yes' -and !$script:failed) {
        $script:failed=$true
        throw 'simulated startup failure'
    }
    & $Python -I -B (Join-Path $AppDir 'report.py') $PID
}
if ($env:FIX_EXIST) {
    $act = [pscustomobject]@{Execute='old.exe'; Arguments=$TaskArgs; WorkingDirectory=$AppDir}
    if ($env:FIX_EXIST -eq 'foreign') { $act.WorkingDirectory='other' }
    $fixture = [pscustomobject]@{State='Running';Actions=@($act);Principal=@{RunLevel='Limited'}}
}
"""


@unittest.skipUnless(os.name == 'nt', 'PowerShell and DPAPI')
class WindowsSetup(unittest.TestCase):
    def test_offline_install_repair_and_uninstall(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="交大 test's [43] ") as tmp:
            home = Path(tmp)
            for name in ('bjtu.py', 'autologin_v4.py', 'bjtu_config.py', 'bjtu_runtime.py',
                         'bjtu_windows.py', 'bjtu_tui.py', 'bjtu_terminal.py', 'bjtu-intermediate.pem'):
                shutil.copyfile(root / name, home / name)
            ps = home / 'windows' / 'install.ps1'
            ps.parent.mkdir()
            script = (root / 'windows' / ps.name).read_text(encoding='utf-8-sig')
            (ps.parent / 'bin').mkdir()
            shutil.copyfile(root / 'windows/bin/bjtu.cmd', ps.parent / 'bin/bjtu.cmd')
            for name in ('bjtu.bat', 'install.bat'):
                shutil.copyfile(root / name, home / name)
            registry = home / 'mock-path.txt'
            original = r'%USERPROFILE%\tools;D:\other;'
            registry.write_text(original, encoding='utf8')
            # No writes to the desktop user's registry or shell during installation.
            script = script[:script.index('function Read-UserPath')] + """
function Read-UserPath { return [IO.File]::ReadAllText($env:FIX_PATH) }
function Write-UserPath([string]$Value) {
    if ($env:FIX_FAIL -eq 'path') { throw 'simulated PATH failure' }
    [IO.File]::WriteAllText($env:FIX_PATH, $Value)
}
""" + script[script.index('function Register-BjtuCommand'):]
            script = re.sub(r'(?i)-ScheduledTask', '-FixtureTask', script)
            script = script.replace('netsh', 'DisabledWlanCommand')
            ps.write_bytes(script.replace('function Get-BjtuTask', FAKES + '\nfunction Get-BjtuTask')
                           .encode('utf-8-sig'))
            (home / 'report.py').write_text("""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from bjtu_runtime import Reporter, process_stamp
from bjtu_config import Store
r = Reporter(Store())
pid = int(sys.argv[1])
r.data.update(pid=pid, started=process_stamp(pid), ready=True)
r.publish('waiting')
""", encoding='utf8')

            def run(existing='', fail='', action='install'):
                env = dict(os.environ, BJTU_PYTHONW=str(Path(sys.executable).with_name('pythonw.exe')),
                           BJTU_USER_ACCOUNT='demo', BJTU_USER_PASSWORD='demo-private',
                           BJTU_KEEP_NETWORK='1', FIX_EXIST=existing, FIX_FAIL=fail, FIX_PATH=str(registry))
                env['PATH'] = os.pathsep.join(p for p in env['PATH'].split(os.pathsep)
                                              if not (Path(p) / 'bjtu.cmd').is_file())
                cmd = (['cmd.exe', '/d', '/c', 'install.bat', '--repair'] if action == 'install' else
                       ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                        '-File', str(ps), '-Action', action])
                p = subprocess.run(cmd, cwd=home, env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, timeout=30)
                self.assertEqual(p.returncode != 0, bool(fail or existing == 'foreign'), p.stdout)
                return re.findall(rb'(?m)^FIX_\w+', p.stdout)

            receipt = ps.parent / '.bjtu-path'
            self.assertEqual(run('', 'path'), [b'FIX_REGISTER', b'FIX_START', b'FIX_STOP', b'FIX_REMOVE'])
            self.assertFalse(receipt.exists())
            self.assertEqual(registry.read_text(encoding='utf8'), original)
            self.assertEqual(run(), [b'FIX_REGISTER', b'FIX_START'])
            registered = original + ';' + str(ps.parent / 'bin')
            self.assertEqual(registry.read_text(encoding='utf8'), registered)
            self.assertEqual(run('owned'), [b'FIX_STOP', b'FIX_REPLACE', b'FIX_START'])
            self.assertEqual(registry.read_text(encoding='utf8'), registered)
            workdir = home / 'other directory'
            workdir.mkdir()
            env = dict(os.environ, PATH=registered + ';' + os.environ['PATH'])
            for shell in (['cmd.exe', '/d', '/c'], ['powershell.exe', '-NoProfile', '-Command']):
                result = subprocess.run(shell + ['bjtu --version'], env=env, cwd=workdir,
                                        capture_output=True, timeout=15, check=True)
                self.assertEqual(result.stdout.strip().decode(), bjtu.VERSION)
                result = subprocess.run(shell + ['bjtu status'], env=env, cwd=workdir,
                                        capture_output=True, timeout=15, check=True)
                self.assertIn(b'"running": false', result.stdout)
            subprocess.run(['cmd.exe', '/d', '/c', 'bjtu config mode wired'],
                           cwd=workdir, env=env, capture_output=True, timeout=10, check=True)
            self.assertEqual(bjtu.Store(home).settings()['mode'], 'wired')
            credentials = (home / 'credentials.json').read_bytes()
            self.assertNotIn(b'demo-private', credentials)
            self.assertEqual(run('foreign'), [])
            self.assertEqual(run('', 'yes'), [b'FIX_REGISTER', b'FIX_START', b'FIX_STOP', b'FIX_REMOVE'])
            self.assertEqual(run('owned', 'yes'), [b'FIX_STOP', b'FIX_REPLACE', b'FIX_START',
                                                   b'FIX_STOP', b'FIX_REPLACE', b'FIX_START'])
            self.assertEqual(run('owned', action='uninstall'), [b'FIX_STOP', b'FIX_REMOVE'])
            self.assertEqual((home / 'credentials.json').read_bytes(), credentials)

            self.assertFalse(receipt.exists())
            self.assertEqual(registry.read_text(encoding='utf8'), original)
            registry.write_text(registered, encoding='utf8')
            run('owned')
            run('owned', action='uninstall')
            self.assertEqual(registry.read_text(encoding='utf8'), registered)
