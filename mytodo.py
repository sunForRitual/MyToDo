# -*- coding: utf-8 -*-
"""
MyToDo —— 轻量待办（Win11 Fluent 风格）
单文件 tkinter 应用：代办列表 + 编辑卡，支持按开始/截止时间排序、插入图片、记录实际完成时间。
"""
import json
import filecmp
import os
import sys
import uuid
import copy
import shutil
import calendar
import collections
import ctypes
import subprocess
import zipfile
import re
import webbrowser
import urllib.request
import urllib.error
from datetime import datetime, timedelta

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, colorchooser

try:
    from PIL import Image, ImageTk, ImageDraw, ImageGrab
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

try:
    import pystray
    HAS_TRAY = True
except ImportError:
    HAS_TRAY = False

# ---------------------------------------------------------------- 路径
def _base_dir():
    if getattr(sys, 'frozen', False):
        d = os.path.dirname(sys.executable)
    else:
        d = os.path.dirname(os.path.abspath(__file__))
    if _is_writable(d):
        return d
    return os.path.join(os.environ.get('APPDATA', os.path.expanduser('~')), 'MyToDo')

def _is_writable(d):
    try:
        probe = os.path.join(d, '.write_probe')
        with open(probe, 'w', encoding='utf-8') as f:
            f.write('x')
        os.remove(probe)
        return True
    except OSError:
        return False

# 配置文件固定放在基础目录，切换数据目录后仍能找到
CONFIG_FILE = os.path.join(_base_dir(), 'mytodo_config.json')

def _load_config():
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}

def _resolve_data_dir():
    custom = _load_config().get('data_dir')
    if custom and os.path.isdir(custom) and _is_writable(custom):
        return os.path.abspath(custom)
    return _base_dir()

DATA_DIR = _resolve_data_dir()
IMAGES_DIR = os.path.join(DATA_DIR, 'images')
ATTACH_DIR = os.path.join(DATA_DIR, 'attachments')
DATA_FILE = os.path.join(DATA_DIR, 'mytodo_data.json')
os.makedirs(IMAGES_DIR, exist_ok=True)
os.makedirs(ATTACH_DIR, exist_ok=True)

def _migrate_images(src_dir, dst_dir):
    os.makedirs(dst_dir, exist_ok=True)
    if not os.path.isdir(src_dir):
        return
    for fn in os.listdir(src_dir):
        src = os.path.join(src_dir, fn)
        dst = os.path.join(dst_dir, fn)
        if os.path.isfile(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)

def _migrate_attachments(src_dir, dst_dir):
    """迁移附件目录（含子文件夹），已存在的目标不覆盖。"""
    if not os.path.isdir(src_dir):
        return
    os.makedirs(dst_dir, exist_ok=True)
    for name in os.listdir(src_dir):
        src = os.path.join(src_dir, name)
        dst = os.path.join(dst_dir, name)
        if os.path.isdir(src):
            if not os.path.exists(dst):
                shutil.copytree(src, dst)
        elif os.path.isfile(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)

def attachment_path(item):
    """解析附件路径：相对路径基于当前数据目录，旧绝对路径保持兼容。"""
    p = (item or {}).get('path', '')
    if not p:
        return ''
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(DATA_DIR, p))

def copy_attachment(src, kind):
    """把附件复制进数据目录，返回可持久化的相对路径。"""
    os.makedirs(ATTACH_DIR, exist_ok=True)
    name = os.path.basename(os.path.normpath(src.rstrip('\\/')))
    if not name:
        raise ValueError('附件名称无效')
    dst = os.path.join(ATTACH_DIR, name)
    if os.path.exists(dst):
        # 重复关联同一文件直接复用；不同来源的重名文件不能覆盖已有附件。
        if (kind == 'file' and os.path.isfile(dst) and
                filecmp.cmp(src, dst, shallow=False)):
            return os.path.join('attachments', name)
        label = '文件' if kind == 'file' else '文件夹'
        raise FileExistsError(f'attachments 中已存在同名{label}「{name}」，请先移除原附件或更改源名称后再关联。')
    if kind == 'file':
        shutil.copy2(src, dst)
    else:
        shutil.copytree(src, dst)
    return os.path.join('attachments', name)

def read_geom(data, key, screen_w=None, screen_h=None, min_w=300, min_h=240):
    """读取已保存的窗口几何，非法或超出屏幕的值返回 None。"""
    v = (data.get('window_geom') or {}).get(key)
    m = re.fullmatch(r'(\d+)x(\d+)\+(-?\d+)\+(-?\d+)', v or '') if isinstance(v, str) else None
    if not m:
        return None
    w, h, x, y = (int(g) for g in m.groups())
    if w < min_w or h < min_h:
        return None
    if screen_w and (x < -20 or x > screen_w - 100 or y < -20 or y > screen_h - 60):
        return None
    return v

def remember_geom(window, data, key):
    """窗口关闭时记录位置尺寸；失败不影响关闭流程。"""
    try:
        if window.state() == 'withdrawn':
            return
        data.setdefault('window_geom', {})[key] = window.geometry()
        save_data(data)
    except Exception:
        pass

def set_data_dir(new_dir):
    """切换用户数据目录：迁移现有 JSON、图片与附件，写配置并更新全局路径。"""
    global DATA_DIR, IMAGES_DIR, ATTACH_DIR, DATA_FILE
    new_dir = os.path.abspath(new_dir)
    os.makedirs(new_dir, exist_ok=True)
    new_images = os.path.join(new_dir, 'images')
    new_attach = os.path.join(new_dir, 'attachments')
    old_data, new_data = DATA_FILE, os.path.join(new_dir, 'mytodo_data.json')
    if os.path.exists(old_data) and not os.path.exists(new_data):
        shutil.copy2(old_data, new_data)
    _migrate_images(IMAGES_DIR, new_images)
    _migrate_attachments(ATTACH_DIR, new_attach)
    cfg = _load_config(); cfg['data_dir'] = new_dir
    with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    DATA_DIR, IMAGES_DIR, ATTACH_DIR, DATA_FILE = new_dir, new_images, new_attach, new_data

def reset_data_dir():
    """清除自定义目录，回到默认位置并迁移数据。"""
    global DATA_DIR, IMAGES_DIR, ATTACH_DIR, DATA_FILE
    default = _base_dir()
    cfg = _load_config(); cfg.pop('data_dir', None)
    try:
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    def_images = os.path.join(default, 'images')
    old_data, new_data = DATA_FILE, os.path.join(default, 'mytodo_data.json')
    if os.path.exists(old_data) and not os.path.exists(new_data):
        shutil.copy2(old_data, new_data)
    _migrate_images(IMAGES_DIR, def_images)
    _migrate_attachments(ATTACH_DIR, os.path.join(default, 'attachments'))
    DATA_DIR, IMAGES_DIR, ATTACH_DIR, DATA_FILE = default, def_images, os.path.join(default, 'attachments'), new_data

def export_backup(zip_path):
    """把数据 JSON 与图片打包成 zip 备份。"""
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as z:
        if os.path.exists(DATA_FILE):
            z.write(DATA_FILE, 'mytodo_data.json')
        if os.path.isdir(IMAGES_DIR):
            for fn in os.listdir(IMAGES_DIR):
                p = os.path.join(IMAGES_DIR, fn)
                if os.path.isfile(p):
                    z.write(p, os.path.join('images', fn))
        if os.path.isdir(ATTACH_DIR):
            for root, _, files in os.walk(ATTACH_DIR):
                for fn in files:
                    p = os.path.join(root, fn)
                    z.write(p, os.path.join('attachments', os.path.relpath(p, ATTACH_DIR)))

def resource_path(name):
    base = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)

# ---------------------------------------------------------------- Bento / Apple 配色
BG       = '#F5F5F7'   # 浅灰背景
CARD     = '#FFFFFF'   # 卡片白
INK      = '#1D1D1F'   # 主文字
SUB      = '#86868B'   # 次要文字
ACCENT   = '#0071E3'   # 苹果蓝
ACCENT_D = '#0066C0'
ACCENT_H = '#0077ED'   # 蓝按钮 hover
ACCENT_L = '#E8F1FB'   # 浅蓝底
LINE     = '#E8E8ED'   # 浅灰边框
SOFT     = '#F5F5F7'   # 次级按钮底
WARN     = '#FF3B30'   # 苹果红
CHK_LINE = '#D2D2D7'
CARD_PAGE_SIZE = 40   # 列表每次渲染的卡片数量，避免数据量大时全量重建
LIST_THUMB = 36       # 列表缩略图边长（与备注同行，不额外撑高卡片）
APP_VERSION = '2.8.0'  # 当前应用版本（与 GitHub Release 标签对应）
RELEASE_API = 'https://api.github.com/repos/sunForRitual/MyToDo/releases/latest'
RELEASE_PAGE = 'https://github.com/sunForRitual/MyToDo/releases/latest'

DEFAULT_PRIORITIES = [
    {'id': 'high',   'label': '高',   'color': '#FF3B30'},
    {'id': 'normal', 'label': '普通', 'color': '#0071E3'},
    {'id': 'low',    'label': '低',   'color': '#8E8E93'},
]

# 默认截止时间：日期规则（N 日后 / 本月月末 / 不设置）+ 时分秒
# 存储结构：{'rule': 'days'|'month_end'|'none', 'days': int, 'time': 'HH:MM:SS'}
_OLD_DUE_KEYS = ('none', 'today', 'tomorrow', 'in3', 'in7')
DUE_RULE_LABELS = ('N 日后', '本月月末', '不设置')
DUE_RULE_KEYS = {'N 日后': 'days', '本月月末': 'month_end', '不设置': 'none'}
DEFAULT_DUE_RULE = {'rule': 'days', 'days': 1, 'time': '23:59:59'}

# 默认临期提醒阈值（分钟）：设置页可改，未勾选自定义提醒的待办始终用这个值
DEFAULT_REMIND_MIN = 30


def normalize_remind_minutes(value):
    """校验提醒分钟数，非法回退默认值；范围 1 ~ 10080（7 天）。"""
    try:
        n = int(value)
    except (ValueError, TypeError):
        return DEFAULT_REMIND_MIN
    return n if 1 <= n <= 10080 else DEFAULT_REMIND_MIN


def parse_time(s):
    """校验并归一化为 HH:MM:SS；接受 HH:MM，非法返回 None。"""
    if not s:
        return None
    m = re.fullmatch(r'\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*', str(s))
    if not m:
        return None
    h, mi, se = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    if not (0 <= h <= 23 and 0 <= mi <= 59 and 0 <= se <= 59):
        return None
    return f'{h:02d}:{mi:02d}:{se:02d}'


def due_from_rule(rule, now=None):
    """按日期规则 + 时间生成 due 字符串；'none' 返回空串。"""
    if not isinstance(rule, dict):
        return ''
    if rule.get('rule') == 'none':
        return ''
    now = now or datetime.now()
    if rule.get('rule') == 'month_end':
        last = calendar.monthrange(now.year, now.month)[1]
        day = datetime(now.year, now.month, last)
    elif rule.get('rule') == 'days':
        day = now + timedelta(days=int(rule.get('days', 1)))
    else:
        return ''
    return day.strftime('%Y-%m-%d') + ' ' + (parse_time(rule.get('time')) or '23:59:59')


def normalize_default_due(value):
    """兼容旧数据：新 dict 校验、旧下拉 key 与旧绝对时间字符串迁移。"""
    if isinstance(value, dict):
        rule = value.get('rule')
        if rule not in ('days', 'month_end', 'none'):
            return copy.deepcopy(DEFAULT_DUE_RULE)
        try:
            days = max(0, min(3650, int(value.get('days', 1))))
        except (ValueError, TypeError):
            days = 1
        return {'rule': rule, 'days': days,
                'time': parse_time(value.get('time')) or '23:59:59'}
    if value in _OLD_DUE_KEYS:
        if value == 'none':
            return {'rule': 'none', 'days': 1, 'time': '23:59:59'}
        return {'rule': 'days',
                'days': {'today': 0, 'tomorrow': 1, 'in3': 3, 'in7': 7}[value],
                'time': '23:59:59'}
    if value == '':
        return {'rule': 'none', 'days': 1, 'time': '23:59:59'}
    dt = parse_dt(value)
    if dt:
        # 旧绝对日期 → 距今天数 + 原时分秒
        days = max(0, (dt.date() - datetime.now().date()).days)
        return {'rule': 'days', 'days': days, 'time': dt.strftime('%H:%M:%S')}
    return copy.deepcopy(DEFAULT_DUE_RULE)

def normalize_color(s):
    """校验并归一化为 #RRGGBB，非法返回 None。"""
    if s is None:
        return None
    s = str(s).strip()
    if not s:
        return None
    if not s.startswith('#'):
        s = '#' + s
    if len(s) == 7 and all(ch in '0123456789abcdefABCDEF' for ch in s[1:]):
        return s.upper()
    return None

def prio_by_id(priorities, pid):
    for p in priorities:
        if p.get('id') == pid:
            return p
    # 回退到“普通”，再回退到第一条
    for p in priorities:
        if p.get('id') == 'normal':
            return p
    return priorities[0] if priorities else {'id': 'normal', 'label': '普通', 'color': ACCENT}

def tag_by_id(tags, tid):
    for t in tags:
        if t.get('id') == tid:
            return t
    return None

# ---- 加载随包携带的设计字体 ----
def _load_bundle_fonts():
    loaded = []
    fdir = resource_path('fonts')
    if os.path.isdir(fdir):
        for fn in ('SpaceGrotesk.ttf', 'IBMPlexSans.ttf'):
            p = os.path.join(fdir, fn)
            if os.path.exists(p):
                try:
                    ctypes.windll.gdi32.AddFontResourceW(p)
                    loaded.append(p)
                except Exception:
                    pass
    return loaded

_LOADED_FONTS = _load_bundle_fonts()

import tkinter.font as tkfont

def _resolve_family(pref, fallback):
    try:
        f = tkfont.Font(family=pref, size=10)
        if f.actual('family') == pref:
            return pref
    except Exception:
        pass
    return fallback

FONT_TITLE = _resolve_family('SF Pro Display', 'Segoe UI Semibold')
FONT_BODY  = _resolve_family('SF Pro Text', 'Microsoft YaHei UI')
FONT = FONT_BODY

# ---------------------------------------------------------------- 圆角工具
def rrect_points(x, y, w, h, r):
    r = min(r, w / 2, h / 2)
    return [
        x + r, y, x + w - r, y,
        x + w, y, x + w, y,
        x + w, y + r, x + w, y + h - r,
        x + w, y + h, x + w, y + h,
        x + w - r, y + h, x + r, y + h,
        x, y + h, x, y + h,
        x, y + h - r, x, y + r,
        x, y, x, y,
        x + r, y,
    ]

def draw_rrect(cv, x, y, w, h, r, fill=None, outline=None, width=1):
    pts = rrect_points(x, y, w, h, r)
    if fill:
        cv.create_polygon(pts, smooth=True, fill=fill, outline=outline or '', width=width)
    if outline:
        cv.create_polygon(pts, smooth=True, fill='', outline=outline, width=width)

def _hex_rgb(h):
    h = h.lstrip('#')
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

_GRAD_CACHE = collections.OrderedDict()
_GRAD_CACHE_MAX = 48
_FONT_CACHE = {}


def cached_font(spec):
    """复用 tkfont.Font 实例，避免每次绘制卡片重复向 Tcl 注册字体。"""
    key = tuple(spec) if isinstance(spec, (tuple, list)) else spec
    f = _FONT_CACHE.get(key)
    if f is None:
        f = tkfont.Font(font=spec)
        _FONT_CACHE[key] = f
    return f


def _round_gradient(w, h, radius, top, bottom, outline=None):
    w = max(1, int(w)); h = max(1, int(h))
    key = (w, h, radius, top, bottom, outline)
    hit = _GRAD_CACHE.get(key)
    if hit is not None:
        _GRAD_CACHE.move_to_end(key)
        return hit
    base = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(base)
    tr, br = _hex_rgb(top), _hex_rgb(bottom)
    for y in range(h):
        t = y / (h - 1) if h > 1 else 0
        c = tuple(int(tr[i] + (br[i] - tr[i]) * t) for i in range(3))
        d.line([(0, y), (w, y)], fill=c + (255,))
    mask = Image.new('L', (w, h), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=255)
    base.putalpha(mask)
    if outline:
        d.rounded_rectangle([0, 0, w - 1, h - 1], radius=radius,
                            outline=_hex_rgb(outline) + (255,), width=1)
    _GRAD_CACHE[key] = base
    if len(_GRAD_CACHE) > _GRAD_CACHE_MAX:
        _GRAD_CACHE.popitem(last=False)
    return base


# ---------------------------------------------------------------- 缩略图缓存
_THUMB_CACHE = collections.OrderedDict()
_THUMB_CACHE_MAX = 100


def thumb_image(name, size=(56, 56)):
    """按「文件名 + mtime」缓存缩略图 PhotoImage；文件变化自动失效，容量超限淘汰最久未用。

    只接受文件名，拒绝数据目录外的路径（图片名来自 JSON，需视为不可信输入）。
    """
    if not HAS_PIL:
        return None
    safe = os.path.basename(str(name))
    if not safe:
        return None
    path = os.path.join(IMAGES_DIR, safe)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    key = (safe, mtime, size)
    hit = _THUMB_CACHE.get(key)
    if hit is not None:
        _THUMB_CACHE.move_to_end(key)
        return hit
    try:
        im = Image.open(path)
        im.thumbnail(size)
        photo = ImageTk.PhotoImage(im)
    except Exception:
        return None
    _THUMB_CACHE[key] = photo
    if len(_THUMB_CACHE) > _THUMB_CACHE_MAX:
        _THUMB_CACHE.popitem(last=False)
    return photo

# ---------------------------------------------------------------- 按需滚动容器
# 全局滚动容器注册表：widget -> {cv, content, vsb}。Tk 的 bind 不会被子控件继承，
# 因此滚轮统一由全局处理器按鼠标所在控件的父链，找到最内层可滚容器来路由。
_SCROLL_REG = {}


def _global_wheel(e):
    chain = []
    cur = e.widget
    while cur is not None:
        rec = _SCROLL_REG.get(cur)
        if rec:
            chain.append(rec)
        cur = cur.master
    for rec in chain:  # 由最内层向外层优先
        if rec['vsb'].winfo_manager():
            rec['cv'].yview_scroll(int(-e.delta / 120), 'units')
            return 'break'


def make_scroll(parent, bg=BG, height=None):
    """构建 Canvas + 滚动条；仅当内容超出可视高度时才显示滚动条并响应滚轮。
    height 给定则容器固定该高度（用于限高列表，超出后滚动）；否则随父容器伸展。
    返回 (canvas, content_frame, scrollbar)。"""
    outer = tk.Frame(parent, bg=bg)
    cv = tk.Canvas(outer, bg=bg, highlightthickness=0)
    vsb = ttk.Scrollbar(outer, orient='vertical', command=cv.yview,
                        style='Light.Vertical.TScrollbar')
    content = tk.Frame(cv, bg=bg)
    win = cv.create_window((0, 0), window=content, anchor='nw')

    def _sync(*_):
        cv.update_idletasks()
        cv.configure(scrollregion=cv.bbox('all'))
        reg = cv.bbox('all')
        if reg and reg[3] - reg[1] > cv.winfo_height() + 2:
            vsb.pack(side='right', fill='y')
            cv.configure(yscrollcommand=vsb.set)
        else:
            vsb.pack_forget()
            cv.configure(yscrollcommand='')

    rec = {'cv': cv, 'content': content, 'vsb': vsb}
    _SCROLL_REG[cv] = rec
    _SCROLL_REG[content] = rec

    content.bind('<Configure>', _sync)
    cv.bind('<Configure>', lambda e: cv.itemconfig(win, width=e.width), add='+')
    if height:
        outer.configure(height=height)
        outer.pack_propagate(False)
        outer.pack(fill='x', expand=False)
    else:
        outer.pack(fill='both', expand=True)
    vsb.pack(side='right', fill='y')
    cv.pack(side='left', fill='both', expand=True)
    return cv, content, vsb


# ---------------------------------------------------------------- 圆角渐变按钮（按压效果）
class RoundedButton(tk.Canvas):
    GRADS = {
        'blue':  {'normal': ('#0A84FF', '#0071E3'), 'hover': ('#1E90FF', '#0077ED'), 'press': ('#0066C0', '#005AB8')},
        'red':   {'normal': ('#FF5148', '#FF3B30'), 'hover': ('#FF5E55', '#FF453A'), 'press': ('#E6352C', '#D93025')},
        'light': {'normal': ('#F0F7FF', '#E8F1FB'), 'hover': ('#EAF3FF', '#DCECFB'), 'press': ('#DCEAF7', '#CFE2F4')},
        'dim':   {'normal': ('#9A9AA0', '#8E8E93'), 'hover': ('#A6A6AC', '#96969B'), 'press': ('#86868C', '#7A7A80')},
        'gray':  {'normal': ('#FFFFFF', '#F2F2F5'), 'hover': ('#FFFFFF', '#ECECEF'), 'press': ('#ECECEF', '#E0E0E4')},
        'ghost': {'normal': ('#FFFFFF', '#FFFFFF'), 'hover': ('#F5F5F7', '#F5F5F7'), 'press': ('#ECECEF', '#ECECEF')},
    }

    def __init__(self, master, text, command, width=96, height=34, radius=10,
                 bg=CARD, fg=INK, hover=None, font=None, bold=False, transparent=False,
                 icon=None, icon_size=16):
        super().__init__(master, width=width, height=height, bg=master['bg'],
                         highlightthickness=0, relief='flat')
        self.command = command
        self._normal = bg
        self._hover = hover
        self._pressed = False
        self._hover_active = False
        self._transparent = transparent
        self._solid = False
        self._fg = fg
        self._radius = radius
        self._bw, self._bh = width, height
        self._font = font or (FONT, 10, 'bold' if bold else 'normal')
        self._text = text
        self._photo = None
        self._icon = self._load_icon(icon, icon_size)
        self._draw()
        self.bind('<ButtonPress-1>', self._press)
        self.bind('<ButtonRelease-1>', self._release)
        self.bind('<Enter>', self._enter)
        self.bind('<Leave>', self._leave)

    def _kind(self):
        if self._transparent:
            return 'plain'
        if self._text == '✕':
            return 'clear'
        if self._normal == ACCENT:
            return 'blue'
        if self._normal == WARN:
            return 'red'
        if self._fg == WARN:
            return 'ghost'
        if self._normal in ('#8E8E93', '#6B6B6B'):
            return 'dim'
        if self._normal == ACCENT_L:
            return 'light'
        return 'gray'

    def _enter(self, _e):
        self._hover_active = True
        self._draw()

    def _leave(self, _e):
        self._hover_active = False
        self._draw()

    def _press(self, _e):
        self._pressed = True
        self._draw()

    def _release(self, e):
        self._pressed = False
        inside = 0 <= e.x <= self._bw and 0 <= e.y <= self._bh
        self._hover_active = inside
        self._draw()
        if inside:
            self.command()

    def _set_text(self, text):
        """更新按钮文字并重绘（用于状态切换，如「检查更新」→「检查中…」）。"""
        self._text = text
        self._draw()

    def _load_icon(self, path, size):
        """加载按钮图标并等比缩放；缺失或解码失败时返回 None，按钮退回纯文字。"""
        if not path or not os.path.exists(path):
            return None
        try:
            if HAS_PIL:
                with Image.open(path) as im:
                    im.thumbnail((size, size), Image.LANCZOS)
                    return ImageTk.PhotoImage(im)
            return tk.PhotoImage(file=path)
        except Exception:
            return None

    def _draw_content(self, dy):
        """绘制文字（含可选图标）：整体水平居中，图标与文字间距 5px。"""
        if not self._icon:
            self.create_text(self._bw / 2, self._bh / 2 + dy, text=self._text,
                             fill=self._fg, font=self._font)
            return
        try:
            text_w = cached_font(self._font).measure(self._text)
        except Exception:
            text_w = 0
        iw, ih = self._icon.width(), self._icon.height()
        total = iw + 5 + text_w
        x0 = (self._bw - total) / 2
        y0 = (self._bh - ih) / 2 + dy
        self.create_image(x0, y0, image=self._icon, anchor='nw')
        self.create_text(x0 + iw + 5 + text_w / 2, self._bh / 2 + dy,
                         text=self._text, fill=self._fg, font=self._font)

    def _draw(self, *_a):
        self.delete('all')
        dy = 1 if self._pressed else 0
        if self._solid:
            if (self._hover_active or self._pressed) and self._hover:
                fill = self._hover
            else:
                fill = self._normal
            draw_rrect(self, 1, 1 + dy, self._bw - 2, self._bh - 2, self._radius,
                       fill=fill, outline=None, width=1)
            self._draw_content(dy)
            return
        state = 'press' if self._pressed else ('hover' if self._hover_active else 'normal')
        kind = self._kind()
        if kind not in ('clear', 'plain'):
            top, bottom = self.GRADS[kind][state]
            outline = None if kind in ('blue', 'red', 'dim') else LINE
            if HAS_PIL:
                img = _round_gradient(self._bw, self._bh, self._radius, top, bottom, outline)
                self._photo = ImageTk.PhotoImage(img)
                self.create_image(0, 0, image=self._photo, anchor='nw')
            else:
                draw_rrect(self, 1, 1 + dy, self._bw - 2, self._bh - 2, self._radius,
                           fill=bottom, outline=outline, width=1)
        self._draw_content(dy)

# ---------------------------------------------------------------- 圆角输入框
def apply_window_icon(win):
    """统一窗口标题栏图标：优先根目录 logo.ico，回退 logo.png。"""
    try:
        ico = resource_path('logo.ico')
        if os.path.exists(ico):
            win.iconbitmap(ico)
            return True
        png = resource_path('logo.png')
        if os.path.exists(png):
            win.iconphoto(True, tk.PhotoImage(file=png))
            return True
    except Exception:
        pass
    return False


def show_image_window(parent, data, name):
    """打开图片预览窗，所有缩略图入口共享位置与尺寸记忆。"""
    path = os.path.join(IMAGES_DIR, os.path.basename(str(name)))
    win = tk.Toplevel(parent)
    apply_window_icon(win)
    win.title('查看图片')
    win.configure(bg=BG)
    try:
        if HAS_PIL:
            with Image.open(path) as im:
                im.thumbnail((760, 720))
                photo = ImageTk.PhotoImage(im)
        else:
            photo = tk.PhotoImage(file=path)
        lbl = tk.Label(win, image=photo, bg=BG)
        lbl.image = photo
        lbl.pack(padx=12, pady=12)
    except Exception as e:
        tk.Label(win, text=f'无法打开图片：{e}', bg=BG, fg=INK).pack(padx=20, pady=20)
    win.update_idletasks()
    saved = read_geom(data, 'image_preview', win.winfo_screenwidth(),
                      win.winfo_screenheight(), min_w=80, min_h=60)
    if saved:
        win.geometry(saved)
    else:
        x = max(0, parent.winfo_rootx() + (parent.winfo_width() - win.winfo_width()) // 2)
        y = max(0, parent.winfo_rooty() + (parent.winfo_height() - win.winfo_height()) // 2)
        win.geometry(f'+{x}+{y}')

    def close():
        remember_geom(win, data, 'image_preview')
        win.destroy()

    win.protocol('WM_DELETE_WINDOW', close)
    return win


def enable_undo(widget):
    """为 Entry / Text 启用 Ctrl+Z 撤回、Ctrl+Y / Ctrl+Shift+Z 重做。

    Tk 8.6 的 Text 有内建撤销栈；Entry 没有，这里为 Entry 维护自定义历史。
    """
    if isinstance(widget, tk.Text):
        try:
            widget.configure(undo=True, maxundo=-1)
        except Exception:
            return

        def _undo(_e=None):
            try:
                widget.edit_undo()
            except Exception:
                pass
            return 'break'

        def _redo(_e=None):
            try:
                widget.edit_redo()
            except Exception:
                pass
            return 'break'

        widget.bind('<Control-z>', _undo)
        widget.bind('<Control-y>', _redo)
        widget.bind('<Control-Shift-z>', _redo)
        widget.bind('<Control-Shift-Z>', _redo)
        return

    # Entry：自定义撤销栈。只在用户按键触发时记录快照，程序化 set 不入栈。
    widget._undo_stack = []
    widget._redo_stack = []

    def _snapshot():
        widget._undo_stack.append((widget.get(), widget.index('insert')))
        if len(widget._undo_stack) > 200:
            del widget._undo_stack[0]
        widget._redo_stack[:] = []

    def _restore(text, pos):
        widget.delete(0, 'end')
        widget.insert(0, text)
        try:
            widget.icursor(min(pos, len(text)))
        except Exception:
            pass

    def _undo_entry(_e=None):
        if not widget._undo_stack:
            return 'break'
        cur = (widget.get(), widget.index('insert'))
        text, pos = widget._undo_stack.pop()
        widget._redo_stack.append(cur)
        _restore(text, pos)
        return 'break'

    def _redo_entry(_e=None):
        if not widget._redo_stack:
            return 'break'
        cur = (widget.get(), widget.index('insert'))
        text, pos = widget._redo_stack.pop()
        widget._undo_stack.append(cur)
        _restore(text, pos)
        return 'break'

    _NAV_KEYS = {'Left', 'Right', 'Up', 'Down', 'Home', 'End', 'Prior', 'Next',
                 'Control_L', 'Control_R', 'Shift_L', 'Shift_R', 'Alt_L', 'Alt_R',
                 'Caps_Lock', 'Num_Lock', 'Scroll_Lock', 'Escape', 'Insert'}

    def _on_keypress(e):
        if e.state & 0x0004:          # Ctrl 组合键：仅在粘贴前留快照
            if e.keysym.lower() == 'v':
                _snapshot()
            return
        if e.keysym in _NAV_KEYS or e.keysym.startswith('F'):
            return
        _snapshot()

    widget._undo_snapshot_cb = _on_keypress
    widget.bind('<KeyPress>', _on_keypress, add='+')
    widget.bind('<Control-z>', _undo_entry)
    widget.bind('<Control-y>', _redo_entry)
    widget.bind('<Control-Shift-z>', _redo_entry)
    widget.bind('<Control-Shift-Z>', _redo_entry)
    widget._undo_cb, widget._redo_cb = _undo_entry, _redo_entry


def reset_undo(widget):
    """程序化改写文本后清空撤销栈，避免撤回操作撤销掉渲染/初始化内容。"""
    if isinstance(widget, tk.Text):
        try:
            widget.edit_reset()
        except Exception:
            pass


class RoundedEntry(tk.Canvas):
    def __init__(self, master, width=160, height=32, textvariable=None,
                 font=None, radius=10, bg=CARD, transparent=False):
        super().__init__(master, width=width, height=height, bg=master['bg'],
                         highlightthickness=0)
        entry_bg = master['bg'] if transparent else bg
        if not transparent:
            draw_rrect(self, 1, 1, width - 2, height - 2, radius, fill=bg, outline=LINE, width=1)
        self.entry = tk.Entry(self, textvariable=textvariable, relief='flat', bd=0,
                              bg=entry_bg, fg=INK, font=font or (FONT, 11),
                              highlightthickness=0)
        enable_undo(self.entry)
        self.create_window(12, height / 2, window=self.entry, anchor='w', width=width - 24)

# ---------------------------------------------------------------- 透明下拉框
class Dropdown(tk.Frame):
    def __init__(self, master, variable, options, on_select, width=110, font=None):
        super().__init__(master, bg=master['bg'])
        self.var = variable
        self.options = options
        self.on_select = on_select
        self._font = font or (FONT_BODY, 10)
        self._menu = tk.Menu(self, tearoff=0, bg=CARD, fg=INK,
                             activebackground=ACCENT_L, activeforeground=INK,
                             borderwidth=0, font=self._font)
        for opt in options:
            self._menu.add_command(label=opt, command=lambda o=opt: self._pick(o))
        self._btn = RoundedButton(self, self._label_text(), self._open,
                                  width=width, height=30, bg=CARD,
                                  fg=INK, font=self._font)
        self._btn.pack()
        variable.trace_add('write', lambda *a: self._refresh())

    def _label_text(self):
        return self.var.get() + '  ▾'

    def _open(self):
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + 2
        self._menu.tk_popup(x, y)

    def _pick(self, opt):
        self.var.set(opt)
        self.on_select(opt)

    def _refresh(self):
        self._btn._text = self._label_text()
        self._btn._draw()

# ---------------------------------------------------------------- 圆角勾选框
class RoundedCheck(tk.Canvas):
    def __init__(self, master, value=False, command=None, size=20):
        super().__init__(master, width=size, height=size, bg=master['bg'],
                         highlightthickness=0)
        self.value = value
        self.command = command
        self._size = size
        self._draw()
        self.bind('<Button-1>', self._click)

    def _click(self, e):
        self.value = not self.value
        self._draw()
        if self.command:
            self.command(self.value)

    def _draw(self):
        self.delete('all')
        s = self._size
        if self.value:
            draw_rrect(self, 0, 0, s, s, 5, fill=ACCENT, outline=ACCENT)
            self.create_line(5, 10, 8.5, 14, 15, 6, fill='white', width=2, smooth=True)
        else:
            draw_rrect(self, 0.5, 0.5, s - 1, s - 1, 5, fill=CARD, outline=CHK_LINE, width=1.5)

# ---------------------------------------------------------------- 圆角卡片
class RoundedCard(tk.Canvas):
    def __init__(self, master, on_click=None, radius=14):
        super().__init__(master, bg=BG, highlightthickness=0)
        self._radius = radius
        self.on_click = on_click
        self.content = tk.Frame(self, bg=CARD)
        self._ch = 0
        self._last = (0, 0)
        self._hover = False
        self._last_hover = False
        self.bind('<Configure>', self._redraw)
        for w in (self, self.content):
            w.bind('<Enter>', self._on_enter)
            w.bind('<Leave>', self._on_leave)
            if on_click:
                w.bind('<Button-1>', lambda e: on_click())

    def fit(self):
        self._ch = self.content.winfo_reqheight()
        self._redraw(None)

    def _on_enter(self, _e):
        self._hover = True
        self._redraw(None)

    def _on_leave(self, _e):
        self._hover = False
        self._redraw(None)

    def _redraw(self, e):
        w = self.winfo_width()
        if w <= 1:
            return
        h = self._ch + 18
        if (w, h) == self._last and self._last_hover == self._hover:
            return
        self._last = (w, h)
        self._last_hover = self._hover
        self.config(height=h)
        self.delete('all')
        shadow = '#D6D7DC' if self._hover else '#E6E7E8'
        outline = LINE if not self._hover else '#D8DDE6'
        draw_rrect(self, 2, 5, w - 4, h - 5, self._radius, fill=shadow)
        draw_rrect(self, 0, 0, w - 2, h - 2, self._radius, fill=CARD, outline=outline, width=1)
        self.content.place(x=12, y=9, width=w - 24, height=self._ch)

# ---------------------------------------------------------------- 时间工具
FMT_DATE = '%Y-%m-%d'
FMT_SEC = '%Y-%m-%d %H:%M:%S'
FMT_MIN = '%Y-%m-%d %H:%M'

def parse_dt(s):
    if not s:
        return None
    for fmt in (FMT_SEC, FMT_MIN, '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M', FMT_DATE):
        try:
            return datetime.strptime(s.strip(), fmt)
        except (ValueError, TypeError):
            continue
    return None

def fmt_short(dt):
    return dt.strftime('%m-%d %H:%M') if dt else ''

# ---------------------------------------------------------------- Markdown
_MD_INLINE = re.compile(r'(\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`\n]+`|\[[^\]\n]+\]\([^)\n]+\))')


def _md_inline_plain(token):
    if token.startswith('**') and token.endswith('**'):
        return token[2:-2]
    if token.startswith('`') and token.endswith('`'):
        return token[1:-1]
    if token.startswith('['):
        m = re.match(r'\[([^\]]+)\]\(([^)]+)\)', token)
        return m.group(1) if m else token
    if token.startswith('*') and token.endswith('*'):
        return token[1:-1]
    return token


def md_to_plain(s):
    """去掉 Markdown 标记，生成用于列表摘要的纯文本。"""
    if not s:
        return ''
    out = []
    in_code = False
    for raw in str(s).splitlines():
        line = raw.rstrip()
        if line.strip().startswith('```'):
            in_code = not in_code
            continue
        if in_code:
            out.append(line)
            continue
        if re.fullmatch(r'\s*([-*_])(\s*\1){2,}\s*', line):
            continue
        line = re.sub(r'^\s{0,3}#{1,6}\s+', '', line)
        line = re.sub(r'^\s{0,3}>\s?', '', line)
        line = re.sub(r'^\s*(?:[-*+]|\d+\.)\s+', '', line)
        line = _MD_INLINE.sub(lambda m: _md_inline_plain(m.group(0)), line)
        out.append(line)
    return '\n'.join(out)


def _md_insert_inline(widget, line):
    pos = 0
    for m in _MD_INLINE.finditer(line):
        if m.start() > pos:
            widget.insert('end', line[pos:m.start()])
        token = m.group(0)
        if token.startswith('**'):
            widget.insert('end', token[2:-2], 'md_bold')
        elif token.startswith('`'):
            widget.insert('end', token[1:-1], 'md_code')
        elif token.startswith('['):
            mm = re.match(r'\[([^\]]+)\]\(([^)]+)\)', token)
            widget.insert('end', mm.group(1) if mm else token, 'md_link')
        else:
            widget.insert('end', token[1:-1], 'md_italic')
        pos = m.end()
    if pos < len(line):
        widget.insert('end', line[pos:])


def render_markdown(widget, md):
    """把 Markdown 渲染进 tk.Text（详情页备注框与放大窗口预览共用）。"""
    saved_view = widget.yview()
    widget.configure(state='normal')
    widget.delete('1.0', 'end')
    tags = (
        ('md_h1', dict(font=(FONT_TITLE, 17, 'bold'), spacing1=10, spacing3=5)),
        ('md_h2', dict(font=(FONT_TITLE, 15, 'bold'), spacing1=8, spacing3=4)),
        ('md_h3', dict(font=(FONT_TITLE, 13, 'bold'), spacing1=6, spacing3=3)),
        ('md_h4', dict(font=(FONT, 12, 'bold'), spacing1=6, spacing3=3)),
        ('md_h5', dict(font=(FONT, 11, 'bold'), spacing1=4, spacing3=2)),
        ('md_h6', dict(font=(FONT, 11, 'bold'), spacing1=4, spacing3=2)),
        ('md_bold', dict(font=(FONT, 11, 'bold'))),
        ('md_italic', dict(font=(FONT, 11, 'italic'))),
        ('md_code', dict(font=('Consolas', 10), foreground='#D14', background='#EFEFF4')),
        ('md_codeblock', dict(font=('Consolas', 10), background='#F2F2F7',
                              lmargin1=14, lmargin2=14, spacing1=4, spacing3=4)),
        ('md_quote', dict(foreground=SUB, lmargin1=14)),
        ('md_hr', dict(foreground=LINE)),
        ('md_list', dict(lmargin1=20, lmargin2=20)),
        ('md_link', dict(foreground=ACCENT, underline=1)),
    )
    for name, kw in tags:
        widget.tag_configure(name, **kw)

    in_code = False
    code_lines = []
    for raw in (md or '').splitlines():
        line = raw.rstrip()
        if line.strip().startswith('```'):
            if in_code:
                widget.insert('end', '\n'.join(code_lines) + '\n', 'md_codeblock')
                code_lines = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_lines.append(line)
            continue
        if not line.strip():
            widget.insert('end', '\n')
            continue
        m = re.match(r'^(#{1,6})\s+(.*)$', line)
        if m:
            widget.insert('end', m.group(2) + '\n', 'md_h' + str(len(m.group(1))))
            continue
        if re.fullmatch(r'\s*([-*_])(\s*\1){2,}\s*', line):
            widget.insert('end', '─' * 28 + '\n', 'md_hr')
            continue
        m = re.match(r'^\s*>\s?(.*)$', line)
        if m:
            widget.insert('end', '▌ ' + m.group(1) + '\n', 'md_quote')
            continue
        m = re.match(r'^(\s*)([-*+]|\d+\.)\s+(.*)$', line)
        if m:
            indent = '    ' * (len(m.group(1)) // 2)
            mark = '• ' if m.group(2) in ('-', '*', '+') else m.group(2) + ' '
            widget.insert('end', indent, 'md_list')
            _md_insert_inline(widget, mark + m.group(3))
            widget.insert('end', '\n')
            continue
        _md_insert_inline(widget, line)
        widget.insert('end', '\n')
    if in_code and code_lines:
        widget.insert('end', '\n'.join(code_lines) + '\n', 'md_codeblock')
    widget.configure(state='disabled')
    widget.yview_moveto(saved_view[0])

# ---------------------------------------------------------------- 持久化
def default_data():
    return {'todos': [], 'sort': {'field': 'due', 'desc': False}, 'filter': 'all',
            'priorities': copy.deepcopy(DEFAULT_PRIORITIES), 'tags': [],
            'default_due': copy.deepcopy(DEFAULT_DUE_RULE),
            'remind_minutes': DEFAULT_REMIND_MIN,
            'reminded': {}, 'window_geom': {}}

def _backup_corrupt_data():
    """数据文件损坏时先备份原文件，再重置，避免无声丢数据。"""
    try:
        if os.path.exists(DATA_FILE):
            ts = datetime.now().strftime('%Y%m%d_%H%M%S')
            shutil.copy2(DATA_FILE, DATA_FILE + f'.bak.{ts}')
    except OSError:
        pass

def load_data():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get('todos'), list):
                d.setdefault('priorities', copy.deepcopy(DEFAULT_PRIORITIES))
                d.setdefault('tags', [])
                if not isinstance(d.get('reminded'), dict):
                    d['reminded'] = {}
                if not isinstance(d.get('window_geom'), dict):
                    d['window_geom'] = {}
                d['default_due'] = normalize_default_due(d.get('default_due'))
                if not isinstance(d['default_due'], dict):
                    d['default_due'] = copy.deepcopy(DEFAULT_DUE_RULE)
                # 旧数据没有该字段时回退默认提醒分钟数
                d['remind_minutes'] = normalize_remind_minutes(d.get('remind_minutes'))
                return d
        except Exception:
            _backup_corrupt_data()
    return default_data()

def save_data(data):
    tmp = DATA_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)

# ---- 图片孤儿回收：未被任何待办引用的图片文件会被清理 ----
IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp'}
# 应用自带资源，不参与回收
RESOURCE_FILES = {'logo.png'}

def collect_referenced_images(data):
    refs = set()
    for t in data.get('todos', []):
        for name in t.get('images', []) or []:
            if name:
                refs.add(os.path.basename(name))
    return refs

def sweep_orphan_images(data):
    """删除图片目录中已无任何待办引用的图片，避免冗余占用空间。"""
    if not os.path.isdir(IMAGES_DIR):
        return
    refs = collect_referenced_images(data)
    for fn in os.listdir(IMAGES_DIR):
        if fn in RESOURCE_FILES:
            continue
        if os.path.splitext(fn)[1].lower() not in IMAGE_EXTS:
            continue
        if fn in refs:
            continue
        try:
            os.remove(os.path.join(IMAGES_DIR, fn))
        except OSError:
            pass

# ---- 图片压缩 ----
MAX_IMG_EDGE = 1280      # 长边最大像素
JPEG_QUALITY = 85        # JPEG 保存质量

def save_source_image(src_path):
    """外部图片压缩长边后存入目录。返回 (文件名, 是否新写入)。"""
    ext = os.path.splitext(src_path)[1].lower() or '.png'
    name = uuid.uuid4().hex + ext
    dest = os.path.join(IMAGES_DIR, name)
    if HAS_PIL:
        try:
            im = Image.open(src_path)
            if im.mode in ('P', 'LA'):
                im = im.convert('RGBA')
            im.thumbnail((MAX_IMG_EDGE, MAX_IMG_EDGE), Image.LANCZOS)
            if ext in ('.jpg', '.jpeg'):
                im = im.convert('RGB')
                im.save(dest, quality=JPEG_QUALITY)
            else:
                im.save(dest)
            return name, True
        except Exception:
            pass
    shutil.copyfile(src_path, dest)
    return name, True

def save_pil_image(im):
    """保存剪贴板位图，压缩长边后落盘，返回文件名。"""
    name = uuid.uuid4().hex + '.png'
    dest = os.path.join(IMAGES_DIR, name)
    if HAS_PIL:
        if im.mode in ('P', 'LA'):
            im = im.convert('RGBA')
        im.thumbnail((MAX_IMG_EDGE, MAX_IMG_EDGE), Image.LANCZOS)
        im.save(dest)
    return name

# ---------------------------------------------------------------- 时间滚轮与组合选择器
class _WheelCol(tk.Frame):
    """单列竖排滚轮选择（时/分/秒）。"""
    def __init__(self, master, count, current, width=54):
        super().__init__(master, bg=CARD)
        self._count = count
        self.lb = tk.Listbox(self, width=4, height=7, justify='center', relief='flat', bd=0,
                             bg=CARD, fg=INK, font=(FONT, 11), selectmode='single',
                             exportselection=False, highlightthickness=0, activestyle='none',
                             selectbackground=ACCENT, selectforeground='white')
        for i in range(count):
            self.lb.insert('end', f'{i:02d}')
        current = max(0, min(count - 1, current))
        self.lb.selection_set(current)
        self.lb.see(current)
        self.lb.pack()
        self.lb.bind('<MouseWheel>', self._wheel)

    def _wheel(self, e):
        cur = self.lb.curselection()
        cur = cur[0] if cur else 0
        n = (cur - (1 if e.delta > 0 else -1)) % self._count
        self.lb.selection_clear(0, 'end')
        self.lb.selection_set(n)
        self.lb.see(n)

    def get(self):
        sel = self.lb.curselection()
        return sel[0] if sel else 0


class DateTimePopup(tk.Toplevel):
    """日期 + 时间组合选择弹窗：左侧日历，右侧时分秒滚轮。"""
    def __init__(self, master, current, anchor_widget, on_pick):
        super().__init__(master)
        apply_window_icon(self)
        self.on_pick = on_pick
        self.transient(master)
        self.title('选择时间')
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.grab_set()

        now = datetime.now()
        base = current or now
        self.year, self.month, self.day = base.year, base.month, base.day

        body = tk.Frame(self, bg=CARD)
        body.pack(padx=14, pady=(12, 6))

        # 左侧日历
        left = tk.Frame(body, bg=CARD)
        left.pack(side='left', padx=(0, 16))
        head = tk.Frame(left, bg=CARD)
        head.pack(fill='x', pady=(0, 4))
        RoundedButton(head, '‹', self._prev, width=32, height=28, radius=8,
                      bg=CARD, fg=SUB, font=(FONT, 13, 'bold')).pack(side='left')
        self.title_lbl = tk.Label(head, bg=CARD, fg=INK, font=(FONT, 12, 'bold'))
        self.title_lbl.pack(side='left', expand=True)
        RoundedButton(head, '›', self._next, width=32, height=28, radius=8,
                      bg=CARD, fg=SUB, font=(FONT, 13, 'bold')).pack(side='right')

        weekdays = ['一', '二', '三', '四', '五', '六', '日']
        wf = tk.Frame(left, bg=CARD)
        wf.pack()
        for i, w in enumerate(weekdays):
            tk.Label(wf, text=w, bg=CARD, fg=SUB, width=4, font=(FONT, 9)).grid(row=0, column=i, pady=2)
        self.grid = tk.Frame(left, bg=CARD)
        self.grid.pack(pady=(2, 0))
        self._render_days()

        # 右侧时间滚轮
        right = tk.Frame(body, bg=CARD)
        right.pack(side='left')
        self.w_h = _WheelCol(right, 24, base.hour)
        self.w_h.pack(side='left')
        tk.Label(right, text=':', bg=CARD, fg=INK, font=(FONT, 12, 'bold')).pack(side='left', padx=3)
        self.w_m = _WheelCol(right, 60, base.minute)
        self.w_m.pack(side='left')
        tk.Label(right, text=':', bg=CARD, fg=INK, font=(FONT, 12, 'bold')).pack(side='left', padx=3)
        self.w_s = _WheelCol(right, 60, base.second)
        self.w_s.pack(side='left')

        foot = tk.Frame(self, bg=CARD)
        foot.pack(fill='x', padx=14, pady=(6, 12))
        RoundedButton(foot, '取消', self._cancel, width=72, height=32, bg=SOFT, fg=SUB).pack(side='right', padx=(8, 0))
        RoundedButton(foot, '确定', self._ok, width=72, height=32, bg=ACCENT, fg='white').pack(side='right')

        x = anchor_widget.winfo_rootx()
        y = anchor_widget.winfo_rooty() + anchor_widget.winfo_height() + 4
        self.geometry(f'+{x}+{y}')
        self.bind('<Escape>', lambda e: self.destroy())

    def _prev(self):
        self.month -= 1
        if self.month < 1:
            self.month, self.year = 12, self.year - 1
        self._render_days()

    def _next(self):
        self.month += 1
        if self.month > 12:
            self.month, self.year = 1, self.year + 1
        self._render_days()

    def _render_days(self):
        self.title_lbl.config(text=f'{self.year} 年 {self.month} 月')
        for w in self.grid.winfo_children():
            w.destroy()
        days = calendar.monthrange(self.year, self.month)[1]
        self.day = min(self.day, days)
        first = datetime(self.year, self.month, 1)
        offset = first.weekday()
        today = datetime.now()
        cells = [None] * offset + [datetime(self.year, self.month, d) for d in range(1, days + 1)]
        while len(cells) % 7 != 0:
            cells.append(None)
        for idx, dt in enumerate(cells):
            r, c = divmod(idx, 7)
            if dt is None:
                tk.Label(self.grid, text='', bg=CARD, width=4).grid(row=r, column=c, padx=1, pady=1)
                continue
            selected = dt.day == self.day and dt.month == self.month and dt.year == self.year
            is_today = dt.date() == today.date()
            cell = tk.Canvas(self.grid, width=34, height=30, bg=CARD, highlightthickness=0)
            cell.grid(row=r, column=c, padx=1, pady=1)
            bg = ACCENT if selected else CARD
            fg = 'white' if selected else INK
            outline = ACCENT if is_today and not selected else ''
            draw_rrect(cell, 1, 1, 32, 28, 7, fill=bg, outline=outline, width=1.5)
            cell.create_text(17, 15, text=str(dt.day), fill=fg, font=(FONT, 10))
            cell.bind('<Button-1>', lambda e, d=dt: self._pick_day(d))

    def _pick_day(self, dt):
        self.year, self.month, self.day = dt.year, dt.month, dt.day
        self._render_days()

    def _ok(self):
        try:
            dt = datetime(self.year, self.month, self.day,
                          self.w_h.get(), self.w_m.get(), self.w_s.get())
        except ValueError:
            return
        self.on_pick(dt)
        self.destroy()

    def _cancel(self):
        self.destroy()


class TimePopup(tk.Toplevel):
    """纯时分秒选择弹窗，回调 on_pick('HH:MM:SS')。"""
    def __init__(self, master, current, anchor_widget, on_pick):
        super().__init__(master)
        apply_window_icon(self)
        self.on_pick = on_pick
        self.transient(master)
        self.title('选择时间')
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.grab_set()

        t = parse_time(current) or parse_time(datetime.now().strftime('%H:%M:%S'))
        h, m, s = (int(x) for x in t.split(':'))

        body = tk.Frame(self, bg=CARD)
        body.pack(padx=16, pady=(14, 8))
        self.w_h = _WheelCol(body, 24, h)
        self.w_h.pack(side='left')
        tk.Label(body, text=':', bg=CARD, fg=INK, font=(FONT, 12, 'bold')).pack(side='left', padx=3)
        self.w_m = _WheelCol(body, 60, m)
        self.w_m.pack(side='left')
        tk.Label(body, text=':', bg=CARD, fg=INK, font=(FONT, 12, 'bold')).pack(side='left', padx=3)
        self.w_s = _WheelCol(body, 60, s)
        self.w_s.pack(side='left')

        foot = tk.Frame(self, bg=CARD)
        foot.pack(fill='x', padx=16, pady=(4, 12))
        RoundedButton(foot, '取消', self.destroy, width=72, height=32,
                      bg=SOFT, fg=SUB).pack(side='right', padx=(8, 0))
        RoundedButton(foot, '确定', self._ok, width=72, height=32,
                      bg=ACCENT, fg='white').pack(side='right')

        x = anchor_widget.winfo_rootx()
        y = anchor_widget.winfo_rooty() + anchor_widget.winfo_height() + 4
        self.geometry(f'+{x}+{y}')
        self.bind('<Escape>', lambda e: self.destroy())

    def _ok(self):
        self.on_pick(f'{self.w_h.get():02d}:{self.w_m.get():02d}:{self.w_s.get():02d}')
        self.destroy()

# ---------------------------------------------------------------- Markdown 放大编辑器
class MarkdownEditor(tk.Toplevel):
    """备注放大编辑器：左侧源码，右侧实时预览。"""
    def __init__(self, master, text, on_save):
        super().__init__(master)
        apply_window_icon(self)
        self.on_save = on_save
        self._preview_job = None
        self._closed = False
        self.title('编辑备注 · Markdown')
        self.configure(bg=BG)
        self.transient(master)
        self.resizable(True, True)
        ew, eh = 920, 332
        try:
            master.update_idletasks()
            mx, my = master.winfo_x(), master.winfo_y()
            mw, mh = master.winfo_width(), master.winfo_height()
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            x = max(0, min(max(0, mx + (mw - ew) // 2), max(0, sw - ew - 10)))
            y = max(0, min(max(0, my + (mh - eh) // 2), max(0, sh - eh - 48)))
            self.geometry(f'{ew}x{eh}+{x}+{y}')
        except Exception:
            self.geometry(f'{ew}x{eh}')
        self.minsize(640, 260)

        tk.Label(self, text='支持 # 标题、**粗体**、*斜体*、`行内代码`、代码块、列表、引用、链接',
                 bg=BG, fg=SUB, font=(FONT, 9), anchor='w').pack(fill='x', padx=16, pady=(12, 4))

        body = tk.Frame(self, bg=BG)
        body.pack(fill='both', expand=True, padx=14, pady=(4, 12))
        # 可拖拽分隔条：左右等宽起步，两侧各有最小宽度，避免预览被挤没
        self.paned = tk.PanedWindow(body, orient='horizontal', sashwidth=8,
                                    sashrelief='flat', bg=LINE, opaqueresize=True)
        self.paned.pack(fill='both', expand=True)
        left = tk.Frame(self.paned, bg=CARD, highlightthickness=1, highlightbackground=LINE)
        right = tk.Frame(self.paned, bg=CARD, highlightthickness=1, highlightbackground=LINE)
        self.paned.add(left, minsize=240, stretch='always')
        self.paned.add(right, minsize=240, stretch='always')
        self._sash_set = False
        self.paned.bind('<Configure>', self._center_sash)
        for parent, caption in ((left, 'Markdown 源码'), (right, '预览')):
            tk.Label(parent, text=caption, bg=CARD, fg=SUB, font=(FONT, 10),
                     anchor='w').pack(fill='x', padx=10, pady=(8, 4))

        self.src = tk.Text(left, font=(FONT, 11), bg=CARD, fg=INK, relief='flat', bd=0,
                           wrap='word', highlightthickness=0, padx=10, pady=6,
                           undo=True, maxundo=-1)
        enable_undo(self.src)
        self.src.pack(side='left', fill='both', expand=True)
        self.preview = tk.Text(right, font=(FONT, 11), bg=CARD, fg=INK, relief='flat', bd=0,
                               wrap='word', highlightthickness=0, padx=10, pady=6)
        self.preview.pack(side='left', fill='both', expand=True)

        self.src_vsb = ttk.Scrollbar(left, orient='vertical', command=self.src.yview,
                                     style='Light.Vertical.TScrollbar')
        self.src_vsb.pack(side='right', fill='y')
        self.src.configure(yscrollcommand=self.src_vsb.set)
        self.preview_vsb = ttk.Scrollbar(right, orient='vertical', command=self.preview.yview,
                                         style='Light.Vertical.TScrollbar')
        self.preview_vsb.pack(side='right', fill='y')
        self.preview.configure(yscrollcommand=self.preview_vsb.set)

        self.src.insert('1.0', text or '')
        reset_undo(self.src)   # 初始内容不进入撤销栈
        self.src.bind('<KeyRelease>', self._on_change)
        self.src.bind('<MouseWheel>', self._src_wheel)
        self.preview.bind('<MouseWheel>', self._preview_wheel)

        # 关闭窗口即保存，不再需要底部“保存/取消”按钮
        self.protocol('WM_DELETE_WINDOW', self._close)
        self._render()

    def _center_sash(self, _e=None):
        if self._sash_set:
            return
        try:
            w = self.paned.winfo_width()
            if w > 480:
                self.paned.sash_place(0, self._sash_x(w), 0)
                # 初始布局期间宽度还会变化，稍后按最终宽度再校准一次
                self.after(120, self._settle_sash)
        except Exception:
            pass

    @staticmethod
    def _sash_x(width):
        return max(240, min(int(width * 0.7), width - 240))

    def _settle_sash(self):
        if self._sash_set:
            return
        try:
            w = self.paned.winfo_width()
            self.paned.sash_place(0, self._sash_x(w), 0)
            self._sash_set = True
        except Exception:
            pass

    def _src_wheel(self, e):
        self.src.yview_scroll(int(-e.delta / 120), 'units')
        return 'break'

    def _preview_wheel(self, e):
        self.preview.yview_scroll(int(-e.delta / 120), 'units')
        return 'break'

    def _on_change(self, _e=None):
        if self._preview_job is not None:
            try:
                self.after_cancel(self._preview_job)
            except Exception:
                pass
        self._preview_job = self.after(120, self._render)

    def _render(self):
        self._preview_job = None
        render_markdown(self.preview, self.src.get('1.0', 'end-1c'))

    def _close(self):
        """关闭编辑窗口时自动保存源码，并防止重复触发。"""
        if self._closed:
            return
        self._closed = True
        if self._preview_job is not None:
            try:
                self.after_cancel(self._preview_job)
            except Exception:
                pass
            self._preview_job = None
        self.on_save(self.src.get('1.0', 'end').strip())
        self.destroy()

# ---------------------------------------------------------------- 备注放大按钮图标
_EXPAND_ICON = None

def _note_expand_icon(size=20):
    """加载项目根目录的 最大化.png（透明底黑色图标）并缩放缓存；失败回退字符图标。"""
    global _EXPAND_ICON
    if _EXPAND_ICON is not None or not HAS_PIL:
        return _EXPAND_ICON
    try:
        im = Image.open(resource_path('最大化.png')).convert('RGBA')
        _EXPAND_ICON = ImageTk.PhotoImage(im.resize((size, size), Image.LANCZOS))
    except Exception:
        _EXPAND_ICON = None
    return _EXPAND_ICON

# ---------------------------------------------------------------- 编辑卡
class TodoEditor(tk.Toplevel):
    def __init__(self, master, app, todo, is_new=False):
        super().__init__(master)
        apply_window_icon(self)
        self.app = app
        self._editor_key = todo.get('id') or id(todo)
        self.todo = todo
        self.is_new = is_new
        self.images = list(todo.get('images', []))
        self.tags = list(todo.get('tags', []) or [])
        self._thumbs = []
        self._prio_btns = {}
        self._tag_btns = {}
        self._added_new = set()      # 本次会话新写入目录的图片（取消时回滚）
        self._added_attach = []      # 本次会话新复制的附件相对路径（取消时回滚）
        self._saved = False

        self.title('新建待办' if is_new else '编辑待办')
        self.configure(bg=BG)
        self.resizable(True, True)
        self.transient(master)
        ew, eh = 480, 700
        try:
            master.update_idletasks()
            mx, my = master.winfo_x(), master.winfo_y()
            mw, mh = master.winfo_width(), master.winfo_height()
            x = max(0, mx + (mw - ew) // 2)
            y = max(0, my + (mh - eh) // 2)
            self.geometry(f'{ew}x{eh}+{x}+{y}')
        except Exception:
            self.geometry(f'{ew}x{eh}')
        self.minsize(440, 620)
        saved_geom = read_geom(self.app.data, 'editor', self.winfo_screenwidth(),
                               self.winfo_screenheight())
        if saved_geom:
            self.geometry(saved_geom)

        if is_new:
            now = datetime.now()
            todo['start'] = now.strftime(FMT_SEC)
            todo['due'] = due_from_rule(self.app.data.get('default_due'))

        self.attachments = list(todo.get('attachments', []))

        # ---- 底部固定按钮栏 ----
        bottom = tk.Frame(self, bg=BG)
        bottom.pack(side='bottom', fill='x', pady=12)
        if not is_new:
            RoundedButton(bottom, '删除', self.delete_todo, width=86, height=36, radius=8,
                         bg=CARD, fg=WARN, hover=SOFT).pack(side='left', padx=(18, 0))
        RoundedButton(bottom, '取消', self._on_close, width=86, height=36, radius=10,
                      bg=SOFT, fg=SUB, hover='#E8E8ED').pack(side='right', padx=(8, 18))
        RoundedButton(bottom, '保存', self.save, width=86, height=36, radius=8,
                      bg=ACCENT, fg='white', bold=True, hover=ACCENT_H).pack(side='right')

        # ---- 可滚动表单区 ----
        outer = tk.Frame(self, bg=BG)
        outer.pack(side='top', fill='both', expand=True)
        self.scroll_cv, form, _vsb = make_scroll(outer)
        self._form_bg_img = None
        self.scroll_cv.bind('<Configure>', self._paint_form_bg, add='+')

        row = 0
        # 标题（右侧显示只读的最近更新时间）
        title_head = tk.Frame(form, bg=BG)
        title_head.grid(row=row, column=0, sticky='w', padx=18, pady=(16, 4))
        tk.Label(title_head, text='标题', bg=BG, fg=SUB, font=(FONT, 10)).pack(side='left')
        shown_updated = todo.get('updated') or todo.get('created') or '—'
        tk.Label(title_head, text=f'[更新时间：{shown_updated}]',
                 bg=BG, fg='#a1c3de', font=(FONT, 10)).pack(side='left', padx=(10, 0))
        row += 1
        self.title_var = tk.StringVar(value=todo.get('title', ''))
        RoundedEntry(form, width=432, height=36, textvariable=self.title_var,
                     font=(FONT, 12)).grid(row=row, column=0, padx=18, sticky='ew', pady=(0, 8))
        row += 1

        # 开始时间
        self._start_dt = parse_dt(todo.get('start', ''))
        self.start_var = tk.StringVar(value=self._start_dt.strftime(FMT_SEC) if self._start_dt else '')
        tk.Label(form, text='开始时间', bg=BG, fg=SUB, font=(FONT, 10)).grid(
            row=row, column=0, sticky='w', padx=18, pady=(4, 4))
        row += 1
        f1 = tk.Frame(form, bg=BG)
        f1.grid(row=row, column=0, sticky='ew', padx=18, pady=(0, 8))
        self.start_box = RoundedEntry(f1, width=200, height=32, textvariable=self.start_var, font=(FONT, 11))
        self.start_box.pack(side='left')
        RoundedButton(f1, '📅', lambda: self._open_dt(self._start_dt, self.start_box, self._on_start_pick),
                      width=38, height=32, radius=8, bg=ACCENT_L, fg=ACCENT,
                      font=(FONT, 12)).pack(side='left', padx=(8, 0))
        row += 1

        # 截止时间
        self._due_dt = parse_dt(todo.get('due', ''))
        self.due_var = tk.StringVar(value=self._due_dt.strftime(FMT_SEC) if self._due_dt else '')
        tk.Label(form, text='截止时间', bg=BG, fg=SUB, font=(FONT, 10)).grid(
            row=row, column=0, sticky='w', padx=18, pady=(4, 4))
        row += 1
        f2 = tk.Frame(form, bg=BG)
        f2.grid(row=row, column=0, sticky='ew', padx=18, pady=(0, 8))
        self.due_box = RoundedEntry(f2, width=200, height=32, textvariable=self.due_var, font=(FONT, 11))
        self.due_box.pack(side='left')
        RoundedButton(f2, '📅', lambda: self._open_dt(self._due_dt, self.due_box, self._on_due_pick),
                      width=38, height=32, radius=8, bg=ACCENT_L, fg=ACCENT,
                      font=(FONT, 12)).pack(side='left', padx=(8, 0))
        row += 1

        # 提醒方式单选：默认提醒（30 分钟） / 自定义（设置页的分钟数）
        remind_min = normalize_remind_minutes(self.app.data.get('remind_minutes'))
        tk.Label(form, text='截止提醒', bg=BG, fg=SUB, font=(FONT, 10)).grid(
            row=row, column=0, sticky='w', padx=18, pady=(4, 4))
        row += 1
        rf = tk.Frame(form, bg=BG)
        rf.grid(row=row, column=0, sticky='w', padx=18, pady=(0, 8))
        self.custom_remind_var = tk.IntVar(value=1 if todo.get('custom_remind') else 0)
        tk.Radiobutton(rf, text=f'默认（截止前 {DEFAULT_REMIND_MIN} 分钟）', variable=self.custom_remind_var,
                       value=0, bg=BG, fg=INK, selectcolor=CARD, activebackground=BG,
                       highlightthickness=0, font=(FONT, 10)).pack(side='left')
        tk.Radiobutton(rf, text=f'自定义（截止前 {remind_min} 分钟）', variable=self.custom_remind_var,
                       value=1, bg=BG, fg=INK, selectcolor=CARD, activebackground=BG,
                       highlightthickness=0, font=(FONT, 10)).pack(side='left', padx=(14, 0))
        row += 1

        # 优先级
        tk.Label(form, text='优先级', bg=BG, fg=SUB, font=(FONT, 10)).grid(
            row=row, column=0, sticky='w', padx=18, pady=(4, 4))
        row += 1
        self.prio_var = tk.StringVar(value=todo.get('priority', 'normal'))
        pf = tk.Frame(form, bg=BG)
        pf.grid(row=row, column=0, sticky='w', padx=18, pady=(0, 8))
        for p in self.app.data.get('priorities', DEFAULT_PRIORITIES):
            key, label = p['id'], p['label']
            b = RoundedButton(pf, label, lambda k=key: self._set_prio(k),
                              width=86, height=34, radius=8, bg=CARD, fg=SUB)
            b.pack(side='left', padx=(0, 10))
            self._prio_btns[key] = b
        self._set_prio(self.prio_var.get())
        row += 1

        # 标签（多选）：标题与添加入口同一行，下方行只放已选胶囊
        tag_head = tk.Frame(form, bg=BG)
        tag_head.grid(row=row, column=0, sticky='w', padx=18, pady=(4, 4))
        tk.Label(tag_head, text='标签', bg=BG, fg=SUB, font=(FONT, 10)).pack(side='left')
        self.add_tag_btn = RoundedButton(tag_head, '＋ 添加标签', self._open_tag_menu,
                                          width=104, height=28, radius=15, bg=CARD, fg=ACCENT)
        self.add_tag_btn.pack(side='left', padx=(10, 0))
        row += 1
        self.tag_frame = tk.Frame(form, bg=BG)
        self._tag_row = row
        self.tag_frame.grid(row=row, column=0, sticky='w', padx=18, pady=(0, 8))
        self._refresh_tag_btns()
        row += 1

        # 备注：默认显示与放大窗口一致的渲染预览，点击框内进入源码编辑，失焦恢复预览
        tk.Label(form, text='备注（Markdown 预览 · 点击框内可编辑）', bg=BG, fg=SUB, font=(FONT, 10)).grid(
            row=row, column=0, sticky='w', padx=18, pady=(4, 4))
        row += 1
        note_wrap = tk.Frame(form, bg=CARD, highlightthickness=1, highlightbackground=LINE, height=96)
        note_wrap.grid(row=row, column=0, padx=18, sticky='ew', pady=(0, 8))
        self.note_wrap = note_wrap
        self._note_md = todo.get('note', '')
        self._note_editing = False
        self.note = tk.Text(note_wrap, height=4, width=36, font=(FONT, 11), relief='flat', bd=0,
                            bg=CARD, fg=INK, wrap='word', highlightthickness=0,
                            undo=True, maxundo=-1)
        enable_undo(self.note)
        self.note.pack(side='left', fill='both', expand=True, padx=(8, 0), pady=8)
        self.note_vsb = ttk.Scrollbar(note_wrap, orient='vertical', command=self.note.yview,
                                      style='Light.Vertical.TScrollbar')
        render_markdown(self.note, self._note_md)
        reset_undo(self.note)

        # 右上角放大按钮：鼠标聚焦/悬停备注框时显示，点击打开 Markdown 大窗口
        icon = _note_expand_icon()
        if icon is not None:
            self.note_expand = tk.Label(note_wrap, image=icon, bg=CARD,
                                        bd=0, highlightthickness=0,
                                        padx=4, pady=4, cursor='hand2')
            self.note_expand._icon = icon
        else:
            self.note_expand = tk.Label(note_wrap, text='⤢', bg=CARD, fg=INK,
                                        font=(FONT, 12, 'bold'), width=2, cursor='hand2')
        self.note_expand.bind('<Button-1>', lambda e: self._open_markdown_editor())
        self.note_expand.place_forget()

        def _note_sync(*_):
            self.note.update_idletasks()
            disp = self.note.count('1.0', 'end-1c', 'displaylines')
            disp = disp[0] if disp else 0
            if disp > 4:
                self.note_vsb.pack(side='right', fill='y')
                self.note.configure(yscrollcommand=self.note_vsb.set)
            else:
                self.note_vsb.pack_forget()
                self.note.configure(yscrollcommand='')
        self._note_sync = _note_sync
        self.note.bind('<Configure>', self._note_sync)
        self.note.bind('<Button-1>', self._on_note_click)
        self.note.bind('<KeyRelease>', self._on_note_change)
        self.note.bind('<FocusIn>', self._on_note_focus_in)
        self.note.bind('<FocusOut>', self._on_note_focus_out)
        note_wrap.bind('<Enter>', lambda e: self._show_note_expand())
        note_wrap.bind('<Leave>', lambda e: self._hide_note_expand())

        def _note_wheel(e):
            if self.note_vsb.winfo_manager():
                self.note.yview_scroll(int(-e.delta / 120), 'units')
                return 'break'
        self.note.bind('<MouseWheel>', _note_wheel)
        self._note_sync()
        self.after(120, self._note_sync)
        row += 1

        # 图片
        tk.Label(form, text='图片（点击缩略图放大，点 ✕ 删除）', bg=BG, fg=SUB,
                 font=(FONT, 10)).grid(row=row, column=0, sticky='w', padx=18, pady=(4, 4))
        row += 1
        self.img_frame_row = row
        self.thumbs_frame = tk.Frame(form, bg=BG)
        self.thumbs_frame.grid(row=row, column=0, sticky='ew', padx=18, pady=(0, 4))
        row += 1
        btns = tk.Frame(form, bg=BG)
        btns.grid(row=row, column=0, sticky='w', padx=18, pady=(0, 8))
        RoundedButton(btns, '＋ 添加图片', self.add_images, width=116, height=34, radius=8,
                      bg=ACCENT, fg='white', bold=True, hover=ACCENT_H).pack(side='left')
        RoundedButton(btns, '📋 粘贴图片', self.paste_image, width=116, height=34, radius=8,
                      bg=CARD, fg=INK, hover=SOFT).pack(side='left', padx=(10, 0))
        row += 1

        # 相关文件
        tk.Label(form, text='相关文件（可关联文件或文件夹，点定位在资源管理器中显示）', bg=BG, fg=SUB,
                 font=(FONT, 10)).grid(row=row, column=0, sticky='w', padx=18, pady=(8, 4))
        row += 1
        self.af = tk.Frame(form, bg=BG)
        self.af.grid(row=row, column=0, sticky='w', padx=18, pady=(0, 6))
        RoundedButton(self.af, '关联文件', self.add_file_attachments, width=100, height=32, radius=8,
                      bg=CARD, fg=INK, hover=SOFT).pack(side='left', padx=(0, 10))
        RoundedButton(self.af, '关联文件夹', self.add_folder_attachment, width=100, height=32, radius=8,
                      bg=CARD, fg=INK, hover=SOFT).pack(side='left')
        row += 1
        self.att_frame_row = row
        self.attach_frame = tk.Frame(form, bg=BG)
        self.attach_frame.grid(row=row, column=0, sticky='ew', padx=18, pady=(0, 8))
        row += 1

        # 完成状态
        self.done_var = tk.BooleanVar(value=bool(todo.get('done')))
        cf = tk.Frame(form, bg=BG)
        cf.grid(row=row, column=0, sticky='w', padx=18, pady=(6, 2))
        self.done_chk = RoundedCheck(cf, value=self.done_var.get(), command=self._toggle_done)
        self.done_chk.pack(side='left')
        tk.Label(cf, text='标记为已完成', bg=BG, fg=INK, font=(FONT, 11)).pack(side='left', padx=(8, 12))
        row += 1

        # 完成时间（可自行编辑）
        self.completed_at = todo.get('completed_at') or None
        self._comp_dt = parse_dt(self.completed_at or '')
        self.comp_var = tk.StringVar(value=self._comp_dt.strftime(FMT_SEC) if self._comp_dt else '')
        tk.Label(form, text='完成时间', bg=BG, fg=SUB, font=(FONT, 10)).grid(
            row=row, column=0, sticky='w', padx=18, pady=(4, 4))
        row += 1
        cf2 = tk.Frame(form, bg=BG)
        cf2.grid(row=row, column=0, sticky='w', padx=18, pady=(0, 8))
        self.comp_box = RoundedEntry(cf2, width=200, height=32, textvariable=self.comp_var, font=(FONT, 11))
        self.comp_box.pack(side='left')
        self.comp_btn = RoundedButton(cf2, '📅', self._open_comp,
                                      width=38, height=32, radius=8, bg=ACCENT_L, fg=ACCENT,
                                      font=(FONT, 12))
        self.comp_btn.pack(side='left', padx=(8, 0))
        row += 1
        self._set_comp_enabled(self.done_var.get())

        form.grid_columnconfigure(0, weight=1)
        self.refresh_thumbs()
        self.refresh_attachments()
        self.protocol('WM_DELETE_WINDOW', self._on_close)
        self.bind('<Control-v>', self._on_ctrl_v)
        self.bind('<Control-V>', self._on_ctrl_v)

        # 编辑在副本上进行；保存时与基线比对，避免多窗口/主列表改动被静默覆盖
        self.todo = copy.deepcopy(todo)
        self._baseline = copy.deepcopy(todo)
        self._initial_form = self._form_state()
        self.app._editors[self._editor_key] = self

    def _on_ctrl_v(self, _e):
        # 焦点在输入框/下拉框时照常粘贴文本，其余位置按粘贴图片处理
        w = self.focus_get()
        if isinstance(w, (tk.Entry, tk.Text, ttk.Combobox)):
            return
        self.paste_image()

    def _sync_note(self):
        """编辑中同步源码文本。"""
        if self._note_editing:
            self._note_md = self.note.get('1.0', 'end').strip()
            self._note_sync()

    def _begin_note_edit(self):
        """点击备注框进入源码编辑。"""
        if self._note_editing:
            return
        self._note_editing = True
        self.note.configure(state='normal')
        self.note.delete('1.0', 'end')
        self.note.insert('1.0', self._note_md)
        reset_undo(self.note)
        self._note_sync()

    def _end_note_edit(self):
        """失焦后恢复为与放大窗口一致的渲染预览。"""
        if not self._note_editing:
            return
        self._note_md = self.note.get('1.0', 'end').strip()
        render_markdown(self.note, self._note_md)
        reset_undo(self.note)
        self._note_editing = False
        self._note_sync()

    def _on_note_change(self, _e=None):
        self._sync_note()

    def _on_note_click(self, _e=None):
        self._begin_note_edit()
        try:
            self.note.focus_set()
        except Exception:
            pass
        self._show_note_expand()

    def _note_pointer_inside(self):
        try:
            x, y = self.winfo_pointerxy()
            w = self.note_wrap.winfo_containing(x, y)
            if w is None:
                return False
            base = str(self.note_wrap)
            return str(w) == base or str(w).startswith(base + '.')
        except Exception:
            return False

    def _show_note_expand(self):
        self.note_expand.place(relx=1.0, rely=0.0, x=-7, y=5, anchor='ne')

    def _hide_note_expand(self):
        def _hide():
            if self._note_editing:
                return
            try:
                if self._note_pointer_inside() or self.focus_get() is self.note_expand:
                    return
            except Exception:
                pass
            self.note_expand.place_forget()
        self.after(120, _hide)

    def _on_note_focus_in(self, _e=None):
        self._begin_note_edit()
        self._show_note_expand()

    def _on_note_focus_out(self, _e=None):
        self._end_note_edit()
        self._hide_note_expand()

    def _open_markdown_editor(self):
        self._sync_note()
        MarkdownEditor(self, self._note_md, self._apply_markdown_note)

    def _apply_markdown_note(self, text):
        self._note_md = text
        if self._note_editing:
            self.note.delete('1.0', 'end')
            self.note.insert('1.0', text)
        else:
            render_markdown(self.note, text)
        reset_undo(self.note)
        self._note_sync()

    def _paint_form_bg(self, e=None):
        c = self.scroll_cv
        w, h = c.winfo_width(), c.winfo_height()
        if w <= 1 or h <= 1 or not HAS_PIL:
            return
        img = _round_gradient(w, h, 0, '#ECECF1', '#F7F7FA')
        self._form_bg_img = ImageTk.PhotoImage(img)
        c.delete('bg')
        c.create_image(0, 0, image=self._form_bg_img, anchor='nw', tags='bg')
        c.tag_lower('bg')

    def _set_prio(self, key):
        self.prio_var.set(key)
        prios = self.app.data.get('priorities', DEFAULT_PRIORITIES)
        sel = prio_by_id(prios, key)
        sel_bg = sel.get('color', ACCENT)
        for k, b in self._prio_btns.items():
            if k == key:
                b._solid = True
                b._normal = sel_bg
                b._hover = sel_bg
                b._fg = 'white'
                b._font = (FONT, 10, 'bold')
                b._draw(sel_bg)
            else:
                b._solid = False
                b._normal = CARD
                b._hover = SOFT
                b._fg = SUB
                b._font = (FONT, 10, 'normal')
                b._draw(CARD)

    def _refresh_tag_btns(self):
        for w in self.tag_frame.winfo_children():
            w.destroy()
        self._tag_btns = {}
        all_tags = self.app.data.get('tags', [])
        chosen = [tag_by_id(all_tags, tid) for tid in self.tags]
        chosen = [t for t in chosen if t]

        # 没有选中标签时收起占位行，下方备注等内容自动上浮；有标签时恢复
        if not chosen:
            self.tag_frame.grid_remove()
        else:
            self.tag_frame.grid(row=self._tag_row, column=0, sticky='w',
                                padx=18, pady=(0, 8))

        for t in chosen:
            tid, label, color = t['id'], t['label'], t.get('color', ACCENT)
            w = max(72, len(label) * 15 + 36)
            b = RoundedButton(self.tag_frame, f'◆ {label}  ✕', lambda k=tid: self._remove_tag(k),
                              width=w, height=30, radius=15, bg=color, fg='white')
            b._solid = True
            b._draw()
            b.pack(side='left', padx=(0, 8))
            self._tag_btns[tid] = b

    def _create_new_tag(self):
        """复用设置页的「添加标签」弹窗；创建后自动挂到当前待办。"""
        def _created(item, is_new):
            self.app.save_and_refresh()
            if item['id'] not in self.tags:
                self.tags.append(item['id'])
            self._refresh_tag_btns()
        open_item_dialog(self, self.app, 'tag', on_commit=_created)

    def _open_tag_menu(self):
        all_tags = self.app.data.get('tags', [])
        if not all_tags:
            # 标签库为空：直接复用设置页的「添加标签」弹窗
            self._create_new_tag()
            return

        menu = tk.Menu(self, tearoff=0, bg=CARD, fg=INK,
                       activebackground=ACCENT_L, activeforeground=INK, borderwidth=0,
                       font=(FONT, 10))
        avail = [t for t in all_tags if t['id'] not in self.tags]
        for t in avail:
            menu.add_command(label=t['label'], command=lambda k=t['id']: self._add_tag(k))
        # 始终保留新建入口：已有标签全部选中时也能继续建第二个、第三个……
        menu.add_separator()
        menu.add_command(label='＋ 新建标签', command=self._create_new_tag)
        self.update_idletasks()
        # 不要用 tag_frame 定位：无选中标签时它被 grid_remove 隐藏，rootx/y 会是 0，
        # 菜单会弹到屏幕左上角。用始终可见的「添加标签」按钮定位。
        anchor = self.add_tag_btn
        menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height() + 4)

    def _add_tag(self, tid):
        if tid not in self.tags:
            self.tags.append(tid)
        self._refresh_tag_btns()

    def _remove_tag(self, tid):
        if tid in self.tags:
            self.tags.remove(tid)
        self._refresh_tag_btns()

    def _open_dt(self, cur, anchor, callback):
        DateTimePopup(self, cur, anchor, callback)

    def _on_start_pick(self, dt):
        self._start_dt = dt
        self.start_var.set(dt.strftime(FMT_SEC))

    def _on_due_pick(self, dt):
        self._due_dt = dt
        self.due_var.set(dt.strftime(FMT_SEC))

    def _toggle_done(self, value):
        self.done_var.set(value)
        if value:
            self._set_comp_enabled(True)
            if not self.completed_at:
                self.completed_at = datetime.now().strftime(FMT_SEC)
            self._fill_completed(self.completed_at)
        else:
            self.completed_at = None
            self._comp_dt = None
            self.comp_var.set('')
            self._set_comp_enabled(False)

    def _fill_completed(self, dt_str):
        dt = parse_dt(dt_str or '')
        self._comp_dt = dt
        self.comp_var.set(dt.strftime(FMT_SEC) if dt else '')

    def _open_comp(self):
        if not self.done_var.get():
            return
        self._open_dt(self._comp_dt, self.comp_box, self._on_comp_pick)

    def _on_comp_pick(self, dt):
        self._comp_dt = dt
        self.comp_var.set(dt.strftime(FMT_SEC))

    def _set_comp_enabled(self, enabled):
        state = 'normal' if enabled else 'disabled'
        self.comp_box.entry.config(state=state)
        self.comp_btn._normal = CARD if enabled else SOFT
        self.comp_btn._fg = SUB if enabled else '#C7C7CC'
        self.comp_btn._draw(self.comp_btn._normal)

    # -- 相关文件 --
    def add_file_attachments(self):
        try:
            self.lift()
            self.focus_force()
            paths = filedialog.askopenfilenames(title='选择要关联的文件（可按住 Ctrl 多选）')
            for p in paths:
                if not p:
                    continue
                rel = copy_attachment(p, 'file')
                self.attachments.append({'type': 'file', 'path': rel,
                                         'name': os.path.basename(p)})
                self._added_attach.append(rel)
            self.refresh_attachments()
        except Exception as e:
            messagebox.showerror('添加文件失败', str(e), parent=self)

    def add_folder_attachment(self):
        try:
            self.lift()
            self.focus_force()
            p = filedialog.askdirectory(title='选择要关联的文件夹')
            if p:
                rel = copy_attachment(p, 'folder')
                self.attachments.append({'type': 'folder', 'path': rel,
                                         'name': os.path.basename(os.path.normpath(p))})
                self._added_attach.append(rel)
            self.refresh_attachments()
        except Exception as e:
            messagebox.showerror('添加文件夹失败', str(e), parent=self)

    def remove_attachment(self, idx):
        self.attachments.pop(idx)
        self.refresh_attachments()

    def locate_attachment(self, item):
        path = attachment_path(item)
        explorer = os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'explorer.exe')

        def _open(params):
            # ShellExecuteW 独立传参，由系统处理空格/中文/引号，避免 /select 回退到文档目录
            ctypes.windll.shell32.ShellExecuteW(None, 'open', explorer, params, None, 1)

        if item['type'] == 'file':
            if os.path.exists(path):
                _open('/select,' + path)
            else:
                messagebox.showwarning('文件不存在', f'找不到文件：\n{path}', parent=self)
        else:
            if os.path.isdir(path):
                _open(path)
            else:
                messagebox.showwarning('文件夹不存在', f'找不到文件夹：\n{path}', parent=self)

    def _sync_img_visibility(self):
        # 空列表时移除缩略图行占位，下方元素实时上浮；有图再放回该行
        if self.images:
            self.thumbs_frame.grid(row=self.img_frame_row, column=0, sticky='ew',
                                   padx=18, pady=(0, 4))
        else:
            self.thumbs_frame.grid_forget()

    def _sync_attach_visibility(self):
        if self.attachments:
            self.attach_frame.grid(row=self.att_frame_row, column=0, sticky='ew',
                                   padx=18, pady=(0, 8))
        else:
            self.attach_frame.grid_forget()

    def refresh_attachments(self):
        for w in self.attach_frame.winfo_children():
            w.destroy()
        for idx, item in enumerate(self.attachments):
            self._render_attach_row(idx, item)
        self._sync_attach_visibility()

    def _render_attach_row(self, idx, item):
        name = item.get('name') or os.path.basename(item['path'].rstrip('\\/')) or item['path']
        row = tk.Frame(self.attach_frame, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        row.pack(fill='x', pady=2)
        icon = '📄' if item['type'] == 'file' else '📁'
        tk.Label(row, text=icon, bg=CARD, fg=SUB, font=(FONT, 11)).pack(side='left', padx=(8, 4))
        tk.Label(row, text=name, bg=CARD, fg=INK, anchor='w', font=(FONT, 10)).pack(
            side='left', fill='x', expand=True, padx=(0, 8))
        RoundedButton(row, '定位', lambda it=item: self.locate_attachment(it), width=56, height=26,
                      radius=6, bg=ACCENT_L, fg=ACCENT, font=(FONT, 9)).pack(side='right', padx=(6, 6))
        RoundedButton(row, '✕', lambda i=idx: self.remove_attachment(i), width=28, height=26, radius=6,
                      bg=SOFT, fg=WARN, font=(FONT, 9)).pack(side='right')

    # -- 图片 --
    def add_images(self):
        types = [('图片文件', '*.png *.jpg *.jpeg *.gif *.bmp *.webp'), ('所有文件', '*.*')]
        paths = filedialog.askopenfilenames(title='选择要插入的图片', filetypes=types)
        if not paths:
            return
        for p in paths:
            try:
                name, is_new = save_source_image(p)
                if name not in self.images:
                    self.images.append(name)
                if is_new:
                    self._added_new.add(name)
            except Exception as e:
                messagebox.showerror('图片添加失败', f'{os.path.basename(p)}：{e}', parent=self)
        self.refresh_thumbs()

    def paste_image(self):
        if not HAS_PIL:
            messagebox.showwarning('无法粘贴', '缺少 Pillow 库，无法处理剪贴板图片', parent=self)
            return
        try:
            clip = ImageGrab.grabclipboard()
        except Exception as e:
            messagebox.showerror('读取剪贴板失败', str(e), parent=self)
            return
        if clip is None:
            messagebox.showinfo('剪贴板为空', '剪贴板里没有图片，可先截图或复制图片', parent=self)
            return
        # 复制的文件（可能含图片）
        if isinstance(clip, list):
            added = 0
            for p in clip:
                ext = os.path.splitext(str(p))[1].lower()
                if ext in ('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp'):
                    try:
                        name, is_new = save_source_image(str(p))
                        if name not in self.images:
                            self.images.append(name)
                        if is_new:
                            self._added_new.add(name)
                        added += 1
                    except Exception as e:
                        messagebox.showerror('图片添加失败', f'{os.path.basename(str(p))}：{e}', parent=self)
            if added:
                self.refresh_thumbs()
            else:
                messagebox.showinfo('无图片文件', '剪贴板中的文件不是支持的图片格式', parent=self)
            return
        # 剪贴板位图
        if isinstance(clip, Image.Image):
            try:
                name = save_pil_image(clip)
                self.images.append(name)
                self._added_new.add(name)
                self.refresh_thumbs()
            except Exception as e:
                messagebox.showerror('图片保存失败', str(e), parent=self)
            return
        messagebox.showinfo('无图片', '剪贴板内容不是图片', parent=self)

    def refresh_thumbs(self):
        for w in self.thumbs_frame.winfo_children():
            w.destroy()
        self._thumbs = []
        for name in self.images:
            path = os.path.join(IMAGES_DIR, name)
            cell = tk.Frame(self.thumbs_frame, bg=CARD, highlightbackground=LINE, highlightthickness=1)
            cell.pack(side='left', padx=(0, 8), pady=4)
            try:
                photo = thumb_image(name, (88, 88)) if HAS_PIL else tk.PhotoImage(file=path)
                if not photo:
                    raise ValueError('empty thumbnail')
                lbl = tk.Label(cell, image=photo, bg=CARD, cursor='hand2')
                lbl.image = photo
                self._thumbs.append(photo)
                lbl.pack(padx=6, pady=6)
                lbl.bind('<Button-1>', lambda e, n=name: self.show_image(n))
            except Exception:
                lbl = tk.Label(cell, text='无法预览', bg=CARD, fg=SUB, width=10, height=5)
                lbl.pack(padx=6, pady=6)
            RoundedButton(cell, '✕', lambda n=name: self.remove_image(n), width=28, height=22,
                          radius=6, bg=SOFT, fg=WARN, font=(FONT, 9)).pack(side='bottom', pady=(0, 4))
        self._sync_img_visibility()

    def remove_image(self, name):
        # 仅从当前待办移除引用；物理文件在保存时由孤儿回收统一清理，
        # 这样取消编辑不会误删，也避免跨待办引用被误删。
        self.images = [x for x in self.images if x != name]
        self.refresh_thumbs()

    def show_image(self, name):
        show_image_window(self, self.app.data, name)

    # -- 保存 / 删除 --
    def save(self):
        title = self.title_var.get().strip()
        if not title:
            messagebox.showwarning('提示', '请填写待办标题', parent=self)
            return

        def parse_field(text):
            t = text.strip()
            if not t:
                return '', True
            dt = parse_dt(t)
            return (dt.strftime(FMT_SEC) if dt else None), bool(dt)

        start, ok_start = parse_field(self.start_var.get())
        due, ok_due = parse_field(self.due_var.get())
        if not ok_start:
            messagebox.showwarning('格式有误', '开始时间格式不正确，应为 2026-11-25 12:00:00（可点 📅 选择）', parent=self)
            return
        if not ok_due:
            messagebox.showwarning('格式有误', '截止时间格式不正确，应为 2026-11-25 12:00:00（可点 📅 选择）', parent=self)
            return

        now_str = datetime.now().strftime(FMT_SEC)
        self.todo['title'] = title
        self.todo['updated'] = now_str
        if self._note_editing:
            self._note_md = self.note.get('1.0', 'end').strip()
        self.todo['note'] = self._note_md.strip()
        self.todo['start'] = start
        self.todo['due'] = due
        self.todo['custom_remind'] = bool(self.custom_remind_var.get())
        self.todo['priority'] = self.prio_var.get()
        self.todo['tags'] = list(self.tags)
        self.todo['images'] = self.images
        self.todo['attachments'] = self.attachments
        done = self.done_var.get()
        self.todo['done'] = done
        if done:
            c_str, c_ok = parse_field(self.comp_var.get())
            self.todo['completed_at'] = c_str if c_ok and c_str else datetime.now().strftime(FMT_SEC)
        else:
            self.todo['completed_at'] = None

        if self.is_new:
            self.todo['id'] = uuid.uuid4().hex
            self.todo['created'] = now_str
            self.app.data['todos'].append(self.todo)
        else:
            key = self.todo.get('id')
            current = next((t for t in self.app.data['todos'] if t.get('id') == key), None)
            if current is None:
                if not messagebox.askyesno('待办已不存在',
                                           '这条待办已被删除，是否重新保存？', parent=self):
                    return
                self.app.data['todos'].append(self.todo)
            else:
                if current != self._baseline and not messagebox.askyesno(
                        '内容冲突',
                        '这条待办已在其他位置被修改（例如主列表勾选完成或批量操作）。\n'
                        '继续保存会覆盖较新的内容，仍要保存吗？', parent=self):
                    return
                idx = self.app.data['todos'].index(current)
                self.app.data['todos'][idx] = self.todo
        self._saved = True
        self.app.save_and_refresh()
        remember_geom(self, self.app.data, 'editor')
        self.app._editors.pop(self._editor_key, None)
        self.destroy()

    def _form_state(self):
        """当前表单内容快照，用于判断关闭时是否存在未保存改动。"""
        note = (self.note.get('1.0', 'end').strip() if self._note_editing
                else self._note_md.strip())
        return {
            'title': self.title_var.get().strip(),
            'note': note,
            'start': self.start_var.get().strip(),
            'due': self.due_var.get().strip(),
            'custom_remind': bool(self.custom_remind_var.get()),
            'priority': self.prio_var.get(),
            'tags': list(self.tags),
            'images': list(self.images),
            'attachments': list(self.attachments),
            'done': bool(self.done_var.get()),
            'completed_at': self.comp_var.get().strip() if self.done_var.get() else '',
        }

    def _on_close(self):
        if (not self._saved and self._form_state() != self._initial_form
                and not messagebox.askyesno('未保存的更改',
                                            '当前改动尚未保存，确定放弃这些改动吗？',
                                            parent=self)):
            return
        # 未保存就关闭：回滚本次会话新写入、但未被保留的图片与附件，避免残留冗余
        if not self._saved:
            for name in self._added_new:
                if name not in self.images:
                    try:
                        os.remove(os.path.join(IMAGES_DIR, name))
                    except OSError:
                        pass
            for item in self._added_attach:
                p = attachment_path({'path': item})
                try:
                    if os.path.isdir(p):
                        shutil.rmtree(p)
                    elif os.path.isfile(p):
                        os.remove(p)
                except OSError:
                    pass
        remember_geom(self, self.app.data, 'editor')
        self.app._editors.pop(self._editor_key, None)
        self.destroy()

    def delete_todo(self):
        if messagebox.askyesno('删除待办', f'确定删除「{self.todo.get("title", "")}」吗？', parent=self):
            self.app.data['todos'] = [t for t in self.app.data['todos'] if t.get('id') != self.todo.get('id')]
            self.app.save_and_refresh()
            remember_geom(self, self.app.data, 'editor')
            self.app._editors.pop(self._editor_key, None)
            self.destroy()


# ---------------------------------------------------------------- 优先级/标签条目编辑（设置页与详情页共用）
def commit_item(app, kind, existing, label, color):
    """写入一条优先级/标签，返回写入后的条目字典。"""
    items = app.data['priorities'] if kind == 'prio' else app.data['tags']
    if existing:
        for it in items:
            if it['id'] == existing['id']:
                it['label'] = label
                it['color'] = color
                return it
    item = {'id': ('p' if kind == 'prio' else 't') + uuid.uuid4().hex[:8],
            'label': label, 'color': color}
    items.append(item)
    return item


def open_item_dialog(master, app, kind, existing=None, on_commit=None):
    """打开优先级/标签的新增/编辑弹窗。

    on_commit(item, is_new) 可选；不传时默认保存数据并刷新主界面。
    """
    dlg = tk.Toplevel(master)
    apply_window_icon(dlg)
    dlg.transient(master)
    dlg.configure(bg=BG)
    dlg.resizable(False, False)
    dlg.title(('编辑' if existing else '添加') + ('优先级' if kind == 'prio' else '标签'))
    dlg_width, dlg_height = 340, 220
    master.update_idletasks()
    px, py = master.winfo_x(), master.winfo_y()
    pw, ph = master.winfo_width(), master.winfo_height()
    dx = max(0, px + (pw - dlg_width) // 2)
    dy = max(0, py + (ph - dlg_height) // 2)
    dlg.geometry(f'{dlg_width}x{dlg_height}+{dx}+{dy}')

    name_var = tk.StringVar(value=existing.get('label', '') if existing else '')
    color_var = tk.StringVar(value=existing.get('color', ACCENT) if existing else ACCENT)

    tk.Label(dlg, text='名称', bg=BG, fg=SUB, font=(FONT, 10)).pack(anchor='w', padx=18, pady=(16, 4))
    RoundedEntry(dlg, width=280, height=32, textvariable=name_var, font=(FONT, 11)).pack(anchor='w', padx=18)

    tk.Label(dlg, text='颜色', bg=BG, fg=SUB, font=(FONT, 10)).pack(anchor='w', padx=18, pady=(12, 4))
    crow = tk.Frame(dlg, bg=BG)
    crow.pack(anchor='w', padx=18)
    preview = tk.Frame(crow, width=28, height=28, bg=normalize_color(color_var.get()) or ACCENT,
                       highlightthickness=1, highlightbackground=LINE)
    preview.pack(side='left', padx=(0, 10))
    color_entry = RoundedEntry(crow, width=150, height=32, textvariable=color_var, font=(FONT, 10))
    color_entry.pack(side='left')

    def pick():
        cur = normalize_color(color_var.get()) or ACCENT
        res = colorchooser.askcolor(color=cur, parent=dlg)
        if res and res[1]:
            color_var.set(res[1].upper())
            preview.config(bg=res[1])

    RoundedButton(crow, '取色器', pick, width=76, height=32, radius=8, bg=CARD, fg=INK,
                  font=(FONT, 10)).pack(side='left', padx=(10, 0))

    def commit():
        label = name_var.get().strip()
        if not label:
            messagebox.showwarning('提示', '请填写名称', parent=dlg)
            return
        color = normalize_color(color_var.get())
        if not color:
            messagebox.showwarning('颜色格式有误', '颜色应为 #RRGGBB 六位十六进制，例如 #0071E3', parent=dlg)
            return
        item = commit_item(app, kind, existing, label, color)
        if on_commit:
            on_commit(item, not bool(existing))
        else:
            app.save_and_refresh()
        dlg.destroy()

    btns = tk.Frame(dlg, bg=BG)
    btns.pack(side='bottom', pady=16)
    RoundedButton(btns, '取消', dlg.destroy, width=88, height=32, radius=8,
                  bg=CARD, fg=INK, font=(FONT, 10)).pack(side='right', padx=(10, 0))
    RoundedButton(btns, '确定', commit, width=88, height=32, radius=8,
                  bg=ACCENT, fg='white', bold=True, hover=ACCENT_H).pack(side='right')
    return dlg


# ---------------------------------------------------------------- 设置弹窗
class SettingsDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        apply_window_icon(self)
        self.app = app
        self.title('设置')
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(app)
        try:
            app.update_idletasks()
            dlg_h = min(740, max(560, self.winfo_screenheight() - 80))
            x = app.winfo_x() + (app.winfo_width() - 440) // 2
            y = app.winfo_y() + (app.winfo_height() - dlg_h) // 2
            self.geometry(f'440x{dlg_h}+{max(0, x)}+{max(0, y)}')
        except Exception:
            self.geometry('440x740')
        saved_geom = read_geom(self.app.data, 'settings', self.winfo_screenwidth(),
                               self.winfo_screenheight())
        if saved_geom:
            self.geometry(saved_geom)

        pad_outer = tk.Frame(self, bg=BG)
        pad_outer.pack(fill='both', expand=True)
        self.set_cv, pad, self.set_vsb = make_scroll(pad_outer)
        inner = tk.Frame(pad, bg=BG)
        inner.pack(fill='both', expand=True, padx=20, pady=(16, 22))

        tk.Label(inner, text='设置', bg=BG, fg=INK,
                 font=(FONT_TITLE, 18, 'bold')).pack(anchor='w')

        # ---- 默认截止时间（日期规则 + 时分秒）----
        tk.Label(inner, text='默认截止时间', bg=BG, fg=SUB,
                 font=(FONT, 10)).pack(anchor='w', pady=(16, 4))
        rule = self.app.data.get('default_due') or copy.deepcopy(DEFAULT_DUE_RULE)
        reverse_rules = {v: k for k, v in DUE_RULE_KEYS.items()}

        date_row = tk.Frame(inner, bg=BG)
        date_row.pack(anchor='w')
        self.rule_var = tk.StringVar(value=reverse_rules.get(rule.get('rule'), 'N 日后'))
        self.rule_drop = Dropdown(date_row, self.rule_var, DUE_RULE_LABELS,
                                  self._on_due_rule_change, width=110, font=(FONT, 10))
        self.rule_drop.pack(side='left')
        self.days_var = tk.StringVar(value=str(rule.get('days', 1)))
        self.days_box = RoundedEntry(date_row, width=60, height=32,
                                     textvariable=self.days_var, font=(FONT, 11))
        self.days_box.pack(side='left', padx=(10, 0))
        tk.Label(date_row, text='日后', bg=BG, fg=SUB, font=(FONT, 10)).pack(
            side='left', padx=(6, 0))

        time_row = tk.Frame(inner, bg=BG)
        time_row.pack(anchor='w', pady=(8, 0))
        tk.Label(time_row, text='时间', bg=BG, fg=SUB, font=(FONT, 10)).pack(side='left')
        self.time_var = tk.StringVar(value=rule.get('time', '23:59:59'))
        self.time_box = RoundedEntry(time_row, width=110, height=32,
                                     textvariable=self.time_var, font=(FONT, 11))
        self.time_box.pack(side='left', padx=(8, 0))
        RoundedButton(time_row, '🕐', self._open_time_picker,
                      width=38, height=32, radius=8, bg=ACCENT_L, fg=ACCENT,
                      font=(FONT, 12)).pack(side='left', padx=(8, 0))
        tk.Label(inner, text='新建待办按此规则自动填入截止时间；选「不设置」则留空。',
                 bg=BG, fg=SUB, font=(FONT, 9)).pack(anchor='w', pady=(4, 0))

        # ---- 弹窗提醒（截止时间前 N 分钟）----
        tk.Label(inner, text='弹窗提醒', bg=BG, fg=SUB,
                 font=(FONT, 10)).pack(anchor='w', pady=(16, 4))
        remind_row = tk.Frame(inner, bg=BG)
        remind_row.pack(anchor='w')
        self.remind_var = tk.StringVar(
            value=str(normalize_remind_minutes(self.app.data.get('remind_minutes'))))
        self.remind_box = RoundedEntry(remind_row, width=72, height=32,
                                       textvariable=self.remind_var, font=(FONT, 11))
        self.remind_box.pack(side='left')
        tk.Label(remind_row, text='分钟前弹窗提醒', bg=BG, fg=SUB,
                 font=(FONT, 10)).pack(side='left', padx=(8, 0))
        tk.Label(inner, text='此时间供编辑卡勾选「使用自定义提醒」的待办使用；未勾选的按默认 '
                 + str(DEFAULT_REMIND_MIN) + ' 分钟提醒。',
                 bg=BG, fg=SUB, font=(FONT, 9), wraplength=360,
                 justify='left').pack(anchor='w', pady=(4, 0))

        # ---- 优先级管理 ----
        tk.Label(inner, text='优先级', bg=BG, fg=SUB,
                 font=(FONT, 10)).pack(anchor='w', pady=(16, 4))
        prio_block = tk.Frame(inner, bg=BG)
        prio_block.pack(fill='x')
        prio_plain = tk.Frame(prio_block, bg=BG)
        prio_add = RoundedButton(prio_block, '＋ 添加优先级', lambda: self._open_item('prio'),
                                  width=130, height=30, radius=8, bg=CARD, fg=ACCENT,
                                  font=(FONT, 10))

        # ---- 标签管理 ----
        tk.Label(inner, text='标签', bg=BG, fg=SUB,
                 font=(FONT, 10)).pack(anchor='w', pady=(18, 4))
        tag_block = tk.Frame(inner, bg=BG)
        tag_block.pack(fill='x')
        tag_plain = tk.Frame(tag_block, bg=BG)
        tag_add = RoundedButton(tag_block, '＋ 添加标签', lambda: self._open_item('tag'),
                                width=130, height=30, radius=8, bg=CARD, fg=ACCENT,
                                font=(FONT, 10))

        self._sec = {
            'prio': {'block': prio_block, 'plain': prio_plain, 'add': prio_add, 'scroll': None},
            'tag':  {'block': tag_block,  'plain': tag_plain,  'add': tag_add,  'scroll': None},
        }

        # ---- 数据存放位置 ----
        tk.Label(inner, text='数据存放位置', bg=BG, fg=SUB,
                 font=(FONT, 10)).pack(anchor='w', pady=(20, 4))
        self.path_label = tk.Label(inner, text='', bg=CARD, fg=INK, justify='left',
                                   wraplength=360, font=(FONT, 10), anchor='w')
        self.path_label.pack(fill='x', ipady=8)
        btns = tk.Frame(inner, bg=BG)
        btns.pack(fill='x', pady=(10, 0))
        RoundedButton(btns, '更改目录', self._choose_dir, width=100, height=32, radius=8,
                      bg=CARD, fg=INK, font=(FONT, 10)).pack(side='left')
        RoundedButton(btns, '恢复默认', self._reset_dir, width=100, height=32, radius=8,
                      bg=CARD, fg=INK, font=(FONT, 10)).pack(side='left', padx=(10, 0))

        tk.Label(inner, text='备份', bg=BG, fg=SUB,
                 font=(FONT, 10)).pack(anchor='w', pady=(20, 4))
        RoundedButton(inner, '导出备份（zip）', self._export, width=150, height=32, radius=8,
                      bg=ACCENT, fg='white', bold=True, hover=ACCENT_H).pack(anchor='w')

        tk.Label(inner, text='数据包含待办记录与上传的图片；默认存放在程序同级目录。',
                 bg=BG, fg=SUB, font=(FONT, 9), wraplength=360, justify='left').pack(anchor='w', pady=(18, 0))

        # ---- 版本与更新（仿设置列表：左标题 / 右状态 / 箭头，整体居中）----
        tk.Label(inner, text='版本与更新', bg=BG, fg=SUB,
                 font=(FONT, 10)).pack(pady=(20, 4))
        _ver_row_h = 48
        ver_card = tk.Frame(inner, bg=CARD, highlightthickness=1,
                            highlightbackground=LINE, width=360,
                            height=_ver_row_h * 4 + 3 + 2)
        ver_card.pack()
        ver_card.pack_propagate(False)

        def _ver_row(title, value='', command=None, arrow=False, last=False):
            row = tk.Frame(ver_card, bg=CARD, height=_ver_row_h)
            row.pack(fill='x')
            row.pack_propagate(False)
            tk.Label(row, text=title, bg=CARD, fg=INK,
                     font=(FONT, 11)).pack(side='left', padx=(14, 0))
            val = tk.Label(row, text=value, bg=CARD, fg=SUB,
                           font=(FONT, 10))
            val.pack(side='right', padx=(0, 6 if arrow else 14))
            if arrow:
                tk.Label(row, text='›', bg=CARD, fg=SUB,
                         font=(FONT_TITLE, 14)).pack(side='right')
            if command:
                for w in [row] + list(row.winfo_children()):
                    w.bind('<Button-1>', lambda e, cmd=command: cmd())
            if not last:
                tk.Frame(ver_card, bg=LINE, height=1).pack(fill='x')
            return val

        _ver_row('当前版本', 'V ' + APP_VERSION)
        self.update_status = _ver_row('版本更新', '检查更新',
                                      command=self._check_update, arrow=True)
        _ver_row('功能介绍', command=lambda: webbrowser.open(
            'https://github.com/sunForRitual/MyToDo#readme'), arrow=True)
        _ver_row('官网', command=lambda: webbrowser.open(
            'https://github.com/sunForRitual/MyToDo'), arrow=True, last=True)

        self._refresh_managers()
        self._refresh_path()
        self.days_box.entry.bind('<FocusOut>', self._commit_default_due)
        self.days_box.entry.bind('<Return>', self._commit_default_due)
        self.time_box.entry.bind('<FocusOut>', self._commit_default_due)
        self.time_box.entry.bind('<Return>', self._commit_default_due)
        self.remind_box.entry.bind('<FocusOut>', self._commit_remind_minutes)
        self.remind_box.entry.bind('<Return>', self._commit_remind_minutes)
        self.protocol('WM_DELETE_WINDOW', self._on_close)
        self._sync_due_rule_ui()

    def _sync_due_rule_ui(self):
        """按规则切换天数/时间控件显示。"""
        rule = DUE_RULE_KEYS.get(self.rule_var.get(), 'days')
        if rule == 'days':
            self.days_box.pack(side='left', padx=(10, 0))
        else:
            self.days_box.pack_forget()
        if rule == 'none':
            self.time_var.set('')
            self.time_box.master.pack_forget()
        else:
            if not self.time_box.master.winfo_manager():
                self.time_box.master.pack(anchor='w', pady=(8, 0))
            if not self.time_var.get():
                self.time_var.set('23:59:59')

    def _on_due_rule_change(self, label):
        # 以传入选项为准（Dropdown 会先 set 变量，测试/程序调用也保持一致）
        self.rule_var.set(label)
        self._sync_due_rule_ui()
        self._commit_default_due()

    def _open_time_picker(self):
        TimePopup(self, self.time_var.get(), self.time_box, self._on_time_pick)

    def _on_time_pick(self, value):
        self.time_var.set(value)
        self._commit_default_due()

    def _commit_default_due(self, _e=None):
        rule = DUE_RULE_KEYS.get(self.rule_var.get(), 'days')
        value = {'rule': rule, 'days': 1, 'time': '23:59:59'}
        if rule == 'days':
            raw = self.days_var.get().strip()
            if not raw.isdigit() or int(raw) < 0 or int(raw) > 3650:
                messagebox.showwarning('天数有误', '天数需为 0 ~ 3650 的整数。', parent=self)
                return False
            value['days'] = int(raw)
        if rule != 'none':
            t = parse_time(self.time_var.get())
            if not t:
                messagebox.showwarning('格式有误',
                                       '时间格式不正确，应为 23:59:59（可点 🕐 选择）',
                                       parent=self)
                return False
            value['time'] = t
            self.time_var.set(t)
        if self.app.data.get('default_due') != value:
            self.app.data['default_due'] = value
            self.app.save_and_refresh()
        return True

    def _commit_remind_minutes(self, _e=None):
        raw = self.remind_var.get().strip()
        if not raw.isdigit() or not (1 <= int(raw) <= 10080):
            messagebox.showwarning('提醒时间有误', '请输入 1 ~ 10080 之间的整数分钟。', parent=self)
            self.remind_var.set(str(normalize_remind_minutes(
                self.app.data.get('remind_minutes'))))
            return False
        value = int(raw)
        self.remind_var.set(str(value))
        if self.app.data.get('remind_minutes') != value:
            self.app.data['remind_minutes'] = value
            self.app.save_and_refresh()
        return True

    def _on_close(self):
        if self._commit_default_due() and self._commit_remind_minutes():
            remember_geom(self, self.app.data, 'settings')
            self.destroy()

    # ---------- 优先级 / 标签 通用管理 ----------
    def _items(self, kind):
        return self.app.data['priorities'] if kind == 'prio' else self.app.data['tags']

    def _refresh_managers(self):
        self._render_section('prio')
        self._render_section('tag')

    def _render_section(self, kind):
        sec = self._sec[kind]
        block, plain, add_btn = sec['block'], sec['plain'], sec['add']
        n = len(self._items(kind))

        # 复位布局与旧内容
        plain.pack_forget()
        add_btn.pack_forget()
        for w in plain.winfo_children():
            w.destroy()
        if sec['scroll']:
            cv, content, vsb = sec['scroll']
            cv.master.pack_forget()
            for w in content.winfo_children():
                w.destroy()

        if n > 4:
            # 超过 4 个：限高滚动容器，添加按钮放在容器外下方
            plain.pack_forget()
            if not sec['scroll']:
                cv, content, vsb = make_scroll(block, height=166)
                sec['scroll'] = (cv, content, vsb)
            cv, content, vsb = sec['scroll']
            cv.master.pack(fill='x')
            self._render_rows(content, kind)
            add_btn.pack(anchor='w', pady=(6, 0))
        else:
            # 0~4 个：普通列表，添加按钮接在最后一个元素后方；空列表即在标题下方
            scroll_master = sec['scroll'][0].master if sec['scroll'] else None
            if scroll_master:
                scroll_master.pack_forget()
            self._render_rows(plain, kind)
            if n > 0:
                plain.pack(fill='x')
            else:
                # 空列表移除列表容器占位，下方元素实时上浮，避免残留旧高度
                plain.pack_forget()
            add_btn.pack(anchor='w', pady=(6, 0))

    def _render_rows(self, container, kind):
        for w in container.winfo_children():
            w.destroy()
        for item in self._items(kind):
            rowf = tk.Frame(container, bg=CARD)
            rowf.pack(fill='x', pady=3)
            tk.Frame(rowf, width=14, height=18, bg=item.get('color', ACCENT)).pack(
                side='left', padx=(10, 10), pady=8)
            tk.Label(rowf, text=item.get('label', ''), bg=CARD, fg=INK,
                     font=(FONT, 10), anchor='w').pack(side='left', fill='x', expand=True)
            RoundedButton(rowf, '编辑', lambda it=item: self._open_item(kind, it),
                          width=56, height=28, radius=8, bg=SOFT, fg=INK,
                          font=(FONT, 9)).pack(side='right', padx=(6, 8))
            RoundedButton(rowf, '删除', lambda it=item: self._delete_item(kind, it),
                          width=56, height=28, radius=8, bg=CARD, fg=WARN,
                          font=(FONT, 9)).pack(side='right')

    def _open_item(self, kind, existing=None):
        def _done(item, is_new):
            self.app.save_and_refresh()
            self._refresh_managers()
        open_item_dialog(self, self.app, kind, existing, on_commit=_done)

    def _delete_item(self, kind, item):
        label = item.get('label', '')
        if not messagebox.askyesno('删除', f'确定删除{("优先级" if kind == "prio" else "标签")}「{label}」吗？', parent=self):
            return
        items = self._items(kind)
        items[:] = [it for it in items if it['id'] != item['id']]
        if kind == 'tag':
            for t in self.app.data['todos']:
                if t.get('tags'):
                    t['tags'] = [x for x in t['tags'] if x != item['id']]
        self.app.save_and_refresh()
        self._refresh_managers()

    def _refresh_path(self):
        custom = bool(_load_config().get('data_dir'))
        tag = '自定义' if custom else '默认'
        self.path_label.config(text=f'[{tag}]\n{DATA_DIR}')

    def _reload(self):
        self.app.data = load_data()
        self.app.refresh()

    def _choose_dir(self):
        d = filedialog.askdirectory(title='选择数据存放目录', parent=self)
        if not d:
            return
        if not _is_writable(d):
            messagebox.showwarning('目录不可写', '所选目录没有写入权限，请换一个目录。', parent=self)
            return
        if not messagebox.askyesno('更改目录', f'现有待办与图片将迁移到：\n{d}\n确定继续？', parent=self):
            return
        try:
            set_data_dir(d)
            self._reload()
            self._refresh_path()
            messagebox.showinfo('完成', '数据已迁移到新目录。', parent=self)
        except Exception as e:
            messagebox.showerror('迁移失败', str(e), parent=self)

    def _reset_dir(self):
        if not messagebox.askyesno('恢复默认', '将数据目录恢复为程序同级目录并迁移现有数据？', parent=self):
            return
        try:
            reset_data_dir()
            self._reload()
            self._refresh_path()
            messagebox.showinfo('完成', '已恢复默认位置。', parent=self)
        except Exception as e:
            messagebox.showerror('操作失败', str(e), parent=self)

    def _export(self):
        path = filedialog.asksaveasfilename(title='导出备份', defaultextension='.zip',
                                           filetypes=[('Zip 压缩包', '*.zip')], parent=self)
        if not path:
            return
        try:
            export_backup(path)
            messagebox.showinfo('备份完成', f'已导出到：\n{path}', parent=self)
        except Exception as e:
            messagebox.showerror('备份失败', str(e), parent=self)

    # ---------- 版本更新 ----------
    def _check_update(self):
        """后台检查 GitHub 最新 Release，避免阻塞 UI。"""
        if getattr(self, '_update_checking', False):
            return
        self._update_checking = True
        self.update_status.config(text='检查中…', fg=SUB)
        self.update_idletasks()

        import threading
        def worker():
            result = None
            try:
                req = urllib.request.Request(
                    RELEASE_API, headers={'User-Agent': 'MyToDo/' + APP_VERSION,
                                          'Accept': 'application/vnd.github+json'})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    data = json.loads(resp.read().decode('utf-8'))
                result = ('ok', str(data.get('tag_name', '')).lstrip('v'),
                          str(data.get('html_url') or RELEASE_PAGE),
                          str(data.get('body') or '')[:400])
            except Exception as e:
                result = ('error', str(e))
            self.after(0, lambda: self._on_update_result(result))

        threading.Thread(target=worker, daemon=True).start()

    def _on_update_result(self, result):
        self._update_checking = False
        if not result or result[0] == 'error':
            self.update_status.config(text='检查失败，请重试', fg=WARN)
            return

        _, latest, url, notes = result
        def _is_newer(a, b):
            def parts(s):
                return [int(x) for x in re.findall(r'\d+', s)[:3]]
            pa, pb = parts(a), parts(b)
            for i in range(3):
                va = pa[i] if i < len(pa) else 0
                vb = pb[i] if i < len(pb) else 0
                if va != vb:
                    return va > vb
            return False

        if not latest:
            self.update_status.config(text='未获取到版本', fg=SUB)
        elif _is_newer(latest, APP_VERSION):
            self.update_status.config(text=f'有新版本 v{latest}', fg=ACCENT)
            msg = f'发现新版本 v{latest}（当前 v{APP_VERSION}）。\n\n'
            if notes:
                msg += '更新说明：\n' + notes + '\n\n'
            msg += '是否现在前往下载页面？'
            if messagebox.askyesno('发现新版本', msg, parent=self):
                webbrowser.open(url)
        else:
            self.update_status.config(text='已是最新版本', fg=ACCENT)


# ---------------------------------------------------------------- 主窗口
class TodoApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.data = load_data()
        sweep_orphan_images(self.data)
        self._card_refs = []
        self.multi_mode = False
        self.selected = set()
        self.batch_bar = None
        self._tray = None
        self.data.setdefault('reminded', {})
        self._search_job = None
        self._editors = {}

        self.title('MyToDo · 轻量待办')
        self.configure(bg=BG)
        self.bind_all('<MouseWheel>', _global_wheel)
        style = ttk.Style(self)
        style.configure('Light.Vertical.TScrollbar', background=LINE, troughcolor=BG,
                        bordercolor=BG, arrowcolor=SUB, width=10)
        self.geometry('440x760')
        saved_geom = read_geom(self.data, 'main', self.winfo_screenwidth(),
                               self.winfo_screenheight())
        if saved_geom:
            self.geometry(saved_geom)
        self.minsize(380, 560)
        if sys.platform == 'win32':
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('MyToDo.App')
            except Exception:
                pass
        apply_window_icon(self)

        self._bg_img = None
        self._bg_paint_job = None
        self._list_bg_paint_job = None
        self._bg_canvas = tk.Canvas(self, highlightthickness=0, bg=BG)
        self._bg_canvas.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._bg_canvas.bind('<Configure>', self._schedule_bg_paint)

        self._build_header()
        self._build_toolbar()
        self._build_list()
        self.refresh()

        self.bind('<Control-n>', lambda e: self.new_todo())
        self.bind('<Control-N>', lambda e: self.new_todo())
        self.bind('<Delete>', self._on_delete_key)
        self.bind('<Escape>', self._on_escape)
        self.protocol('WM_DELETE_WINDOW', self._on_close)
        self._setup_tray()
        self.after(300, self._startup_reminder)
        self.after(60000, self._reminder_tick)

    def _schedule_bg_paint(self, _e=None):
        # 拖动窗口时 Configure 连续触发，合并到一次重绘
        if self._bg_paint_job is None:
            self._bg_paint_job = self.after(50, self._do_paint_bg)

    def _do_paint_bg(self):
        self._bg_paint_job = None
        try:
            self._paint_bg()
        except tk.TclError:
            pass

    def _paint_bg(self, e=None):
        w = self._bg_canvas.winfo_width()
        h = self._bg_canvas.winfo_height()
        if w <= 1 or h <= 1 or not HAS_PIL:
            return
        img = _round_gradient(w, h, 0, '#ECECF1', '#F7F7FA')
        self._bg_img = ImageTk.PhotoImage(img)
        self._bg_canvas.delete('all')
        self._bg_canvas.create_image(0, 0, image=self._bg_img, anchor='nw')

    def _build_header(self):
        head = tk.Frame(self, bg='#ECECF1')
        head.pack(fill='x', padx=18, pady=(16, 4))
        tk.Label(head, text='MyToDo', bg='#ECECF1', fg=INK,
                 font=(FONT_TITLE, 22, 'bold')).pack(side='left')
        RoundedButton(head, '新  建', self.new_todo, width=100, height=36,
                      bg=ACCENT, fg='white', bold=True, hover=ACCENT_H).pack(side='right')

    def _build_toolbar(self):
        # 第一行：排序 + 筛选
        bar1 = tk.Frame(self, bg='#ECECF1')
        bar1.pack(fill='x', padx=18, pady=(8, 4))

        tk.Label(bar1, text='排序', bg='#ECECF1', fg=SUB, font=(FONT, 10)).pack(side='left')
        sort_map = {'due': '截止时间', 'start': '开始时间',
                    'updated': '更新时间', 'created': '创建时间'}
        self.sort_field = tk.StringVar(value=sort_map.get(self.data['sort'].get('field', 'due'), '截止时间'))
        self.sort_drop = Dropdown(bar1, self.sort_field, list(sort_map.values()),
                                  self._set_sort_field, width=112, font=(FONT_BODY, 10))
        self.sort_drop.pack(side='left', padx=(4, 6))

        self.sort_dir_btn = RoundedButton(bar1, '↑', self._toggle_dir, width=36, height=30, radius=8,
                                          bg=CARD, fg=ACCENT, font=(FONT, 11, 'bold'))
        self.sort_dir_btn.pack(side='left', padx=(0, 14))

        tk.Label(bar1, text='筛选', bg='#ECECF1', fg=SUB, font=(FONT, 10)).pack(side='left')
        filter_map = {'all': '全部', 'active': '进行中', 'done': '已完成', 'overdue': '已逾期'}
        self.filter_var = tk.StringVar(value=filter_map.get(self.data.get('filter', 'all'), '全部'))
        self.filter_drop = Dropdown(bar1, self.filter_var, list(filter_map.values()),
                                    self._set_filter, width=112, font=(FONT_BODY, 10))
        self.filter_drop.pack(side='left', padx=(4, 0))

        # 第二行：搜索（左）+ 管理（右）
        bar2 = tk.Frame(self, bg='#ECECF1')
        bar2.pack(fill='x', padx=18, pady=(0, 6))

        self.settings_btn = RoundedButton(bar2, '设置', self._open_settings, width=84, height=30,
                                          radius=8, bg=CARD, fg=INK, font=(FONT, 10),
                                          icon=resource_path('设置.png'), icon_size=16)
        self.settings_btn.pack(side='right', padx=(0, 10))
        self.manage_btn = RoundedButton(bar2, '管理', self._toggle_multi, width=70, height=30,
                                       radius=8, bg=CARD, fg=INK, font=(FONT, 10))
        self.manage_btn.pack(side='right')

        tk.Label(bar2, text='搜索', bg='#ECECF1', fg=SUB, font=(FONT, 10)).pack(side='left')
        self.search_var = tk.StringVar()
        self.search_var.trace_add('write', lambda *a: self._on_search_change())
        self.search_box = RoundedEntry(bar2, width=210, height=30, textvariable=self.search_var,
                                       font=(FONT, 10))
        self.search_box.pack(side='left', padx=(4, 0))

    def _on_search_change(self):
        # 搜索输入节流：连续按键只触发最后一次全量刷新
        if self._search_job is not None:
            try:
                self.after_cancel(self._search_job)
            except Exception:
                pass
        self._search_job = self.after(150, self.refresh)

    def _set_sort_field(self, label):
        m = {'截止时间': 'due', '开始时间': 'start',
             '更新时间': 'updated', '创建时间': 'created'}
        self.data['sort']['field'] = m.get(label, 'due')
        self.save_and_refresh()

    def _toggle_dir(self):
        self.data['sort']['desc'] = not self.data['sort'].get('desc', False)
        self.save_and_refresh()

    def _set_filter(self, label):
        m = {'全部': 'all', '进行中': 'active', '已完成': 'done', '已逾期': 'overdue'}
        self.data['filter'] = m.get(label, 'all')
        self.save_and_refresh()

    # -- 批量管理 --
    def _toggle_multi(self):
        if self.multi_mode:
            self._exit_multi()
        else:
            self._enter_multi()

    def _enter_multi(self):
        self.multi_mode = True
        self.selected = set()
        self.manage_btn._text = '退出'
        self.manage_btn._draw(self.manage_btn._normal)
        self._build_batch_bar()
        self.refresh()

    def _exit_multi(self):
        self.multi_mode = False
        self.selected = set()
        self.manage_btn._text = '管理'
        self.manage_btn._draw(self.manage_btn._normal)
        if self.batch_bar:
            self.batch_bar.destroy()
            self.batch_bar = None
        self.refresh()

    def _build_batch_bar(self):
        if self.batch_bar:
            self.batch_bar.destroy()
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill='x', padx=18, pady=(0, 4))
        self.batch_label = tk.Label(bar, text='已选 0 项', bg=BG, fg=SUB, font=(FONT, 10))
        self.batch_label.pack(side='left')
        RoundedButton(bar, '删除所选', self._batch_delete, width=90, height=30, radius=8,
                      bg=WARN, fg='white', bold=True, hover='#B02A30').pack(side='right')
        self.batch_bar = bar

    def _refresh_batch_label(self):
        lbl = getattr(self, 'batch_label', None)
        if lbl is not None:
            lbl.config(text=f'已选 {len(self.selected)} 项')

    def _toggle_select(self, todo, value):
        if value:
            self.selected.add(todo['id'])
        else:
            self.selected.discard(todo['id'])
        self._refresh_batch_label()
        self._vc_paint()

    def _batch_delete(self):
        if not self.selected:
            messagebox.showinfo('提示', '还没有勾选任何待办')
            return
        if messagebox.askyesno('批量删除', f'确定删除选中的 {len(self.selected)} 项待办吗？'):
            self.data['todos'] = [t for t in self.data['todos'] if t['id'] not in self.selected]
            self.selected = set()
            self.save_and_refresh()

    def _on_card_del(self, e, todo):
        self._delete_one(todo)
        return 'break'

    def _delete_one(self, todo):
        if messagebox.askyesno('删除待办', f'确定删除「{todo.get("title", "")}」吗？'):
            self.data['todos'] = [t for t in self.data['todos'] if t['id'] != todo['id']]
            self.selected.discard(todo['id'])
            self.save_and_refresh()

    def _build_list(self):
        stat = tk.Frame(self, bg=BG)
        stat.pack(fill='x', padx=18, pady=(0, 2))
        self.stat_var = tk.StringVar()
        tk.Label(stat, textvariable=self.stat_var, bg=BG, fg=SUB,
                 font=(FONT, 9)).pack(side='left')

        wrap = tk.Frame(self, bg=BG)
        wrap.pack(fill='both', expand=True, padx=12, pady=(4, 8))
        # 虚拟化列表：单 Canvas 自绘可见卡片，不再为每张卡创建一整棵 widget 树
        self.canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0)
        self._list_vsb = ttk.Scrollbar(wrap, orient='vertical',
                                       command=self.canvas.yview,
                                       style='Light.Vertical.TScrollbar')
        self._list_vsb.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)
        self.canvas.configure(yscrollcommand=self._on_list_scroll)
        _SCROLL_REG[self.canvas] = {'cv': self.canvas, 'content': self.canvas,
                                    'vsb': self._list_vsb}
        self.canvas.bind('<Button-1>', self._vc_click)
        self.canvas.bind('<Motion>', self._vc_motion)
        self.canvas.bind('<Leave>', self._vc_leave)
        self.canvas.bind('<Configure>', self._on_list_configure, add='+')

        self._list_bg_img = None
        self._vc_layouts = []
        self._vc_hits = []
        self._vc_total_h = 0
        self._vc_hover_idx = -1
        self._vc_hover_del = False
        self._vc_suspend = False

    def _schedule_list_bg_paint(self, _e=None):
        if self._list_bg_paint_job is None:
            self._list_bg_paint_job = self.after(50, self._do_paint_list_bg)

    def _do_paint_list_bg(self):
        self._list_bg_paint_job = None
        try:
            self._paint_list_bg()
        except tk.TclError:
            pass

    def _paint_list_bg(self, e=None):
        c = self.canvas
        w, h = c.winfo_width(), c.winfo_height()
        if w <= 1 or h <= 1 or not HAS_PIL:
            return
        img = _round_gradient(w, h, 0, '#ECECF1', '#F7F7FA')
        self._list_bg_img = ImageTk.PhotoImage(img)
        c.delete('bg')
        c.create_image(0, 0, image=self._list_bg_img, anchor='nw', tags='bg')
        c.tag_lower('bg')

    # ---------------- 虚拟化列表：只绘制可见卡片 ----------------
    def _on_list_scroll(self, *args):
        self._list_vsb.set(*args)
        if not self._vc_suspend:
            self._vc_paint()

    def _on_list_configure(self, _e=None):
        self._schedule_list_bg_paint()
        if self._vc_layouts and not self._vc_suspend:
            self._vc_relayout()
            self._vc_paint()

    def _vc_relayout(self):
        """只做尺寸测量与位置计算：不创建 widget、不解码图片。"""
        todos = self._render_todos[:self._shown_count]
        cw = self.canvas.winfo_width()
        if cw <= 1:
            cw = self.winfo_width() - 24
        cw = max(320, cw)
        font9 = cached_font((FONT, 9))
        layouts = []
        y = 0
        for todo in todos:
            # 标题按卡片实际宽度截断，并为完成时间、悬浮删除按钮预留空间
            done = bool(todo.get('done'))
            title_font = (cached_font((FONT_BODY, 11, 'overstrike')) if done
                          else cached_font((FONT_TITLE, 12, 'bold')))
            title = str(todo.get('title', '') or '(无标题)')
            mark_w = 0
            if done and todo.get('completed_at'):
                mark_w = font9.measure('✔ ' + str(todo['completed_at'])[5:16]) + 8
            reserve = 100 + mark_w
            max_title_w = max(80, cw - reserve)
            if title_font.measure(title) > max_title_w:
                out = ''
                for ch in title:
                    if title_font.measure(out + ch + '…') > max_title_w:
                        break
                    out += ch
                title = out + '…'
            title_w = title_font.measure(title)

            imgs = list(todo.get('images', []) or [])[:4]
            thumb_w = len(imgs) * (LIST_THUMB + 6) if imgs else 0
            note = ' '.join(md_to_plain(todo.get('note', '')).split())
            if note:
                # 缩略图与备注同行，备注可用宽度需为右侧缩略图让位
                max_w = max(120, cw - 70 - thumb_w)
                if font9.measure(note) > max_w:
                    out = ''
                    for ch in note:
                        if font9.measure(out + ch + '…') > max_w:
                            break
                        out += ch
                    note = out + '…'
            tags = []
            for tid in (todo.get('tags', []) or []):
                t = tag_by_id(self.data.get('tags', []), tid)
                if t:
                    tags.append(t)

            ay = y + 7 + 9          # 卡片上边距 + 内容上边距
            top_y = ay + 9
            meta_y = top_y + 26
            cur = meta_y + 20
            tag_y = note_y = img_y = None
            if tags:
                tag_y = cur
                cur += 26
            if note:
                note_y = cur
                cur += 20
            if imgs:
                # 有备注时缩略图放在备注行右侧，不再单独占一行；无备注时独占一行
                img_y = note_y if note_y is not None else cur
                if note_y is None:
                    cur += LIST_THUMB + 6
            col_h = cur - ay + 9
            card_h = col_h + 18
            slot_h = card_h + 14
            layouts.append({'todo': todo, 'y': y, 'card_h': card_h,
                            'col_h': col_h, 'top_y': top_y, 'meta_y': meta_y,
                            'tag_y': tag_y, 'note_y': note_y, 'img_y': img_y,
                            'thumb_w': thumb_w, 'title': title, 'title_w': title_w,
                            'note': note, 'tags': tags, 'imgs': imgs})
            y += slot_h

        self._vc_layouts = layouts
        more_h = 56 if self._shown_count < len(self._render_todos) else 8
        self._vc_total_h = y + more_h
        self.canvas.configure(scrollregion=(0, 0, cw,
                                            max(self._vc_total_h,
                                                self.canvas.winfo_height())))
        need_bar = self._vc_total_h > self.canvas.winfo_height() + 2
        if need_bar and not self._list_vsb.winfo_manager():
            self._list_vsb.pack(side='right', fill='y')
        elif not need_bar and self._list_vsb.winfo_manager():
            self._list_vsb.pack_forget()

    def _vc_paint(self, *_a):
        c = self.canvas
        try:
            c.delete('card')
        except tk.TclError:
            return
        self._vc_hits = []
        w = c.winfo_width()
        if w <= 1:
            return
        if not self._vc_layouts:
            self._vc_draw_empty(w)
            return
        top, bottom = c.canvasy(0), c.canvasy(0) + c.winfo_height()
        for idx, lay in enumerate(self._vc_layouts):
            if lay['y'] + lay['card_h'] + 14 < top - 40 or lay['y'] > bottom + 40:
                continue
            self._vc_draw_card(idx, lay, w)
        if self._shown_count < len(self._render_todos):
            self._vc_draw_more(w)

    def _vc_draw_empty(self, w):
        c = self.canvas
        cy = max(60, c.winfo_height() // 2 - 30)
        c.create_text(w / 2, cy, text='✦', fill=SUB, font=(FONT, 24), tags='card')
        hint = ('暂无待办，点右上角「＋ 新建」开始吧' if not self.data.get('todos')
                else '没有符合当前筛选或搜索的待办')
        c.create_text(w / 2, cy + 44, text=hint, fill=SUB,
                      font=(FONT, 11), tags='card')

    def _vc_draw_card(self, idx, lay, cw):
        c = self.canvas
        todo = lay['todo']
        done = bool(todo.get('done'))
        hover = (idx == self._vc_hover_idx)
        cy = lay['y'] + 7
        ch = lay['card_h']
        cx, cwidth = 6, cw - 12
        ay = cy + 9
        tx = 30
        font9 = cached_font((FONT, 9))

        # 卡片阴影与白底
        c.create_polygon(rrect_points(2, cy + 5, cwidth - 4, ch - 5, 14),
                         smooth=True, fill='#D6D7DC' if hover else '#E6E7E8',
                         outline='', tags='card')
        c.create_polygon(rrect_points(cx, cy, cwidth - 2, ch - 2, 14),
                         smooth=True, fill=CARD,
                         outline='#D8DDE6' if hover else LINE, width=1, tags='card')

        due_dt = parse_dt(todo.get('due'))
        now = datetime.now()
        overdue = (not done) and due_dt is not None and due_dt < now
        if overdue:
            bar_color = WARN
        elif done:
            bar_color = ACCENT
        else:
            bar_color = prio_by_id(self.data.get('priorities', DEFAULT_PRIORITIES),
                                   todo.get('priority', 'normal')).get('color', ACCENT)
        c.create_rectangle(18, ay, 22, ay + lay['col_h'],
                           fill=bar_color, outline='', tags='card')

        # 复选框
        ty = lay['top_y']
        checked = ((todo.get('id') in self.selected) if self.multi_mode else done)
        if checked:
            c.create_polygon(rrect_points(tx, ty, 20, 20, 5), smooth=True,
                             fill=ACCENT, outline=ACCENT, tags='card')
            c.create_line(tx + 5, ty + 10, tx + 8.5, ty + 14, tx + 15, ty + 6,
                          fill='white', width=2, smooth=True, tags='card')
        else:
            c.create_polygon(rrect_points(tx + 0.5, ty + 0.5, 19, 19, 5), smooth=True,
                             fill=CARD, outline=CHK_LINE, width=1, tags='card')
        self._vc_hits.append((tx, ty, tx + 20, ty + 20, 'check', todo))

        # 标题 / 完成时间 / 悬浮删除（标题已在 relayout 阶段按宽度截断）
        title = lay['title']
        title_font = (cached_font((FONT_BODY, 11, 'overstrike')) if done
                      else cached_font((FONT_TITLE, 12, 'bold')))
        c.create_text(tx + 28, ty, text=title, anchor='nw',
                      fill=SUB if done else INK, font=title_font, tags='card')
        self._vc_hits.append((tx + 28, ty, tx + 28 + lay['title_w'] + 8,
                              ty + 20, 'open', todo))
        if done and todo.get('completed_at'):
            c.create_text(tx + 28 + lay['title_w'] + 8, ty + 2,
                          text='✔ ' + todo['completed_at'][5:16], anchor='nw',
                          fill=ACCENT, font=font9, tags='card')
        if not self.multi_mode:
            dx = cx + cwidth - 24
            c.create_text(dx, ty, text='✕', anchor='nw',
                          fill=WARN if (hover and self._vc_hover_del) else CARD,
                          font=cached_font((FONT, 11, 'bold')), tags='card')
            self._vc_hits.append((dx - 4, ty - 4, dx + 18, ty + 22, 'del', todo))

        # 开始 / 截止 / 优先级
        mx = tx
        start = parse_dt(todo.get('start'))
        if start:
            s = '开始 ' + fmt_short(start)
            c.create_text(mx, lay['meta_y'], text=s, anchor='nw',
                          fill=SUB, font=font9, tags='card')
            mx += font9.measure(s) + 10
        if due_dt:
            s = '截止 ' + fmt_short(due_dt) + (' · 已逾期' if overdue else '')
            c.create_text(mx, lay['meta_y'], text=s, anchor='nw',
                          fill=WARN if overdue else SUB, font=font9, tags='card')
            mx += font9.measure(s) + 10
        pr = prio_by_id(self.data.get('priorities', DEFAULT_PRIORITIES),
                        todo.get('priority', 'normal'))
        s = pr.get('label', '普通') + '优先级'
        c.create_text(mx, lay['meta_y'], text=s, anchor='nw',
                      fill=pr.get('color', ACCENT),
                      font=cached_font((FONT, 9, 'bold')), tags='card')

        # 标签胶囊
        if lay['tag_y'] is not None:
            mx = tx
            for t in lay['tags']:
                s = '◆ ' + t.get('label', '')
                tw = font9.measure(s) + 22
                c.create_polygon(rrect_points(mx, lay['tag_y'], tw, 22, 10),
                                 smooth=True, fill=t.get('color', ACCENT), tags='card')
                c.create_text(mx + tw / 2, lay['tag_y'] + 11, text=s,
                              fill='white', font=font9, tags='card')
                mx += tw + 8

        # 备注（单行截断，右侧为缩略图预留空间）
        if lay['note_y'] is not None:
            c.create_text(tx, lay['note_y'], text=lay['note'], anchor='nw',
                          fill=SUB, font=font9, tags='card')
            right = cw - 20 - lay['thumb_w'] if lay['img_y'] is not None else cw - 20
            self._vc_hits.append((tx, lay['note_y'], right,
                                  lay['note_y'] + 16, 'open', todo))

        # 缩略图：与备注同行时右对齐，命中缓存不再逐次解码
        if lay['img_y'] is not None:
            ix0 = cw - 20 - lay['thumb_w']
            for i, name in enumerate(lay['imgs']):
                photo = thumb_image(name, (LIST_THUMB, LIST_THUMB))
                if not photo:
                    continue
                ix = ix0 + i * (LIST_THUMB + 6)
                c.create_image(ix, lay['img_y'], image=photo, anchor='nw', tags='card')
                self._vc_hits.append((ix, lay['img_y'], ix + LIST_THUMB,
                                      lay['img_y'] + LIST_THUMB, 'img', name))

        # 整卡兜底命中区（最后添加，保证前面的具体控件优先）
        self._vc_hits.append((cx, cy, cx + cwidth, cy + ch, 'open', todo))

    def _vc_draw_more(self, w):
        c = self.canvas
        remaining = len(self._render_todos) - self._shown_count
        text = f'显示更多（还有 {remaining} 项）'
        font = cached_font((FONT, 10))
        tw = font.measure(text) + 32
        x, y = (w - tw) / 2, self._vc_total_h - 48
        c.create_polygon(rrect_points(x, y, tw, 32, 8), smooth=True,
                         fill=CARD, outline=ACCENT, tags='card')
        c.create_text(w / 2, y + 16, text=text, fill=ACCENT, font=font, tags='card')
        self._vc_hits.append((x, y, x + tw, y + 32, 'more', None))

    def _vc_motion(self, e):
        x, y = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        idx = -1
        for i, lay in enumerate(self._vc_layouts):
            if lay['y'] <= y <= lay['y'] + lay['card_h'] + 14:
                idx = i
                break
        del_hover = False
        interactive = False
        if idx >= 0:
            for x1, y1, x2, y2, kind, _payload in self._vc_hits:
                if not (x1 <= x <= x2 and y1 <= y <= y2):
                    continue
                interactive = True
                if kind == 'del':
                    del_hover = True
        want_cursor = 'hand2' if interactive else ''
        if self.canvas.cget('cursor') != want_cursor:
            self.canvas.configure(cursor=want_cursor)
        if idx != self._vc_hover_idx or del_hover != self._vc_hover_del:
            self._vc_hover_idx, self._vc_hover_del = idx, del_hover
            self._vc_paint()

    def _vc_leave(self, _e=None):
        if self.canvas.cget('cursor'):
            self.canvas.configure(cursor='')
        if self._vc_hover_idx != -1 or self._vc_hover_del:
            self._vc_hover_idx, self._vc_hover_del = -1, False
            self._vc_paint()

    def _vc_click(self, e):
        x, y = self.canvas.canvasx(e.x), self.canvas.canvasy(e.y)
        for x1, y1, x2, y2, kind, payload in self._vc_hits:
            if not (x1 <= x <= x2 and y1 <= y <= y2):
                continue
            if kind == 'check':
                if self.multi_mode:
                    self._toggle_select(payload, payload.get('id') not in self.selected)
                else:
                    self._toggle_done(payload, not bool(payload.get('done')))
                return 'break'
            if kind == 'open':
                if not self.multi_mode:
                    self.open_editor(payload)
                return 'break'
            if kind == 'del':
                self._on_card_del(e, payload)
                return 'break'
            if kind == 'img':
                self._quick_view(payload)
                return 'break'
            if kind == 'more':
                self._show_more_cards()
                return 'break'
        return None

    def save_and_refresh(self):
        # 孤儿图片统一在启动时与退出时清理，避免每次保存都全盘扫描目录
        save_data(self.data)
        self.refresh()

    def _visible(self):
        todos = list(self.data['todos'])
        f = self.data.get('filter', 'all')
        now = datetime.now()
        if f == 'active':
            todos = [t for t in todos if not t.get('done')]
        elif f == 'done':
            todos = [t for t in todos if t.get('done')]
        elif f == 'overdue':
            todos = [t for t in todos if not t.get('done')
                     and (parse_dt(t.get('due')) or datetime.max) < now]
        q = self.search_var.get().strip().lower()
        if q:
            todos = [t for t in todos if self._match_query(t, q)]
        return todos

    def _match_query(self, t, q):
        if q in t.get('title', '').lower():
            return True
        if q in t.get('note', '').lower():
            return True
        for a in t.get('attachments', []) or []:
            name = os.path.basename(a.get('path', '').rstrip('\\/')).lower()
            if q in name:
                return True
        tag_ids = t.get('tags', []) or []
        tags = self.data.get('tags', [])
        for tid in tag_ids:
            tag = tag_by_id(tags, tid)
            if tag and q in tag.get('label', '').lower():
                return True
        return False

    def _sorted(self, todos):
        field = self.data['sort'].get('field', 'due')
        desc = self.data['sort'].get('desc', False)

        def sort_value(t):
            # 旧数据没有 updated 时回退到创建时间，避免全部沉底
            v = t.get(field)
            if field == 'updated' and not v:
                v = t.get('created')
            return v

        def inner(group):
            with_t = [t for t in group if parse_dt(sort_value(t))]
            without_t = [t for t in group if not parse_dt(sort_value(t))]
            with_t.sort(key=lambda t: parse_dt(sort_value(t)), reverse=desc)
            without_t.sort(key=lambda t: parse_dt(t.get('created')) or datetime.min, reverse=desc)
            return with_t + without_t

        active = [t for t in todos if not t.get('done')]
        done = [t for t in todos if t.get('done')]
        return inner(active) + inner(done)

    def _update_stats(self):
        all_t = self.data.get('todos', [])
        total = len(all_t)
        done = sum(1 for t in all_t if t.get('done'))
        active = total - done
        now = datetime.now()
        overdue = sum(1 for t in all_t
                      if not t.get('done') and (parse_dt(t.get('due')) or datetime.max) < now)
        self.stat_var.set(f'共 {total} 项 · 已完成 {done} · 未完成 {active} · 逾期 {overdue}')

    def refresh(self):
        self._search_job = None
        self.sort_dir_btn._normal = CARD
        self.sort_dir_btn._fg = ACCENT
        self.sort_dir_btn._draw(CARD)
        self.sort_dir_btn._text = '↓' if self.data['sort'].get('desc') else '↑'
        self.sort_dir_btn._draw(CARD)
        self._update_stats()
        self._card_refs = []

        self._render_todos = self._sorted(self._visible())
        self._shown_count = min(CARD_PAGE_SIZE, len(self._render_todos))
        self._vc_hover_idx, self._vc_hover_del = -1, False
        self._vc_suspend = True
        try:
            self._vc_relayout()
        finally:
            self._vc_suspend = False
        self._vc_paint()

    def _show_more_cards(self):
        self._shown_count = min(len(self._render_todos),
                                self._shown_count + CARD_PAGE_SIZE)
        self._vc_relayout()
        self._vc_paint()

    # 卡片绘制已由 _vc_* 虚拟化渲染器接管，旧 widget 版 _render_card 已移除

    def _quick_view(self, name):
        show_image_window(self, self.data, name)

    def _toggle_done(self, todo, value):
        todo['done'] = value
        if value:
            todo['completed_at'] = datetime.now().strftime(FMT_SEC)
        else:
            todo['completed_at'] = None
        self.save_and_refresh()

    def _open_settings(self):
        SettingsDialog(self)

    def _on_delete_key(self, _e):
        if self.multi_mode:
            self._batch_delete()

    def _on_escape(self, _e):
        if self.multi_mode:
            self._exit_multi()

    def _ensure_visible_for_dialog(self):
        # 托盘驻留时主窗口处于 withdraw 状态，以它为 parent 的消息框会不可见
        try:
            if self.state() == 'withdrawn':
                self._show_window()
        except Exception:
            pass

    def _startup_reminder(self):
        now = datetime.now()
        today = now.date()
        due_today, overdue = [], []
        for t in self.data.get('todos', []):
            if t.get('done'):
                continue
            dt = parse_dt(t.get('due'))
            if not dt:
                continue
            if dt.date() < today:
                overdue.append(t)
            elif dt.date() == today:
                due_today.append(t)
        if not overdue and not due_today:
            return
        self._ensure_visible_for_dialog()
        lines = []
        if overdue:
            names = '、'.join(t.get('title', '(无标题)') for t in overdue[:5])
            lines.append(f'已逾期 {len(overdue)} 项：{names}')
        if due_today:
            names = '、'.join(t.get('title', '(无标题)') for t in due_today[:5])
            lines.append(f'今日到期 {len(due_today)} 项：{names}')
        messagebox.showinfo('待办提醒', '\n'.join(lines), parent=self)

    # ---- 临期定时提醒 ----
    DUE_SOON_MIN = DEFAULT_REMIND_MIN  # 默认临期阈值（分钟）

    def _reminder_minutes_for(self, todo):
        """每条待办的实际提醒阈值：勾选自定义用设置值，否则用默认值。"""
        if todo.get('custom_remind'):
            return normalize_remind_minutes(self.data.get('remind_minutes'))
        return self.DUE_SOON_MIN

    def _reminder_tick(self):
        now = datetime.now()
        soon, overdue = [], []
        reminded = self.data.setdefault('reminded', {})
        for t in self.data.get('todos', []):
            if t.get('done'):
                continue
            due_str = t.get('due', '')
            dt = parse_dt(due_str)
            if not dt:
                continue
            key = t.get('id') or id(t)
            # 同一截止时间只提醒一次；截止时间变化后可再次提醒，且重启后状态保留
            if reminded.get(key) == due_str:
                continue
            minutes = self._reminder_minutes_for(t)
            if dt < now:
                overdue.append(t)
                reminded[key] = due_str
            elif (dt - now) <= timedelta(minutes=minutes):
                soon.append((t, minutes))
                reminded[key] = due_str
        if soon or overdue:
            save_data(self.data)
            self._ensure_visible_for_dialog()
            lines = []
            if overdue:
                lines.append('已逾期：' + '、'.join(x.get('title', '(无标题)') for x in overdue[:5]))
            # 按提醒阈值分组，避免把自定义与默认待办混在同一句文案里
            by_min = {}
            for t, minutes in soon:
                by_min.setdefault(minutes, []).append(t)
            for minutes in sorted(by_min):
                names = '、'.join(x.get('title', '(无标题)') for x in by_min[minutes][:5])
                lines.append(f'{minutes} 分钟内到期：{names}')
            try:
                messagebox.showwarning('待办提醒', '\n'.join(lines), parent=self)
            except Exception:
                pass
        self.after(60000, self._reminder_tick)

    # ---- 系统托盘 ----
    def _setup_tray(self):
        if not HAS_TRAY:
            return
        try:
            icon_path = resource_path('logo.ico')
            if os.path.exists(icon_path):
                image = Image.open(icon_path).convert('RGBA')
            else:
                png_path = resource_path('logo.png')
                image = (Image.open(png_path).convert('RGBA')
                         if os.path.exists(png_path)
                         else Image.new('RGBA', (64, 64), (0, 113, 227, 255)))
            menu = pystray.Menu(
                pystray.MenuItem('显示主窗口', self._tray_show, default=True),
                pystray.MenuItem('退出 MyToDo', self._tray_quit),
            )
            self._tray = pystray.Icon('MyToDo', image, 'MyToDo', menu)
            self._tray.run_detached()
        except Exception:
            self._tray = None

    def _tray_show(self, *_):
        self.after(0, self._show_window)

    def _show_window(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def _on_close(self):
        if self._tray is not None:
            self.withdraw()
        else:
            self._real_quit()

    def _tray_quit(self, *_):
        self.after(0, self._real_quit)

    def _real_quit(self):
        # 清理已删除待办的提醒状态，避免长期积累；随后统一写入与扫描
        ids = {t.get('id') for t in self.data.get('todos', [])}
        reminded = self.data.setdefault('reminded', {})
        for key in list(reminded):
            if key not in ids:
                reminded.pop(key, None)
        remember_geom(self, self.data, 'main')
        sweep_orphan_images(self.data)
        try:
            if self._tray is not None:
                self._tray.stop()
        except Exception:
            pass
        self.destroy()

    def new_todo(self):
        todo = {'title': '', 'note': '', 'start': '', 'due': '', 'priority': 'normal',
                'tags': [], 'images': [], 'done': False, 'created': '', 'updated': '',
                'completed_at': None}
        TodoEditor(self, self, todo, is_new=True)

    def open_editor(self, todo):
        key = todo.get('id') or id(todo)
        existing = self._editors.get(key)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            existing.focus_force()
            return
        TodoEditor(self, self, todo, is_new=False)


def main():
    app = TodoApp()
    app.mainloop()

if __name__ == '__main__':
    main()
