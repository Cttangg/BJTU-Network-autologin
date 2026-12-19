"""Management entry point shared by Windows scripts and /usr/local/bin/bjtu."""
import argparse
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import time

if __name__ == '__main__' and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from bjtu_config import Store, VERSION, parse_option
from bjtu_runtime import status


def change_credentials(store, unattended=False):
    if unattended and ('BJTU_USER_ACCOUNT' in os.environ or 'BJTU_USER_PASSWORD' in os.environ):
        store.save_credentials(os.getenv('BJTU_USER_ACCOUNT'), os.getenv('BJTU_USER_PASSWORD'))
        return
    if not sys.stdin.isatty():
        raise ValueError('请使用交互终端输入凭据')
    account = input('学号 / 工号 > ')
    password = getpass.getpass('密码（输入不回显）> ')
    store.save_credentials(account, password)


def initialize(store):
    if store.credentials.exists():
        store.load_credentials()
    else:
        change_credentials(store, unattended=True)
    values = store.settings()
    if not store.config.exists():
        if 'BJTU_SSID' in os.environ:
            values['ssid'] = os.environ['BJTU_SSID']
        store.save_settings(values)
    store.log.parent.mkdir(mode=0o700, exist_ok=True)
    print('配置和凭据已就绪')


def service(store, action):
    if os.name == 'nt':
        script = store.home / 'windows' / 'install.ps1'
        cmd = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
               str(script), '-Action', action]
    else:
        if os.geteuid() != 0 or store.home != Path('/opt/bjtu-autologin'):
            raise ValueError('请使用 sudo bjtu 管理已安装的服务')
        if action == 'uninstall':
            cmd = ['/bin/bash', str(store.home / 'uninstall.sh')]
        else:
            cmd = ['systemctl', action, 'bjtu-autologin.service']
    subprocess.run(cmd, check=True, timeout=90)
    if action in ('start', 'restart'):
        for _ in range(30):
            if status(store)['running']:
                return
            time.sleep(.3)
        raise ValueError('未检测到本目录的后台进程，请查看日志或检查其他安装')


def purge(store):
    if status(store)['running']:
        raise ValueError('请先停止后台')
    for file in (store.credentials, store.config, store.status, store.request, store.log,
                 store.log.with_name(store.log.name + '.old')):
        if file.parent.resolve() not in (store.home.resolve(), store.home.resolve() / 'logs'):
            raise ValueError('拒绝清理安装目录之外的文件')
        try:
            file.unlink()
        except FileNotFoundError:
            pass


def recent(store, count=20):
    try:
        with store.log.open(encoding='utf-8', errors='replace') as f:
            from collections import deque
            return [x.rstrip() for x in deque(f, maxlen=count)]
    except FileNotFoundError:
        return []


def request_check(store):
    if not status(store)['running']:
        raise ValueError('后台未运行')
    store.request.touch(mode=0o600, exist_ok=True)


def execute(store, args):
    cmd = args.command
    if cmd == 'init':
        initialize(store)
    elif cmd == 'status':
        print(json.dumps(status(store), ensure_ascii=False, indent=2))
    elif cmd == 'config':
        if args.option is None:
            print(json.dumps(store.settings(effective=True), ensure_ascii=False, indent=2))
        else:
            if args.value is None:
                raise ValueError('需要指定配置值')
            values = store.settings()
            values[args.option] = parse_option(args.option, args.value)
            store.save_settings(values)
            print('已保存。环境变量优先于文件配置。')
    elif cmd == 'passwd':
        change_credentials(store)
        print('凭据已更新')
    elif cmd == 'check':
        request_check(store)
        print('已请求后台重新检测')
    elif cmd == 'logs':
        for line in recent(store, args.lines):
            print(line)
    elif cmd in ('start', 'stop', 'restart', 'enable', 'disable', 'uninstall'):
        service(store, cmd)
        if cmd == 'uninstall' and args.purge:
            purge(store)
            print('已清除本目录中的配置、凭据、状态和日志')
    else:
        from bjtu_tui import menu
        menu(store, demo=args.demo)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='bjtu', description='BJTU 校园网自动登录')
    parser.add_argument('--version', action='version', version=VERSION)
    parser.add_argument('--demo', action='store_true', help='打开不访问本机服务和数据的模拟界面')
    commands = parser.add_subparsers(dest='command')
    for command in ('init', 'status', 'start', 'stop', 'restart', 'enable', 'disable',
                    'passwd', 'check', 'menu'):
        commands.add_parser(command)
    commands.add_parser('logs').add_argument('-n', '--lines', type=int, default=20)
    commands.add_parser('uninstall').add_argument('--purge', action='store_true')
    config = commands.add_parser('config')
    config.add_argument('option', nargs='?')
    config.add_argument('value', nargs='?')
    args = parser.parse_args(argv)
    if args.demo and args.command not in (None, 'menu'):
        parser.error('--demo 仅适用于交互界面')
    try:
        execute(Store(), args)
        return 0
    except (KeyboardInterrupt, EOFError):
        return 130
    except subprocess.SubprocessError:
        print('服务操作失败', file=sys.stderr)
    except (OSError, ValueError) as exc:
        print('操作失败：' + str(exc), file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
