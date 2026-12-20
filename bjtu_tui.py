"""Interactive full-screen manager. No daemon or network activity on import."""
import os
import shutil
import subprocess
import sys
import time

from bjtu_config import VERSION, DEFAULTS, validate, parse_option
from bjtu_runtime import status
from bjtu_terminal import ESC, RESET, fit, safe, terminal, wrap, width as cell_width

TABS = ['运行概览', '连接设置', '账号管理', '运行日志', '系统管理']
STATES = dict(stopped='后台已停止', starting='正在启动', stale='状态超时', waiting='等待网络',
              online='外网可用', pending='等待放行', rejected='认证未通过', cooldown='等待重试',
              network_error='探测失败', unknown='联网状态未确认', invalid_config='配置或凭据不可用')
ERRORS = dict(credentials='账号或密码错误，请在账号管理中修改', account='账号状态受限，稍后重试',
              tls='证书验证失败', temporary='门户暂未接受登录', probe_failed='网络检查异常')
OPTIONS = [('mode', '连接模式'), ('auto_connect_wifi', '自动连接校园 WiFi'),
           ('prefer_wired', '有线恢复后释放自动连接的 WiFi'), ('probe_interval', '检测间隔（秒）'),
           ('wired_iface', '有线网卡'), ('wlan_iface', '无线网卡'), ('ssid', '校园 WiFi 名称'),
           ('wired_prefixes', '有线 IPv4 前缀'),
           ('force_wifi', '允许切换其他 WiFi'), ('allow_logout', '冲突时尝试注销本机无线会话')]
MODES = dict(auto='自动', wired='仅有线', wireless='仅无线')
ACTIONS = [('toggle','启动 / 停止后台'), ('restart','重启后台'), ('enable','开启登录或开机自启'),
           ('disable','关闭自启'), ('uninstall','卸载，保留配置和凭据'), ('purge','卸载并清除配置、凭据和日志')]
BG, PAPER, INK, ACCENT, SELECT, WARN = 17, 253, 235, 24, 25, 125


def paint(value, size, fg=231, bg=BG, bold=False):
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
    if key == 'wired_prefixes':
        return ','.join(value)
    return str(value) or '自动选择'


class Manager:
    def __init__(self, store, demo=False):
        self.store, self.demo = store, demo
        self.page = self.cursor = self.scroll = self.home_cursor = self.button = 0
        self.mode_cursor = None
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
        self.button = 1

    def edit_option(self):
        key, name = OPTIONS[self.cursor]
        current = self.values[key]
        if isinstance(current, bool):
            if key in ('force_wifi','allow_logout') and not current:
                self.confirm('allow:'+key, name + '可能中断连接，继续？')
                return
            self.values[key] = not current
        elif key == 'mode':
            self.mode_cursor = list(MODES).index(current)
            self.until = 0
        else:
            self.edit, self.buffer = key, (','.join(current) if isinstance(current,list) else str(current))
            self.until = 0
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

    def go(self, page):
        if self.dirty and page != self.page:
            self.tell('请按 S 保存或 Esc 撤销更改')
            return
        if self.page == 0:
            self.home_cursor = self.cursor
        self.page = page
        self.cursor = self.home_cursor if page == 0 else 0
        self.button = self.scroll = 0
        self.until = 0

    def save(self):
        if not self.dirty:
            self.tell('当前设置没有变化')
            return
        if not self.demo:
            self.store.save_settings(self.values, expected=self.base)
        self.base, self.dirty = self.values.copy(), False
        self.refresh()
        self.button = 0
        self.tell('连接设置已保存')

    def buttons(self):
        if self.pending:
            return ['确认', '取消']
        if self.edit or self.mode_cursor is not None:
            return ['确定', '取消']
        if self.page == 1:
            return ['修改', '保存', '返回']
        if self.page == 3:
            return ['返回']
        if self.page == 2:
            return ['返回'] if self.demo else ['修改', '返回']
        return ['确定', '退出' if self.page == 0 else '返回']

    def home(self):
        return [('连接设置', MODES.get(self.data.get('mode'), MODES[self.base['mode']])),
                ('账号管理', '修改凭据' if not self.demo else '模拟账号'),
                ('运行日志', 'L'), ('系统管理', '自启 / 卸载'),
                ('重新检测', 'R'), ('停止后台' if self.data['running'] else '启动后台', 'P')]

    def key(self, key):
        if key == 'interrupt':
            self.done = True
            return
        if key in ('tab', 'backtab', 'left', 'right'):
            step = -1 if key in ('backtab','left') else 1
            self.button = (self.button+step) % len(self.buttons())
            return
        if self.pending:
            if key.lower() in ('y','n','esc','enter',' '):
                action, _ = self.pending
                yes = key.lower() == 'y' or (key in ('enter',' ') and self.button == 0)
                self.pending, self.button = None, 0
                if yes:
                    self.perform(action)
            return
        if self.edit or self.mode_cursor is not None:
            if key == 'enter' and self.button == 1:
                key = 'esc'
            if self.edit:
                self.input_key(key)
            elif key == 'esc':
                self.mode_cursor = None
            elif key in ('up','down'):
                self.mode_cursor = (self.mode_cursor + (1 if key=='down' else -1)) % len(MODES)
            elif key in ('enter',' '):
                self.values['mode'] = list(MODES)[self.mode_cursor]
                self.mode_cursor = None
                self.dirty = self.values != self.base
            self.button = 0
            return
        key = key.lower()
        if key in ('enter',' '):
            button = self.buttons()[self.button]
            self.button = 0
            key = {'返回':'esc','退出':'q','保存':'s'}.get(button, key)
        if key in ('q','0'):
            if self.dirty:
                self.confirm('quit', '放弃未保存的设置并退出？')
            else:
                self.done = True
        elif key == 'esc':
            if self.dirty:
                self.perform('discard')
                self.button = 0
            elif self.page:
                self.go(0)
            else:
                self.done = True
        elif key in ('l','1','2','3','4','5'):
            self.go(3 if key == 'l' else int(key)-1)
        elif key in ('up','down','pgup','pgdn','home','end'):
            self.button = 0
            step = -1 if key in ('up','pgup') else 1
            if self.page == 3:
                self.scroll = max(0, self.scroll-step*(8 if key.startswith('pg') else 1))
                if key in ('home','end'):
                    self.scroll = len(self.wrapped) if key == 'home' else 0
            elif self.page != 2:
                count = len({0:self.home(), 1:OPTIONS, 4:ACTIONS}[self.page])
                self.cursor = (self.cursor+step) % count
                if key in ('home','end'):
                    self.cursor = 0 if key == 'home' else count-1
        elif self.page == 1 and key == 's':
            self.save()
        elif key in ('enter',' '):
            if self.page == 0:
                if self.cursor < 4:
                    self.go(self.cursor+1)
                else:
                    self.key('r' if self.cursor == 4 else 'p')
            elif self.page == 1:
                if self.config_error:
                    raise ValueError('请先修正 config.json 格式')
                self.edit_option()
            elif self.page == 2:
                self.edit, self.buffer, self.until = 'account', '', 0
            elif self.page == 4:
                action, name = ACTIONS[self.cursor]
                if action == 'toggle':
                    action = 'stop' if self.data['running'] else 'start'
                    name = '停止后台' if self.data['running'] else '启动后台'
                self.confirm(action, name+'？')
        elif self.page == 0 and key == 'r':
            if self.data['running']:
                self.perform('check')
            else:
                self.tell('请先启动当前目录的后台')
        elif self.page == 0 and key == 'p':
            running = self.data['running']
            self.confirm('stop' if running else 'start', '停止自动登录？' if running else '启动自动登录？')

    def render(self, width, height):
        w = width-1
        if w < 44 or height < 15:
            return [paint('请放大窗口至 45 × 15 以上，Q 退出', max(1,w), 231, BG)]
        data = self.data
        modal = self.pending or self.edit or self.mode_cursor is not None
        title = TABS[self.page]
        if self.page == 0:
            title = 'BJTU 校园网管理'
        elif self.page == 1 and self.dirty:
            title += '  *'
        box = min(w-2, 94 if self.page == 3 else 66)
        inner = box-4
        available = min(height-9, 23 if self.page == 3 else 13)
        lines = []
        tip = '↑↓ 选择   Enter 确定   Tab 切换按钮   Esc 返回'
        msg = ''
        def add(label='', fg=INK, active=False):
            lines.append(paint((' > ' if active else '   ')+label, inner,
                               231 if active else fg, SELECT if active else PAPER))
        def paragraph(value):
            for part in wrap(value, inner-4):
                add(part)
        def choices(items, selected):
            room = max(1, available-len(lines))
            first = max(0, selected-room+1)
            for idx in range(first, min(len(items),first+room)):
                add(items[idx], INK, idx==selected)

        if self.pending:
            tip = 'Tab 切换按钮   Enter 确定   Esc 取消'
            title = '请确认操作'
            add()
            paragraph(self.pending[1])
            add('Y 确认，N 或 Esc 取消', ACCENT)
            add()
        elif self.mode_cursor is not None:
            title = '选择连接模式'
            add('当前方式  '+MODES[self.values['mode']], ACCENT)
            choices([('(*) ' if key==self.values['mode'] else '( ) ')+value
                     for key,value in MODES.items()],self.mode_cursor)
            msg = '选择后按确定，再按 S 保存。'
        elif self.edit:
            title = dict(OPTIONS, account='新账号', password='新密码')[self.edit]
            label = {'account':'输入学号或工号', 'password':'输入密码，按确定保存凭据',
                     'wired_prefixes':'例如 172.,10.20.  多项用英文逗号分隔',
                     'ssid':'校园 WiFi 名称，最多 32 字节', 'probe_interval':'请输入 5 至 3600 之间的整数'}
            paragraph(label.get(self.edit, '输入网卡名称，留空自动选择'))
            add()
            content = '*'*len(self.buffer) if self.edit in ('account','password') else self.buffer
            add(fit(content,inner-6,tail=True).rstrip()+'_',active=True)
            add()
            tip = 'Enter 确定   Ctrl+U 清空   Esc 取消'
        elif self.page == 0:
            state = STATES.get(data['state'],'未知')
            net = {'wired':'有线校园网','wireless':'无线校园网'}.get(data.get('network'),'')
            add('  '.join(filter(None,[state, net, data.get('interface')])),ACCENT)
            if available >= 8:
                add('IPv4  '+(data.get('ip') or '--')+'   检测  '+clock(data.get('last_check')), ACCENT)
            if available >= 10:
                add()
            choices([fit(k, min(26,inner-18))+v for k,v in self.home()], self.cursor)
            msg = ERRORS.get(data.get('last_error'), '')
            if not msg and data.get('running'):
                due = data.get('next_check')
                if self.demo:
                    due = data['last_check']+self.base['probe_interval']
                msg = 'PID %s' % data.get('pid','--')
                if due and 0 < due < 10**11:
                    msg += '   下次检测约 %d 秒' % max(0,int(due-time.time()))
            if not data['running'] and not self.demo:
                msg = '当前目录未运行后台，请先确认已安装。'
        elif self.page == 1:
            items = []
            for key,label in OPTIONS:
                val = self.values[key]
                mark = '*' if not self.demo and 'BJTU_'+key.upper() in os.environ else ''
                if isinstance(val,bool):
                    items.append(('[*] ' if val else '[ ] ')+label+mark)
                else:
                    items.append(fit(label,min(inner-18,30))+display(key,val)+mark)
            choices(items,self.cursor)
            msg = '有未保存的更改' if self.dirty else '[*] 已选中，名称末尾的 * 表示环境变量优先'
            tip = '↑↓ 选择   Enter 修改   S 保存   Esc 撤销或返回'
        elif self.page == 2:
            if self.demo:
                add('模拟账号   23****18')
                paragraph('预览不读取、不保存凭据。')
            else:
                add('凭据文件   '+('已设置' if self.store.credentials.is_file() else '未设置'), ACCENT)
                paragraph('保护方式   '+('Windows 用户 DPAPI' if os.name=='nt' else 'Linux 权限 600'))
                add()
                paragraph('修改后后台自动加载，保留当前联网会话。')
        elif self.page == 3:
            signature = (self.log_id,inner)
            if self.wrap_id != signature:
                entries = [part for entry in self.logs for part in wrap(entry,inner-4)]
                if self.scroll and self.wrap_id and self.wrap_id[1]==inner:
                    self.scroll += max(0,len(entries)-len(self.wrapped))
                self.wrapped,self.wrap_id = entries,signature
            self.scroll = min(self.scroll,max(0,len(self.wrapped)-available))
            end = len(self.wrapped)-self.scroll
            for entry in self.wrapped[max(0,end-available):end] or ['暂无日志']:
                add(entry, WARN if any(s in entry for s in ('错误','失败','异常')) else INK)
            while len(lines)<available:
                add()
            msg = '浏览历史' if self.scroll else '跟随最新   '+clock(time.time())
            tip = '↑↓ 滚动   PgUp/PgDn 翻页   End 跟随   Esc 返回'
        else:
            labels = [name for _,name in ACTIONS]
            labels[0] = '停止后台' if data['running'] else '启动后台'
            choices(labels,self.cursor)
            msg = '仅管理当前安装。操作前需要确认。'
        if self.config_error and not modal:
            msg = '配置读取失败，请检查 config.json'
        if not self.pending and time.monotonic()<self.until:
            msg = self.notice
        left = (w-box-2)//2
        empty = paint('',w,INK,BG)
        heading = '模拟预览' if self.demo else ('后台运行中' if data['running'] else '后台已停')
        rows = [paint(' BJTU   v'+VERSION, w-12, 231, BG, True)+paint(' '+heading,12,INK,222 if self.demo else 153)]
        def panel(body):
            rows.append(paint('',left,INK,BG)+body+paint('',2,232,232)+paint('',w-left-box-2,INK,BG))
        def side(body):
            panel(paint('│ ',2,ACCENT,PAPER)+body+paint(' │',2,ACCENT,PAPER))
        top = '╭─ '+title+' '
        room = height-3
        padding = min(2,max(0,(room-len(lines)-5)//2))
        used = len(lines)+5+padding*2
        rows.extend([empty]*max(0,(room-used)//2))
        panel(paint(top+'─'*(box-1-sum(map(cell_width,top)))+'╮',box,ACCENT,PAPER,True))
        blank = paint('',inner,INK,PAPER)
        for _ in range(padding):
            side(blank)
        for body in lines:
            side(body)
        for _ in range(padding):
            side(blank)
        side(paint(' '+msg,inner,WARN if self.pending or self.config_error else ACCENT,PAPER))
        side(paint('─'*inner,inner,247,PAPER))
        labels = self.buttons()
        margin = (inner-12*len(labels))//2
        buttons = paint('',margin,INK,PAPER)
        for i,name in enumerate(labels):
            buttons += paint('  ',2,INK,PAPER)
            buttons += paint('< '+name+' >',8,231 if i==self.button else INK,
                             125 if i==self.button else PAPER, i==self.button)
            buttons += paint('',2,INK,PAPER)
        side(buttons+paint('',inner-margin-12*len(labels),INK,PAPER))
        panel(paint('╰'+'─'*(box-2)+'╯',box,ACCENT,PAPER))
        rows.extend([empty]*max(0,height-2-len(rows)))
        if w < 56:
            tip = '↑↓ 选择   Enter 确定   Esc 返回' if not self.edit else 'Enter 确定   Ctrl+U 清空   Esc 取消'
        rows.append(paint(' '+tip+('' if modal else '   Q 退出'),w,153,BG))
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
            confirming = app.pending and (key.lower() == 'y' or (key in ('enter',' ') and app.button == 0))
            if confirming:
                sys.stdout.write(ESC+'%d;1H' % (len(rows)-1)+paint('  正在处理…', min(114, size.columns-1), 231))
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
