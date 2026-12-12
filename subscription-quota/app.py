"""Subscription quota dashboard."""
import ctypes
import os
import queue
import subprocess
import threading
import tkinter as tk
from collections import Counter
from datetime import datetime
from tkinter import messagebox, simpledialog, ttk

from media_providers import DREAMINA_CREDIT_DETAIL
from quota_core import SERVICES, QuotaError, QuotaTool
from provider_support import AccountLoginRequired

BG = '#111319'
CARD = '#1b1e28'
INK = '#f1f2f8'
MUTED = '#bac2d2'
LINE = '#33384a'
GREEN = '#a9bcff'
ACTIVE = '#75ddba'
PALE = '#303c5b'
AMBER = '#f1c778'
RED = '#ffa99a'
FONT = 'Microsoft JhengHei UI'


def ui_font(size, bold=False):
    return (FONT, size + 1, 'bold' if bold else 'normal')


def quota_color(value):
    if value >= 50:
        return '#75ddba'
    if value <= 25:
        return '#f28d91'
    return '#f2ce78'


ACCENTS = {'codex': '#75ddba', 'claude': '#f0aa84', 'agy': '#8eabff',
           'dreamina': '#eda3c7', 'higgsfield': '#f2ce78'}
CLI_SERVICES = {'codex', 'claude', 'agy', 'dreamina', 'higgsfield'}
ASSISTED_LOGIN_MODES = {'codex', 'agy', 'dreamina'}
SHARED_CLI_SERVICES = {'agy', 'claude', 'higgsfield'}


class Dashboard:
    def __init__(self, root):
        self.root = root
        self.tool = QuotaTool()
        self.events = queue.Queue()
        self.busy = False
        self.active = {}
        self.dreamina_logins = {}
        self.errors = {}
        self.device_window = None
        self.login_cancel = None
        self.drag_service = None
        self.drag_target = None
        self.card_frames = {}
        self.dpi_scale = self.root.winfo_fpixels('1i') / 96.0
        self.root.title('訂閱額度總覽')
        self._initial_geometry()
        self.root.minsize(520, 500)
        self.root.configure(bg=BG)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self._style()
        self._build()
        self.render()
        self.root.after(100, self._poll)
        self.start_detection()

    def _initial_geometry(self):
        scale = self.dpi_scale
        left = top = 0
        right, bottom = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        if os.name == 'nt':
            from ctypes import wintypes
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
                left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
        width = min(round(1160 * scale), max(1, right - left - 16))
        height = min(round(780 * scale), max(1, bottom - top - 48))
        x = left + max(0, (right - left - width) // 2)
        y = top + max(0, (bottom - top - height - 32) // 2)
        self.root.geometry(f'{width}x{height}+{x}+{y}')

    def close(self):
        if self.login_cancel is not None:
            self.login_cancel.set()
        self.root.destroy()

    def _style(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('Vertical.TScrollbar', background='#64708a', troughcolor=BG,
                        bordercolor=BG, arrowcolor=MUTED)
        style.configure('TCombobox', fieldbackground='#252a38', background='#33384a', foreground=INK, arrowcolor=INK)
        style.map('TCombobox', fieldbackground=[('readonly', '#252a38')], foreground=[('readonly', INK)])
        self.root.option_add('*TCombobox*Listbox.background', '#252a38')
        self.root.option_add('*TCombobox*Listbox.foreground', INK)
        self.root.option_add('*TCombobox*Listbox.font', ui_font(10))
        style.configure('Quota.Horizontal.TProgressbar', troughcolor='#33384a',
                        background=GREEN, bordercolor='#33384a', lightcolor=GREEN,
                        darkcolor=GREEN, thickness=7)
        for service in SERVICES:
            service_id = service.id
            accent = ACCENTS.get(service_id, MUTED)
            style.configure(f'{service_id}.Horizontal.TProgressbar', troughcolor=LINE, bordercolor=LINE,
                            background=accent, lightcolor=accent, darkcolor=accent, thickness=6)

    def label(self, parent, text, size=10, color=INK, bg=None, bold=False, **kwargs):
        return tk.Label(parent, text=text, font=ui_font(size, bold),
                        fg=color, bg=bg or parent['bg'], anchor='w', **kwargs)

    def button(self, parent, text, command, primary=False, enabled=True):
        bg = GREEN if primary else CARD
        fg = '#141c32' if primary else GREEN
        button = tk.Button(parent, text=text, command=command, font=ui_font(9, bold=True),
                           bg=bg, fg=fg, activebackground='#c6d3ff' if primary else PALE,
                           activeforeground=fg, relief='flat', bd=0, padx=7, pady=4,
                           cursor='hand2', highlightthickness=1, highlightcolor=GREEN,
                           highlightbackground=LINE, disabledforeground='#879c90',
                           takefocus=True)
        if not enabled:
            button.configure(state='disabled', cursor='arrow')
        return button

    def _build(self):
        top = tk.Frame(self.root, bg=BG, padx=22, pady=14)
        top.pack(fill='x')
        left = tk.Frame(top, bg=BG)
        left.pack(side='left', fill='x', expand=True)
        self.label(left, '訂閱額度總覽', 20, bold=True).pack(anchor='w', pady=(3, 0))
        self.actions = tk.Frame(top, bg=BG)
        self.actions.pack(side='right', anchor='center')
        self.status = tk.StringVar(value='準備就緒')
        self.label(self.actions, '', 9, MUTED, textvariable=self.status).pack(side='left', padx=(0, 14))
        self.settings_button = self.button(self.actions, '管理帳號', self.manage)
        self.settings_button.pack(side='left', padx=(0, 8))
        self.refresh_button = self.button(self.actions, '重新整理全部', self.refresh_all, primary=True)
        self.refresh_button.pack(side='left')

        area = tk.Frame(self.root, bg=BG)
        area.pack(fill='both', expand=True, padx=(22, 14), pady=(0, 12))
        self.canvas = tk.Canvas(area, bg=BG, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(area, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        self.content = tk.Frame(self.canvas, bg=BG)
        self.canvas_window = self.canvas.create_window((0, 0), window=self.content, anchor='nw')
        self.content.bind('<Configure>', lambda event: self._sync_scroll())
        self.canvas.bind('<Configure>', self._canvas_resize)
        self.canvas.bind_all('<MouseWheel>', self._wheel)

    def _canvas_resize(self, event):
        self.canvas.itemconfigure(self.canvas_window, width=event.width)
        self._sync_scroll()

    def _sync_scroll(self):
        height = self.canvas.winfo_height()
        content_height = self.content.winfo_reqheight()
        self.canvas.configure(scrollregion=(0, 0, self.canvas.winfo_width(), max(height, content_height)))
        if content_height <= height:
            self.canvas.yview_moveto(0)
            self.scrollbar.pack_forget()
        elif not self.scrollbar.winfo_manager():
            self.scrollbar.pack(side='right', fill='y', before=self.canvas)

    def _wheel(self, event):
        widget = self.root.winfo_containing(event.x_root, event.y_root)
        while widget is not None and widget is not self.canvas:
            widget = widget.master
        if widget is self.canvas and self.content.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-event.delta / 120), 'units')

    def copy(self, value):
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        self.status.set('已複製到剪貼簿')

    def open_link(self, url, *, private=False):
        paths = []
        for base in (os.environ.get('PROGRAMFILES'), os.environ.get('PROGRAMFILES(X86)'),
                     os.environ.get('LOCALAPPDATA')):
            if base:
                paths.extend((os.path.join(base, 'Google', 'Chrome', 'Application', 'chrome.exe'),
                              os.path.join(base, 'Mozilla Firefox', 'firefox.exe')))
        for path in paths:
            if os.path.isfile(path):
                try:
                    args = [path]
                    if private:
                        args.append('--incognito' if path.endswith('chrome.exe') else '-private-window')
                    subprocess.Popen([*args, url])
                    self.status.set('已開啟服務連結')
                    return
                except OSError:
                    continue
        self.copy(url)
        messagebox.showinfo('連結已複製', '找不到可用的 Chrome 或 Firefox，連結已複製，可自行貼到瀏覽器。', parent=self.root)

    def render(self):
        for child in self.content.winfo_children():
            child.destroy()
        try:
            accounts = self.tool.list_accounts()
            defaults = {service.id: self.tool.get_default(service.id) for service in SERVICES}
        except (QuotaError, OSError) as exc:
            self.label(self.content, '無法讀取帳號設定  ' + str(exc), 11, RED).pack(anchor='w', pady=20)
            return
        services = {service.id: service for service in SERVICES}
        try:
            order = self.tool.service_order()
        except (QuotaError, OSError) as exc:
            self.label(self.content, '無法讀取服務順序  ' + str(exc), 10, RED).pack(anchor='w')
            order = list(services)
        self.card_frames = {}
        for service_id in order:
            if service_id not in services:
                continue
            service = services[service_id]
            members = [account for account in accounts if account.service_id == service.id]
            self.service_card(self.content, service, members, defaults[service.id])

    def move_service(self, service_id, target_id):
        if self.busy or service_id == target_id:
            return
        try:
            order = self.tool.service_order()
            source = order.index(service_id)
            target = order.index(target_id)
            order.pop(source)
            order.insert(target, service_id)
            self.tool.save_service_order(order)
            self.status.set('服務順序已更新')
            self.render()
        except (QuotaError, OSError, ValueError) as exc:
            messagebox.showerror('無法更新順序', str(exc), parent=self.root)

    def nudge_service(self, service_id, delta):
        if self.busy:
            return 'break'
        try:
            order = self.tool.service_order()
            index = order.index(service_id)
            target = index + delta
            if 0 <= target < len(order):
                self.move_service(service_id, order[target])
                self.handles[service_id].focus_set()
        except (QuotaError, OSError, ValueError) as exc:
            messagebox.showerror('無法更新順序', str(exc), parent=self.root)
        return 'break'

    def drag_start(self, event, service_id):
        if not self.busy:
            self.drag_service = service_id
            self.drag_target = service_id

    def drag_motion(self, event):
        if not self.drag_service or not self.card_frames:
            return
        target = next((service_id for service_id, frame in self.card_frames.items()
                       if event.y_root < frame.winfo_rooty() + frame.winfo_height()),
                      next(reversed(self.card_frames)))
        self.drag_target = target
        for service_id, frame in self.card_frames.items():
            frame.configure(highlightbackground=GREEN if service_id == target and target != self.drag_service else BG)

    def drag_end(self, event):
        source, target = self.drag_service, self.drag_target
        self.drag_service = self.drag_target = None
        for frame in self.card_frames.values():
            frame.configure(highlightbackground=BG)
        if source and target:
            self.move_service(source, target)

    def service_card(self, parent, service, accounts, default):
        if not hasattr(self, 'handles'):
            self.handles = {}
        outer = tk.Frame(parent, bg=BG, highlightthickness=1, highlightbackground=BG)
        outer.pack(fill='x', pady=(0, 6), padx=(0, 5))
        self.card_frames[service.id] = outer
        accent = ACCENTS.get(service.id, MUTED)
        card = tk.Frame(outer, bg=BG)
        card.pack(fill='x')
        tab_width = round(180 * self.dpi_scale)
        tab_height = round(44 * self.dpi_scale)
        tab = tk.Frame(card, bg='#252a38', width=tab_width, height=tab_height, padx=5, pady=5)
        tab.pack(side='left', anchor='n')
        tab.pack_propagate(False)
        tk.Frame(tab, bg=accent, width=3).pack(side='left', fill='y', padx=(0, 5))
        handle = tk.Label(tab, text='⋮⋮', bg='#252a38', fg=MUTED, font=ui_font(12, bold=True),
                          cursor='fleur', takefocus=True, highlightthickness=1,
                          highlightbackground='#252a38', highlightcolor=GREEN)
        handle.pack(side='left', padx=(0, 4))
        self.handles[service.id] = handle
        handle.bind('<ButtonPress-1>', lambda event, sid=service.id: self.drag_start(event, sid))
        handle.bind('<B1-Motion>', self.drag_motion)
        handle.bind('<ButtonRelease-1>', self.drag_end)
        handle.bind('<Up>', lambda event, sid=service.id: self.nudge_service(sid, -1))
        handle.bind('<Down>', lambda event, sid=service.id: self.nudge_service(sid, 1))
        name = self.label(tab, service.name, 10, bg='#252a38', bold=True,
                          wraplength=round(130 * self.dpi_scale))
        name.pack(side='left', fill='x', expand=True)
        tab.configure(height=max(tab_height, name.winfo_reqheight() + 10))
        body_border = tk.Frame(card, bg=LINE, padx=1, pady=1)
        body_border.pack(side='left', fill='both', expand=True)
        body = tk.Frame(body_border, bg=CARD, padx=9, pady=4)
        body.pack(fill='both', expand=True)
        header = tk.Frame(body, bg=CARD)
        header.pack(fill='x')
        mode_name = {'codex': 'CLI', 'agy': 'CLI 用量', 'dreamina': 'CLI 點數', 'statusline': '用量介面',
                     'active': '目前 CLI', 'manual': '官網／手動'}
        sub = f'{len(accounts)} 個帳號  ·  {mode_name.get(service.mode, service.mode)}'
        self.label(header, sub, 9, MUTED).pack(side='left')
        links = tk.Frame(header, bg=CARD)
        links.pack(side='right')
        for name, url in service.links:
            self.button(links, f'開啟{name}', lambda u=url: self.open_link(u)).pack(side='left', padx=(2, 0))
        if service.mode == 'agy' and accounts:
            self.button(links, '狀態列設定', lambda a=accounts[0]: self.show_setup(a)).pack(side='left', padx=(2, 0))
        if service.mode == 'dreamina' and accounts:
            self.button(links, 'CLI 說明', lambda a=accounts[0]: self.show_setup(a)).pack(side='left', padx=(2, 0))
        if service.id in CLI_SERVICES:
            current = self.active.get(service.id, '尚未確認')
            signed_in = bool(current and current not in ('尚未確認', '無法確認'))
            caption = '目前 CLI 登入'
            status = current or '未登入'
            if service.id == 'dreamina' and accounts:
                caption = '額度查詢登入'
                states = [self.dreamina_logins.get((account.id, account.identity)) for account in accounts]
                available = states.count(True)
                signed_in = available > 0
                if signed_in:
                    status = '已登入' if len(states) == 1 else f'{available}/{len(states)} 個帳號已登入'
                else:
                    status = '尚未確認' if None in states else '未登入'
            login = tk.Frame(body, bg=CARD)
            login.pack(anchor='w')
            self.label(login, caption, 8, MUTED).pack(side='left')
            self.label(login, status, 8, ACTIVE if signed_in else MUTED,
                       bold=signed_in).pack(side='left', padx=(7, 0))
        if not accounts:
            empty = tk.Frame(body, bg=CARD)
            empty.pack(fill='x')
            self.label(empty, '尚未加入帳號', 9, MUTED).pack(side='left')
            self.button(empty, '加入帳號', lambda s=service.id: self.manage(s), enabled=not self.busy).pack(side='right')
        for account in accounts:
            self.account_row(body, service, account, default, has_multiple=len(accounts) > 1)

    def account_row(self, parent, service, account, default, *, has_multiple=False):
        row = tk.Frame(parent, bg='#232735', padx=5, pady=2)
        row.pack(fill='x', pady=(2, 0))
        actions = tk.Frame(row, bg='#232735')
        actions.pack(side='right')
        if service.supported and (has_multiple or service.id in SHARED_CLI_SERVICES):
            self.button(actions, '切換登入', lambda a=account: self.connect(a, False, switch_current=True),
                        enabled=not self.busy).pack(side='left')
        if service.mode in ASSISTED_LOGIN_MODES:
            if service.id != 'agy':
                self.button(actions, '協助登入', lambda a=account: self.connect(a, False), enabled=not self.busy).pack(side='left')
            self.button(actions, '設為預設', lambda a=account: self.connect(a, True), enabled=not self.busy).pack(side='left')
        elif service.mode in ('statusline', 'active'):
            self.button(actions, '連接說明', lambda a=account: self.show_setup(a), enabled=not self.busy).pack(side='left')
            self.button(actions, '設為預設', lambda a=account: self.prefer(a), enabled=not self.busy).pack(side='left')
        if service.supported:
            self.button(actions, '更新', lambda a=account: self.refresh_one(a), enabled=not self.busy).pack(side='left')
        elif service.mode == 'manual':
            self.button(actions, '設為預設', lambda a=account: self.prefer(a), enabled=not self.busy).pack(side='left')
            self.button(actions, '記錄額度', lambda a=account: self.manual_entry(a), enabled=not self.busy).pack(side='left')
        info = tk.Frame(row, bg='#232735')
        info.pack(side='left', fill='x', expand=True)
        heading = tk.Frame(info, bg='#232735')
        heading.pack(fill='x')
        self.label(heading, account.label, 9, bold=True).pack(side='left')
        self.label(heading, '  ' + (account.identity or '未填寫帳號識別'), 8, MUTED).pack(side='left')
        if default == account.id:
            tk.Label(heading, text='預設帳號' if service.mode in ASSISTED_LOGIN_MODES else '看板預設', font=ui_font(8), fg=AMBER, bg=heading['bg'],
                     padx=4, pady=0, highlightthickness=1, highlightbackground=GREEN).pack(side='left', padx=(8, 0))
        current = self.active.get(service.id)
        if current and account.identity and current.casefold() == account.identity.casefold():
            self.label(heading, '  目前 CLI', 8, ACTIVE).pack(side='left')
        elif service.id == 'dreamina' and has_multiple and self.dreamina_logins.get((account.id, account.identity)):
            self.label(heading, '  已登入', 8, ACTIVE).pack(side='left')
        try:
            snapshot = self.tool.get_snapshot(account.id)
        except (QuotaError, OSError) as exc:
            snapshot = None
            self.errors[account.id] = str(exc)
        if snapshot:
            if not snapshot.limits:
                self.label(info, '暫無額度數值', 9, MUTED).pack(anchor='w')
            for index, limit in enumerate(snapshot.limits):
                if index % 2 == 0:
                    metrics = tk.Frame(info, bg=info['bg'])
                    metrics.pack(anchor='w', fill='x')
                metric = tk.Frame(metrics, bg=metrics['bg'])
                metric.pack(side='left', padx=(0, 12))
                if service.mode != 'dreamina' or limit.name != DREAMINA_CREDIT_DETAIL:
                    self.label(metric, limit.name + ' ', 8, MUTED).pack(side='left')
                if limit.remaining_percent is not None:
                    percent = max(0, min(100, limit.remaining_percent))
                    color = quota_color(percent)
                    bar = tk.Canvas(metric, width=64, height=6, bg='#394051',
                                    highlightthickness=0, bd=0)
                    bar.pack(side='left', padx=(0, 4))
                    if percent:
                        bar.create_rectangle(0, 0, 64 * percent / 100, 6, fill=color, width=0)
                    self.label(metric, f'{percent:.0f}%', 9, color, bold=True).pack(side='left')
                if limit.credits is not None:
                    self.label(metric, f' {limit.credits:g} 點', 9, AMBER).pack(side='left')
                if limit.remaining_count is not None:
                    self.label(metric, f' 剩餘數量 {limit.remaining_count:g}', 9, INK).pack(side='left')
                elif limit.remaining_percent is None and limit.credits is None:
                    self.label(metric, '暫無數值', 8, MUTED).pack(side='left')
                if limit.resets_at is not None:
                    try:
                        reset = datetime.fromtimestamp(limit.resets_at).strftime('%m/%d %H:%M')
                        self.label(metric, f'  {reset} 重置', 8, MUTED).pack(side='left')
                    except (ValueError, OSError, OverflowError):
                        pass
                if limit.expires_at is not None:
                    try:
                        expires = datetime.fromtimestamp(limit.expires_at)
                        date_format = '%Y/%m/%d %H:%M' if expires.year != datetime.now().year else '%m/%d %H:%M'
                        self.label(metric, f'  {expires:{date_format}} 到期', 8, MUTED).pack(side='left')
                    except (ValueError, OSError, OverflowError):
                        pass
        else:
            text = ('尚無額度資料，請記錄額度' if service.mode == 'manual' else
                    '尚無額度資料，請先登入並更新' if service.mode in ASSISTED_LOGIN_MODES else
                    '尚無額度資料，請參考連接說明並更新')
            self.label(info, text, 8, MUTED).pack(anchor='w')
        if account.id in self.errors:
            self.label(info, '更新失敗  ' + self.errors[account.id], 9, RED, wraplength=700, justify='left').pack(anchor='w')

    def show_setup(self, account):
        try:
            description, snippet = self.tool.setup_info(account.service_id, account.id)
        except (QuotaError, OSError, ValueError) as exc:
            messagebox.showerror('無法取得連接說明', str(exc), parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title('連接說明')
        dialog.configure(bg=CARD, padx=22, pady=18)
        dialog.transient(self.root)
        self.label(dialog, '連接說明', 15, bold=True).pack(anchor='w')
        self.label(dialog, description, 10, INK, wraplength=580, justify='left').pack(anchor='w', pady=(10, 12))
        if snippet:
            field = tk.Text(dialog, height=8, width=70, wrap='char', bg='#252a38', fg=INK,
                            insertbackground=INK, relief='flat', font=ui_font(9))
            field.insert('1.0', snippet)
            field.configure(state='disabled')
            field.pack(fill='x')
            self.button(dialog, '複製設定', lambda: self.copy(snippet)).pack(anchor='w', pady=(8, 0))
        def record_instead():
            dialog.destroy()
            self.manual_entry(account)
        self.button(dialog, '手動記錄額度', record_instead).pack(anchor='w', pady=(8, 0))

    def prefer(self, account):
        try:
            self.tool.set_preferred(account.id)
            self.render()
            self.status.set('已更新看板預設')
            if account.service_id in CLI_SERVICES and self.active.get(account.service_id) != account.identity:
                self.show_setup(account)
        except (QuotaError, OSError, ValueError) as exc:
            messagebox.showerror('無法設定看板預設', str(exc), parent=self.root)

    def manual_entry(self, account):
        dialog = tk.Toplevel(self.root)
        dialog.title('記錄額度')
        dialog.configure(bg=CARD, padx=22, pady=18)
        dialog.transient(self.root)
        dialog.grab_set()
        self.label(dialog, '記錄額度', 15, bold=True).pack(anchor='w')
        self.label(dialog, '記錄官網顯示的數值，後續請自行更新。', 9, MUTED).pack(anchor='w', pady=(4, 12))
        label_var = tk.StringVar(value='可用額度')
        amount_var = tk.StringVar()
        kind_var = tk.StringVar(value='點數')
        for title, var in (('名稱', label_var), ('數值', amount_var)):
            self.label(dialog, title, 9, MUTED).pack(anchor='w')
            tk.Entry(dialog, textvariable=var, font=ui_font(10), bg='#252a38', fg=INK,
                     insertbackground=INK, highlightthickness=1, highlightcolor=GREEN).pack(fill='x', pady=(3, 8), ipady=3)
        self.label(dialog, '數值類型', 9, MUTED).pack(anchor='w')
        ttk.Combobox(dialog, textvariable=kind_var, values=('剩餘百分比', '點數'),
                     state='readonly', font=ui_font(10)).pack(fill='x', pady=(3, 10))
        def save():
            try:
                self.tool.record_manual(account.id, label_var.get().strip(), amount_var.get().strip(),
                                        kind_var.get() == '剩餘百分比')
                self.errors.pop(account.id, None)
                self.render()
                self.status.set('已記錄手動額度')
                dialog.destroy()
            except (QuotaError, OSError, ValueError) as exc:
                messagebox.showerror('無法記錄額度', str(exc), parent=dialog)
        self.button(dialog, '儲存', save, primary=True).pack(anchor='w')

    def set_busy(self, busy, text):
        self.busy = busy
        self.status.set(text)
        state = 'disabled' if busy else 'normal'
        self.settings_button.configure(state=state)
        self.refresh_button.configure(state=state)
        self.render()

    def run(self, text, work):
        if self.busy:
            return
        self.set_busy(True, text)
        def worker():
            try:
                work()
            except Exception as exc:
                if self.login_cancel is None or not self.login_cancel.is_set():
                    self.events.put(('error', str(exc) or '操作未完成'))
            finally:
                self.events.put(('done', None))
        threading.Thread(target=worker, daemon=True).start()

    def detect_cli_accounts(self):
        detected = []
        for service in SERVICES:
            try:
                identity, account = self.tool.detect_account(service.id)
                if account is not None:
                    detected.append((service, account))
            except (QuotaError, OSError):
                identity = '無法確認'
            self.report_cli_login(service.id, identity)
        return detected

    def report_cli_login(self, service_id, identity):
        if service_id != 'dreamina':
            self.events.put(('active', (service_id, identity)))
            return
        logins = {}
        for account in self.tool.list_accounts():
            if account.service_id != 'dreamina':
                continue
            try:
                signed_in = self.tool.has_dreamina_login(account, identity)
                logins[(account.id, account.identity)] = signed_in if signed_in or identity != '無法確認' else None
            except (QuotaError, OSError):
                logins[(account.id, account.identity)] = None
        self.events.put(('dreamina_logins', (identity, logins)))

    def check_cli_login(self, service_id):
        try:
            identity = self.tool.check_active(service_id)
        except (QuotaError, OSError):
            identity = '無法確認'
        self.report_cli_login(service_id, identity)

    def start_detection(self):
        def work():
            for service, account in self.detect_cli_accounts():
                if service.mode == 'statusline':
                    continue
                try:
                    if self.tool.get_snapshot(account.id) is None:
                        self.tool.refresh_account(account.id)
                        self.events.put(('account_ok', account.id))
                except (QuotaError, OSError) as exc:
                    self.events.put(('account_error', (account.id, str(exc))))
        self.run('正在偵測 CLI 登入狀態', work)

    def refresh_one(self, account):
        def work():
            try:
                self.tool.refresh_account(account.id)
                self.events.put(('account_ok', account.id))
            except Exception as exc:
                self.events.put(('account_error', (account.id, str(exc))))
            finally:
                if account.service_id == 'dreamina':
                    self.check_cli_login(account.service_id)
        self.run('正在更新額度', work)

    def refresh_all(self):
        supported = {service.id for service in SERVICES if service.supported}
        def work():
            detected = self.detect_cli_accounts()
            current = {service.id: account.id for service, account in detected}
            accounts = self.tool.list_accounts()
            counts = Counter(account.service_id for account in accounts)
            for account in accounts:
                if account.service_id not in supported:
                    continue
                current_id = current.get(account.service_id)
                if (counts[account.service_id] > 1 and account.service_id in SHARED_CLI_SERVICES
                        and account.id != current_id):
                    self.events.put(('account_ok', account.id))
                    continue
                try:
                    self.tool.refresh_account(account.id)
                    self.events.put(('account_ok', account.id))
                except AccountLoginRequired as exc:
                    if counts[account.service_id] > 1:
                        self.events.put(('account_ok', account.id))
                    else:
                        self.events.put(('account_error', (account.id, str(exc))))
                except Exception as exc:
                    self.events.put(('account_error', (account.id, str(exc))))
        self.run('正在更新所有帳號', work)

    def connect(self, account, make_default, *, switch_current=False):
        if make_default and account.service_id == 'dreamina':
            current = self.active.get(account.service_id)
            if current and current.isdecimal() and current != account.identity and not messagebox.askyesno(
                    '切換 Dreamina CLI', '切換會重新授權平常使用的 Dreamina CLI 登入。要繼續嗎？', parent=self.root):
                return
        self.login_cancel = threading.Event()
        cancel_event = self.login_cancel
        def authorization(url, code):
            target = (account.label if account.service_id == 'dreamina' else account.identity) if switch_current else None
            self.events.put(('device', (url, code, target)))
        def choose_workspace(workspaces):
            answer = queue.Queue()
            self.events.put(('workspace', (workspaces, answer)))
            while not cancel_event.is_set():
                try:
                    return answer.get(timeout=0.25)
                except queue.Empty:
                    pass
        def work():
            try:
                self.tool.connect_account(account.id, make_default=make_default, switch_current=switch_current,
                                          on_device_code=authorization,
                                          on_workspace=choose_workspace,
                                          cancel_event=cancel_event)
                if switch_current:
                    self.events.put(('account_ok', account.id))
            finally:
                self.events.put(('device_close', None))
                self.check_cli_login(account.service_id)
        message = {'agy': '請在 AGY 終端機完成登入', 'claude': '請完成 Claude Code 登入'}.get(
            account.service_id, '正在等候登入授權')
        self.run(message, work)

    def _poll(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'device':
                    self.show_device(*value)
                elif kind == 'workspace':
                    workspaces, answer = value
                    self.close_device()
                    options = '\n'.join(f'{index}. {workspace.get("name") or "個人工作區"}'
                                        for index, workspace in enumerate(workspaces, 1))
                    selected = simpledialog.askinteger('選擇 Higgsfield 工作區', '請輸入工作區編號\n\n' + options,
                                                       minvalue=1, maxvalue=len(workspaces), parent=self.root)
                    answer.put(workspaces[selected - 1]['id'] if selected is not None else None)
                elif kind == 'device_close':
                    self.close_device()
                elif kind == 'active':
                    self.active[value[0]] = value[1]
                    self.render()
                elif kind == 'dreamina_logins':
                    self.active['dreamina'], self.dreamina_logins = value
                    self.render()
                elif kind == 'account_ok':
                    self.errors.pop(value, None)
                elif kind == 'account_error':
                    self.errors[value[0]] = value[1] or '請稍後再試'
                elif kind == 'error':
                    self.close_device()
                    messagebox.showerror('操作未完成', value, parent=self.root)
                elif kind == 'done':
                    self.close_device()
                    self.login_cancel = None
                    self.set_busy(False, '已完成')
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def close_device(self):
        if self.device_window is not None:
            self.device_window.destroy()
            self.device_window = None

    def show_device(self, url, code, target=None):
        self.close_device()
        window = self.device_window = tk.Toplevel(self.root)
        window.title('登入授權')
        window.configure(bg=CARD, padx=24, pady=22)
        window.transient(self.root)
        def cancel():
            if self.login_cancel is not None:
                self.login_cancel.set()
            self.close_device()
            self.status.set('正在取消登入')
        window.protocol('WM_DELETE_WINDOW', cancel)
        self.label(window, '完成登入授權', 16, bold=True).pack(anchor='w')
        if target:
            self.label(window, f'請登入帳號 {target}，並依網頁提示完成授權。', 10, MUTED).pack(anchor='w', pady=(7, 16))
            self.button(window, '在私密視窗開啟授權', lambda: self.open_link(url, private=True), primary=True).pack(anchor='w')
        else:
            instruction = '點擊網址開啟授權頁面，依網頁提示輸入下方代碼。' if code else '點擊網址開啟授權頁面，完成登入。'
            self.label(window, instruction, 10, MUTED).pack(anchor='w', pady=(7, 16))
            self.label(window, '授權網址', 9, MUTED).pack(anchor='w')
            link = self.label(window, url, 10, GREEN, wraplength=480, justify='left', cursor='hand2',
                              takefocus=True, highlightthickness=1, highlightbackground=CARD, highlightcolor=GREEN)
            link.pack(anchor='w', pady=(3, 5))
            for event in ('<Button-1>', '<Return>', '<space>'):
                link.bind(event, lambda _: self.open_link(url))
        self.button(window, '複製授權網址', lambda: self.copy(url)).pack(anchor='w')
        if code:
            self.label(window, '一次性代碼', 9, MUTED).pack(anchor='w', pady=(15, 2))
            self.label(window, code, 20, bold=True).pack(anchor='w')
            self.button(window, '複製代碼', lambda: self.copy(code)).pack(anchor='w', pady=(5, 0))
        self.label(window, '完成後請回到此視窗，系統會自動繼續。', 9, MUTED).pack(anchor='w', pady=(15, 0))
        self.button(window, '取消登入', cancel).pack(anchor='w', pady=(10, 0))

    def manage(self, selected_service=None):
        if self.busy:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title('管理帳號')
        dialog.geometry('720x500')
        dialog.minsize(620, 420)
        dialog.configure(bg=CARD, padx=24, pady=20)
        dialog.transient(self.root)
        dialog.grab_set()
        self.label(dialog, '管理帳號', 16, bold=True).pack(anchor='w')
        self.label(dialog, '新增或編輯各服務的帳號資料', 9, MUTED).pack(anchor='w', pady=(4, 14))
        body = tk.Frame(dialog, bg=CARD)
        body.pack(fill='both', expand=True)
        left = tk.Frame(body, bg=CARD)
        left.pack(side='left', fill='both', expand=True, padx=(0, 20))
        listing = tk.Listbox(left, font=ui_font(10), bg='#252a38', fg=INK, selectbackground=GREEN,
                             selectforeground='#141c32', relief='flat', highlightthickness=1,
                             highlightbackground=LINE, highlightcolor=GREEN, exportselection=False)
        listing.pack(fill='both', expand=True)
        right = tk.Frame(body, bg=CARD, width=260)
        right.pack(side='right', fill='y')
        names = {service.name: service.id for service in SERVICES}
        service_var = tk.StringVar(value=next((s.name for s in SERVICES if s.id == selected_service), SERVICES[0].name))
        label_var = tk.StringVar()
        identity_var = tk.StringVar()
        selected = [None]
        for text, var in [('服務', service_var), ('顯示名稱', label_var), ('帳號識別或電子郵件', identity_var)]:
            self.label(right, text, 9, MUTED).pack(anchor='w', pady=(0, 4))
            if var is service_var:
                widget = ttk.Combobox(right, textvariable=var, values=list(names), state='readonly',
                                      width=27, font=ui_font(10))
            else:
                widget = tk.Entry(right, textvariable=var, font=ui_font(10), relief='solid', bd=1,
                                  highlightcolor=GREEN, highlightthickness=1, width=29, bg='#252a38', fg=INK, insertbackground=INK)
            widget.pack(fill='x', pady=(0, 12), ipady=4)
        records = []
        def reload_list():
            records[:] = self.tool.list_accounts()
            listing.delete(0, 'end')
            service_names = {s.id: s.name for s in SERVICES}
            for account in records:
                listing.insert('end', f'{service_names.get(account.service_id, account.service_id)}  ·  {account.label}')
        def clear():
            selected[0] = None
            listing.selection_clear(0, 'end')
            label_var.set('')
            identity_var.set('')
        def choose(event):
            selection = listing.curselection()
            if selection:
                account = records[selection[0]]
                selected[0] = account.id
                service_var.set(next((s.name for s in SERVICES if s.id == account.service_id), SERVICES[0].name))
                label_var.set(account.label)
                identity_var.set(account.identity)
        def save():
            if not label_var.get().strip():
                messagebox.showwarning('請輸入名稱', '請填寫帳號的顯示名稱。', parent=dialog)
                return
            try:
                self.tool.save_account(names[service_var.get()], label_var.get().strip(),
                                       identity_var.get().strip(), account_id=selected[0])
                reload_list()
                clear()
                self.render()
            except (QuotaError, OSError, ValueError) as exc:
                messagebox.showerror('無法儲存', str(exc), parent=dialog)
        def remove():
            if not selected[0]:
                return
            if messagebox.askyesno('移除帳號', '確定移除此帳號？', parent=dialog):
                try:
                    self.tool.remove_account(selected[0])
                    reload_list()
                    clear()
                    self.render()
                except (QuotaError, OSError, ValueError) as exc:
                    messagebox.showerror('無法移除', str(exc), parent=dialog)
        self.button(right, '儲存帳號', save, primary=True).pack(fill='x', pady=(4, 8))
        self.button(right, '新增另一個', clear).pack(fill='x', pady=(0, 8))
        self.button(right, '移除選取帳號', remove).pack(fill='x')
        listing.bind('<<ListboxSelect>>', choose)
        try:
            reload_list()
        except (QuotaError, OSError, ValueError) as exc:
            messagebox.showerror('無法讀取帳號', str(exc), parent=dialog)
            dialog.destroy()


def main():
    if os.name == 'nt':
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    try:
        Dashboard(root)
    except QuotaError as exc:
        messagebox.showerror('無法啟動', str(exc), parent=root)
        root.destroy()
        return
    root.mainloop()


if __name__ == '__main__':
    main()
