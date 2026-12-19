"""Interactive full-screen manager. No daemon or network activity on import."""
import os
import shutil
import subprocess
import sys
import time

from bjtu_config import VERSION, DEFAULTS, validate, parse_option
from bjtu_runtime import status
from bjtu_terminal import ESC, RESET, fit, safe, terminal, wrap

TABS = ['运行概览', '连接设置', '账号管理', '运行日志', '系统管理']
STATES = dict(stopped='后台已停止', starting='正在启动', stale='状态超时', waiting='等待网络',
              online='外网可用', pending='等待放行', rejected='认证未通过', cooldown='等待重试',
              network_error='探测失败', unknown='联网状态未确认', invalid_config='配置或凭据不可用')
ERRORS = dict(credentials='账号或密码错误，请在账号管理中修改', account='账号状态受限，稍后重试',
              tls='证书验证失败', temporary='门户暂未接受登录', probe_failed='网络检查异常')
OPTIONS = [('mode', '连接模式'), ('auto_connect_wifi', '自动连接校园 WiFi'),
           ('prefer_wired', '有线恢复后释放自动连接的 WiFi'), ('probe_interval', '检测间隔（秒）'),
           ('wired_iface', '有线网卡'), ('wlan_iface', '无线网卡'), ('ssid', '校园 WiFi 名称'),
           ('force_wifi', '允许切换其他 WiFi'), ('allow_logout', '冲突时尝试注销本机无线会话')]
MODES = dict(auto='自动', wired='仅有线', wireless='仅无线')
ACTIONS = [('toggle','启动 / 停止后台'), ('restart','重启后台'), ('enable','开启登录或开机自启'),
           ('disable','关闭自启'), ('uninstall','卸载，保留配置和凭据'), ('purge','卸载并清除配置、凭据和日志')]
BODY, DIM, TITLE, GOOD, WARN = 253, 110, 81, 79, 215
BG, PANEL, SELECT = 234, 236, 24


def paint(value, size, fg=BODY, bg=BG, bold=False):
    return ESC + ('1;' if bold else '') + '38;5;%d;48;5;%dm' % (fg, bg) + fit(value, size) + RESET


def clock(stamp):
    try:
        return time.strftime('%H:%M:%S', time.localtime(stamp)) if stamp else '--:--:--'
    except (ValueError, OSError, OverflowError, TypeError):
        return '--:--:--'


def display(key, value):
    if isinstance(value, bool):
        return '开启' if value else '关闭'
    if key == 'mode':
        return MODES[value]
    return str(value) or '自动选择'


class Manager:
    def __init__(self, store, demo=False):
        self.store, self.demo = store, demo
        self.page = self.cursor = self.scroll = 0
        self.buffer, self.edit, self.pending = '', None, None
        self.account = ''
        self.notice, self.until = '', 0
        self.done = self.dirty = False
        self.logs, self.log_id = [], None
        self.wrapped, self.wrap_id = [], None
        self.values = DEFAULTS.copy()
        self.base = self.values.copy()
        self.config_error = False
        self.data = {}
        if demo:
            self.data = dict(state='online', running=True, pid=4268, last_check=time.time())
            for line in ['自动登录服务已启动', '已选择有线校园网', '外网连接验证通过']:
                self.event(line)
        self.refresh()

    def event(self, line):
        self.wrap_id = None
        self.logs.append(clock(time.time()) + '   ' + line)
        self.logs = self.logs[-300:]

    def tell(self, line):
        self.notice, self.until = line, time.monotonic()+5

    def refresh(self):
        if self.demo:
            wireless = self.base['mode'] == 'wireless'
            if self.data['running']:
                self.data.update(network='wireless' if wireless else 'wired',
                                 interface=(self.base['wlan_iface'] or 'WLAN') if wireless else
                                 (self.base['wired_iface'] or 'Ethernet'),
                                 ip='10.60.12.36' if wireless else '172.29.84.26')
                if time.time() - self.data['last_check'] >= self.base['probe_interval']:
                    self.data['last_check'] = time.time()
                    self.event('模拟外网检测通过')
            return
        self.data = status(self.store)
        if not self.dirty and not self.edit and not self.pending:
            try:
                self.values = self.store.settings()
                self.base = self.values.copy()
                self.config_error = False
            except (OSError, ValueError):
                self.config_error = True
        try:
            info = self.store.log.stat()
            signature = (info.st_mtime_ns, info.st_size)
            if signature != self.log_id:
                from bjtu import recent
                lines = recent(self.store, 300)
                self.logs, self.log_id = lines, signature
        except OSError:
            self.logs, self.log_id = [], None

    def perform(self, action):
        if action.startswith('allow:'):
            self.values[action[6:]] = True
            self.dirty = self.values != self.base
            return
        if action == 'discard':
            self.values = self.base.copy()
            self.dirty = False
            self.tell('已撤销更改')
            return
        if action == 'quit':
            self.done = True
            return
        if self.demo:
            if action in ('stop', 'uninstall', 'purge'):
                self.data = dict(state='stopped', running=False)
            elif action in ('start','restart'):
                self.data = dict(state='online', running=True, pid=4268, last_check=time.time())
            elif action == 'check' and self.data['running']:
                self.data['last_check'] = time.time()
            labels = dict(ACTIONS, start='已启动后台', stop='已停止后台', check='模拟外网检测通过')
            self.event('模拟操作  /  '+labels[action])
        else:
            from bjtu import service, purge, request_check
            if action == 'check':
                request_check(self.store)
            else:
                service(self.store, 'uninstall' if action == 'purge' else action)
                if action == 'purge':
                    purge(self.store)
                if action in ('purge','uninstall'):
                    self.done = True
        self.refresh()
        self.tell('已请求重新检测' if action == 'check' else '操作完成')

    def confirm(self, action, label):
        self.pending = (action, label)

    def edit_option(self):
        key, name = OPTIONS[self.cursor]
        current = self.values[key]
        if isinstance(current, bool):
            if key in ('force_wifi','allow_logout') and not current:
                self.confirm('allow:'+key, name + '可能中断连接，继续？')
                return
            self.values[key] = not current
        elif key == 'mode':
            order = list(MODES)
            self.values[key] = order[(order.index(current)+1) % len(order)]
        else:
            self.edit, self.buffer = key, str(current)
            self.tell('输入 5 至 3600 之间的整数' if key == 'probe_interval' else '输入新值，按回车完成')
        self.dirty = self.values != self.base

    def input_key(self, key):
        if key == 'esc':
            self.edit, self.buffer, self.account = None, '', ''
        elif key == 'back':
            self.buffer = self.buffer[:-1]
        elif key == 'clear':
            self.buffer = ''
        elif key == 'enter':
            if self.edit == 'account':
                if not self.buffer.strip():
                    raise ValueError('账号不能为空')
                self.account, self.buffer, self.edit = self.buffer.strip(), '', 'password'
                return
            if self.edit == 'password':
                if not self.buffer:
                    raise ValueError('密码不能为空')
                try:
                    self.store.save_credentials(self.account, self.buffer)
                finally:
                    self.buffer, self.account, self.edit = '', '', None
                self.tell('凭据已保存，后台将在下一轮检查时加载')
            else:
                new = parse_option(self.edit, self.buffer)
                self.values = validate(dict(self.values, **{self.edit:new}))
                self.dirty = self.values != self.base
            self.edit, self.buffer = None, ''
        elif len(key) == 1 and key.isprintable() and len(self.buffer) < 512:
            self.buffer += key

    def key(self, key):
        if key == 'interrupt':
            self.done = True
            return
        if self.edit:
            self.input_key(key)
            return
        key = key.lower()
        if self.pending:
            action, _ = self.pending
            self.pending = None
            if key == 'y':
                self.perform(action)
            return
        if key in ('q','0'):
            if self.dirty:
                self.confirm('quit', '放弃未保存的设置并退出？')
            else:
                self.done = True
        elif key == 'esc' and self.dirty:
            self.perform('discard')
        elif key in ('left','right','tab','backtab','esc','l','1','2','3','4','5'):
            dest = (self.page + (-1 if key in ('left','backtab') else 1)) % len(TABS)
            if key.isdigit():
                dest = int(key)-1
            elif key in ('esc','l'):
                dest = 0 if key == 'esc' else 3
            if self.dirty and dest != self.page:
                self.tell('先按 S 保存或 Esc 撤销更改')
            else:
                self.page, self.cursor, self.scroll = dest, 0, 0
        elif key in ('up','down','pgup','pgdn','home','end'):
            step = -1 if key in ('up','pgup') else 1
            if self.page == 3:
                self.scroll = max(0, self.scroll-step*(8 if key.startswith('pg') else 1))
                if key in ('home','end'):
                    self.scroll = len(self.wrapped) if key == 'home' else 0
            elif self.page in (1,4):
                count = len(OPTIONS if self.page == 1 else ACTIONS)
                self.cursor = (self.cursor+step) % count
                if key in ('home','end'):
                    self.cursor = 0 if key == 'home' else count-1
        elif self.page == 1 and key == 's' and self.dirty:
            if not self.demo:
                if self.store.settings() != self.base:
                    raise ValueError('配置已在其他终端变更，请按 Esc 撤销并刷新')
                self.store.save_settings(self.values)
            self.base, self.dirty = self.values.copy(), False
            self.refresh()
            self.tell('连接设置已保存')
        elif key in ('enter',' '):
            if self.page == 1:
                if self.config_error:
                    raise ValueError('请先修正 config.json 格式')
                self.edit_option()
            elif self.page == 2:
                if self.demo:
                    self.tell('预览不接受真实凭据')
                else:
                    self.edit, self.buffer = 'account', ''
            elif self.page == 4:
                action, name = ACTIONS[self.cursor]
                if action == 'toggle':
                    action = 'stop' if self.data['running'] else 'start'
                    name = '停止后台' if self.data['running'] else '启动后台'
                self.confirm(action, name + '？')
        elif self.page == 0 and key == 'r':
            if self.data['running']:
                self.perform('check')
            else:
                self.tell('请先启动当前目录的后台')
        elif self.page == 0 and key == 'p':
            running = self.data['running']
            self.confirm('stop' if running else 'start', '停止自动登录？' if running else '启动自动登录？')

    def render(self, width, height):
        w = min(114, width-1)
        if w < 44 or height < 15:
            return [paint('请放大窗口至 45 × 15 以上，Q 退出', max(1,w), WARN)]
        data = self.data
        live = data['running']
        title = ' BJTU   校园网自动登录   v' + VERSION
        tag = '模拟预览' if self.demo else '后台运行中' if live else '后台已停'
        rows = [paint(title, w-12, TITLE, BG, True) + paint(' '+tag, 12, BG, WARN if self.demo else GOOD if live else DIM)]
        tabs = []
        for i, name in enumerate(TABS):
            selected = i == self.page
            size = w//5 + int(i < w%5)
            label = (' %d ' % (i+1) if size >= 12 else '') + name
            tabs.append(paint(label, size, BG if selected else DIM, TITLE if selected else PANEL, selected))
        rows += [''.join(tabs), paint('',w)]
        limit = min(height, 42)-4

        def line(text='', color=BODY, bg=BG):
            rows.append(paint('  '+text, w, color, bg))

        def loglines(offset):
            n = max(0, limit-len(rows))
            if not self.logs:
                line('暂无日志', DIM)
            else:
                signature = (self.log_id, w)
                if self.wrap_id != signature:
                    lines = [part for entry in self.logs for part in wrap(entry, w-2)]
                    if self.scroll and self.wrapped and self.wrap_id and self.wrap_id[1] == w:
                        self.scroll += max(0, len(lines)-len(self.wrapped))
                    self.wrapped, self.wrap_id = lines, signature
                skip = min(max(0,len(self.wrapped)-n), self.scroll if offset else 0)
                if self.page == 3:
                    self.scroll = skip
                end = len(self.wrapped)-skip
                for entry in self.wrapped[max(0,end-n):end]:
                    line(entry, WARN if any(s in entry for s in ('错误','异常','失败')) else BODY)

        tip = ''
        hints = 'Tab 切页   Q 退出'
        if self.page == 0:
            network = {'wired':'有线校园网','wireless':'无线校园网'}.get(data.get('network'), '')
            state = STATES.get(data['state'], '未知')
            stamp = data.get('last_check')
            interval = self.base['probe_interval']
            next_check = '--'
            due = data.get('next_check')
            if self.demo and stamp:
                due = stamp + interval
            if isinstance(due, (float, int)) and 0 < due < 10**11:
                next_check = '约 %d 秒' % max(0, int(due-time.time()))
            line('●  ' + state + ('    /    ' + network if network else ''), GOOD if data['state']=='online' else WARN, PANEL)
            left = ['网卡    '+(data.get('interface') or '--'), 'IPv4    '+(data.get('ip') or '--'),
                    '模式    '+MODES.get(data.get('mode'), MODES[self.base['mode']])]
            right = ['进程      '+str(data.get('pid','--')), '上次检查  '+clock(stamp), '下次检查  '+next_check]
            for lval, rval in zip(left, right):
                rows.append(paint('  '+lval,w//2,BODY,PANEL) + paint(' '+rval,w-w//2,DIM,PANEL))
            tip = ERRORS.get(data.get('last_error'), '')
            if self.config_error:
                tip = '请检查 config.json，当前设置无法读取'
            elif not live and not self.demo:
                tip = '本目录后台未运行。首次使用请先运行安装脚本。'
            line()
            line('最近活动    /    '+clock(time.time()), TITLE)
            loglines(0)
            hints = 'R 检测   P 启停   L 日志   Tab 切页   Q 退出'
        elif self.page in (1,4):
            config = self.page == 1
            choices = OPTIONS if config else ACTIONS
            line(('连接策略   '+('有未保存的更改' if self.dirty else '')) if config else '后台服务与安装', TITLE)
            space = max(1,limit-len(rows))
            start = max(0, self.cursor-space+1)
            for i in range(start, min(len(choices),start+space)):
                key, label = choices[i]
                active = self.cursor == i
                if key == 'toggle':
                    label = '停止后台' if live else '启动后台'
                color = WARN if key in ('uninstall','purge') else BODY
                bg = SELECT if active else BG
                name = ('  > ' if active else '    ')+label
                if config:
                    split = min(43,w-15)
                    value = self.values[key]
                    mark = '*' if not self.demo and 'BJTU_'+key.upper() in os.environ else ''
                    rows.append(paint(name,split,BODY,bg)+paint(' '+display(key,value)+mark,w-split,
                                                               GOOD if value is True else TITLE,bg))
                else:
                    rows.append(paint(name,w,color,bg))
            if config:
                tip = '上下选择，回车修改。* 表示本终端有环境变量覆盖。'
                if self.config_error:
                    tip = '配置读取失败，请检查 config.json'
                hints = '↑↓ 选择   Enter 修改   S 保存   Esc 撤销   Q 退出'
            else:
                tip = '仅管理当前安装。操作前需确认。'
                hints = '↑↓ 选择   Enter 执行   Tab 切页   Q 退出'
        elif self.page == 2:
            line('校园网凭据', TITLE)
            line()
            if self.demo:
                line('示例账号    23****18')
                line('预览模式不读取或写入凭据。', WARN)
            else:
                line('凭据文件    '+('已设置' if self.store.credentials.is_file() else '尚未设置'))
                line('保护方式    '+('当前 Windows 用户 DPAPI' if os.name=='nt' else 'Linux 文件权限 600'))
                line()
                line('按 Enter 输入新账号和密码。', TITLE)
                line('保存后后台会重新加载，不会主动注销。', DIM)
            hints = 'Enter 修改凭据   Tab 切页   Q 退出' if not self.demo else hints
        else:
            line('运行日志   /   '+('浏览历史' if self.scroll else '跟随最新')+'   '+clock(time.time()), TITLE)
            loglines(self.scroll)
            hints = '↑↓ 滚动   PgUp/PgDn 翻页   End 跟随   Q 退出'
        rows = rows[:limit]
        rows.extend([paint('',w)]*(limit-len(rows)))
        if time.monotonic() < self.until:
            tip = self.notice
        if w < 55:
            hints = {0:'R 检测  P 启停  L 日志  Tab 切页  Q 退出',
                     1:'↑↓ 选择  Enter 改  S 保存  Esc 撤销  Q 退',
                     3:'↑↓ 滚动  End 跟随  Tab 切页  Q 退出'}.get(self.page, hints)
        if self.pending:
            tip = self.pending[1]
            hints = 'Y 确认    其他键取消'
        if self.edit:
            label = dict(OPTIONS, account='学号 / 工号', password='密码')[self.edit]
            content = '*'*len(self.buffer) if self.edit in ('account','password') else self.buffer
            suffix = '（留空自动）' if self.edit.endswith('_iface') else ''
            line(label+suffix+'  >  '+fit(content,w-27,tail=True).rstrip()+'_', TITLE, PANEL)
            hints = 'Enter 确认   Ctrl+U 清空   Esc 取消'
        else:
            line('模拟数据，不影响本机' if self.demo else str(self.store.home),DIM)
        line(tip, WARN if self.pending or self.config_error else TITLE)
        line(hints, BODY, PANEL)
        return rows


def menu(store, demo=False):
    app = Manager(store, demo)
    with terminal() as read:
        previous, size = [], None
        due = 0
        while not app.done:
            if time.monotonic() >= due:
                app.refresh()
                due = time.monotonic()+1
            new = shutil.get_terminal_size()
            if size != new:
                previous, size = [], new
                sys.stdout.write(ESC+'2J')
            rows = app.render(*size)
            for index, row in enumerate(rows):
                if index >= len(previous) or row != previous[index]:
                    sys.stdout.write(ESC+'%d;1H' % (index+1)+row+ESC+'K')
            sys.stdout.flush()
            previous = rows
            key = read(.25)
            if not key:
                continue
            if size.columns < 45 or size.lines < 15:
                if key in ('q', 'Q', 'interrupt'):
                    break
                continue
            confirming = app.pending and key.lower() == 'y'
            if confirming:
                sys.stdout.write(ESC+'%d;1H' % (len(rows)-1)+paint('  正在处理…', min(114, size.columns-1), TITLE))
                sys.stdout.flush()
            try:
                app.key(key)
            except subprocess.SubprocessError:
                app.tell('服务操作未完成，请检查安装目录、权限和后台日志')
            except (ValueError, OSError) as exc:
                app.tell('操作失败  '+safe(exc))
            if confirming:
                previous = []
                sys.stdout.write(ESC+'2J')
