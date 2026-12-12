"""Subscription quota dashboard (Carbon Studio Edition)."""
import ctypes
import math
import os
import queue
import subprocess
import threading
import time
import tkinter as tk
from collections import Counter
from datetime import datetime
from tkinter import messagebox, simpledialog, ttk

from media_providers import DREAMINA_CREDIT_DETAIL
from provider_support import AccountLoginRequired
from quota_core import SERVICES, QuotaError, QuotaTool

# --- Design Tokens (Carbon Studio / ui-fx-vocab) ---
COLORS = {
    'bg': '#08090C',
    'card': '#13151A',
    'card_hover': '#161922',
    'left_bg': '#151820',
    'surface_input': '#181B24',
    'border': '#22252F',
    'border_hover': '#303546',
    'hairline': '#1D202A',
    'btn_bg': '#1C1F28',
    'btn_hover': '#272B38',
    'btn_border': '#2E3342',
    'primary': '#5B7CFA',
    'primary_hover': '#4B6DF2',
    'primary_fg': '#FFFFFF',
    'ink': '#F5F7FA',
    'secondary': '#A6AEBE',
    'muted': '#6E7689',
    'track': '#1E222D',
    'ok': '#2DD4A8',
    'ok_bg': '#122723',
    'ok_ink': '#6CE5C2',
    'warn': '#F5B841',
    'warn_bg': '#272115',
    'warn_ink': '#F8CE73',
    'danger': '#F2636B',
    'danger_bg': '#2C161A',
    'danger_border': '#5E272F',
    'danger_ink': '#FCA5A9',
    'drop_rail': '#6E8BFF',
}

SERVICE_THEME = {
    'codex': {
        'accent': '#2DD4A8', 'tint_bg': '#112824', 'tint_border': '#1F5249',
        'anchor_bg': '#0F1F1D', 'card_bg': '#111818', 'border': '#1E3532', 'hairline': '#1A2927',
    },
    'claude': {
        'accent': '#F09A6E', 'tint_bg': '#291C16', 'tint_border': '#54372A',
        'anchor_bg': '#211715', 'card_bg': '#191414', 'border': '#3B2822', 'hairline': '#291E1B',
    },
    'agy': {
        'accent': '#7E98FF', 'tint_bg': '#171E34', 'tint_border': '#33457A',
        'anchor_bg': '#141929', 'card_bg': '#121621', 'border': '#273252', 'hairline': '#1E253A',
    },
    'dreamina': {
        'accent': '#F075B4', 'tint_bg': '#291624', 'tint_border': '#592B4B',
        'anchor_bg': '#21141E', 'card_bg': '#191319', 'border': '#3E2338', 'hairline': '#2A1B27',
    },
    'higgsfield': {
        'accent': '#E6D94C', 'tint_bg': '#262414', 'tint_border': '#524D24',
        'anchor_bg': '#1E1D13', 'card_bg': '#171711', 'border': '#38361E', 'hairline': '#262518',
    },
}
DEFAULT_THEME = {
    'accent': '#38BDF8', 'tint_bg': '#13242E', 'tint_border': '#265066',
    'anchor_bg': '#121C24', 'card_bg': '#11171D', 'border': '#22384A', 'hairline': '#1B2834',
}

DEFAULT_UI_SCALE = 1.1
BODY_BOTTOM_PADDING = 12

FONT = 'Microsoft JhengHei UI'
NUM_FONT = 'Segoe UI'
CLI_SERVICES = {'codex', 'claude', 'agy', 'dreamina', 'higgsfield'}
ASSISTED_LOGIN_MODES = {'codex', 'agy', 'dreamina'}
SHARED_CLI_SERVICES = {'agy', 'claude', 'higgsfield'}


def quota_color(value):
    if value <= 20:
        return COLORS['danger']
    if value <= 50:
        return COLORS['warn']
    return COLORS['ok']


def format_reset_time(ts):
    try:
        dt = datetime.fromtimestamp(ts)
    except (ValueError, OSError, OverflowError):
        return ''
    now = datetime.now()
    if dt.date() == now.date():
        return f'今天 {dt:%H:%M}'
    delta_days = (dt.date() - now.date()).days
    if delta_days == 1:
        return f'明天 {dt:%H:%M}'
    return f'{dt:%m/%d %H:%M}'


def format_expiry_time(ts):
    try:
        dt = datetime.fromtimestamp(ts)
    except (ValueError, OSError, OverflowError):
        return ''
    now = datetime.now()
    if dt.year - now.year >= 5:
        return '長期有效'
    if dt.date() == now.date():
        return f'今天 {dt:%H:%M} 到期'
    if dt.year != now.year:
        return f'{dt:%Y/%m/%d} 到期'
    return f'{dt:%m/%d %H:%M} 到期'


def draw_rounded_rect(canvas, x1, y1, x2, y2, radius, **kwargs):
    r = max(0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=12, **kwargs)


def draw_service_icon(canvas, service_id, size, theme):
    """Draw a simplified authentic geometric logo for each service inside a tinted squircle."""
    canvas.delete('all')
    accent = theme['accent']
    draw_rounded_rect(canvas, 1, 1, size - 1, size - 1, max(6, size * 0.24),
                      fill=theme['tint_bg'], outline=theme['tint_border'], width=1)
    cx = cy = size / 2.0
    u = size / 32.0
    sw = max(1.5, 1.8 * u)

    if service_id == 'codex':
        # Simplified OpenAI 6-petal interlocking blossom knot
        r_ring = 5.4 * u
        r_petal = 4.6 * u
        for i in range(6):
            angle = math.radians(i * 60 - 90)
            px = cx + r_ring * math.cos(angle)
            py = cy + r_ring * math.sin(angle)
            canvas.create_oval(px - r_petal, py - r_petal, px + r_petal, py + r_petal,
                               outline=accent, width=max(1.3, 1.45 * u))
        # Hollow center dot to sharpen the blossom core
        r_core = 2.6 * u
        canvas.create_oval(cx - r_core, cy - r_core, cx + r_core, cy + r_core,
                           fill=theme['tint_bg'], outline=accent, width=max(1.1, 1.2 * u))

    elif service_id == 'claude':
        # Simplified Anthropic Claude 8-ray organic sunburst
        for i in range(8):
            angle = math.radians(i * 45)
            outer = (9.2 if i % 2 == 0 else 7.2) * u
            inner = 2.1 * u
            x1 = cx + inner * math.cos(angle)
            y1 = cy + inner * math.sin(angle)
            x2 = cx + outer * math.cos(angle)
            y2 = cy + outer * math.sin(angle)
            canvas.create_line(x1, y1, x2, y2, fill=accent, width=sw, capstyle='round')
        r_mid = 2.2 * u
        canvas.create_oval(cx - r_mid, cy - r_mid, cx + r_mid, cy + r_mid, fill=accent, outline='')

    elif service_id == 'agy':
        # Simplified Google Antigravity flowing curved floating arch
        pts = [
            cx - 7.8 * u, cy + 7.2 * u,
            cx - 4.4 * u, cy - 1.5 * u,
            cx, cy - 8.4 * u,
            cx + 4.4 * u, cy - 1.5 * u,
            cx + 7.8 * u, cy + 7.2 * u,
        ]
        canvas.create_line(*pts, fill=accent, width=max(2.2, 2.7 * u), smooth=True, capstyle='round')
        # Floating horizon ribbon arc underneath
        arc_pts = [
            cx - 4.4 * u, cy + 2.8 * u,
            cx, cy + 0.2 * u,
            cx + 4.4 * u, cy + 2.8 * u,
        ]
        canvas.create_line(*arc_pts, fill=accent, width=max(1.6, 2.0 * u), smooth=True, capstyle='round')

    elif service_id == 'dreamina':
        # Simplified Dreamina circular swirling vortex / spiral-top
        r_out = 9.0 * u
        canvas.create_oval(cx - r_out, cy - r_out, cx + r_out, cy + r_out,
                           outline=accent, width=max(1.4, 1.6 * u))
        for start in (15, 135, 255):
            a0 = math.radians(start)
            a1 = math.radians(start + 55)
            a2 = math.radians(start + 115)
            pts = [
                cx + 7.6 * u * math.cos(a0), cy + 7.6 * u * math.sin(a0),
                cx + 4.6 * u * math.cos(a1), cy + 4.6 * u * math.sin(a1),
                cx + 1.6 * u * math.cos(a2), cy + 1.6 * u * math.sin(a2),
            ]
            canvas.create_line(*pts, fill=accent, width=max(1.5, 1.7 * u), smooth=True, capstyle='round')
        r_dot = 2.0 * u
        canvas.create_oval(cx - r_dot, cy - r_dot, cx + r_dot, cy + r_dot, fill=accent, outline='')

    elif service_id == 'higgsfield':
        # Simplified Higgsfield minimalist bold geometric "H" with diagonal energy bar
        lx = cx - 5.8 * u
        rx = cx + 5.8 * u
        top_y = cy - 7.5 * u
        bot_y = cy + 7.5 * u
        bar_w = max(2.2, 2.6 * u)
        canvas.create_line(lx, top_y, lx, bot_y, fill=accent, width=bar_w, capstyle='round')
        canvas.create_line(rx, top_y, rx, bot_y, fill=accent, width=bar_w, capstyle='round')
        canvas.create_line(lx, cy + 1.4 * u, rx, cy - 1.4 * u, fill=accent, width=bar_w, capstyle='round')

    else:
        # Clean geometric fallback for future services
        r_out = 8.2 * u
        canvas.create_oval(cx - r_out, cy - r_out, cx + r_out, cy + r_out, outline=accent, width=sw)
        canvas.create_line(cx, cy - 4.2 * u, cx, cy + 4.2 * u, fill=accent, width=sw, capstyle='round')
        canvas.create_line(cx - 4.2 * u, cy, cx + 4.2 * u, cy, fill=accent, width=sw, capstyle='round')


class GaugeBar(tk.Canvas):
    """Responsive rounded progress bar with 25/50/75% tick marks."""

    def __init__(self, parent, percent, color, height=8, bg=None):
        super().__init__(parent, height=height, bg=bg or parent['bg'],
                         highlightthickness=0, bd=0)
        self.percent = max(0.0, min(100.0, float(percent)))
        self.color = color
        self.bar_height = height
        self.bind('<Configure>', self._draw)

    def _draw(self, event=None):
        self.delete('all')
        w = max(self.winfo_width(), 40)
        h = self.bar_height
        r = h / 2.0
        draw_rounded_rect(self, 0, 0, w, h, r, fill=COLORS['track'], outline='')
        if self.percent > 0:
            fill_w = max(h, w * self.percent / 100.0)
            draw_rounded_rect(self, 0, 0, min(w, fill_w), h, r, fill=self.color, outline='')
        # Subtle 25 / 50 / 75% tick dividers
        for frac in (0.25, 0.5, 0.75):
            tx = round(w * frac)
            self.create_line(tx, 1, tx, h - 1, fill=COLORS['bg'], width=1)


class Dashboard:
    def __init__(self, root):
        self.root = root
        self.tool = QuotaTool()
        self.events = queue.Queue()
        self.busy = False
        self.active = {}
        self.dreamina_logins = {}
        self.errors = {}
        self.skipped_accounts = set()
        self.refresh_accounts = set()
        self.completed_accounts = set()
        self.loading_text = tk.StringVar(root, value='抓取資料中...')
        self.status_is_error = False
        self.run_ok_count = 0
        self.run_error_count = 0
        self.run_had_error = False
        self.device_window = None
        self.login_cancel = None

        # Drag-and-drop state
        self.drag_service = None
        self.drag_drop_index = None
        self.drag_ghost = None
        self.drop_indicator = None
        self.just_dropped_service = None
        self.card_frames = {}
        self.card_order = []
        self.account_widgets = {}
        self.account_services = {}
        self.handles = {}

        self.dpi_scale = self.root.winfo_fpixels('1i') / 96.0
        try:
            self.ui_scale = self.tool.ui_scale()
        except (QuotaError, OSError):
            self.ui_scale = DEFAULT_UI_SCALE

        self.root.withdraw()
        self.root.title('訂閱額度總覽')
        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app.ico')
        if os.path.isfile(icon_path):
            try:
                self.root.iconbitmap(default=icon_path)
            except tk.TclError:
                pass
        self.root.configure(bg=COLORS['bg'])
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self._style()
        self._build()
        self._bind_zoom_shortcuts()
        # Measure the full rows while the window is still hidden.
        self.render()
        self.startup_fit_size = self._fit_window()
        self.refresh_all()
        self.root.deiconify()
        self.root.after(100, self._poll)

    def sc(self, px):
        return max(1, round(px * self.dpi_scale * self.ui_scale))

    def ui_font(self, size, bold=False, numeric=False):
        scaled = max(7, round(size * self.ui_scale))
        family = NUM_FONT if numeric else FONT
        return (family, scaled, 'bold' if bold else 'normal')

    def _work_area(self):
        left = top = 0
        right, bottom = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        if os.name == 'nt':
            from ctypes import wintypes
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
                left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
        return left, top, right, bottom

    def _fit_window(self):
        left, top, right, bottom = self._work_area()
        title_space = round(40 * self.dpi_scale)
        max_width = max(1, right - left - round(16 * self.dpi_scale))
        max_height = max(1, bottom - top - title_space)
        self.root.minsize(min(720, max_width), min(480, max_height))
        while True:
            self.root.update_idletasks()
            toolbar_width = self.top_bar.winfo_reqwidth()
            content_height = self.top_bar.winfo_reqheight() + self.content.winfo_reqheight() + BODY_BOTTOM_PADDING
            if (toolbar_width <= max_width and content_height <= max_height) or self.ui_scale <= 0.8:
                break
            self._apply_zoom(max(0.8, round(self.ui_scale - 0.05, 2)))
        width = min(max_width, max(720, round(1320 * self.dpi_scale), toolbar_width))
        height = min(max_height, max(480, content_height))
        x = left + max(0, (right - left - width) // 2)
        y = top + max(0, (bottom - top - height - title_space) // 2)
        self.root.geometry(f'{width}x{height}+{x}+{y}')
        return width, height

    def close(self):
        if self.login_cancel is not None:
            self.login_cancel.set()
        self._cleanup_drag()
        self.root.destroy()

    def _style(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('Vertical.TScrollbar', background='#343A4B', troughcolor=COLORS['bg'],
                        bordercolor=COLORS['bg'], arrowcolor=COLORS['muted'])
        style.configure('TCombobox', fieldbackground=COLORS['surface_input'],
                        background=COLORS['btn_bg'], foreground=COLORS['ink'],
                        arrowcolor=COLORS['ink'], bordercolor=COLORS['border'])
        style.map('TCombobox', fieldbackground=[('readonly', COLORS['surface_input'])],
                  foreground=[('readonly', COLORS['ink'])])
        self.root.option_add('*TCombobox*Listbox.background', COLORS['surface_input'])
        self.root.option_add('*TCombobox*Listbox.foreground', COLORS['ink'])
        self.root.option_add('*TCombobox*Listbox.font', self.ui_font(10))

    def label(self, parent, text, size=10, color=None, bg=None, bold=False, numeric=False, **kwargs):
        return tk.Label(parent, text=text, font=self.ui_font(size, bold, numeric),
                        fg=color or COLORS['ink'], bg=bg or parent['bg'], anchor='w', **kwargs)

    def button(self, parent, text, command, variant='secondary', enabled=True, padx=None, pady=None):
        if variant == 'primary':
            bg, hover, fg, border = COLORS['primary'], COLORS['primary_hover'], COLORS['primary_fg'], COLORS['primary']
        elif variant == 'ghost':
            bg, hover, fg, border = parent['bg'], COLORS['btn_bg'], COLORS['secondary'], COLORS['btn_border']
        else:
            bg, hover, fg, border = COLORS['btn_bg'], COLORS['btn_hover'], COLORS['ink'], COLORS['btn_border']

        btn = tk.Button(
            parent, text=text, command=command, font=self.ui_font(9, bold=(variant != 'ghost')),
            bg=bg, fg=fg, activebackground=hover, activeforeground=COLORS['ink'],
            relief='flat', bd=0,
            padx=self.sc(10 if padx is None else padx),
            pady=self.sc(4 if pady is None else pady),
            cursor='hand2', highlightthickness=1, highlightcolor=COLORS['primary'],
            highlightbackground=border, disabledforeground=COLORS['muted'],
            takefocus=True,
        )
        btn.bind('<Enter>', lambda _e, b=btn, h=hover: b.configure(bg=h) if str(b['state']) != 'disabled' else None)
        btn.bind('<Leave>', lambda _e, b=btn, o=bg: b.configure(bg=o) if str(b['state']) != 'disabled' else None)
        if not enabled:
            btn.configure(state='disabled', cursor='arrow')
        return btn

    def text_link(self, parent, text, command):
        lbl = tk.Label(parent, text=text, font=self.ui_font(8.5), fg=COLORS['muted'],
                       bg=parent['bg'], cursor='hand2', takefocus=True)
        lbl.bind('<Button-1>', lambda _e: command())
        lbl.bind('<Return>', lambda _e: command())
        lbl.bind('<Enter>', lambda _e: lbl.configure(fg=COLORS['ink']))
        lbl.bind('<Leave>', lambda _e: lbl.configure(fg=COLORS['muted']))
        return lbl

    def _build(self):
        self.top_bar = tk.Frame(self.root, bg=COLORS['bg'])
        self.top_bar.pack(fill='x')
        self._build_top_bar()

        area = tk.Frame(self.root, bg=COLORS['bg'])
        area.pack(fill='both', expand=True, padx=(16, 12), pady=(0, BODY_BOTTOM_PADDING))
        self.canvas = tk.Canvas(area, bg=COLORS['bg'], highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(area, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        self.content = tk.Frame(self.canvas, bg=COLORS['bg'])
        self.canvas_window = self.canvas.create_window((0, 0), window=self.content, anchor='nw')
        self.content.bind('<Configure>', lambda _e: self._sync_scroll())
        self.canvas.bind('<Configure>', self._canvas_resize)
        self.canvas.bind_all('<MouseWheel>', self._wheel)

    def _build_top_bar(self):
        for child in self.top_bar.winfo_children():
            child.destroy()
        pad_x = self.sc(18)
        pad_y = self.sc(11)
        inner = tk.Frame(self.top_bar, bg=COLORS['bg'], padx=pad_x, pady=pad_y)
        inner.pack(fill='x')

        left = tk.Frame(inner, bg=COLORS['bg'])
        left.pack(side='left', fill='x', expand=True)
        self.label(left, '訂閱額度總覽', 15, COLORS['ink'], bold=True).pack(side='left')
        self.summary_badge = tk.Label(
            left, text='', font=self.ui_font(8.5, numeric=True),
            fg=COLORS['secondary'], bg='#161820',
            padx=self.sc(8), pady=self.sc(2),
            highlightthickness=1, highlightbackground='#242834',
        )
        self.summary_badge.pack(side='left', padx=(self.sc(10), 0))

        self.alert_container = tk.Frame(left, bg=COLORS['bg'])
        self.alert_container.pack(side='left', padx=(self.sc(8), 0))
        self.shown_alerts = None

        right = tk.Frame(inner, bg=COLORS['bg'])
        right.pack(side='right')
        if not hasattr(self, 'status'):
            self.status = tk.StringVar(value='準備就緒')
        status_fg = COLORS['danger_ink'] if self.status_is_error else COLORS['muted']
        self.status_label = self.label(right, '', 8.5, status_fg, textvariable=self.status)
        self.status_label.pack(side='left', padx=(0, self.sc(10)))

        # Built-in UI Zoom Pill: [ − | 110% | ＋ ]
        zoom_pill = tk.Frame(right, bg='#14161D', highlightthickness=1, highlightbackground='#252936')
        zoom_pill.pack(side='left', padx=(0, self.sc(8)))
        for txt, cmd, tip in (('−', lambda: self.step_zoom(-0.05), '縮小'),
                              (f'{round(self.ui_scale * 100)}%', lambda: self.set_zoom(DEFAULT_UI_SCALE), '重設預設 110%'),
                              ('＋', lambda: self.step_zoom(0.05), '放大')):
            is_mid = '%' in txt
            b = tk.Button(
                zoom_pill, text=txt, command=cmd,
                font=self.ui_font(8.5, bold=(not is_mid), numeric=is_mid),
                bg='#14161D', fg=COLORS['ink'] if is_mid else COLORS['secondary'],
                activebackground='#202430', activeforeground=COLORS['ink'],
                relief='flat', bd=0, padx=self.sc(7), pady=self.sc(3), cursor='hand2',
            )
            b.bind('<Enter>', lambda _e, btn=b: btn.configure(bg='#202430', fg=COLORS['ink']))
            b.bind('<Leave>', lambda _e, btn=b, mid=is_mid: btn.configure(
                bg='#14161D', fg=COLORS['ink'] if mid else COLORS['secondary']))
            b.pack(side='left')
            if is_mid:
                self.zoom_label_btn = b

        self.settings_button = self.button(right, '管理帳號', self.manage, variant='secondary', enabled=not self.busy)
        self.settings_button.pack(side='left', padx=(0, self.sc(8)))
        self.refresh_button = self.button(right, '重新整理全部', self.refresh_all, variant='primary', enabled=not self.busy)
        self.refresh_button.pack(side='left')

    def _bind_zoom_shortcuts(self):
        for seq in ('<Control-plus>', '<Control-equal>', '<Control-KP_Add>'):
            self.root.bind_all(seq, lambda _e: self.step_zoom(0.05))
        for seq in ('<Control-minus>', '<Control-KP_Subtract>'):
            self.root.bind_all(seq, lambda _e: self.step_zoom(-0.05))
        self.root.bind_all('<Control-0>', lambda _e: self.set_zoom(DEFAULT_UI_SCALE))

    def step_zoom(self, delta):
        self.set_zoom(self.ui_scale + delta)

    def set_zoom(self, new_scale):
        clamped = max(0.8, min(1.5, round(new_scale, 2)))
        if clamped == self.ui_scale:
            return
        self.startup_fit_size = None
        try:
            self.tool.save_ui_scale(clamped)
        except (QuotaError, OSError):
            pass
        self._apply_zoom(clamped)
        self.status.set(f'介面縮放 {round(clamped * 100)}%')

    def _apply_zoom(self, scale):
        self.ui_scale = scale
        self._style()
        self._build_top_bar()
        self.render()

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
        # Ctrl + MouseWheel adjusts UI Zoom
        if event.state & 0x0004:
            self.step_zoom(0.05 if event.delta > 0 else -0.05)
            return 'break'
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

    def _update_summary_and_alerts(self, services_count, accounts, low_items):
        self.summary_badge.configure(text=f'{services_count} 服務 · {len(accounts)} 帳號')
        alerts = low_items[:4]
        if alerts == self.shown_alerts:
            return
        self.shown_alerts = alerts
        for child in self.alert_container.winfo_children():
            child.destroy()
        if not alerts:
            return
        pill = tk.Frame(self.alert_container, bg=COLORS['danger_bg'],
                        highlightthickness=1, highlightbackground=COLORS['danger_border'],
                        padx=self.sc(8), pady=self.sc(2))
        pill.pack(side='left')
        tk.Label(pill, text='● 偏低：', font=self.ui_font(8.5, bold=True),
                 fg=COLORS['danger'], bg=COLORS['danger_bg']).pack(side='left')
        for idx, (account_id, text) in enumerate(alerts):
            if idx > 0:
                tk.Label(pill, text=' · ', font=self.ui_font(8.5),
                         fg=COLORS['muted'], bg=COLORS['danger_bg']).pack(side='left')
            btn = tk.Label(pill, text=text, font=self.ui_font(8.5, bold=True, numeric=True),
                           fg=COLORS['danger_ink'], bg=COLORS['danger_bg'], cursor='hand2')
            btn.pack(side='left')
            btn.bind('<Button-1>', lambda _e, aid=account_id: self._pulse_account(aid))
            btn.bind('<Enter>', lambda _e, b=btn: b.configure(fg=COLORS['ink']))
            btn.bind('<Leave>', lambda _e, b=btn: b.configure(fg=COLORS['danger_ink']))

    def _pulse_account(self, account_id):
        frame = self.account_widgets.get(account_id)
        if not frame or not frame.winfo_exists():
            return
        frame.configure(highlightthickness=1, highlightbackground=COLORS['danger'])
        self.root.after(900, lambda f=frame: f.configure(highlightthickness=0) if f.winfo_exists() else None)

    def render(self, service_ids=None):
        if service_ids is None:
            for child in self.content.winfo_children():
                child.destroy()
            self.card_frames = {}
            self.card_order = []
            self.card_alerts = {}
            self.account_widgets = {}
            self.handles = {}
        services = {service.id: service for service in SERVICES}
        selected = services if service_ids is None else service_ids

        try:
            accounts = self.tool.list_accounts()
            defaults = {service_id: self.tool.get_default(service_id) for service_id in selected}
        except (QuotaError, OSError) as exc:
            if service_ids is None:
                self.label(self.content, '無法讀取帳號設定  ' + str(exc), 11, COLORS['danger']).pack(anchor='w', pady=20)
            else:
                self.render()
            return

        self.account_services = {account.id: account.service_id for account in accounts}
        if service_ids is None:
            try:
                order = self.tool.service_order()
            except (QuotaError, OSError) as exc:
                self.label(self.content, '無法讀取服務順序  ' + str(exc), 10, COLORS['danger']).pack(anchor='w')
                order = list(services)
            self.card_order = [service_id for service_id in order if service_id in services]

        for service_id in self.card_order:
            if service_id not in selected:
                continue
            service = services[service_id]
            members = [account for account in accounts if account.service_id == service.id]
            low_items = self.card_alerts[service_id] = []
            self.service_card(self.content, service, members, defaults[service.id], low_items)

        low_items = [item for service_id in self.card_order for item in self.card_alerts[service_id]]
        self._update_summary_and_alerts(len(self.card_order), accounts, low_items)

        if self.just_dropped_service and self.just_dropped_service in self.card_frames:
            dropped = self.card_frames[self.just_dropped_service]
            sid = self.just_dropped_service
            normal_border = SERVICE_THEME.get(sid, DEFAULT_THEME)['border']
            self.just_dropped_service = None
            dropped.configure(highlightbackground=COLORS['drop_rail'])
            self.root.after(
                600,
                lambda f=dropped, b=normal_border: f.configure(highlightbackground=b) if f.winfo_exists() else None,
            )

    def move_service(self, service_id, target_index):
        if self.busy:
            return
        try:
            order = self.tool.service_order()
            source = order.index(service_id)
            if target_index > source:
                target_index -= 1
            target_index = max(0, min(len(order) - 1, target_index))
            if source == target_index:
                return
            order.pop(source)
            order.insert(target_index, service_id)
            self.tool.save_service_order(order)
            self.just_dropped_service = service_id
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
                order.pop(index)
                order.insert(target, service_id)
                self.tool.save_service_order(order)
                self.just_dropped_service = service_id
                self.status.set('服務順序已更新')
                self.render()
                if service_id in self.handles:
                    self.handles[service_id].focus_set()
        except (QuotaError, OSError, ValueError) as exc:
            messagebox.showerror('無法更新順序', str(exc), parent=self.root)
        return 'break'

    # --- Polished Vertical Drag-and-Drop Effects ---
    def _cleanup_drag(self):
        if self.drag_ghost is not None:
            try:
                self.drag_ghost.destroy()
            except tk.TclError:
                pass
            self.drag_ghost = None
        if self.drop_indicator is not None:
            try:
                self.drop_indicator.destroy()
            except tk.TclError:
                pass
            self.drop_indicator = None
        self.drag_service = None
        self.drag_drop_index = None

    def _spawn_drag_ghost(self, service, account_count, x_root, y_root):
        theme = SERVICE_THEME.get(service.id, DEFAULT_THEME)
        ghost = tk.Toplevel(self.root)
        ghost.overrideredirect(True)
        ghost.attributes('-topmost', True)
        try:
            ghost.attributes('-alpha', 0.92)
        except tk.TclError:
            pass
        ghost.configure(bg=COLORS['drop_rail'], padx=1, pady=1)

        inner = tk.Frame(ghost, bg='#1A1D26')
        inner.pack(fill='both', expand=True)
        tk.Frame(inner, bg=theme['accent'], width=4).pack(side='left', fill='y')
        body = tk.Frame(inner, bg='#1A1D26', padx=self.sc(12), pady=self.sc(8))
        body.pack(side='left', fill='both', expand=True)

        icon_sz = self.sc(26)
        icon = tk.Canvas(body, width=icon_sz, height=icon_sz, bg='#1A1D26', highlightthickness=0, bd=0)
        icon.pack(side='left', padx=(0, self.sc(8)))
        draw_service_icon(icon, service.id, icon_sz, theme)

        text_box = tk.Frame(body, bg='#1A1D26')
        text_box.pack(side='left', padx=(0, self.sc(16)))
        self.label(text_box, service.name, 10, COLORS['ink'], bg='#1A1D26', bold=True).pack(anchor='w')
        self.label(text_box, f'{account_count} 個帳號', 8, COLORS['secondary'], bg='#1A1D26').pack(anchor='w')

        tk.Label(body, text='移動排序中', font=self.ui_font(8, bold=True),
                 fg='#9BB1FF', bg='#1E2642', padx=self.sc(8), pady=self.sc(2)).pack(side='right')

        ghost.geometry(f'+{x_root + 14}+{y_root - 18}')
        self.drag_ghost = ghost

    def drag_start(self, event, service, account_count):
        if self.busy:
            return
        self._cleanup_drag()
        self.drag_service = service.id
        self.drag_drop_index = self.card_order.index(service.id) if service.id in self.card_order else 0
        self._spawn_drag_ghost(service, account_count, event.x_root, event.y_root)

        # Dim source card border to show it's being moved
        src = self.card_frames.get(service.id)
        if src:
            src.configure(highlightbackground=COLORS['drop_rail'])

        # Luminous 3px insertion rail placed dynamically between cards
        self.drop_indicator = tk.Frame(self.content, bg=COLORS['drop_rail'], height=3)

    def drag_motion(self, event):
        if not self.drag_service or not self.card_frames:
            return
        if self.drag_ghost is not None:
            self.drag_ghost.geometry(f'+{event.x_root + 14}+{event.y_root - 18}')

        # Determine insertion slot based on cursor Y vs card midpoints
        new_index = len(self.card_order)
        for idx, sid in enumerate(self.card_order):
            frame = self.card_frames.get(sid)
            if not frame:
                continue
            mid_y = frame.winfo_rooty() + frame.winfo_height() / 2
            if event.y_root < mid_y:
                new_index = idx
                break

        if new_index != self.drag_drop_index:
            self.drag_drop_index = new_index
            self._place_drop_indicator(new_index)

    def _place_drop_indicator(self, drop_index):
        if self.drop_indicator is None or not self.card_order:
            return
        source_index = self.card_order.index(self.drag_service) if self.drag_service in self.card_order else -1
        self.drop_indicator.pack_forget()
        # Hide indicator if dropping in same position
        if drop_index in (source_index, source_index + 1):
            return
        if drop_index < len(self.card_order):
            before_frame = self.card_frames[self.card_order[drop_index]]
            self.drop_indicator.pack(fill='x', pady=(0, self.sc(4)), before=before_frame)
        else:
            self.drop_indicator.pack(fill='x', pady=(0, self.sc(4)))

    def drag_end(self, _event):
        if not self.drag_service:
            return
        source_id = self.drag_service
        drop_index = self.drag_drop_index
        src = self.card_frames.get(source_id)
        if src and src.winfo_exists():
            src.configure(highlightbackground=SERVICE_THEME.get(source_id, DEFAULT_THEME)['border'])
        self._cleanup_drag()
        if drop_index is not None:
            self.move_service(source_id, drop_index)

    # --- Service Card & Account Lanes ---
    def service_card(self, parent, service, accounts, default, low_items):
        theme = SERVICE_THEME.get(service.id, DEFAULT_THEME)
        card_bg = theme['card_bg']
        hairline = theme['hairline']
        outer = self.card_frames.get(service.id)
        if outer is None:
            outer = tk.Frame(parent, bg=card_bg, highlightthickness=1, highlightbackground=theme['border'])
            outer.pack(fill='x', pady=(0, self.sc(10)))
            self.card_frames[service.id] = outer
        else:
            for child in outer.winfo_children():
                child.destroy()

        # Full-height 3px left accent strip
        tk.Frame(outer, bg=theme['accent'], width=3).pack(side='left', fill='y')

        # Full-height Left Service Anchor (fixed width via strut, auto height so links never clip)
        anchor_w = self.sc(242)
        anchor = tk.Frame(outer, bg=theme['anchor_bg'])
        anchor.pack(side='left', fill='y')
        tk.Frame(anchor, bg=theme['anchor_bg'], width=anchor_w, height=0).pack()

        anchor_inner = tk.Frame(anchor, bg=theme['anchor_bg'], padx=self.sc(10), pady=self.sc(9))
        anchor_inner.pack(fill='both', expand=True)

        top_row = tk.Frame(anchor_inner, bg=theme['anchor_bg'])
        top_row.pack(fill='x')

        handle = tk.Label(
            top_row, text='⋮⋮', bg=theme['anchor_bg'], fg=COLORS['muted'],
            font=self.ui_font(10, bold=True), cursor='fleur', padx=self.sc(3), pady=self.sc(2),
            takefocus=True, highlightthickness=1,
            highlightbackground=theme['anchor_bg'], highlightcolor=COLORS['primary'],
        )
        handle.pack(side='left', padx=(0, self.sc(5)))
        self.handles[service.id] = handle
        handle.bind('<Enter>', lambda _e, h=handle: h.configure(bg=COLORS['btn_hover'], fg=COLORS['ink']))
        handle.bind('<Leave>', lambda _e, h=handle, bg=theme['anchor_bg']: h.configure(bg=bg, fg=COLORS['muted']))
        handle.bind('<ButtonPress-1>', lambda e, s=service, c=len(accounts): self.drag_start(e, s, c))
        handle.bind('<B1-Motion>', self.drag_motion)
        handle.bind('<ButtonRelease-1>', self.drag_end)
        handle.bind('<Up>', lambda _e, sid=service.id: self.nudge_service(sid, -1))
        handle.bind('<Down>', lambda _e, sid=service.id: self.nudge_service(sid, 1))

        # Simplified Authentic Service Logo Canvas
        icon_sz = self.sc(30)
        icon = tk.Canvas(top_row, width=icon_sz, height=icon_sz, bg=theme['anchor_bg'],
                         highlightthickness=0, bd=0)
        icon.pack(side='left', padx=(0, self.sc(8)))
        draw_service_icon(icon, service.id, icon_sz, theme)

        title_col = tk.Frame(top_row, bg=theme['anchor_bg'])
        title_col.pack(side='left', fill='x', expand=True)
        self.label(title_col, service.name, 10, COLORS['ink'], bg=theme['anchor_bg'], bold=True).pack(anchor='w')

        # Inline CLI status right under service name
        if service.id in CLI_SERVICES:
            cli_status, signed_in = self._cli_status_text(service, accounts)
            status_row = tk.Frame(title_col, bg=theme['anchor_bg'])
            status_row.pack(anchor='w', fill='x')
            dot_color = COLORS['ok'] if signed_in else COLORS['muted']
            tk.Label(status_row, text='●', font=self.ui_font(7), fg=dot_color,
                     bg=theme['anchor_bg']).pack(side='left', padx=(0, self.sc(4)))
            short_status = cli_status if len(cli_status) <= 22 else cli_status[:21] + '…'
            self.label(status_row, short_status, 8, COLORS['ok_ink'] if signed_in else COLORS['muted'],
                       bg=theme['anchor_bg']).pack(side='left')

        # Subtle external links row inside left anchor
        links_row = tk.Frame(anchor_inner, bg=theme['anchor_bg'])
        links_row.pack(anchor='w', pady=(self.sc(6), 0), padx=(self.sc(20), 0))
        link_items = [(f'{name} ↗', lambda u=url: self.open_link(u)) for name, url in service.links]
        if service.mode == 'agy' and accounts:
            link_items.append(('狀態列 ↗', lambda a=accounts[0]: self.show_setup(a)))
        if service.mode == 'dreamina' and accounts:
            link_items.append(('說明 ↗', lambda a=accounts[0]: self.show_setup(a)))
        for idx, (label_text, cmd) in enumerate(link_items):
            self.text_link(links_row, label_text, cmd).pack(side='left', padx=(0 if idx == 0 else self.sc(8), 0))

        # Subtle vertical divider between left anchor & right lanes
        tk.Frame(outer, bg=hairline, width=1).pack(side='left', fill='y')

        # Right Zone: Hairline-separated Account Lanes (service-tinted card_bg)
        right = tk.Frame(outer, bg=card_bg)
        right.pack(side='left', fill='both', expand=True)

        if not accounts:
            empty = tk.Frame(right, bg=card_bg, padx=self.sc(16), pady=self.sc(14))
            empty.pack(fill='both', expand=True)
            text_box = tk.Frame(empty, bg=card_bg)
            text_box.pack(side='left')
            self.label(text_box, f'尚未加入 {service.name} 帳號', 9.5, COLORS['secondary'], bg=card_bg, bold=True).pack(anchor='w')
            self.label(text_box, '新增帳號即可追蹤剩餘額度與快速切換登入。', 8, COLORS['muted'], bg=card_bg).pack(anchor='w')
            self.button(empty, '＋ 加入帳號', lambda s=service.id: self.manage(s),
                        enabled=not self.busy).pack(side='right')
            return

        for idx, account in enumerate(accounts):
            if idx > 0:
                tk.Frame(right, bg=hairline, height=1).pack(fill='x')
            self.account_lane(right, service, account, default, len(accounts) > 1, low_items, theme)

    def _cli_status_text(self, service, accounts):
        current = self.active.get(service.id, '尚未確認')
        signed_in = bool(current and current not in ('尚未確認', '無法確認'))
        status = current or '未登入'
        if service.id == 'dreamina' and accounts:
            states = [self.dreamina_logins.get((account.id, account.identity)) for account in accounts]
            available = states.count(True)
            signed_in = available > 0
            if signed_in:
                status = '額度查詢已登入' if len(states) == 1 else f'{available}/{len(states)} 已登入'
            else:
                status = '尚未確認' if None in states else '未登入'
        return status, signed_in

    def account_lane(self, parent, service, account, default, has_multiple, low_items, theme):
        card_bg = theme['card_bg']
        lane = tk.Frame(parent, bg=card_bg, padx=self.sc(14), pady=self.sc(8))
        lane.pack(fill='x')
        self.account_widgets[account.id] = lane

        row = tk.Frame(lane, bg=card_bg)
        row.pack(fill='x')

        current = self.active.get(service.id)
        is_current_cli = bool(current and account.identity and current.casefold() == account.identity.casefold())
        is_dreamina_signed = (service.id == 'dreamina' and has_multiple
                              and self.dreamina_logins.get((account.id, account.identity)))

        # 1. Fixed Left Identity Column (width strut, never clips descenders)
        id_col = tk.Frame(row, bg=card_bg)
        id_col.pack(side='left', fill='y', padx=(0, self.sc(14)))
        tk.Frame(id_col, bg=card_bg, width=self.sc(168), height=0).pack()

        name_line = tk.Frame(id_col, bg=card_bg)
        name_line.pack(anchor='w', fill='x')
        self.label(name_line, account.label, 9.5, COLORS['ink'], bg=card_bg, bold=True).pack(side='left')
        if is_current_cli:
            tk.Label(name_line, text='CLI', font=self.ui_font(7.5, bold=True),
                     fg=COLORS['ok_ink'], bg=COLORS['ok_bg'],
                     padx=self.sc(5), pady=0).pack(side='left', padx=(self.sc(5), 0))
        elif is_dreamina_signed:
            tk.Label(name_line, text='已登入', font=self.ui_font(7.5, bold=True),
                     fg=COLORS['ok_ink'], bg=COLORS['ok_bg'],
                     padx=self.sc(5), pady=0).pack(side='left', padx=(self.sc(5), 0))
        if default == account.id:
            tk.Label(name_line, text='預設', font=self.ui_font(7.5, bold=True),
                     fg=COLORS['warn_ink'], bg=COLORS['warn_bg'],
                     padx=self.sc(5), pady=0).pack(side='left', padx=(self.sc(4), 0))

        identity_text = account.identity or '未填寫帳號識別'
        if len(identity_text) > 24:
            identity_text = identity_text[:23] + '…'
        self.label(id_col, identity_text, 8, COLORS['muted'], bg=card_bg).pack(anchor='w', pady=(self.sc(1), 0))

        # 2. Fixed-Width Right Actions Column (guarantees identical middle width across all rows!)
        actions_col = tk.Frame(row, bg=card_bg)
        actions_col.pack(side='right', padx=(self.sc(12), 0))
        tk.Frame(actions_col, bg=card_bg, width=self.sc(138), height=0).pack()
        btn_row = tk.Frame(actions_col, bg=card_bg)
        btn_row.pack(anchor='e')

        is_magnific = service.id == 'magnific'
        can_switch = service.supported and not is_magnific and (has_multiple or service.id in SHARED_CLI_SERVICES)
        loading = (service.supported and account.id not in self.completed_accounts
                   and (self.refresh_accounts is None or account.id in self.refresh_accounts))

        # Read snapshot early so overflow menu can also display zero-credit footnotes cleanly
        snapshot = None
        magnific_connected = False
        try:
            if not loading:
                snapshot = self.tool.get_snapshot(account.id)
            if is_magnific:
                magnific_connected = self.tool.magnific_connected(account.id)
        except (QuotaError, OSError) as exc:
            snapshot = None
            self.errors[account.id] = str(exc)

        if snapshot and (account.id in self.skipped_accounts or account.id in self.errors):
            self.label(name_line, '上次額度', 7.5, COLORS['warn_ink'], bg=card_bg).pack(side='left', padx=(self.sc(5), 0))

        extra_credits_note = None
        if snapshot and service.id == 'codex':
            for lim in snapshot.limits:
                if lim.remaining_percent is None and lim.credits == 0:
                    extra_credits_note = f'{lim.name}：0 點'

        # Pack right-to-left inside btn_row so 更新 and ⋯ stay pinned to the exact same right edge
        more_btn = self.button(btn_row, '⋯', lambda: None, variant='ghost', enabled=not self.busy, padx=6, pady=3)
        more_btn.configure(command=lambda b=more_btn, s=service, a=account, sw=can_switch, cur=is_current_cli, note=extra_credits_note:
                           self._open_account_menu(b, s, a, sw, cur, note))
        more_btn.pack(side='right')

        if is_magnific and not magnific_connected:
            self.button(btn_row, '連接', lambda a=account: self.connect(a, False, switch_current=True),
                        variant='primary', enabled=not self.busy, padx=9, pady=3).pack(side='right', padx=(0, self.sc(5)))
        elif service.supported:
            self.button(btn_row, '更新', lambda a=account: self.refresh_one(a),
                        variant='secondary', enabled=not self.busy, padx=9, pady=3).pack(side='right', padx=(0, self.sc(5)))
        elif service.mode == 'manual':
            self.button(btn_row, '記錄', lambda a=account: self.manual_entry(a),
                        variant='secondary', enabled=not self.busy, padx=9, pady=3).pack(side='right', padx=(0, self.sc(5)))

        if can_switch and not is_current_cli:
            self.button(btn_row, '切換', lambda a=account: self.connect(a, False, switch_current=True),
                        variant='ghost', enabled=not self.busy, padx=8, pady=3).pack(side='right', padx=(0, self.sc(5)))

        # 3. Middle Fluid Metrics / Credits Column
        mid = tk.Frame(row, bg=card_bg)
        mid.pack(side='left', fill='both', expand=True)
        if loading:
            self.label(mid, '', 9, COLORS['secondary'], textvariable=self.loading_text,
                       width=15).pack(anchor='w', pady=self.sc(8))
        else:
            self._render_metrics(mid, service, account, snapshot, low_items, theme)

        if not loading and account.id in self.errors:
            err_box = tk.Frame(lane, bg=COLORS['danger_bg'], highlightthickness=1,
                               highlightbackground=COLORS['danger_border'],
                               padx=self.sc(10), pady=self.sc(4))
            err_box.pack(fill='x', pady=(self.sc(6), 0))
            self.label(err_box, '⚠ 更新失敗：' + self.errors[account.id], 8.5, COLORS['danger_ink'],
                       bg=COLORS['danger_bg'], wraplength=780, justify='left').pack(side='left', fill='x', expand=True)

    def _render_metrics(self, parent, service, account, snapshot, low_items, theme):
        card_bg = theme['card_bg']
        hairline = theme['hairline']
        if not snapshot:
            text = ('尚無額度資料，請記錄額度' if service.mode == 'manual' else
                    '尚無額度資料，請先登入並更新' if service.mode in ASSISTED_LOGIN_MODES else
                    '尚無額度資料，請連接 Magnific 帳號' if service.id == 'magnific' else
                    '尚無額度資料，請參考連接說明並更新')
            self.label(parent, text, 8.5, COLORS['muted'], bg=card_bg).pack(anchor='w', pady=self.sc(4))
            return

        if not snapshot.limits:
            self.label(parent, '暫無額度數值', 8.5, COLORS['muted'], bg=card_bg).pack(anchor='w', pady=self.sc(4))
            return

        # Separate percentage metrics vs credit metrics
        percent_limits = [l for l in snapshot.limits if l.remaining_percent is not None]
        credit_limits = [l for l in snapshot.limits if l.remaining_percent is None]

        # A. Dreamina multi-credit Hero layout (Hero total on left + 3 breakdown columns on right)
        if service.mode == 'dreamina' and credit_limits and not percent_limits:
            hero = credit_limits[0]
            breakdown = credit_limits[1:]
            wrap = tk.Frame(parent, bg=card_bg)
            wrap.pack(fill='x')

            hero_box = tk.Frame(wrap, bg=card_bg)
            hero_box.pack(side='left', padx=(0, self.sc(14)))
            tk.Frame(hero_box, bg=card_bg, width=self.sc(140), height=0).pack()
            self.label(hero_box, hero.name, 8, COLORS['muted'], bg=card_bg).pack(anchor='w')
            val_line = tk.Frame(hero_box, bg=card_bg)
            val_line.pack(anchor='w')
            val_txt = f'{hero.credits:,.0f}' if hero.credits is not None else '—'
            self.label(val_line, val_txt, 16, COLORS['warn'], bg=card_bg, bold=True, numeric=True).pack(side='left')
            self.label(val_line, ' 點', 8.5, COLORS['secondary'], bg=card_bg).pack(side='left', pady=(self.sc(4), 0))

            if breakdown:
                tk.Frame(wrap, bg=hairline, width=1).pack(side='left', fill='y', padx=(0, self.sc(14)))
                grid_box = tk.Frame(wrap, bg=card_bg)
                grid_box.pack(side='left', fill='x', expand=True)
                cols = max(1, len(breakdown))
                for col in range(cols):
                    grid_box.grid_columnconfigure(col, weight=1, uniform='dbreak')
                for col, item in enumerate(breakdown):
                    cell = tk.Frame(grid_box, bg=card_bg)
                    cell.grid(row=0, column=col, sticky='ew', padx=(0 if col == 0 else self.sc(10), 0))
                    name = item.name if item.name != DREAMINA_CREDIT_DETAIL else '明細'
                    self.label(cell, name, 8, COLORS['muted'], bg=card_bg).pack(anchor='w')
                    c_txt = f'{item.credits:,.0f} 點' if item.credits is not None else '—'
                    self.label(cell, c_txt, 10, COLORS['ink'], bg=card_bg, bold=True, numeric=True).pack(anchor='w')
                    if item.expires_at is not None:
                        self.label(cell, format_expiry_time(item.expires_at), 7.5, COLORS['muted'], bg=card_bg).pack(anchor='w')
            return

        # B. Percentage Metrics Grid (2 columns or 4 columns in a single aligned band)
        if percent_limits:
            cols = 4 if len(percent_limits) >= 4 else 2
            grid_box = tk.Frame(parent, bg=card_bg)
            grid_box.pack(fill='x')
            for col in range(cols):
                grid_box.grid_columnconfigure(col, weight=1, uniform='metric')

            pct_col_w = self.sc(44 if cols == 4 else 50)
            for idx, lim in enumerate(percent_limits):
                r, c = divmod(idx, cols)
                cell = tk.Frame(grid_box, bg=card_bg)
                cell.grid(row=r, column=c, sticky='ew',
                          padx=(0 if c == 0 else self.sc(14 if cols == 4 else 22), 0),
                          pady=(0 if r == 0 else self.sc(6), 0))

                percent = max(0.0, min(100.0, lim.remaining_percent))
                rounded_pct = round(percent)
                color = quota_color(rounded_pct)
                is_low = rounded_pct <= 20
                if is_low:
                    short_svc = service.name.split(' ')[0]
                    low_items.append((account.id, f'{short_svc} {rounded_pct}%'))

                # Top line: Metric label left, concise reset time right
                top_line = tk.Frame(cell, bg=card_bg)
                top_line.pack(fill='x')
                metric_name = lim.name
                if cols == 4:
                    metric_name = (metric_name
                                   .replace('Claude and GPT models', 'Claude/GPT')
                                   .replace('Gemini Models', 'Gemini')
                                   .replace('5 小時', '5h')
                                   .replace('每週', '週'))
                self.label(top_line, metric_name, 8.5, COLORS['secondary'], bg=card_bg).pack(side='left')
                reset_txt = format_reset_time(lim.resets_at) if lim.resets_at is not None else '—'
                self.label(top_line, reset_txt, 7.5,
                           COLORS['danger_ink'] if is_low else COLORS['muted'], bg=card_bg).pack(side='right')

                # Main line: Fixed-width Hero % column + responsive ticked GaugeBar (pixel-aligned!)
                gauge_line = tk.Frame(cell, bg=card_bg)
                gauge_line.pack(fill='x', pady=(self.sc(3), 0))
                gauge_line.grid_columnconfigure(0, minsize=pct_col_w)
                gauge_line.grid_columnconfigure(1, weight=1)

                pct_size = 11 if cols == 4 else 12.5
                if is_low:
                    pct_lbl = tk.Label(
                        gauge_line, text=f'{rounded_pct}%',
                        font=self.ui_font(pct_size, bold=True, numeric=True),
                        fg=color, bg=COLORS['danger_bg'],
                        padx=self.sc(4), pady=0,
                        highlightthickness=1, highlightbackground=COLORS['danger_border'],
                    )
                else:
                    pct_lbl = tk.Label(
                        gauge_line, text=f'{rounded_pct}%',
                        font=self.ui_font(pct_size, bold=True, numeric=True),
                        fg=color, bg=card_bg, anchor='e',
                    )
                pct_lbl.grid(row=0, column=0, sticky='e', padx=(0, self.sc(8)))

                bar = GaugeBar(gauge_line, percent, color, height=self.sc(8), bg=card_bg)
                bar.grid(row=0, column=1, sticky='ew')

            # Show non-zero extra credits (e.g. Codex add-on credits > 0 or unlimited) subtly below
            non_zero_extras = [l for l in credit_limits if l.credits is None or l.credits > 0]
            if non_zero_extras:
                extra_row = tk.Frame(parent, bg=card_bg)
                extra_row.pack(anchor='w', pady=(self.sc(4), 0))
                for lim in non_zero_extras:
                    txt = lim.name if lim.credits is None else f'{lim.name} {lim.credits:g} 點'
                    self.label(extra_row, txt, 8, COLORS['warn_ink'], bg=card_bg).pack(side='left', padx=(0, self.sc(12)))
            return

        # C. Single / Simple Credit or Count Row (e.g. Higgsfield, Manual)
        row_box = tk.Frame(parent, bg=card_bg)
        row_box.pack(fill='x')
        for lim in credit_limits:
            item = tk.Frame(row_box, bg=card_bg)
            item.pack(side='left', padx=(0, self.sc(20)))
            display_name = '個人點數' if service.id == 'higgsfield' else lim.name
            self.label(item, display_name, 8.5, COLORS['secondary'], bg=card_bg).pack(side='left', padx=(0, self.sc(10)))
            if lim.credits is not None:
                is_low_credit = lim.credits <= 5
                val_bg = COLORS['danger_bg'] if is_low_credit else card_bg
                val_fg = COLORS['danger'] if is_low_credit else COLORS['warn']
                pill = tk.Frame(item, bg=val_bg,
                                highlightthickness=1 if is_low_credit else 0,
                                highlightbackground=COLORS['danger_border'],
                                padx=self.sc(7 if is_low_credit else 0), pady=self.sc(1 if is_low_credit else 0))
                pill.pack(side='left')
                self.label(pill, f'{lim.credits:g}', 14, val_fg, bg=val_bg, bold=True, numeric=True).pack(side='left')
                self.label(pill, ' 點', 8.5, COLORS['danger_ink'] if is_low_credit else COLORS['secondary'],
                           bg=val_bg).pack(side='left', pady=(self.sc(3), 0))
                if is_low_credit:
                    self.label(item, '餘額偏低', 8, COLORS['danger_ink'], bg=card_bg).pack(side='left', padx=(self.sc(8), 0))
            elif lim.remaining_count is not None:
                self.label(item, f'剩餘 {lim.remaining_count:g}', 12, COLORS['ink'], bg=card_bg, bold=True, numeric=True).pack(side='left')
            else:
                self.label(item, '暫無數值', 8.5, COLORS['muted'], bg=card_bg).pack(side='left')

    def _open_account_menu(self, anchor_btn, service, account, can_switch, is_current_cli, extra_note=None):
        if self.busy:
            return
        menu = tk.Menu(
            self.root, tearoff=0, bg='#1A1D26', fg=COLORS['ink'],
            activebackground='#282E3E', activeforeground=COLORS['ink'],
            bd=1, relief='solid', font=self.ui_font(9),
        )
        if can_switch and is_current_cli:
            menu.add_command(label='重新切換登入',
                             command=lambda a=account: self.connect(a, False, switch_current=True))
        if service.id == 'magnific':
            menu.add_command(label='重新連接', command=lambda a=account: self.connect(a, False, switch_current=True))
            menu.add_command(label='連接說明', command=lambda a=account: self.show_setup(a))
        elif service.mode in ASSISTED_LOGIN_MODES:
            if service.id != 'agy':
                menu.add_command(label='協助登入', command=lambda a=account: self.connect(a, False))
            menu.add_command(label='設為預設帳號', command=lambda a=account: self.connect(a, True))
        elif service.mode in ('statusline', 'active'):
            menu.add_command(label='連接說明', command=lambda a=account: self.show_setup(a))
            menu.add_command(label='設為看板預設', command=lambda a=account: self.prefer(a))
        elif service.mode == 'manual':
            menu.add_command(label='設為看板預設', command=lambda a=account: self.prefer(a))

        if service.mode != 'manual':
            menu.add_separator()
            menu.add_command(label='手動記錄額度', command=lambda a=account: self.manual_entry(a))
        if extra_note:
            menu.add_separator()
            menu.add_command(label=extra_note, state='disabled')

        x = anchor_btn.winfo_rootx()
        y = anchor_btn.winfo_rooty() + anchor_btn.winfo_height() + 2
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    # --- Dialogs (styled to Carbon Studio palette) ---
    def show_setup(self, account):
        try:
            description, snippet = self.tool.setup_info(account.service_id, account.id)
        except (QuotaError, OSError, ValueError) as exc:
            messagebox.showerror('無法取得連接說明', str(exc), parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title('連接說明')
        dialog.configure(bg=COLORS['card'], padx=22, pady=18)
        dialog.transient(self.root)
        self.label(dialog, '連接說明', 14, bold=True).pack(anchor='w')
        self.label(dialog, description, 9.5, COLORS['secondary'], wraplength=580, justify='left').pack(anchor='w', pady=(10, 12))
        if snippet:
            field = tk.Text(dialog, height=8, width=70, wrap='char', bg=COLORS['surface_input'], fg=COLORS['ink'],
                            insertbackground=COLORS['ink'], relief='flat', font=self.ui_font(9),
                            highlightthickness=1, highlightbackground=COLORS['border'])
            field.insert('1.0', snippet)
            field.configure(state='disabled')
            field.pack(fill='x')
            self.button(dialog, '複製設定', lambda: self.copy(snippet), variant='primary').pack(anchor='w', pady=(10, 0))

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
        dialog.configure(bg=COLORS['card'], padx=22, pady=18)
        dialog.transient(self.root)
        dialog.grab_set()
        self.label(dialog, '記錄額度', 14, bold=True).pack(anchor='w')
        self.label(dialog, '記錄官網顯示的數值，後續請自行更新。', 9, COLORS['muted']).pack(anchor='w', pady=(4, 12))
        label_var = tk.StringVar(value='可用額度')
        amount_var = tk.StringVar()
        kind_var = tk.StringVar(value='點數')
        for title, var in (('名稱', label_var), ('數值', amount_var)):
            self.label(dialog, title, 9, COLORS['secondary']).pack(anchor='w')
            tk.Entry(dialog, textvariable=var, font=self.ui_font(10), bg=COLORS['surface_input'], fg=COLORS['ink'],
                     insertbackground=COLORS['ink'], relief='flat',
                     highlightthickness=1, highlightbackground=COLORS['border'],
                     highlightcolor=COLORS['primary']).pack(fill='x', pady=(3, 8), ipady=4)
        self.label(dialog, '數值類型', 9, COLORS['secondary']).pack(anchor='w')
        ttk.Combobox(dialog, textvariable=kind_var, values=('剩餘百分比', '點數'),
                     state='readonly', font=self.ui_font(10)).pack(fill='x', pady=(3, 12))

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

        self.button(dialog, '儲存', save, variant='primary').pack(anchor='w')

    def set_busy(self, busy, text, *, is_error=False):
        self.busy = busy
        self.status_is_error = is_error
        self.status.set(text)
        if hasattr(self, 'status_label') and self.status_label.winfo_exists():
            self.status_label.configure(fg=COLORS['danger_ink'] if is_error else COLORS['muted'])
        state = 'disabled' if busy else 'normal'
        self.settings_button.configure(state=state)
        self.refresh_button.configure(state=state)
        if busy:
            self.render()
        else:
            widgets = self.content.winfo_children()
            while widgets:
                widget = widgets.pop()
                if isinstance(widget, tk.Button):
                    widget.configure(state='normal', cursor='hand2')
                else:
                    widgets.extend(widget.winfo_children())

    def run(self, text, work, *, refresh_accounts=()):
        if self.busy:
            return
        self.run_ok_count = 0
        self.run_error_count = 0
        self.run_had_error = False
        self.refresh_accounts = None if refresh_accounts is None else set(refresh_accounts)
        self.completed_accounts.clear()
        self.loading_text.set('抓取資料中...')
        self.set_busy(True, text, is_error=False)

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

        self.run('正在更新額度', work, refresh_accounts=(account.id,))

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
                    self.events.put(('account_skipped', account.id))
                    continue
                try:
                    if account.service_id == 'magnific' and not self.tool.magnific_connected(account.id):
                        self.events.put(('account_skipped', account.id))
                        continue
                    self.tool.refresh_account(account.id)
                    self.events.put(('account_ok', account.id))
                except AccountLoginRequired as exc:
                    if counts[account.service_id] > 1:
                        self.events.put(('account_skipped', account.id))
                    else:
                        self.events.put(('account_error', (account.id, str(exc))))
                except Exception as exc:
                    self.events.put(('account_error', (account.id, str(exc))))

        self.run('正在更新所有帳號', work, refresh_accounts=None)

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
                if account.service_id != 'magnific':
                    self.check_cli_login(account.service_id)

        message = {'agy': '請在 AGY 終端機完成登入', 'claude': '請完成 Claude Code 登入'}.get(
            account.service_id, '正在等候登入授權')
        self.run(message, work)

    def _poll(self):
        dirty_services = set()
        fit_size = None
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
                    service_id, identity = value
                    self.active[service_id] = identity
                    dirty_services.add(service_id)
                elif kind == 'dreamina_logins':
                    self.active['dreamina'], self.dreamina_logins = value
                    dirty_services.add('dreamina')
                elif kind in ('account_ok', 'account_skipped', 'account_error'):
                    account_id = value[0] if kind == 'account_error' else value
                    self.completed_accounts.add(account_id)
                    if account_id in self.account_services:
                        dirty_services.add(self.account_services[account_id])
                    self.errors.pop(account_id, None)
                    self.skipped_accounts.discard(account_id)
                    if kind == 'account_ok':
                        self.run_ok_count += 1
                    elif kind == 'account_skipped':
                        self.skipped_accounts.add(account_id)
                    else:
                        self.run_error_count += 1
                        self.errors[account_id] = value[1] or '請稍後再試'
                elif kind == 'error':
                    self.run_had_error = True
                    self.close_device()
                    messagebox.showerror('操作未完成', value, parent=self.root)
                elif kind == 'done':
                    if self.refresh_accounts is None:
                        supported = {service.id for service in SERVICES if service.supported}
                        self.refresh_accounts = {account_id for account_id, service_id in self.account_services.items()
                                                 if service_id in supported}
                    for account_id in self.refresh_accounts - self.completed_accounts:
                        self.skipped_accounts.add(account_id)
                        if account_id in self.account_services:
                            dirty_services.add(self.account_services[account_id])
                    self.refresh_accounts.clear()
                    cancelled = self.login_cancel is not None and self.login_cancel.is_set()
                    self.close_device()
                    self.login_cancel = None
                    now_str = datetime.now().strftime('%H:%M')
                    if cancelled:
                        self.set_busy(False, '已取消', is_error=False)
                    elif self.run_had_error:
                        self.set_busy(False, f'操作未完成 {now_str}', is_error=True)
                    elif self.run_error_count > 0 and self.run_ok_count == 0:
                        self.set_busy(False, f'更新失敗 {now_str}', is_error=True)
                    elif self.run_error_count > 0:
                        self.set_busy(False, f'部分更新失敗（{self.run_error_count} 項）', is_error=True)
                    elif self.errors:
                        self.set_busy(False, f'尚有 {len(self.errors)} 項失敗', is_error=True)
                    elif self.run_ok_count > 0:
                        self.set_busy(False, f'已更新 {now_str}', is_error=False)
                    else:
                        self.set_busy(False, f'已完成 {now_str}', is_error=False)
                    fit_size = self.startup_fit_size
                    self.startup_fit_size = None
        except queue.Empty:
            pass
        if dirty_services:
            self.render(dirty_services)
        if (fit_size == (self.root.winfo_width(), self.root.winfo_height())
                and self.root.state() == 'normal'):
            self._fit_window()
        if self.busy and (self.refresh_accounts is None or self.refresh_accounts):
            dots = 1 + int(time.monotonic() * 3) % 3
            text = '抓取資料中' + '.' * dots
            if text != self.loading_text.get():
                self.loading_text.set(text)
        self.root.after(100, self._poll)

    def close_device(self):
        if self.device_window is not None:
            self.device_window.destroy()
            self.device_window = None

    def show_device(self, url, code, target=None):
        self.close_device()
        window = self.device_window = tk.Toplevel(self.root)
        window.title('登入授權')
        window.configure(bg=COLORS['card'], padx=24, pady=22)
        window.transient(self.root)

        def cancel():
            if self.login_cancel is not None:
                self.login_cancel.set()
            self.close_device()
            self.status.set('正在取消登入')

        window.protocol('WM_DELETE_WINDOW', cancel)
        self.label(window, '完成登入授權', 15, bold=True).pack(anchor='w')
        if target:
            self.label(window, f'請登入帳號 {target}，並依網頁提示完成授權。', 9.5, COLORS['secondary']).pack(anchor='w', pady=(7, 16))
            self.button(window, '在私密視窗開啟授權', lambda: self.open_link(url, private=True), variant='primary').pack(anchor='w')
        else:
            instruction = '點擊網址開啟授權頁面，依網頁提示輸入下方代碼。' if code else '點擊網址開啟授權頁面，完成登入。'
            self.label(window, instruction, 9.5, COLORS['secondary']).pack(anchor='w', pady=(7, 16))
            self.label(window, '授權網址', 8.5, COLORS['muted']).pack(anchor='w')
            link = self.label(window, url, 9.5, COLORS['primary'], wraplength=480, justify='left', cursor='hand2',
                              takefocus=True, highlightthickness=1, highlightbackground=COLORS['card'],
                              highlightcolor=COLORS['primary'])
            link.pack(anchor='w', pady=(3, 5))
            for event in ('<Button-1>', '<Return>', '<space>'):
                link.bind(event, lambda _: self.open_link(url))
        self.button(window, '複製授權網址', lambda: self.copy(url)).pack(anchor='w', pady=(6, 0))
        if code:
            self.label(window, '一次性代碼', 8.5, COLORS['muted']).pack(anchor='w', pady=(14, 2))
            self.label(window, code, 18, bold=True, numeric=True).pack(anchor='w')
            self.button(window, '複製代碼', lambda: self.copy(code)).pack(anchor='w', pady=(5, 0))
        self.label(window, '完成後請回到此視窗，系統會自動繼續。', 8.5, COLORS['muted']).pack(anchor='w', pady=(14, 0))
        self.button(window, '取消登入', cancel, variant='ghost').pack(anchor='w', pady=(10, 0))

    def manage(self, selected_service=None):
        if self.busy:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title('管理帳號')
        dialog.geometry('740x500')
        dialog.minsize(640, 420)
        dialog.configure(bg=COLORS['card'], padx=24, pady=20)
        dialog.transient(self.root)
        dialog.grab_set()
        self.label(dialog, '管理帳號', 15, bold=True).pack(anchor='w')
        self.label(dialog, '新增或編輯各服務的帳號資料', 9, COLORS['muted']).pack(anchor='w', pady=(4, 14))
        body = tk.Frame(dialog, bg=COLORS['card'])
        body.pack(fill='both', expand=True)
        left = tk.Frame(body, bg=COLORS['card'])
        left.pack(side='left', fill='both', expand=True, padx=(0, 20))
        listing = tk.Listbox(
            left, font=self.ui_font(10), bg=COLORS['surface_input'], fg=COLORS['ink'],
            selectbackground=COLORS['primary'], selectforeground=COLORS['primary_fg'],
            relief='flat', highlightthickness=1, highlightbackground=COLORS['border'],
            highlightcolor=COLORS['primary'], exportselection=False,
        )
        listing.pack(fill='both', expand=True)
        right = tk.Frame(body, bg=COLORS['card'], width=260)
        right.pack(side='right', fill='y')
        names = {service.name: service.id for service in SERVICES}
        service_var = tk.StringVar(value=next((s.name for s in SERVICES if s.id == selected_service), SERVICES[0].name))
        label_var = tk.StringVar()
        identity_var = tk.StringVar()
        selected = [None]
        for text, var in [('服務', service_var), ('顯示名稱', label_var), ('帳號識別或電子郵件', identity_var)]:
            self.label(right, text, 9, COLORS['secondary']).pack(anchor='w', pady=(0, 4))
            if var is service_var:
                widget = ttk.Combobox(right, textvariable=var, values=list(names), state='readonly',
                                      width=27, font=self.ui_font(10))
            else:
                widget = tk.Entry(right, textvariable=var, font=self.ui_font(10), relief='flat', bd=0,
                                  highlightcolor=COLORS['primary'], highlightbackground=COLORS['border'],
                                  highlightthickness=1, width=29, bg=COLORS['surface_input'],
                                  fg=COLORS['ink'], insertbackground=COLORS['ink'])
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

        def choose(_event):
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

        self.button(right, '儲存帳號', save, variant='primary').pack(fill='x', pady=(4, 8))
        self.button(right, '新增另一個', clear).pack(fill='x', pady=(0, 8))
        self.button(right, '移除選取帳號', remove, variant='ghost').pack(fill='x')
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
