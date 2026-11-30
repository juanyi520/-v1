#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抖音直播助手 · 界面版（浅色现代化界面 · 黑色主色）
------------------------------------------------------------
设计说明（只改界面与外围工具，不改核心业务逻辑）：
· 浅色主题：#f4f5f7 背景 + 白色卡片 + 细描边，形成清晰层次
· 主色：原红色统一改为近黑 #14161b，用「填色块 / 字重 / 明度」建立层次
· 圆角统一：卡片 18、按钮 12、输入框 10、标签胶囊 18
· 字阶：标题 25/粗 → 页标题 16/粗 → 正文 14 → 辅助 12 → 说明 11
· 交互状态：悬停变色、禁用置灰、输入框聚焦描边、行勾选颜色过渡
· 动效：标签切换主色渐变 + 顶部扫光、释放内存进度平滑推进、
        运行指示灯呼吸、操作结果浮层滑入，均基于 after 逐帧、开销极小
· 自适应：开启 DPI 感知，窗口尺寸按系统缩放反算，避免溢出屏幕

集成能力：
· 设备检测：adbutils 扫描 + 品牌型号读取，结果同步到设备列表与运行日志
· 一键释放内存：返回桌面 → app_stop → adb force-stop/am kill，逐台进度反馈
"""

import os
import sys
import re
import json
import math
import time
import queue
import threading
import importlib.util
import tkinter as tk
from tkinter import messagebox
from concurrent.futures import ThreadPoolExecutor, as_completed

import customtkinter as ctk

import runtime_config as rc

APP_NAME = "抖音直播助手"
APP_DIR = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
           else os.path.dirname(os.path.abspath(__file__)))
CORE_FILENAME = "抖音直播助手-dsh(3).py"
RULE_FILENAME = "评论规则.json"          # 机型规则（结构化，界面维护）
PRESET_FILENAME = "评论预设.txt"          # 旧版文本预设（仅用于一次性迁移）
RELEASE_PACKAGE = "com.ss.android.ugc.aweme"

# 与核心一致的台词校验：表情 / 颜文字
EMOJI_RE_UI = re.compile(
    "[\U0001F300-\U0001FAFF\U00002700-\U000027BF\U0001F600-\U0001F64F"
    "\U00002600-\U000026FF\U0001F900-\U0001F9FF\uFE0F]"
)


def _model_match(rule_model, device_model):
    """机型匹配（与核心 model_matches 同规则）：归一化后相等或互相包含"""
    def norm(x):
        x = str(x or "").upper()
        for ch in " \t\r\n-_()（）[]【】/\\·.":
            x = x.replace(ch, "")
        return x
    a, b = norm(rule_model), norm(device_model)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def _fmt_clock(seconds):
    """统一时间格式：90 → 01:30（分:秒，与核心 fmt_clock 一致）"""
    try:
        s = int(round(float(seconds)))
    except Exception:
        s = 0
    s = max(0, s)
    return f"{s // 60:02d}:{s % 60:02d}"


def _rule_seconds(rule):
    """规则内部结构 {"m": 分, "s": 秒} → 总秒数；非法返回 None"""
    try:
        m = int(float(str(rule.get("m", 0)).strip() or 0))
        s = int(float(str(rule.get("s", 0)).strip() or 0))
    except Exception:
        return None
    if m < 0 or s < 0:
        return None
    return m * 60 + s


# ---------------- 浅色主题令牌 ----------------
P = {
    "bg": "#f4f5f7",
    "surface": "#ffffff",
    "surface2": "#f2f4f7",
    "surface3": "#e8ebf0",
    "stroke": "#e3e7ee",
    "stroke2": "#d5dae3",
    "text": "#1b1f27",
    "text2": "#3d4451",
    "muted": "#6b7280",
    # 主色：原 #e8395a 红色统一改为黑色系
    "ink": "#14161b",
    "ink_h": "#2f343d",
    "ink_soft": "#eceef2",
    "ink_line": "#b6bcc7",
    "on_ink": "#ffffff",
    "ok": "#0f9b83",
    "ok_soft": "#c9ece4",
    "warn": "#b7791f",
    "log_bg": "#fbfcfe",
}

# 兼容旧命名（原代码里 accent / accent_h / accent_soft / danger）
P["accent"] = P["ink"]
P["accent_h"] = P["ink_h"]
P["accent_soft"] = P["ink_soft"]
P["danger"] = P["ink"]


# ============================================================
# 颜色 / 动画小工具
# ============================================================
def _hex_rgb(c):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def lerp_color(a, b, t):
    """两色线性插值，用于悬停 / 选中 / 淡出等过渡"""
    t = 0.0 if t < 0 else (1.0 if t > 1 else t)
    ar, ag, ab = _hex_rgb(a)
    br, bg, bb = _hex_rgb(b)
    return "#%02x%02x%02x" % (round(ar + (br - ar) * t),
                              round(ag + (bg - ag) * t),
                              round(ab + (bb - ab) * t))


def ease_out(t):
    return 1 - (1 - t) ** 3


def enable_dpi_awareness():
    """高 DPI 感知：避免 125% / 150% 缩放下文字发虚、窗口溢出"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def ensure_adb():
    """确保 adbutils 能找到 adb：exe 同目录 → 常见位置 → PATH"""
    if os.environ.get("ADBUTILS_ADB_PATH"):
        return
    import shutil
    for path in (os.path.join(APP_DIR, "adb.exe"),
                 os.path.join(APP_DIR, "platform-tools", "adb.exe"),
                 r"C:\Users\666\adb.exe"):
        if os.path.exists(path):
            os.environ["ADBUTILS_ADB_PATH"] = path
            return
    found = shutil.which("adb")
    if found:
        os.environ["ADBUTILS_ADB_PATH"] = found


def core_file_path():
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(os.path.join(getattr(sys, "_MEIPASS", APP_DIR), CORE_FILENAME))
    candidates.append(os.path.join(APP_DIR, CORE_FILENAME))
    for p in candidates:
        if os.path.exists(p):
            return p
    return candidates[0]


def load_core(rule_path=None):
    spec = importlib.util.spec_from_file_location("douyin_core", core_file_path())
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.BASE_DIR = APP_DIR
    mod.COMMENT_RULE_FILE = rule_path or os.path.join(APP_DIR, RULE_FILENAME)
    mod.COMMENT_PRESET_FILE = os.path.join(APP_DIR, PRESET_FILENAME)
    mod.COMMENT_SCRIPT_FILE = os.path.join(APP_DIR, "comment_script.json")
    return mod


class LogPipe:
    """把核心脚本的 print 重定向到界面日志队列"""

    def __init__(self, q, orig=None):
        self.q, self.orig = q, orig

    def write(self, s):
        if not s:
            return
        self.q.put(s)
        if self.orig is not None:
            try:
                self.orig.write(s)
            except Exception:
                pass

    def flush(self):
        if self.orig is not None:
            try:
                self.orig.flush()
            except Exception:
                pass


class App(ctk.CTk):
    def __init__(self):
        ctk.set_appearance_mode("light")
        super().__init__(fg_color=P["bg"])

        self.title(APP_NAME)
        self.minsize(900, 600)

        self.f_title = ctk.CTkFont(family="Microsoft YaHei UI", size=25, weight="bold")
        self.f_h = ctk.CTkFont(family="Microsoft YaHei UI", size=16, weight="bold")
        self.f_body = ctk.CTkFont(family="Microsoft YaHei UI", size=14)
        self.f_small = ctk.CTkFont(family="Microsoft YaHei UI", size=12)
        self.f_tiny = ctk.CTkFont(family="Microsoft YaHei UI", size=11)
        self.f_btn = ctk.CTkFont(family="Microsoft YaHei UI", size=14, weight="bold")
        self.f_tab = ctk.CTkFont(family="Microsoft YaHei UI", size=13)
        self.f_mono = ctk.CTkFont(family="Consolas", size=13)
        self.f_err = ctk.CTkFont(family="Microsoft YaHei UI", size=11, weight="bold")

        # 启动前配置：控件变量、错误提示、当前只读快照
        self.cfg_snapshot = None
        self.cfg_vars = {}
        self.cfg_bools = {}
        self.cfg_widgets = []
        self.cfg_widget_map = {}
        self.cfg_hints = {}
        self.cfg_hint_text = {}
        self.cfg_errors = []
        self._cfg_raw, self._cfg_note = rc.load_file(APP_DIR)

        self.core = None
        self.log_queue = queue.Queue()
        self.device_queue = queue.Queue()
        self.ui_queue = queue.Queue()
        self.selected = {}
        self.dev_rows = {}
        self.row_note = {}
        self.device_models = {}
        self.all_serials = []
        # 评论规则编辑状态（时间精确到秒；机型规则 + 设备专属规则）
        self.cmt_rules = {}          # {机型: [{"m": 分, "s": 秒, "text": 文案}]}
        self.cmt_order = []          # 机型展示顺序
        self.cmt_dev_rules = {}      # {serial: [{"m", "s", "text"}]} 设备专属规则
        self.cmt_devices = {}        # {serial: 机型} 设备→机型记忆（含已离线）
        self.cmt_mode = "model"      # 左侧视图：model / device
        self.cmt_model = ""          # 当前编辑的机型
        self.cmt_serial = ""         # 当前编辑的设备
        self.cmt_rows = []           # 当前渲染的编辑行
        self.cmt_row_widgets = []    # 需要随锁定一起禁用的输入控件
        self.cmt_lockables = []      # 需要随锁定一起禁用的按钮
        self.cmt_head_buttons = []   # 右侧标题栏按钮（会随视图重建）
        self.cmt_locked = False
        self.cmt_dirty = False
        self._cmt_pending = None
        self.run_state = "idle"
        self.run_started_at = None
        self.stop_requested_at = None
        self.run_id = 0
        self._stop_watchdog_after = None
        self._finish_logged = False
        self.worker = None
        self.scheduler_thread = None
        self._orig_stdout = sys.stdout
        self.tab_buttons = {}
        self.tab_colors = {}
        self.pages = {}
        self.active_tab = "评论预设"

        # 设备检测 / 内存释放状态
        self.scanning = False
        self.scan_dots = 0
        self.scan_verbose = False
        self.mem_busy = False
        self.mem_total = 0
        self.mem_done = 0
        self.mem_ok = 0
        self.mem_fail = 0
        self._toast_win = None
        self._toast_after = None

        self._ui()
        self._place_window()

        sys.stdout = LogPipe(self.log_queue, self._orig_stdout)
        sys.stderr = sys.stdout

        self.after(300, lambda: self.btn_start.focus_set())
        self.after(80, self._load_core_async)
        self.after(160, self._drain_log)
        self.after(60, self._pump_ui)
        self.after(600, self._poll_devices)
        self.after(500, self._tick_clock)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        try:
            # 全局 ESC：任何控件有焦点时都能立即停止
            self.bind_all("<Escape>", self._on_escape_stop)
        except Exception:
            pass

    # ============================================================
    # 动画内核（基于 after 的轻量逐帧，不阻塞主线程）
    # ============================================================
    def _ui_call(self, fn):
        """工作线程 → 主线程：只入队，由主线程的 _pump_ui 执行（不跨线程碰 Tk）"""
        try:
            self.ui_queue.put(fn)
        except Exception:
            pass

    def _pump_ui(self):
        """主线程定时取出回调执行，窗口关闭后停止（每轮限 50 个，避免抢占主线程）"""
        n = 0
        while n < 50:
            try:
                fn = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            n += 1
            try:
                fn()
            except Exception as e:
                try:
                    print(f"[界面] 回调异常：{e}", flush=True)
                except Exception:
                    pass
        try:
            if self.winfo_exists():
                self.after(60, self._pump_ui)
        except Exception:
            pass

    def _animate(self, ms, on_frame, on_done=None, interval=16):
        if ms <= 0:
            try:
                on_frame(1.0)
            except tk.TclError:
                return
            if on_done:
                on_done()
            return
        t0 = time.perf_counter()

        def tick():
            try:
                if not self.winfo_exists():
                    return
                raw = (time.perf_counter() - t0) * 1000.0 / ms
                if raw >= 1.0:
                    on_frame(1.0)
                    if on_done:
                        on_done()
                    return
                on_frame(ease_out(raw))
                self.after(interval, tick)
            except tk.TclError:
                pass

        tick()

    # ============================================================
    # 窗口与整体结构
    # ============================================================
    def _work_area(self):
        """可用工作区（排除任务栏），避免窗口被任务栏遮挡或溢出"""
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes
                rect = wintypes.RECT()
                if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0,
                                                              ctypes.byref(rect), 0):
                    return (rect.left, rect.top,
                            rect.right - rect.left, rect.bottom - rect.top)
            except Exception:
                pass
        return 0, 0, self.winfo_screenwidth(), self.winfo_screenheight()

    def _place_window(self):
        """CTk 的 geometry 会按系统缩放放大宽高，这里反算逻辑尺寸，保证不溢出"""
        self.update_idletasks()
        try:
            k = float(self._get_window_scaling())
        except Exception:
            k = 1.0
        wx, wy, ww, wh = self._work_area()
        # CTk 的 geometry 用逻辑像素（会再乘 k 变成物理像素），先把工作区换算成逻辑尺寸
        ww_l, wh_l = int(ww / k), int(wh / k)
        w = min(1240, ww_l - 16)
        h = min(700, wh_l - 12)
        x = wx + max(0, (ww - int(w * k)) // 2)
        y = wy + max(0, (wh - int(h * k)) // 2 - int(4 * k))
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        self._header()

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=24, pady=(2, 4))
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=0, minsize=396)
        body.grid_columnconfigure(1, weight=1)

        self._device_card(body)
        self._content(body)
        self._footer()

    def _header(self):
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=26, pady=(18, 8))
        head.grid_columnconfigure(1, weight=1)

        left = ctk.CTkFrame(head, fg_color="transparent")
        left.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(left, text="抖音直播助手", font=self.f_title,
                     text_color=P["text"]).pack(anchor="w")
        ctk.CTkLabel(left, text="多设备进房 · 自动点赞 · 预设评论 · 掉线自愈 · 设备检测",
                     font=self.f_tiny, text_color=P["muted"]).pack(anchor="w", pady=(2, 0))

        right = ctk.CTkFrame(head, fg_color="transparent")
        right.grid(row=0, column=2, sticky="e")

        self.pill = ctk.CTkFrame(right, corner_radius=18, fg_color=P["surface"],
                                 border_width=1, border_color=P["stroke"], height=38)
        self.pill.pack(side="right")
        self.pill_dot = ctk.CTkLabel(self.pill, text="●", font=self.f_tiny,
                                     text_color=P["muted"], width=14)
        self.pill_dot.pack(side="left", padx=(14, 5), pady=8)
        self.pill_text = ctk.CTkLabel(self.pill, text="未运行", font=self.f_small,
                                      text_color=P["muted"])
        self.pill_text.pack(side="left", padx=(0, 16), pady=8)

        self.clock_lbl = ctk.CTkLabel(right, text="00:00", font=ctk.CTkFont(
            family="Consolas", size=16), text_color=P["muted"])
        self.clock_lbl.pack(side="right", padx=(0, 16))

    def _device_card(self, parent):
        card = ctk.CTkFrame(parent, corner_radius=18, fg_color=P["surface"],
                            border_width=1, border_color=P["stroke"])
        card.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        card.grid_rowconfigure(2, weight=1)
        card.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 2))
        ctk.CTkLabel(top, text="设备", font=self.f_h, text_color=P["text"]).pack(side="left")
        self.btn_scan = ctk.CTkButton(
            top, text="检测设备", width=84, height=30, corner_radius=9,
            fg_color=P["surface2"], hover_color=P["surface3"],
            text_color=P["text2"], font=self.f_tiny,
            command=lambda: self._refresh_devices(user=True))
        self.btn_scan.pack(side="right")

        self.dev_count = ctk.CTkLabel(card, text="正在检测设备…", font=self.f_tiny,
                                      text_color=P["muted"], anchor="w")
        self.dev_count.grid(row=1, column=0, sticky="ew", padx=18, pady=(2, 10))

        self.dev_list = ctk.CTkScrollableFrame(
            card, fg_color="transparent", corner_radius=0,
            scrollbar_button_color=P["surface3"], scrollbar_button_hover_color=P["stroke2"])
        self.dev_list.grid(row=2, column=0, sticky="nsew", padx=9, pady=(0, 4))
        self.dev_list.grid_columnconfigure(0, weight=1)

        ops = ctk.CTkFrame(card, fg_color="transparent")
        ops.grid(row=3, column=0, sticky="ew", padx=14, pady=(6, 0))
        # 释放内存：与选中操作分离到右侧，避免误触
        self.mem_btn = ctk.CTkButton(
            ops, text="释放内存", width=92, height=28, corner_radius=8,
            fg_color=P["surface2"], hover_color=P["ink_soft"],
            text_color=P["text2"], font=self.f_tiny, command=self._on_release_memory)
        self.mem_btn.pack(side="right", padx=(8, 0))
        for text, cmd in (("全选", lambda: self._select_all(True)),
                          ("全不选", lambda: self._select_all(False)),
                          ("反选", self._invert_select)):
            ctk.CTkButton(ops, text=text, width=58, height=28, corner_radius=8,
                          fg_color=P["surface2"], hover_color=P["surface3"],
                          text_color=P["muted"], font=self.f_tiny,
                          command=cmd).pack(side="left", padx=(0, 7))

        # 释放内存进度面板（默认隐藏，执行时滑入）
        self.mem_panel = ctk.CTkFrame(card, fg_color="transparent")
        self.mem_panel.grid(row=4, column=0, sticky="ew", padx=18, pady=(10, 0))
        self.mem_panel.grid_columnconfigure(0, weight=1)
        self.mem_lbl = ctk.CTkLabel(self.mem_panel, text="", font=self.f_tiny,
                                    text_color=P["muted"], anchor="w")
        self.mem_lbl.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        self.mem_bar = ctk.CTkProgressBar(self.mem_panel, height=6, corner_radius=3,
                                          fg_color=P["surface3"],
                                          progress_color=P["ink"], border_width=0)
        self.mem_bar.grid(row=1, column=0, sticky="ew")
        self.mem_bar.set(0)
        self.mem_panel.grid_remove()

        ctk.CTkLabel(card, text="点击设备行即可勾选 / 取消，仅选中设备参与运行与清理",
                     font=self.f_tiny, text_color=P["muted"], anchor="w",
                     wraplength=340, justify="left").grid(
            row=5, column=0, sticky="ew", padx=18, pady=(8, 14))

    def _content(self, parent):
        right = ctk.CTkFrame(parent, corner_radius=18, fg_color=P["surface"],
                             border_width=1, border_color=P["stroke"])
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_rowconfigure(1, weight=1)
        right.grid_columnconfigure(0, weight=1)

        # 自绘标签栏：选中=浅灰胶囊+黑字，未选中=白底+灰字，切换做颜色渐变
        bar = ctk.CTkFrame(right, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 6))
        for name in ("评论预设", "运行日志", "启动配置"):
            btn = ctk.CTkButton(bar, text=name, width=104, height=36, corner_radius=18,
                                fg_color=P["surface"], hover_color=P["surface2"],
                                text_color=P["muted"], font=self.f_tab,
                                command=lambda n=name: self._select_tab(n))
            btn.pack(side="left", padx=(0, 6))
            self.tab_buttons[name] = btn
            self.tab_colors[name] = (P["surface"], P["muted"])

        body = ctk.CTkFrame(right, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 14))
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)
        self.page_host = body

        for name, builder in (("评论预设", self._preset_page),
                              ("运行日志", self._log_page),
                              ("启动配置", self._params_page)):
            page = ctk.CTkFrame(body, fg_color="transparent")
            # 用 place 铺满容器：切换时只移动位置，不改变尺寸，避免文本框重排造成抖动
            page.place(x=0, y=0, relwidth=1, relheight=1)
            builder(page)
            self.pages[name] = page

        self._select_tab("评论预设", animate=False)

    def _select_tab(self, name, animate=True):
        if name not in self.pages:
            return
        prev = self.active_tab
        self.active_tab = name
        for n, btn in self.tab_buttons.items():
            on = (n == name)
            try:
                btn.configure(hover_color=P["accent_soft"] if on else P["surface2"])
            except Exception:
                pass
            if n == name or n == prev:
                self._animate_tab(n, on, animate)
        page = self.pages[name]
        page.tkraise()
        if animate and prev != name:
            # 页面内容轻微上移入场（仅位移，尺寸不变）
            self._animate(190, lambda t: page.place_configure(y=int(8 * (1 - t))))

    def _animate_tab(self, name, on, animate=True):
        btn = self.tab_buttons.get(name)
        if btn is None:
            return
        b0, f0 = self.tab_colors.get(name, (P["surface"], P["muted"]))
        b1 = P["accent_soft"] if on else P["surface"]
        f1 = P["ink"] if on else P["muted"]
        self.tab_colors[name] = (b1, f1)
        if not animate:
            try:
                btn.configure(fg_color=b1, text_color=f1)
            except Exception:
                pass
            return

        def frame(t):
            if not btn.winfo_exists():
                return
            btn.configure(fg_color=lerp_color(b0, b1, t),
                          text_color=lerp_color(f0, f1, t))

        self._animate(170, frame)

    def _preset_page(self, page):
        """评论预设：机型 / 设备 双视图，时间精确到秒，设备关联可直接点选"""
        page.grid_columnconfigure(0, weight=0)
        page.grid_columnconfigure(1, weight=1)
        page.grid_rowconfigure(1, weight=1)

        # ---------- 顶部工具条 ----------
        bar = ctk.CTkFrame(page, fg_color="transparent")
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(2, 10))
        ctk.CTkLabel(bar, text="评论规则", font=self.f_h,
                     text_color=P["text"]).pack(side="left")
        ctk.CTkLabel(bar, text="时间精确到秒 · 可按机型批量配置，也可按设备单独指定",
                     font=self.f_tiny, text_color=P["muted"]).pack(side="left", padx=(12, 0), pady=(4, 0))

        btn_save = ctk.CTkButton(bar, text="保存并生效", width=108, height=34, corner_radius=10,
                                 fg_color=P["accent"], hover_color=P["accent_h"],
                                 text_color=P["on_ink"], font=self.f_btn,
                                 command=lambda: self._cmt_save())
        btn_save.pack(side="right")
        btn_reload = ctk.CTkButton(bar, text="重新载入", width=84, height=34, corner_radius=10,
                                   fg_color=P["surface2"], hover_color=P["surface3"],
                                   text_color=P["text2"], font=self.f_small,
                                   command=self._cmt_load)
        btn_reload.pack(side="right", padx=(0, 8))
        btn_check = ctk.CTkButton(bar, text="校验", width=60, height=34, corner_radius=10,
                                  fg_color=P["surface2"], hover_color=P["surface3"],
                                  text_color=P["text2"], font=self.f_small,
                                  command=lambda: self._cmt_validate())
        btn_check.pack(side="right", padx=(0, 8))
        self.preset_buttons = [btn_save, btn_reload, btn_check]

        # ---------- 左：机型 / 设备 双视图 ----------
        left = ctk.CTkFrame(page, width=214, corner_radius=16, fg_color=P["surface"],
                            border_width=1, border_color=P["stroke"])
        left.grid(row=1, column=0, sticky="nsw", padx=(0, 12))
        left.grid_propagate(False)
        left.grid_rowconfigure(2, weight=1)
        left.grid_columnconfigure(0, weight=1)

        lhead = ctk.CTkFrame(left, fg_color="transparent")
        lhead.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        self.cmt_mode_model_btn = ctk.CTkButton(
            lhead, text="按机型", width=62, height=26, corner_radius=8,
            fg_color=P["ink"], hover_color=P["ink_h"], text_color=P["on_ink"],
            font=self.f_tiny, command=lambda: self._cmt_set_mode("model"))
        self.cmt_mode_model_btn.pack(side="left")
        self.cmt_mode_dev_btn = ctk.CTkButton(
            lhead, text="按设备", width=62, height=26, corner_radius=8,
            fg_color=P["surface2"], hover_color=P["surface3"], text_color=P["text2"],
            font=self.f_tiny, command=lambda: self._cmt_set_mode("device"))
        self.cmt_mode_dev_btn.pack(side="left", padx=(6, 0))
        self.cmt_count_lbl = ctk.CTkLabel(lhead, text="0", font=self.f_tiny,
                                          text_color=P["muted"])
        self.cmt_count_lbl.pack(side="right")

        self.cmt_model_list = ctk.CTkScrollableFrame(
            left, fg_color="transparent", scrollbar_button_color=P["surface3"],
            scrollbar_button_hover_color=P["stroke2"])
        self.cmt_model_list.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0, 6))
        self.cmt_model_list.grid_columnconfigure(0, weight=1)

        # 机型视图底部操作
        self.cmt_ops_model = ctk.CTkFrame(left, fg_color="transparent")
        self.cmt_ops_model.grid(row=3, column=0, sticky="ew", padx=10, pady=(6, 12))
        btn_add_model = ctk.CTkButton(self.cmt_ops_model, text="＋  新增机型", height=32,
                                      corner_radius=9, fg_color=P["ink"], hover_color=P["ink_h"],
                                      text_color=P["on_ink"], font=self.f_small,
                                      command=self._cmt_add_model)
        btn_add_model.pack(fill="x")
        self.cmt_btn_import = ctk.CTkButton(self.cmt_ops_model, text="从已连接设备导入",
                                            height=30, corner_radius=9,
                                            fg_color=P["surface2"], hover_color=P["surface3"],
                                            text_color=P["text2"], font=self.f_tiny,
                                            command=self._cmt_import_devices)
        self.cmt_btn_import.pack(fill="x", pady=(6, 0))

        # 设备视图底部操作
        self.cmt_ops_device = ctk.CTkFrame(left, fg_color="transparent")
        self.cmt_ops_device.grid(row=3, column=0, sticky="ew", padx=10, pady=(6, 12))
        btn_redetect = ctk.CTkButton(self.cmt_ops_device, text="重新检测设备", height=32,
                                     corner_radius=9, fg_color=P["ink"], hover_color=P["ink_h"],
                                     text_color=P["on_ink"], font=self.f_small,
                                     command=lambda: self._refresh_devices(user=True))
        btn_redetect.pack(fill="x")
        ctk.CTkLabel(self.cmt_ops_device, text="检测后自动列出每台设备的机型",
                     font=self.f_tiny, text_color=P["muted"], justify="left").pack(
            anchor="w", pady=(6, 0))
        self.cmt_lockables = [btn_add_model, self.cmt_btn_import]
        self.cmt_ops_device.grid_remove()

        # ---------- 右：规则编辑区 ----------
        right = ctk.CTkFrame(page, corner_radius=16, fg_color=P["surface"],
                             border_width=1, border_color=P["stroke"])
        right.grid(row=1, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(4, weight=1)

        rhead = ctk.CTkFrame(right, fg_color="transparent")
        rhead.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 0))
        # 先给按钮留出固定空间，副标题再长也不会把按钮挤出边界
        self.cmt_head_btns = ctk.CTkFrame(rhead, fg_color="transparent")
        self.cmt_head_btns.pack(side="right")
        self.cmt_head_box = ctk.CTkFrame(rhead, fg_color="transparent")
        self.cmt_head_box.pack(side="left", fill="x", expand=True)
        self.cmt_title = ctk.CTkLabel(self.cmt_head_box, text="未选择机型", font=self.f_h,
                                      text_color=P["text"], anchor="w")
        self.cmt_title.pack(anchor="w")
        self.cmt_sub = ctk.CTkLabel(self.cmt_head_box, text="", font=self.f_tiny,
                                    text_color=P["muted"], anchor="w")
        self.cmt_sub.pack(anchor="w", pady=(2, 0))

        # 关联设备 / 机型来源
        self.cmt_chips = ctk.CTkFrame(right, fg_color="transparent")
        self.cmt_chips.grid(row=1, column=0, sticky="ew", padx=18, pady=(6, 0))

        # 时间轴：按秒定位每条规则的发送时刻
        self.cmt_timeline = tk.Canvas(right, height=56, bg=P["surface"],
                                      highlightthickness=0, bd=0)
        self.cmt_timeline.grid(row=2, column=0, sticky="ew", padx=12, pady=(6, 2))
        self.cmt_timeline.bind("<Configure>", lambda e: self._cmt_draw_timeline())

        ctk.CTkLabel(right, text="时间格式「分:秒」（秒 00–59） · 同一目标按时间升序发送 · "
                                "设备专属规则优先于机型规则",
                     font=self.f_tiny, text_color=P["muted"], anchor="w").grid(
            row=3, column=0, sticky="ew", padx=22, pady=(0, 6))

        self.cmt_list = ctk.CTkScrollableFrame(
            right, fg_color="transparent", scrollbar_button_color=P["surface3"],
            scrollbar_button_hover_color=P["stroke2"])
        self.cmt_list.grid(row=4, column=0, sticky="nsew", padx=8, pady=(0, 10))
        self.cmt_list.grid_columnconfigure(0, weight=1)

        # ---------- 底部状态 ----------
        foot = ctk.CTkFrame(page, fg_color="transparent")
        foot.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.preset_status = ctk.CTkLabel(foot, text="尚未载入规则", font=self.f_tiny,
                                          text_color=P["muted"], anchor="w")
        self.preset_status.pack(side="left")
        self.cmt_file_lbl = ctk.CTkLabel(foot, text=RULE_FILENAME, font=self.f_tiny,
                                         text_color=P["muted"])
        self.cmt_file_lbl.pack(side="right")

    def _log_page(self, page):
        page.grid_rowconfigure(1, weight=1)
        page.grid_columnconfigure(0, weight=1)

        bar = ctk.CTkFrame(page, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", pady=(2, 8))
        ctk.CTkLabel(bar, text="实时日志", font=self.f_h,
                     text_color=P["text"]).pack(side="left")
        self.autoscroll = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(bar, text="自动滚动", variable=self.autoscroll, font=self.f_tiny,
                        text_color=P["muted"], fg_color=P["accent"],
                        hover_color=P["accent_h"], border_color=P["stroke2"],
                        checkmark_color=P["on_ink"], checkbox_width=18, checkbox_height=18,
                        corner_radius=5, border_width=2).pack(side="right", padx=(8, 0))
        ctk.CTkButton(bar, text="清空", width=62, height=30, corner_radius=9,
                      fg_color=P["surface2"], hover_color=P["surface3"],
                      text_color=P["text2"], font=self.f_tiny,
                      command=self._clear_log).pack(side="right", padx=(0, 10))
        ctk.CTkButton(bar, text="打开目录", width=84, height=30, corner_radius=9,
                      fg_color=P["surface2"], hover_color=P["surface3"],
                      text_color=P["text2"], font=self.f_tiny,
                      command=lambda: os.startfile(APP_DIR)).pack(side="right", padx=(0, 8))

        self.log_box = ctk.CTkTextbox(page, corner_radius=12, fg_color=P["log_bg"],
                                      border_width=1, border_color=P["stroke"],
                                      font=self.f_mono, wrap="word",
                                      text_color=P["text"],
                                      scrollbar_button_color=P["surface3"])
        self.log_box.grid(row=1, column=0, sticky="nsew")
        raw = self.log_box._textbox
        raw.configure(state="disabled", spacing1=1, spacing3=3)
        for tag, color in (("info", P["text2"]), ("ok", P["ok"]), ("warn", P["warn"]),
                           ("err", P["ink"]), ("sys", P["ink"])):
            raw.tag_config(tag, foreground=color)
        # 原红色强调改为「黑色加粗」，保持错误/系统事件的层次感
        raw.tag_config("err", font=("Consolas", 13, "bold"))
        raw.tag_config("sys", font=("Consolas", 13, "bold"))

    def _params_page(self, page):
        """启动前配置页：分组展示全部配置项；开始运行后整页锁定为只读快照"""
        page.grid_rowconfigure(2, weight=1)
        page.grid_columnconfigure(0, weight=1)

        bar = ctk.CTkFrame(page, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", pady=(2, 6))
        bar.grid_columnconfigure(1, weight=1)

        self.cfg_badge = ctk.CTkLabel(bar, text="未锁定", width=236, height=30,
                                      corner_radius=15, fg_color=P["surface2"],
                                      text_color=P["muted"], font=self.f_tiny)
        self.cfg_badge.grid(row=0, column=0, sticky="w")

        self.btn_save_cfg = ctk.CTkButton(
            bar, text="保存配置", width=92, height=30, corner_radius=9,
            fg_color=P["surface2"], hover_color=P["surface3"],
            text_color=P["text2"], font=self.f_tiny, command=self._on_save_config)
        self.btn_save_cfg.grid(row=0, column=2, padx=(8, 0))

        self.btn_reset_cfg = ctk.CTkButton(
            bar, text="恢复默认", width=78, height=30, corner_radius=9,
            fg_color=P["surface2"], hover_color=P["surface3"],
            text_color=P["muted"], font=self.f_tiny, command=self._on_reset_config)
        self.btn_reset_cfg.grid(row=0, column=3, padx=(8, 0))

        self.cfg_intro = ctk.CTkLabel(
            page, text=self._cfg_intro_text(True), font=self.f_tiny,
            text_color=P["muted"], anchor="w", justify="left")
        self.cfg_intro.grid(row=1, column=0, sticky="ew", pady=(0, 6))

        scroll = ctk.CTkScrollableFrame(
            page, fg_color="transparent", corner_radius=0,
            scrollbar_button_color=P["surface3"],
            scrollbar_button_hover_color=P["stroke2"])
        scroll.grid(row=2, column=0, sticky="nsew")
        scroll.grid_columnconfigure(0, weight=1)

        row_idx = 0
        for group in rc.GROUPS:
            head = ctk.CTkFrame(scroll, fg_color="transparent")
            head.grid(row=row_idx, column=0, sticky="ew", padx=2,
                      pady=(12 if row_idx else 0, 5))
            head.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(head, text=group, font=ctk.CTkFont(
                family="Microsoft YaHei UI", size=12, weight="bold"),
                text_color=P["text"]).grid(row=0, column=0, sticky="w")
            ctk.CTkFrame(head, height=1, fg_color=P["stroke"]).grid(
                row=0, column=1, sticky="ew", padx=(10, 2))
            row_idx += 1

            for f in rc.FIELDS:
                if f.group != group:
                    continue
                row = ctk.CTkFrame(scroll, fg_color="transparent")
                row.grid(row=row_idx, column=0, sticky="ew", padx=2, pady=(4, 2))
                row.grid_columnconfigure(1, weight=1)
                ctk.CTkLabel(row, text=f.label, width=142, anchor="w",
                             font=self.f_body, text_color=P["text"]).grid(
                    row=0, column=0, sticky="w")

                value = self._cfg_raw.get(f.key, f.default)
                if f.kind == "bool":
                    var = tk.BooleanVar(value=bool(value))
                    self.cfg_bools[f.key] = var
                    w = ctk.CTkSwitch(row, text="开" if var.get() else "关",
                                      variable=var, width=44, height=22,
                                      switch_width=42, switch_height=22,
                                      progress_color=P["ink"], button_color=P["surface"],
                                      button_hover_color=P["surface"],
                                      fg_color=P["surface3"], border_width=0,
                                      text_color=P["muted"], font=self.f_tiny)
                    w.configure(command=lambda v=var, sw=w:
                                sw.configure(text="开" if v.get() else "关"))
                    w.grid(row=0, column=1, sticky="w")
                else:
                    var = tk.StringVar(value=self._cfg_text(f, value))
                    self.cfg_vars[f.key] = var
                    width = 230 if f.kind in ("str", "file") else 96
                    w = ctk.CTkEntry(row, textvariable=var, width=width, height=32,
                                     corner_radius=9, fg_color=P["surface2"],
                                     border_width=1, border_color=P["stroke"],
                                     text_color=P["text"], font=self.f_small)
                    w.grid(row=0, column=1, sticky="w")
                    w.bind("<FocusIn>", lambda e, x=w: x.configure(border_color=P["accent"]))
                    w.bind("<FocusOut>", lambda e, x=w: x.configure(border_color=P["stroke"]))
                self.cfg_widgets.append(w)
                self.cfg_widget_map[f.key] = w

                hint_text = (f"{f.type_name()} · 默认 {f.default_text()} · "
                             f"{f.range_text()} · {f.hint}")
                self.cfg_hint_text[f.key] = hint_text
                hint = ctk.CTkLabel(row, text=hint_text, font=self.f_tiny,
                                    text_color=P["muted"], anchor="w",
                                    wraplength=420, justify="left")
                hint.grid(row=1, column=1, sticky="ew", padx=(0, 4), pady=(1, 0))
                self.cfg_hints[f.key] = hint
                row_idx += 1

        # 说明列随滚动区宽度换行（由 _tick_clock 监测宽度变化，窄窗口不裁切）
        self._cfg_scroll = scroll
        self._cfg_wrap_w = 0
        self.after(300, self._sync_cfg_wrap)

        self._set_config_editable(True)

    # ---------------- 启动前配置：采集 / 校验 / 锁定 ----------------
    def _sync_cfg_wrap(self):
        try:
            box = self._cfg_scroll.winfo_width()
        except Exception:
            return
        if box <= 1:
            return
        wrap = max(180, box - 208)
        for lbl in self.cfg_hints.values():
            try:
                lbl.configure(wraplength=wrap)
            except Exception:
                pass

    @staticmethod
    def _cfg_intro_text(editable):
        if editable:
            return ("配置只在点击「开始运行」时读取一次，随后锁定为只读快照；"
                    "本轮结束自动解锁。")
        return "本轮运行中：配置已锁定为只读快照，界面、接口与内部逻辑均不可修改。"

    @staticmethod
    def _cfg_text(f, value):
        if f.kind == "bool":
            return "开" if value else "关"
        if f.kind == "float":
            try:
                return f"{float(value):g}"
            except Exception:
                return str(value)
        return str(value)

    def _collect_cfg_raw(self):
        raw = {}
        for f in rc.FIELDS:
            if f.kind == "bool":
                raw[f.key] = bool(self.cfg_bools[f.key].get())
            else:
                raw[f.key] = self.cfg_vars[f.key].get().strip()
        return raw

    def _apply_cfg_errors(self, errors):
        self.cfg_errors = list(errors or [])
        bad = {k: m for k, m in self.cfg_errors}
        for key, lbl in self.cfg_hints.items():
            try:
                if key in bad:
                    lbl.configure(text=f"✕ {bad[key]}", text_color=P["ink"], font=self.f_err)
                else:
                    lbl.configure(text=self.cfg_hint_text[key],
                                  text_color=P["muted"], font=self.f_tiny)
            except Exception:
                pass

    def _prepare_config(self):
        """校验当前界面值并生成只读快照；失败返回 (None, []) 并在页面标红"""
        values, errors, warnings = rc.normalize(self._collect_cfg_raw())
        if errors:
            self._apply_cfg_errors(errors)
            self._select_tab("启动配置")
            detail = "\n".join(
                f"· {rc.FIELD_MAP[k].label}：{m}" for k, m in errors)
            messagebox.showwarning(APP_NAME, "以下配置不合法，请修正后再开始：\n\n" + detail)
            return None, []
        self._apply_cfg_errors([])
        return rc.ConfigSnapshot(values, source="界面"), warnings

    def _fill_config(self, values):
        for f in rc.FIELDS:
            v = values.get(f.key, f.default)
            try:
                if f.kind == "bool":
                    flag = bool(v)
                    self.cfg_bools[f.key].set(flag)
                    # 程序化赋值不会触发开关的 command，这里同步"开/关"文字
                    self.cfg_widget_map[f.key].configure(text="开" if flag else "关")
                else:
                    self.cfg_vars[f.key].set(self._cfg_text(f, v))
            except Exception:
                pass

    def _on_save_config(self):
        if self.run_state != "idle" or self.cfg_snapshot is not None:
            messagebox.showwarning(APP_NAME, "本轮配置已锁定，运行中不能保存或修改")
            return
        values, errors, warnings = rc.normalize(self._collect_cfg_raw())
        if errors:
            self._apply_cfg_errors(errors)
            detail = "\n".join(f"· {rc.FIELD_MAP[k].label}：{m}" for k, m in errors)
            messagebox.showwarning(APP_NAME, "配置有误，未保存：\n\n" + detail)
            return
        try:
            path = rc.save_file(APP_DIR, values)
        except Exception as e:
            messagebox.showerror(APP_NAME, f"配置保存失败：{e}")
            return
        self._cfg_raw = values
        self._apply_cfg_errors([])
        self.cfg_intro.configure(
            text=f"配置已保存到 {os.path.basename(path)}，将在开始运行时锁定。")
        self._toast("启动配置已保存")

    def _on_reset_config(self):
        if self.run_state != "idle":
            messagebox.showwarning(APP_NAME, "运行中配置已锁定，不能恢复默认")
            return
        if not messagebox.askokcancel(APP_NAME, "将页面上的全部参数恢复为默认值？\n（已保存的配置文件不会被删除）"):
            return
        self._fill_config(rc.default_values())
        self._apply_cfg_errors([])
        self._toast("已恢复默认值")

    def _set_config_editable(self, editable):
        state = "normal" if editable else "disabled"
        for key, w in self.cfg_widget_map.items():
            try:
                w.configure(state=state)
                if rc.FIELD_MAP[key].kind != "bool":
                    w.configure(fg_color=P["surface2"] if editable else P["surface3"],
                                text_color=P["text"] if editable else P["muted"])
            except Exception:
                pass
        for b in (self.btn_save_cfg, self.btn_reset_cfg):
            try:
                b.configure(state=state)
            except Exception:
                pass
        try:
            if editable:
                self.cfg_badge.configure(text="未锁定 · 开始运行后生效并锁定",
                                         fg_color=P["surface2"], text_color=P["muted"])
                self.cfg_intro.configure(text=self._cfg_intro_text(True))
            else:
                snap = self.cfg_snapshot
                text = "已锁定 · 只读快照"
                if snap:
                    text = (f"已锁定 · {snap.fingerprint} · "
                            f"{time.strftime('%H:%M:%S', time.localtime(snap.locked_at))}")
                self.cfg_badge.configure(text=text, fg_color=P["ink"],
                                         text_color=P["on_ink"])
                self.cfg_intro.configure(text=self._cfg_intro_text(False))
        except Exception:
            pass

    def _set_preset_editable(self, editable):
        """规则编辑区随运行锁定 / 解锁（锁定后只读，但可浏览机型与时间轴）"""
        state = "normal" if editable else "disabled"
        self.cmt_locked = not editable
        for b in getattr(self, "preset_buttons", []):
            try:
                b.configure(state=state)
            except Exception:
                pass
        for b in getattr(self, "cmt_lockables", []):
            try:
                b.configure(state=state)
            except Exception:
                pass
        for w in getattr(self, "cmt_row_widgets", []):
            try:
                w.configure(state=state)
            except Exception:
                pass
        for b in getattr(self, "cmt_head_buttons", []):
            try:
                b.configure(state=state)
            except Exception:
                pass
        if not editable:
            snap = self.cfg_snapshot
            tip = (f"已锁定：本轮按快照 {snap.fingerprint} 的评论规则运行"
                   if snap else "已锁定：本轮运行中不可修改规则")
            self._cmt_set_status(tip, P["muted"])
        else:
            self._cmt_update_header()

    def _release_config(self):
        """本轮结束后解除只读，允许下一轮修改（快照对象本身仍然不可变）"""
        snap = self.cfg_snapshot
        self.cfg_snapshot = None
        if self.core is not None:
            try:
                if hasattr(self.core, "unlock_runtime_config"):
                    self.core.unlock_runtime_config()
            except Exception:
                pass
        self._set_config_editable(True)
        self._set_preset_editable(True)
        if snap:
            self._append(f"[配置] 快照 {snap.fingerprint} 已随本轮结束解锁\n", "sys")

    def _footer(self):
        foot = ctk.CTkFrame(self, fg_color=P["surface"], corner_radius=18,
                            border_width=1, border_color=P["stroke"])
        foot.grid(row=2, column=0, sticky="ew", padx=24, pady=(2, 18))
        foot.grid_columnconfigure(2, weight=1)
        self.foot = foot

        box = ctk.CTkFrame(foot, fg_color="transparent")
        box.grid(row=0, column=0, sticky="w", padx=18, pady=14)
        self.btn_start = ctk.CTkButton(box, text="▶   开始运行", width=168, height=48,
                                       corner_radius=12, fg_color=P["accent"],
                                       hover_color=P["accent_h"], text_color=P["on_ink"],
                                       text_color_disabled=P["muted"],
                                       font=ctk.CTkFont(family="Microsoft YaHei UI",
                                                        size=16, weight="bold"),
                                       command=self._on_start)
        self.btn_start.pack(side="left")
        self.btn_stop = ctk.CTkButton(box, text="■   停止", width=120, height=48,
                                      corner_radius=12, fg_color=P["surface2"],
                                      hover_color=P["ink_soft"], text_color=P["ink"],
                                      text_color_disabled=P["muted"], font=self.f_btn,
                                      state="disabled", command=self._on_stop)
        self.btn_stop.pack(side="left", padx=(12, 0))

        self.footer_hint = ctk.CTkLabel(foot, text="就绪：勾选设备 → 配置机型规则 → 开始运行",
                                        font=self.f_small, text_color=P["muted"])
        self.footer_hint.grid(row=0, column=1, sticky="w", padx=(20, 0))

    # ============================================================
    # 浮层提示（操作反馈）
    # ============================================================
    def _toast(self, text, tone="ok"):
        old = self._toast_win
        if old is not None:
            try:
                old.destroy()
            except Exception:
                pass
        if self._toast_after:
            try:
                self.after_cancel(self._toast_after)
            except Exception:
                pass
            self._toast_after = None

        bg = P["ink"] if tone in ("ok", "sys") else P["ink_h"]
        wrap = ctk.CTkFrame(self, corner_radius=14, fg_color=bg)
        ctk.CTkLabel(wrap, text=text, font=self.f_small,
                     text_color=P["on_ink"]).pack(padx=20, pady=10)

        # 浮层贴在底部操作栏上方，避免遮挡提示文字与按钮
        self.update_idletasks()
        try:
            off = self.foot.winfo_height() + 26
        except Exception:
            off = 150
        if off < 96:
            off = 150
        base = -off
        wrap._toast_base = base
        wrap.place(relx=1.0, rely=1.0, anchor="se", x=-40, y=base + 14)
        self._toast_win = wrap

        def slide_in(t):
            if wrap.winfo_exists():
                wrap.place_configure(y=int(base + 14 * (1 - t)))

        self._animate(200, slide_in)
        self._toast_after = self.after(1900, lambda: self._hide_toast(wrap))

    def _hide_toast(self, wrap):
        self._toast_after = None
        if self._toast_win is not wrap:
            return
        base = getattr(wrap, "_toast_base", -140)

        def slide_out(t):
            if wrap.winfo_exists():
                wrap.place_configure(y=int(base + 16 * t))

        def done():
            if wrap.winfo_exists():
                wrap.destroy()
            if self._toast_win is wrap:
                self._toast_win = None

        self._animate(180, slide_out, done)

    # ============================================================
    # 日志
    # ============================================================
    def _append(self, text, tag="info"):
        raw = self.log_box._textbox
        raw.configure(state="normal")
        self.log_box.insert("end", text, tag)
        if int(raw.index("end-1c").split(".")[0]) > 4000:
            raw.delete("1.0", "600.0")
        raw.configure(state="disabled")
        if self.autoscroll.get():
            self.log_box.see("end")

    @staticmethod
    def _log_tag(line):
        if "错误" in line or "异常" in line:
            return "err"
        if "失败" in line or "跳过" in line or "警告" in line:
            return "warn"
        if "成功" in line or "确认进入" in line or "已加载" in line or "完成" in line:
            return "ok"
        if "收到停止" in line or "主程序退出" in line:
            return "sys"
        return "info"

    def _drain_log(self):
        """每次最多处理 200 行：日志洪峰时不占满主线程，保证按钮/ESC 随时可点"""
        lines = []
        try:
            while len(lines) < 200:
                chunk = self.log_queue.get_nowait()
                for line in chunk.splitlines():
                    if line.strip():
                        lines.append(line)
        except queue.Empty:
            pass
        if lines:
            try:
                raw = self.log_box._textbox
                raw.configure(state="normal")
                for line in lines:
                    self.log_box.insert("end", line + "\n", self._log_tag(line))
                if int(raw.index("end-1c").split(".")[0]) > 4000:
                    raw.delete("1.0", "600.0")
                raw.configure(state="disabled")
                if self.autoscroll.get():
                    self.log_box.see("end")
            except Exception:
                pass
        self.after(120, self._drain_log)

    def _clear_log(self):
        raw = self.log_box._textbox
        raw.configure(state="normal")
        raw.delete("1.0", "end")
        raw.configure(state="disabled")

    # ============================================================
    # 核心 / 设备检测
    # ============================================================
    def _load_core_async(self):
        self._append("[界面] 正在加载核心模块...\n", "sys")
        threading.Thread(target=self._load_core, daemon=True).start()

    def _load_core(self):
        try:
            ensure_adb()
            self.core = load_core(self._preset_path())
            self._ui_call(self._after_core)
        except Exception as e:
            msg = str(e)
            self._ui_call(lambda: self._append(f"[界面] 核心模块加载失败：{msg}\n", "err"))

    def _after_core(self):
        core = self.core
        self._append("[界面] 核心模块已加载，可以开始运行\n", "ok")
        self._append(f"[配置] 已载入 {rc.CONFIG_FILENAME}：{self._cfg_note}\n", "sys")
        self._load_preset()
        self._refresh_devices()

    def _refresh_devices(self, user=False):
        if not self.core:
            return
        if self.scanning:
            return
        self.scanning = True
        self.scan_verbose = bool(user)
        self.scan_dots = 0
        self.dev_count.configure(text="正在检测设备")
        threading.Thread(target=self._refresh_worker, daemon=True).start()
        self._spin_scan()

    def _spin_scan(self):
        if not self.scanning:
            return
        self.scan_dots = (self.scan_dots + 1) % 4
        try:
            self.dev_count.configure(text="正在检测设备" + "·" * self.scan_dots)
        except Exception:
            return
        self.after(320, self._spin_scan)

    def _refresh_worker(self):
        """等价于 adb检测.py：列出设备，并读取品牌 / 型号用于界面展示"""
        try:
            devices = self.core.adbutils.AdbClient().device_list()
            items = []
            for d in devices:
                model = ""
                try:
                    model = str(d.prop.model or "").strip()
                except Exception:
                    model = ""
                brand = ""
                try:
                    brand = str(d.prop.get("ro.product.brand") or "").strip()
                except Exception:
                    brand = ""
                label = (f"{brand} {model}".strip() if brand else model).strip()
                if brand and model.lower().startswith(brand.lower()):
                    label = model.strip()
                items.append((d.serial, label[:24]))
            self.device_queue.put(("devices", items))
        except Exception as e:
            self.device_queue.put(("error", str(e)))

    def _poll_devices(self):
        try:
            while True:
                kind, payload = self.device_queue.get_nowait()
                if kind == "devices":
                    self._apply_devices(payload)
                else:
                    self.scanning = False
                    self._append(f"[界面] 读取设备失败：{payload}\n", "err")
                    self.dev_count.configure(text="读取设备失败，请检查 adb")
        except queue.Empty:
            pass
        if self.core and self.dev_rows:
            self._sync_states()
        self.after(700, self._poll_devices)

    def _apply_devices(self, payload):
        items = []
        for it in payload or []:
            if isinstance(it, (tuple, list)) and len(it) >= 2:
                items.append((str(it[0]), str(it[1] or "")))
            else:
                items.append((str(it), ""))
        old = dict(self.selected)
        for w in self.dev_list.winfo_children():
            w.destroy()
        self.dev_rows.clear()
        self.selected.clear()
        self.row_note.clear()
        self.all_serials = [s for s, _ in items]
        self.device_models = {s: m for s, m in items}
        self._cmt_on_devices(items)

        for idx, (serial, model) in enumerate(items):
            self.selected[serial] = old.get(serial, True)
            self._make_row(idx, serial, model)

        self._count()
        self.scanning = False
        verbose, self.scan_verbose = self.scan_verbose, False
        if items:
            if verbose:
                self._append(f"[检测] 当前连接设备数量：{len(items)}\n", "ok")
                for i, (s, m) in enumerate(items, 1):
                    self._append(f"[检测] {i}. SN:{s} | 设备名称:{m or '未知'}\n", "info")
                self._toast(f"检测到 {len(items)} 台设备")
            else:
                self._append(f"[界面] 检测到 {len(items)} 台设备\n", "ok")
        else:
            self._append("[界面] 未检测到设备，请确认 USB 连接与 adb devices\n", "warn")

    def _cmt_on_devices(self, items):
        """检测到设备后：登记设备→机型、旧「设备N」改名、补新机型，并刷新左侧视图"""
        try:
            self._cmt_stash_rows()
            items = [(str(sn), str(m or "").strip()) for sn, m in (items or []) if sn]
            for sn, m in items:
                if m:
                    self.cmt_devices[sn] = m
            # 1) 旧版按设备号导入的分组：设备N → 实际机型（先改名，避免被当成新机型重复添加）
            renamed = []
            for i, (_s, m) in enumerate(items):
                old = f"设备{i}"
                if m and old in self.cmt_rules and m not in self.cmt_rules:
                    self.cmt_rules[m] = self.cmt_rules.pop(old)
                    self.cmt_order[self.cmt_order.index(old)] = m
                    if self.cmt_model == old:
                        self.cmt_model = m
                    renamed.append((old, m))
            # 2) 检测到的其他机型补进列表
            added = []
            for _s, m in items:
                if m and m not in self.cmt_rules:
                    self.cmt_order.append(m)
                    self.cmt_rules[m] = []
                    added.append(m)
            # 3) 当前选中目标失效时重选
            if self.cmt_mode == "model" and self.cmt_model not in self.cmt_rules:
                self.cmt_model = self.cmt_order[0] if self.cmt_order else ""
            dev_items = self._cmt_device_items()
            if self.cmt_mode == "device" and self.cmt_serial not in [s for s, _m, _o in dev_items]:
                self.cmt_serial = dev_items[0][0] if dev_items else ""
            if added or renamed:
                parts = []
                if renamed:
                    parts.append(f"{len(renamed)} 个设备分组已按检测结果命名为机型")
                if added:
                    parts.append(f"新增 {len(added)} 个机型")
                self._cmt_set_status("，".join(parts) + "（确认后保存）", P["muted"])
            self._cmt_render_sidebar()
            self._cmt_render_rules()
            self._cmt_render_chips()
            self._cmt_draw_timeline()
        except Exception:
            pass

    def _make_row(self, idx, serial, model=""):
        row = ctk.CTkFrame(self.dev_list, corner_radius=12, fg_color=P["surface2"],
                           border_width=1, border_color=P["stroke"], height=46)
        row.pack(fill="x", pady=2, padx=2)
        row.grid_columnconfigure(1, weight=1)

        # 勾选圆点用 Canvas 绘制，保证任何缩放下都是正圆、不受文字宽度挤压
        try:
            k = float(self._get_window_scaling())
        except Exception:
            k = 1.0
        size = max(18, int(22 * k))
        mark = tk.Canvas(row, width=size, height=size, bg=P["surface2"],
                         highlightthickness=0, bd=0)
        mark.grid(row=0, column=0, padx=(12, 8), pady=11)
        mark_oval = mark.create_oval(1, 1, size - 1, size - 1,
                                     fill=P["ink"], outline="")
        # 用线段绘制对勾，尺寸随缩放变化又不会被字体裁剪，任何 DPI 下都清晰
        mark_tick = mark.create_line(size * 0.29, size * 0.52,
                                     size * 0.44, size * 0.67,
                                     size * 0.72, size * 0.35,
                                     fill=P["on_ink"], width=max(2, int(1.6 * k)),
                                     capstyle="round", joinstyle="round")

        info = ctk.CTkFrame(row, fg_color="transparent")
        info.grid(row=0, column=1, sticky="w", pady=4)
        num = ctk.CTkLabel(info, text=f"{idx:02d}", font=self.f_tiny,
                           text_color=P["muted"], width=20, anchor="w")
        num.grid(row=0, column=0, sticky="w")
        name = ctk.CTkLabel(info, text=serial,
                            font=ctk.CTkFont(family="Consolas", size=12),
                            text_color=P["text"], anchor="w")
        name.grid(row=0, column=1, sticky="w")
        model_lbl = ctk.CTkLabel(info, text=model or "型号未知", font=self.f_tiny,
                                 text_color=P["muted"], anchor="w")
        model_lbl.grid(row=1, column=1, sticky="w")

        status = ctk.CTkLabel(row, text="待启动", font=self.f_tiny, text_color=P["muted"],
                              width=58, anchor="e")
        status.grid(row=0, column=2, padx=(8, 12))

        for w in (row, mark, info, num, name, model_lbl, status):
            w.bind("<Button-1>", lambda e, s=serial: self._toggle(s))

        self.dev_rows[serial] = {"row": row, "mark": mark, "oval": mark_oval,
                                 "tick": mark_tick, "status": status}
        self._paint_row(serial)

    def _paint_row(self, serial, animate=False):
        w = self.dev_rows.get(serial)
        if not w:
            return
        on = self.selected.get(serial, True)
        mark, oval, tick = w["mark"], w["oval"], w["tick"]
        target = P["ink"] if on else P["surface3"]
        if not animate:
            mark.itemconfigure(oval, fill=target)
            mark.itemconfigure(tick, state="normal" if on else "hidden")
            return
        start = P["surface3"] if on else P["ink"]

        def frame(t):
            if not mark.winfo_exists():
                return
            mark.itemconfigure(oval, fill=lerp_color(start, target, t))
            mark.itemconfigure(tick, state="normal" if (t > 0.3 or not on) else "hidden")

        self._animate(140, frame)

    def _toggle(self, serial):
        self.selected[serial] = not self.selected.get(serial, True)
        self._paint_row(serial, animate=True)
        self._count()

    def _count(self):
        total = len(self.selected)
        picked = sum(1 for v in self.selected.values() if v)
        self.dev_count.configure(text=f"在线 {total} 台 · 已选 {picked} 台")

    def _select_all(self, value):
        for s in self.dev_rows:
            self.selected[s] = value
            self._paint_row(s, animate=True)
        self._count()

    def _invert_select(self):
        for s in self.dev_rows:
            self.selected[s] = not self.selected.get(s, True)
            self._paint_row(s, animate=True)
        self._count()

    def _set_row_note(self, serial, text, color, hold=6.0):
        """临时状态文案（释放内存结果等），到期后由 _sync_states 恢复默认"""
        w = self.dev_rows.get(serial)
        if not w:
            return
        self.row_note[serial] = (text, color, time.time() + hold)
        try:
            w["status"].configure(text=text, text_color=color)
        except Exception:
            pass

    def _sync_states(self):
        controls = getattr(self.core, "device_controls", {})
        now = time.time()
        for serial, w in self.dev_rows.items():
            note = self.row_note.get(serial)
            if note and note[2] > now:
                text, color = note[0], note[1]
            else:
                self.row_note.pop(serial, None)
                if self.mem_busy:
                    text, color = "等待中", P["muted"]
                elif self.run_state == "idle":
                    text, color = "待启动", P["muted"]
                elif self.run_state == "stopping":
                    text, color = "停止中", P["warn"]
                elif serial not in controls:
                    text, color = "未运行", P["muted"]
                else:
                    ctrl = controls[serial]
                    if ctrl.get("need_reenter") and ctrl["need_reenter"].is_set():
                        text, color = "重进中", P["ink"]
                    elif ctrl.get("commenting") and ctrl["commenting"].is_set():
                        text, color = "发评论中", P["warn"]
                    elif ctrl.get("pause_like") and ctrl["pause_like"].is_set():
                        text, color = "暂停中", P["warn"]
                    else:
                        text, color = "点赞中", P["ok"]
            lbl = w["status"]
            if lbl.cget("text") != text:
                lbl.configure(text=text, text_color=color)

    # ============================================================
    # 一键释放内存（集成 释放内存.py）
    # ============================================================
    def _on_release_memory(self):
        if self.mem_busy:
            return
        if not self.core:
            messagebox.showwarning(APP_NAME, "核心模块还在加载，请稍候几秒")
            return
        if self.run_state != "idle":
            messagebox.showwarning(APP_NAME, "任务运行中无法释放内存，请先停止本轮运行")
            return
        if self.scanning:
            self._toast("设备检测中，请稍候再试", tone="warn")
            return
        serials = self._gather()
        if not serials:
            messagebox.showwarning(APP_NAME, "请至少勾选一台设备")
            return
        if not messagebox.askokcancel(
                APP_NAME,
                f"即将对 {len(serials)} 台设备执行内存清理：\n\n"
                f"· 返回桌面\n· 结束抖音进程（app_stop / force-stop）\n\n"
                f"不会清除应用数据，但抖音会退出后台。确认执行？"):
            return

        self.mem_busy = True
        self.mem_total = len(serials)
        self.mem_done = self.mem_ok = self.mem_fail = 0
        self.mem_btn.configure(state="disabled", text="释放中…")
        self.btn_scan.configure(state="disabled")
        self.btn_start.configure(state="disabled", fg_color=P["surface3"],
                                 hover_color=P["surface3"])
        self.mem_panel.grid()
        self.mem_bar.set(0)
        self.mem_lbl.configure(text=f"正在清理 0/{self.mem_total} 台设备…")
        for s in serials:
            self._set_row_note(s, "排队中", P["muted"], hold=300)
        self.footer_hint.configure(text=f"正在为 {len(serials)} 台设备释放内存…")
        self._append(f"[释放内存] 开始：{len(serials)} 台设备（返回桌面 + 结束抖音进程）\n", "sys")

        threading.Thread(target=self._release_worker, args=(serials,), daemon=True).start()

    def _release_worker(self, serials):
        core = self.core
        adb_client = None
        try:
            adb_client = core.adbutils.AdbClient()
        except Exception:
            adb_client = None

        def job(serial):
            try:
                return self._release_one(serial, adb_client)
            except Exception as e:
                print(f"[释放内存] [{serial}] 异常：{e}", flush=True)
                return False

        with ThreadPoolExecutor(max_workers=min(10, len(serials))) as exe:
            futures = {exe.submit(job, s): s for s in serials}
            for fut in as_completed(futures):
                serial = futures[fut]
                try:
                    ok = bool(fut.result())
                except Exception:
                    ok = False
                self._ui_call(lambda s=serial, r=ok: self._mem_step(s, r))
        self._ui_call(self._mem_finish)

    def _release_one(self, serial, adb_client):
        """单台设备：回桌面 → app_stop → adb force-stop / am kill → 等待回收"""
        core = self.core
        pkg = getattr(core, "PACKAGE", RELEASE_PACKAGE)
        print(f"[释放内存] [{serial}] 连接设备…", flush=True)
        d = core.u2.connect(serial)
        try:
            d.serial = serial
        except Exception:
            pass

        try:
            d.press("home")
            time.sleep(0.6)
            print(f"[释放内存] [{serial}] 已返回桌面", flush=True)
        except Exception as e:
            print(f"[释放内存] [{serial}] 返回桌面异常：{e}", flush=True)

        stopped = False
        try:
            d.app_stop(pkg)
            stopped = True
            print(f"[释放内存] [{serial}] app_stop 完成（{pkg}）", flush=True)
        except Exception as e:
            print(f"[释放内存] [{serial}] app_stop 异常：{e}", flush=True)

        if adb_client is not None:
            try:
                adb_dev = adb_client.device(serial)
                out1 = adb_dev.shell(f"am force-stop {pkg}")
                out2 = adb_dev.shell(f"am kill {pkg}")
                stopped = True
                print(f"[释放内存] [{serial}] adb 清理完成（force-stop / am kill）", flush=True)
            except Exception as e:
                print(f"[释放内存] [{serial}] adb 清理异常：{e}", flush=True)

        time.sleep(0.8)
        print(f"[释放内存] [{serial}] 处理完成", flush=True)
        return stopped

    def _animate_bar(self, target, ms=240):
        try:
            start = float(self.mem_bar.get())
        except Exception:
            start = 0.0
        target = max(0.0, min(1.0, target))

        def frame(t):
            try:
                self.mem_bar.set(start + (target - start) * t)
            except Exception:
                pass

        self._animate(ms, frame)

    def _mem_step(self, serial, ok):
        self.mem_done += 1
        if ok:
            self.mem_ok += 1
            self._set_row_note(serial, "已释放", P["ok"], hold=6)
        else:
            self.mem_fail += 1
            self._set_row_note(serial, "释放失败", P["ink"], hold=6)
        self._animate_bar(self.mem_done / max(1, self.mem_total))
        text = f"正在清理 {self.mem_done}/{self.mem_total} 台"
        if self.mem_fail:
            text += f" · 失败 {self.mem_fail}"
        self.mem_lbl.configure(text=text, text_color=P["muted"])

    def _mem_finish(self):
        self.mem_busy = False
        self.mem_btn.configure(state="normal", text="释放内存")
        self.btn_scan.configure(state="normal")
        if self.run_state == "idle":
            self.btn_start.configure(state="normal", fg_color=P["accent"],
                                     hover_color=P["accent_h"])
        self._animate_bar(1.0, 220)

        ok, fail, total = self.mem_ok, self.mem_fail, self.mem_total
        if fail:
            self.mem_lbl.configure(text=f"完成 · 成功 {ok} 台 / 失败 {fail} 台",
                                   text_color=P["ink"])
            self._toast(f"清理完成：成功 {ok} 台，失败 {fail} 台", tone="warn")
            self.footer_hint.configure(text=f"内存清理完成：成功 {ok} / 失败 {fail}")
            self._append(f"[释放内存] 完成：成功 {ok} 台，失败 {fail} 台\n", "warn")
        else:
            self.mem_lbl.configure(text=f"完成 · {total} 台设备已释放内存", text_color=P["ok"])
            self._toast(f"{total} 台设备已释放内存")
            self.footer_hint.configure(text=f"已为 {total} 台设备释放内存，可再次开始运行")
            self._append(f"[释放内存] 全部完成：{total} 台设备已释放内存\n", "ok")

        self._sync_states()
        self.after(2200, self._hide_mem_panel)

    def _hide_mem_panel(self):
        if self.mem_busy:
            return
        try:
            self.mem_panel.grid_remove()
            self.mem_bar.set(0)
        except Exception:
            pass

    # ============================================================
    # 评论预设（机型规则）
    # ============================================================
    def _preset_path(self):
        """规则文件路径：跟随启动配置里的文件名（只允许程序目录下的 .json）"""
        name = RULE_FILENAME
        try:
            if "comment_preset_file" in self.cfg_vars:
                name = self.cfg_vars["comment_preset_file"].get() or name
            else:
                name = self._cfg_raw.get("comment_preset_file", name)
        except Exception:
            pass
        name = os.path.basename(str(name or "").strip()) or RULE_FILENAME
        if not name.lower().endswith(".json"):
            name = RULE_FILENAME
        return os.path.join(APP_DIR, name)

    # ---------- 载入 / 保存 ----------
    def _load_preset(self):
        self._cmt_load()

    def _cmt_load(self):
        """从 JSON 载入规则（兼容 minute 旧字段 / 旧 txt 预设）"""
        self._cmt_stash_rows()
        rules, order, dev_rules, devices = {}, [], {}, {}
        note = ""
        path = self._preset_path()
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                raw = data.get("rules") if isinstance(data, dict) else data
                for m in (data.get("models") if isinstance(data, dict) else None) or []:
                    m = str(m or "").strip()
                    if m and m not in rules:
                        order.append(m)
                        rules[m] = []
                for sn, m in ((data.get("devices") if isinstance(data, dict) else None) or {}).items():
                    sn = str(sn or "").strip()
                    if sn:
                        devices[sn] = str(m or "").strip()
                for item in raw or []:
                    if not isinstance(item, dict):
                        continue
                    text = str(item.get("text") or "").strip()
                    try:
                        if item.get("second") is not None:
                            second = int(float(item.get("second")))
                        else:
                            second = int(float(item.get("minute", 0))) * 60
                    except Exception:
                        second = 0
                    second = max(0, second)
                    ans = {"m": str(second // 60), "s": f"{second % 60:02d}", "text": text}
                    sn = str(item.get("device") or "").strip()
                    if sn:
                        dev_rules.setdefault(sn, []).append(ans)
                        devices.setdefault(sn, str(item.get("model") or "").strip())
                        continue
                    model = str(item.get("model") or "").strip()
                    if not model:
                        continue
                    if model not in rules:
                        rules[model] = []
                        order.append(model)
                    rules[model].append(ans)
                for key in rules:
                    rules[key].sort(key=lambda r: (_rule_seconds(r) is None, _rule_seconds(r) or 0))
                for key in dev_rules:
                    dev_rules[key].sort(key=lambda r: (_rule_seconds(r) is None, _rule_seconds(r) or 0))
                total = (sum(len(v) for v in rules.values())
                         + sum(len(v) for v in dev_rules.values()))
                note = (f"已载入 {total} 条规则 · {len(order)} 个机型 · "
                        f"{len(dev_rules)} 台设备专属")
            except Exception as e:
                note = f"规则文件读取失败：{e}"
                self._append(f"[界面] 评论规则读取失败：{e}\n", "warn")
        elif os.path.exists(os.path.join(APP_DIR, PRESET_FILENAME)):
            rules, order, note = self._cmt_migrate_txt()

        self.cmt_rules = rules
        self.cmt_order = order
        self.cmt_dev_rules = dev_rules
        self.cmt_devices = devices
        # 只有设备专属规则时直接进入设备视图
        if not order and dev_rules:
            self.cmt_mode = "device"
            self.cmt_serial = list(dev_rules.keys())[0]
        else:
            self.cmt_mode = "model"
            self.cmt_serial = ""
        self.cmt_model = order[0] if order else ""
        self.cmt_dirty = False
        try:
            self.cmt_file_lbl.configure(text=os.path.basename(path))
        except Exception:
            pass
        if not order and not note:
            note = "还没有规则：在「按机型」新增机型，或切到「按设备」直接配置"
        self._cmt_render_sidebar()
        self._cmt_render_rules()
        self._cmt_render_chips()
        self._cmt_draw_timeline()
        self._cmt_set_status(note, P["muted"])

    def _cmt_migrate_txt(self):
        """
        旧版 评论预设.txt → 机型分组（保留秒级精度）：
          · 带 @设备号 的行按设备号归组（设备0 / 设备1 …），检测到设备后自动改名为机型
          · 未带设备号的行归到「未指定机型」
        """
        path = os.path.join(APP_DIR, PRESET_FILENAME)
        try:
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except Exception:
            return {}, [], ""
        rules, order = {}, []
        line_re = re.compile(r"^\s*(\d{1,3})[:：](\d{1,2})\s+(?:@(\d+)\s+)?(.+?)\s*$")
        for line in lines:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            m = line_re.match(s)
            if not m:
                continue
            text = m.group(4).strip()
            if not text:
                continue
            total = int(m.group(1)) * 60 + int(m.group(2))
            model = f"设备{int(m.group(3))}" if m.group(3) is not None else "未指定机型"
            if model not in rules:
                rules[model] = []
                order.append(model)
            rules[model].append({"m": str(total // 60), "s": f"{total % 60:02d}", "text": text})

        if not order:
            return {}, [], ""

        def _order_key(name):
            mm = re.match(r"^设备(\d+)$", name)
            return (1, 0) if not mm else (0, int(mm.group(1)))

        order.sort(key=_order_key)
        for name in order:
            rules[name].sort(key=lambda r: _rule_seconds(r) or 0)
        total = sum(len(v) for v in rules.values())
        self._append(f"[界面] 已从旧版 {PRESET_FILENAME} 导入 {total} 条，"
                     f"按 {len(order)} 个设备号分组（检测到设备后自动改名为机型）\n", "sys")
        return rules, order, (f"已从旧版 txt 导入 {total} 条：按设备号分组，"
                              f"检测到设备后自动改名为机型，确认后保存")

    def _save_preset(self, silent=False):
        return self._cmt_save(silent=silent)

    def _cmt_save(self, silent=False):
        if getattr(self, "cmt_locked", False):
            self._cmt_set_status("运行中已锁定，停止后可修改", P["warn"])
            return False
        _rules, errors = self._cmt_collect()
        if errors:
            self._cmt_set_status(f"有 {len(errors)} 处需要修正，已在对应行标出", P["warn"])
            if not silent:
                self._toast("请先修正标出的规则")
            return False

        out, total, used_models, used_devs = [], 0, 0, 0
        for model in self.cmt_order:
            items = []
            for r in self.cmt_rules.get(model, []):
                text = str(r.get("text") or "").strip()
                sec = _rule_seconds(r)
                if not text or sec is None:
                    continue
                items.append({"model": model, "second": sec, "text": text})
            if not items:
                continue
            items.sort(key=lambda x: x["second"])
            out.extend(items)
            total += len(items)
            used_models += 1
        for sn, rules in self.cmt_dev_rules.items():
            items = []
            for r in rules:
                text = str(r.get("text") or "").strip()
                sec = _rule_seconds(r)
                if not text or sec is None:
                    continue
                items.append({"device": sn, "model": self.cmt_devices.get(sn, ""),
                              "second": sec, "text": text})
            if not items:
                continue
            items.sort(key=lambda x: x["second"])
            out.extend(items)
            total += len(items)
            used_devs += 1

        dev_map = dict(self.cmt_devices)
        for sn, m in self.device_models.items():
            if m:
                dev_map[sn] = m
        payload = {
            "schema_version": 2,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "models": [m for m in self.cmt_order],
            "devices": dev_map,
            "rules": out,
        }
        path = self._preset_path()
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except Exception as e:
            messagebox.showerror(APP_NAME, f"规则保存失败：{e}")
            return False

        self.cmt_dirty = False
        if total:
            self._cmt_set_status(f"✓ 已保存：{used_models} 个机型 · {used_devs} 台设备专属 · "
                                 f"{total} 条规则", P["ok"])
        else:
            self._cmt_set_status("✓ 已保存：当前没有任何规则（本轮不会发送评论）", P["ok"])
        self._append(f"[界面] 评论规则已保存：{total} 条 / {used_models} 个机型 / "
                     f"{used_devs} 台设备（{os.path.basename(path)}）\n", "ok")
        if not silent:
            self._toast("已保存，下次启动生效")
        return True

    def _validate_preset(self, silent=False):
        self._cmt_validate(silent=silent)

    def _cmt_validate(self, silent=False):
        if not (self.cmt_model or self.cmt_serial):
            self._cmt_set_status("请先在左侧选择或新增一个机型 / 设备", P["warn"])
            return False
        _rules, errors = self._cmt_collect()
        if errors:
            self._cmt_set_status(f"有 {len(errors)} 处需要修正，已在对应行标出", P["warn"])
            return False

        total, secs, used_models, used_devs = 0, [], 0, 0
        for model in self.cmt_order:
            items = [r for r in self.cmt_rules.get(model, [])
                     if str(r.get("text") or "").strip()]
            if not items:
                continue
            used_models += 1
            total += len(items)
            secs += [v for v in (_rule_seconds(r) for r in items) if v is not None]
        for sn, rules in self.cmt_dev_rules.items():
            items = [r for r in rules if str(r.get("text") or "").strip()]
            if not items:
                continue
            used_devs += 1
            total += len(items)
            secs += [v for v in (_rule_seconds(r) for r in items) if v is not None]
        if not total:
            self._cmt_set_status("还没有任何规则：先选择目标并「＋ 添加规则」", P["warn"])
            return False

        hit = total
        if self.core is not None:
            hit = 0
            covered = {sn for sn, rs in self.cmt_dev_rules.items()
                       if any(str(r.get("text") or "").strip() for r in rs)
                       and sn in self.device_models}
            for model in self.cmt_order:
                items = [r for r in self.cmt_rules.get(model, [])
                         if str(r.get("text") or "").strip()]
                if not items:
                    continue
                matched = [s for s, m in self.device_models.items()
                           if _model_match(model, m) and s not in covered]
                if matched:
                    hit += len(items)
            for sn, rules in self.cmt_dev_rules.items():
                if sn in self.device_models:
                    hit += len([r for r in rules if str(r.get("text") or "").strip()])
        span = f"{_fmt_clock(min(secs))}–{_fmt_clock(max(secs))}" if secs else "—"
        note = f" · 当前设备仅能执行 {hit} 条" if hit < total else ""
        self._cmt_set_status(
            f"✓ {used_models} 个机型 · {used_devs} 台设备专属 · {total} 条规则 · 覆盖 {span}{note}",
            P["ok"] if hit else P["warn"])
        if not silent:
            self._append(f"[界面] 规则校验通过：{total} 条（机型 {used_models} / 设备 {used_devs}），"
                         f"当前设备可执行 {hit} 条\n", "ok")
        return True

    # ---------- 视图与渲染 ----------
    def _cmt_device_items(self):
        """设备清单：在线设备优先，其次已记忆/已配置的设备"""
        items, seen = [], set()
        for sn, m in getattr(self, "device_models", {}).items():
            items.append((sn, str(m or ""), True))
            seen.add(sn)
        for sn, m in getattr(self, "cmt_devices", {}).items():
            if sn not in seen:
                items.append((sn, str(m or ""), False))
                seen.add(sn)
        for sn in getattr(self, "cmt_dev_rules", {}):
            if sn not in seen:
                items.append((sn, "", False))
                seen.add(sn)
        return items

    @staticmethod
    def _cmt_short_serial(sn, limit=15):
        sn = str(sn or "")
        return sn if len(sn) <= limit else sn[:6] + "…" + sn[-4:]

    def _cmt_cur_rules(self):
        """当前编辑目标对应的规则列表（就地可写）"""
        if self.cmt_mode == "device":
            if not self.cmt_serial:
                return []
            return self.cmt_dev_rules.setdefault(self.cmt_serial, [])
        if not self.cmt_model:
            return []
        return self.cmt_rules.setdefault(self.cmt_model, [])

    def _cmt_render_models(self):
        """兼容旧调用"""
        self._cmt_render_sidebar()

    def _cmt_render_sidebar(self):
        try:
            for w in self.cmt_model_list.winfo_children():
                w.destroy()
        except Exception:
            return
        for mode, btn in (("model", getattr(self, "cmt_mode_model_btn", None)),
                          ("device", getattr(self, "cmt_mode_dev_btn", None))):
            if btn is None:
                continue
            on = (self.cmt_mode == mode)
            try:
                btn.configure(fg_color=P["ink"] if on else P["surface2"],
                              hover_color=P["ink_h"] if on else P["surface3"],
                              text_color=P["on_ink"] if on else P["text2"])
            except Exception:
                pass
        try:
            if self.cmt_mode == "model":
                self.cmt_ops_device.grid_remove()
                self.cmt_ops_model.grid()
                self.cmt_count_lbl.configure(text=str(len(self.cmt_order)))
            else:
                self.cmt_ops_model.grid_remove()
                self.cmt_ops_device.grid()
                self.cmt_count_lbl.configure(text=str(len(self._cmt_device_items())))
        except Exception:
            pass

        if self.cmt_mode == "model":
            self._cmt_render_model_rows()
        else:
            self._cmt_render_device_rows()

    def _cmt_render_model_rows(self):
        if not self.cmt_order:
            ctk.CTkLabel(self.cmt_model_list, text="还没有机型\n点下方「新增机型」",
                         font=self.f_tiny, text_color=P["muted"],
                         justify="left").pack(anchor="w", padx=6, pady=10)
            return
        for model in self.cmt_order:
            n = len([r for r in self.cmt_rules.get(model, [])
                     if str(r.get("text") or "").strip()])
            devs = [s for s, m in self.device_models.items() if _model_match(model, m)]
            selected = (model == self.cmt_model)
            item = ctk.CTkFrame(self.cmt_model_list, corner_radius=10, height=54,
                                fg_color=P["ink"] if selected else P["surface2"])
            item.pack(fill="x", pady=2, padx=2)
            item.pack_propagate(False)
            box = ctk.CTkFrame(item, fg_color="transparent")
            box.pack(side="left", fill="both", expand=True, padx=(10, 4), pady=7)
            name = ctk.CTkLabel(box, text=(model[:12] + "…") if len(model) > 13 else model,
                                font=self.f_small, anchor="w",
                                text_color=P["on_ink"] if selected else P["text2"])
            name.pack(anchor="w")
            sub_text = f"{n} 条 · {len(devs)} 台在线" if devs else f"{n} 条 · 无在线设备"
            sub = ctk.CTkLabel(box, text=sub_text, font=self.f_tiny, anchor="w",
                               text_color=P["ink_soft"] if selected else P["muted"])
            sub.pack(anchor="w")
            for w in (item, box, name, sub):
                w.bind("<Button-1>", lambda e, m=model: self._cmt_select(m))
            if not selected:
                for w in (item, box, name, sub):
                    w.bind("<Enter>", lambda e, f=item: f.configure(fg_color=P["surface3"]))
                    w.bind("<Leave>", lambda e, f=item: f.configure(fg_color=P["surface2"]))

    def _cmt_render_device_rows(self):
        items = self._cmt_device_items()
        if not items:
            ctk.CTkLabel(self.cmt_model_list,
                         text="还没有设备\n点下方「重新检测设备」",
                         font=self.f_tiny, text_color=P["muted"],
                         justify="left").pack(anchor="w", padx=6, pady=10)
            return
        for sn, model, online in items:
            n = len([r for r in self.cmt_dev_rules.get(sn, [])
                     if str(r.get("text") or "").strip()])
            selected = (sn == self.cmt_serial)
            item = ctk.CTkFrame(self.cmt_model_list, corner_radius=10, height=56,
                                fg_color=P["ink"] if selected else P["surface2"])
            item.pack(fill="x", pady=2, padx=2)
            item.pack_propagate(False)
            box = ctk.CTkFrame(item, fg_color="transparent")
            box.pack(side="left", fill="both", expand=True, padx=(10, 2), pady=7)
            name = ctk.CTkLabel(box, text=self._cmt_short_serial(sn, 14), font=self.f_small,
                                anchor="w", text_color=P["on_ink"] if selected else P["text2"])
            name.pack(anchor="w")
            sub_text = (model or "机型未知") + ("" if online else " · 未连接")
            sub = ctk.CTkLabel(box, text=(sub_text[:13] + "…") if len(sub_text) > 14 else sub_text,
                               font=self.f_tiny, anchor="w",
                               text_color=P["ink_soft"] if selected else P["muted"])
            sub.pack(anchor="w")
            tag = ctk.CTkLabel(item, text=(f"{n} 条" if n else "继承"), width=36,
                               font=self.f_tiny,
                               text_color=P["on_ink"] if selected else P["muted"])
            tag.pack(side="right", padx=(0, 8))
            for w in (item, box, name, sub, tag):
                w.bind("<Button-1>", lambda e, s=sn: self._cmt_select_device(s))
            if not selected:
                for w in (item, box, name, sub, tag):
                    w.bind("<Enter>", lambda e, f=item: f.configure(fg_color=P["surface3"]))
                    w.bind("<Leave>", lambda e, f=item: f.configure(fg_color=P["surface2"]))

    def _cmt_head_button(self, parent, text, command, kind="soft", width=84):
        kw = dict(text=text, width=width, height=30, corner_radius=9,
                  font=self.f_tiny, command=command)
        if kind == "primary":
            kw.update(fg_color=P["accent"], hover_color=P["accent_h"],
                      text_color=P["on_ink"], font=self.f_small)
        elif kind == "ghost":
            kw.update(fg_color="transparent", hover_color=P["surface2"],
                      text_color=P["muted"])
        else:
            kw.update(fg_color=P["surface2"], hover_color=P["surface3"],
                      text_color=P["text2"])
        return ctk.CTkButton(parent, **kw)

    def _cmt_render_header_buttons(self):
        box = getattr(self, "cmt_head_btns", None)
        if box is None:
            return
        for w in box.winfo_children():
            w.destroy()
        self.cmt_head_buttons = []
        if self.cmt_mode == "device":
            specs = [("＋ 添加规则", self._cmt_add_rule, "primary", 92),
                     ("复制到…", self._cmt_copy_rules, "soft", 72),
                     ("用机型规则填充", self._cmt_fill_from_model, "soft", 112),
                     ("清除专属", self._cmt_clear_device_rules, "ghost", 74)]
        else:
            specs = [("＋ 添加规则", self._cmt_add_rule, "primary", 92),
                     ("复制到…", self._cmt_copy_rules, "soft", 72),
                     ("重命名", self._cmt_rename_model, "ghost", 60),
                     ("删除机型", self._cmt_del_model, "ghost", 72)]
        for text, cmd, kind, width in specs:
            btn = self._cmt_head_button(box, text, cmd, kind, width)
            btn.pack(side="right", padx=(6, 0))
            if getattr(self, "cmt_locked", False):
                try:
                    btn.configure(state="disabled")
                except Exception:
                    pass
            self.cmt_head_buttons.append(btn)
        # 供 _cmt_set_actions 使用
        self.cmt_btn_add = self.cmt_head_buttons[0] if self.cmt_head_buttons else None
        self.cmt_btn_copy = self.cmt_head_buttons[1] if len(self.cmt_head_buttons) > 1 else None

    def _cmt_render_chips(self):
        box = getattr(self, "cmt_chips", None)
        if box is None:
            return
        for w in box.winfo_children():
            w.destroy()

        def label(text, color=None, pad=(0, 0)):
            ctk.CTkLabel(box, text=text, font=self.f_tiny,
                         text_color=color or P["muted"]).pack(side="left", padx=pad)

        def chip(text, command, width=None):
            btn = ctk.CTkButton(box, text=text, height=24, corner_radius=12,
                                fg_color=P["surface2"], hover_color=P["surface3"],
                                text_color=P["text2"], font=self.f_tiny,
                                width=width or max(56, min(150, 14 + len(text) * 7)),
                                command=command)
            btn.pack(side="left", padx=(6, 0))
            return btn

        if self.cmt_mode == "device":
            sn = self.cmt_serial
            model = self.cmt_devices.get(sn) or self.device_models.get(sn) or ""
            n = len([r for r in self.cmt_dev_rules.get(sn, [])
                     if str(r.get("text") or "").strip()])
            label("设备", P["text2"])
            label(f"{self._cmt_short_serial(sn, 18)} · {'在线' if sn in self.device_models else '未连接'}")
            label("｜ 机型", P["text2"], (10, 0))
            base_models = [m for m in self.cmt_order if model and _model_match(m, model)]
            if base_models:
                chip(base_models[0], lambda: self._cmt_set_mode("model"))
            else:
                label(model or "未知机型")
            label(f"｜ 专属 {n} 条，机型规则作为基础", P["muted"], (8, 0))
            return

        model = self.cmt_model
        matched = [(s, m) for s, m in self.device_models.items() if _model_match(model, m)]
        label("关联设备", P["text2"])
        if not matched:
            label("暂无在线设备 · 接入同机型后自动生效")
        for sn, m in matched[:6]:
            text = self._cmt_short_serial(sn, 12)
            chip(text, lambda s=sn: self._cmt_select_device(s))
        if len(matched) > 6:
            label(f"+{len(matched) - 6} 台（左侧「按设备」查看）", P["muted"], (8, 0))

    def _cmt_render_rules(self):
        for w in self.cmt_list.winfo_children():
            w.destroy()
        self.cmt_rows = []
        self.cmt_row_widgets = []
        self._cmt_render_header_buttons()

        if self.cmt_mode == "device" and not self.cmt_serial:
            ctk.CTkLabel(self.cmt_list,
                         text="左侧还没有设备\n\n点「重新检测设备」，检测到后每台设备单独成组；\n"
                              "也可以按机型配置，同机型设备自动轮流执行",
                         font=self.f_small, text_color=P["muted"],
                         justify="left").pack(anchor="w", padx=10, pady=20)
            self._cmt_update_header()
            return
        if self.cmt_mode == "model" and not self.cmt_model:
            ctk.CTkLabel(self.cmt_list,
                         text="左侧还没有机型\n\n点「新增机型」手动填写，或「从已连接设备导入」自动识别",
                         font=self.f_small, text_color=P["muted"],
                         justify="left").pack(anchor="w", padx=10, pady=20)
            self._cmt_update_header()
            return

        rules = list(self._cmt_cur_rules())
        if not rules:
            if self.cmt_mode == "device":
                # 展示当前实际生效的机型规则，避免「看不到将发送什么」
                model = self.cmt_devices.get(self.cmt_serial) or \
                    self.device_models.get(self.cmt_serial) or ""
                inherited = []
                for m, rs in self.cmt_rules.items():
                    if model and _model_match(m, model):
                        inherited.extend([r for r in rs if str(r.get("text") or "").strip()])
                inherited.sort(key=lambda r: _rule_seconds(r) or 0)
                text = "这台设备还没有专属规则\n\n直接「＋ 添加规则」即可。\n"
                if inherited:
                    text += f"当前沿用机型规则（{len(inherited)} 条）：\n"
                    for r in inherited[:4]:
                        text += f"  {_fmt_clock(_rule_seconds(r) or 0)}  {str(r.get('text'))[:18]}\n"
                    if len(inherited) > 4:
                        text += f"  … 其余 {len(inherited) - 4} 条\n"
                else:
                    text += "所属机型还没有规则，先到「按机型」配置，或直接为本机添加。"
            else:
                text = "这个机型还没有规则\n\n点右上角「＋ 添加规则」，例如：04:30 · 老师讲得很清楚"
            ctk.CTkLabel(self.cmt_list, text=text, font=self.f_small,
                         text_color=P["muted"], justify="left").pack(anchor="w", padx=10, pady=20)
            self._cmt_update_header()
            return

        for i, r in enumerate(rules):
            row = ctk.CTkFrame(self.cmt_list, corner_radius=12, fg_color=P["surface2"],
                               border_width=1, border_color=P["stroke"])
            row.pack(fill="x", pady=2, padx=6)
            row.grid_columnconfigure(6, weight=1)

            ctk.CTkLabel(row, text=f"{i + 1:02d}", width=26, font=self.f_tiny,
                         text_color=P["muted"]).grid(row=0, column=0, padx=(10, 2), pady=7)
            ctk.CTkLabel(row, text="第", font=self.f_small,
                         text_color=P["text2"]).grid(row=0, column=1)
            mv = tk.StringVar(value=str(r.get("m", 0)))
            m_entry = ctk.CTkEntry(row, textvariable=mv, width=46, height=30, corner_radius=9,
                                   justify="center", font=self.f_small,
                                   fg_color=P["surface"], border_color=P["stroke2"],
                                   text_color=P["text"], border_width=1)
            m_entry.grid(row=0, column=2, padx=(6, 3))
            ctk.CTkLabel(row, text="分", font=self.f_small,
                         text_color=P["text2"]).grid(row=0, column=3)
            sv = tk.StringVar(value=str(r.get("s", "00")))
            s_entry = ctk.CTkEntry(row, textvariable=sv, width=40, height=30, corner_radius=9,
                                   justify="center", font=self.f_small,
                                   fg_color=P["surface"], border_color=P["stroke2"],
                                   text_color=P["text"], border_width=1)
            s_entry.grid(row=0, column=4, padx=(3, 3))
            ctk.CTkLabel(row, text="秒", font=self.f_small,
                         text_color=P["text2"]).grid(row=0, column=5)

            tv = tk.StringVar(value=str(r.get("text", "")))
            t_entry = ctk.CTkEntry(row, textvariable=tv, height=30, corner_radius=9,
                                   font=self.f_body, fg_color=P["surface"],
                                   border_color=P["stroke2"], text_color=P["text"],
                                   border_width=1, placeholder_text="输入评论文案")
            t_entry.grid(row=0, column=6, sticky="ew", padx=(10, 6))

            cnt = ctk.CTkLabel(row, text="0 字", width=44, font=self.f_tiny,
                               text_color=P["muted"])
            cnt.grid(row=0, column=7, padx=(0, 2))

            del_btn = ctk.CTkButton(row, text="✕", width=28, height=28, corner_radius=8,
                                    fg_color="transparent", hover_color=P["surface3"],
                                    text_color=P["muted"], font=self.f_small,
                                    command=lambda idx=i: self._cmt_del_rule(idx))
            del_btn.grid(row=0, column=8, padx=(0, 10))

            err = ctk.CTkLabel(row, text="", font=self.f_tiny, text_color=P["warn"],
                               anchor="w")
            err.grid(row=1, column=1, columnspan=8, sticky="w", padx=(14, 10), pady=(0, 6))
            err.grid_remove()

            mv.trace_add("write", lambda *_: self._cmt_after_change())
            sv.trace_add("write", lambda *_: self._cmt_after_change())
            tv.trace_add("write", lambda *_: self._cmt_after_change())
            if i == len(rules) - 1:
                # 最后一行按回车 = 继续添加下一条，减少鼠标往返
                for e in (m_entry, s_entry, t_entry):
                    e.bind("<Return>", lambda _e: self._cmt_add_rule())
            self.cmt_rows.append((row, mv, sv, tv, err, cnt))
            self.cmt_row_widgets.extend([m_entry, s_entry, t_entry, del_btn])

        if getattr(self, "cmt_locked", False):
            for w in self.cmt_row_widgets:
                try:
                    w.configure(state="disabled")
                except Exception:
                    pass
        self._cmt_update_counters()
        self._cmt_update_header()

    def _cmt_update_header(self):
        if self.cmt_mode == "device":
            sn = getattr(self, "cmt_serial", "")
            if not sn:
                try:
                    self.cmt_title.configure(text="未选择设备")
                    self.cmt_sub.configure(text="")
                except Exception:
                    pass
                self._cmt_set_actions(False)
                return
            model = self.cmt_devices.get(sn) or self.device_models.get(sn) or ""
            items = [r for r in self.cmt_dev_rules.get(sn, [])
                     if str(r.get("text") or "").strip()]
            secs = [v for v in (_rule_seconds(r) for r in items) if v is not None]
            base = 0
            for m, rs in self.cmt_rules.items():
                if model and _model_match(m, model):
                    base += len([r for r in rs if str(r.get("text") or "").strip()])
            sub = f"专属 {len(items)} 条"
            if secs:
                sub += f" · {_fmt_clock(min(secs))}–{_fmt_clock(max(secs))}"
            if base and items:
                sub += f" · 已覆盖机型 {base} 条"
            elif base:
                sub += f" · 机型 {base} 条生效"
            else:
                sub += " · 未配置机型规则"
            title = model or self._cmt_short_serial(sn, 20)
            try:
                self.cmt_title.configure(text=(title[:20] + "…") if len(title) > 21 else title)
                self.cmt_sub.configure(text=sub)
            except Exception:
                pass
            self._cmt_set_actions(True)
            return

        model = getattr(self, "cmt_model", "")
        if not model:
            try:
                self.cmt_title.configure(text="未选择机型")
                self.cmt_sub.configure(text="")
            except Exception:
                pass
            self._cmt_set_actions(False)
            return
        items = [r for r in self.cmt_rules.get(model, [])
                 if str(r.get("text") or "").strip()]
        secs = [v for v in (_rule_seconds(r) for r in items) if v is not None]
        matched = [s for s, m in self.device_models.items() if _model_match(model, m)]
        sub = f"{len(items)} 条规则"
        if secs:
            sub += f" · {_fmt_clock(min(secs))}–{_fmt_clock(max(secs))}"
        sub += f" · {len(matched)} 台在线" if matched else " · 当前无在线设备"
        try:
            self.cmt_title.configure(text=(model[:20] + "…") if len(model) > 21 else model)
            self.cmt_sub.configure(text=sub)
        except Exception:
            pass
        self._cmt_set_actions(True)

    def _cmt_set_actions(self, enabled):
        if getattr(self, "cmt_locked", False):
            return
        state = "normal" if enabled else "disabled"
        for b in getattr(self, "cmt_head_buttons", []):
            try:
                b.configure(state=state)
            except Exception:
                pass

    def _cmt_update_counters(self):
        for _row, _mv, _sv, tv, _err, cnt in self.cmt_rows:
            text = tv.get().strip()
            n = len(re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9]", "", text))
            color = P["muted"] if not text else P["ok"]
            try:
                cnt.configure(text=f"{n} 字", text_color=color)
            except Exception:
                pass

    def _cmt_update_header_safe(self):
        try:
            self._cmt_update_header()
        except Exception:
            pass

    # ---------- 交互 ----------
    def _cmt_after_change(self):
        self.cmt_dirty = True
        self._cmt_update_counters()
        if getattr(self, "_cmt_pending", None):
            try:
                self.after_cancel(self._cmt_pending)
            except Exception:
                pass
        self._cmt_pending = self.after(200, self._cmt_soft_refresh)

    def _cmt_soft_refresh(self):
        self._cmt_pending = None
        if not getattr(self, "cmt_locked", False):
            self._cmt_stash_rows()
        self._cmt_draw_timeline()
        self._cmt_update_header_safe()
        if self.cmt_dirty and not getattr(self, "cmt_locked", False):
            self._cmt_set_status("有未保存的修改：点右上角「保存并生效」", P["warn"])

    def _cmt_set_status(self, text, color=None):
        try:
            self.preset_status.configure(text=text, text_color=color or P["muted"])
        except Exception:
            pass

    def _cmt_stash_rows(self):
        """把右侧编辑区内容写回内存（切换目标 / 保存前调用）"""
        target = self._cmt_cur_rules()
        if not isinstance(target, list):
            return
        new = []
        for _row, mv, sv, tv, _err, _cnt in getattr(self, "cmt_rows", []):
            try:
                new.append({"m": mv.get().strip(), "s": sv.get().strip(),
                            "text": tv.get().strip()})
            except Exception:
                continue
        target[:] = new

    def _cmt_set_mode(self, mode):
        if mode == self.cmt_mode:
            return
        self._cmt_stash_rows()
        if mode == "device":
            devs = self._cmt_device_items()
            if not self.cmt_serial or self.cmt_serial not in [s for s, _m, _o in devs]:
                self.cmt_serial = devs[0][0] if devs else ""
        self.cmt_mode = mode
        self._cmt_render_sidebar()
        self._cmt_render_rules()
        self._cmt_render_chips()
        self._cmt_draw_timeline()
        if mode == "device" and not self.cmt_serial:
            self._cmt_set_status("还没有设备：点左侧「重新检测设备」", P["warn"])
        else:
            self._cmt_set_status("已切换视图（同一份规则文件）", P["muted"])

    def _cmt_select(self, model):
        if model == self.cmt_model and self.cmt_mode == "model":
            return
        self._cmt_stash_rows()
        self.cmt_mode = "model"
        self.cmt_model = model
        self._cmt_render_sidebar()
        self._cmt_render_rules()
        self._cmt_render_chips()
        self._cmt_draw_timeline()

    def _cmt_select_device(self, sn):
        if sn == self.cmt_serial and self.cmt_mode == "device":
            return
        self._cmt_stash_rows()
        self.cmt_mode = "device"
        self.cmt_serial = sn
        self.cmt_dev_rules.setdefault(sn, [])
        self._cmt_render_sidebar()
        self._cmt_render_rules()
        self._cmt_render_chips()
        self._cmt_draw_timeline()

    def _cmt_add_model(self):
        if getattr(self, "cmt_locked", False):
            return
        name = self._cmt_dialog("新增机型",
                                "填写设备型号，与设备列表中显示的型号一致；"
                                "也可以只填关键词（如 P30），会自动包含匹配。")
        if not name:
            return
        if name in self.cmt_rules:
            self._cmt_select(name)
            self._toast("该机型已存在")
            return
        self._cmt_stash_rows()
        self.cmt_order.append(name)
        self.cmt_rules[name] = []
        self.cmt_mode = "model"
        self.cmt_model = name
        self._cmt_render_sidebar()
        self._cmt_render_rules()
        self._cmt_render_chips()
        self._cmt_draw_timeline()
        self._cmt_after_change()
        self._cmt_set_status(f"已新增机型「{name}」，添加规则后记得保存", P["muted"])

    def _cmt_rename_model(self):
        old = self.cmt_model
        if not old or self.cmt_mode != "model":
            return
        name = self._cmt_dialog("重命名机型", "只修改机型名称，规则内容保持不变。", initial=old)
        if not name or name == old:
            return
        if name in self.cmt_rules:
            messagebox.showwarning(APP_NAME, "该机型名称已存在")
            return
        self._cmt_stash_rows()
        self.cmt_rules[name] = self.cmt_rules.pop(old)
        self.cmt_order[self.cmt_order.index(old)] = name
        self.cmt_model = name
        # 设备表里记录的旧机型名同步更新，避免设备视图显示旧名
        for sn, m in list(self.cmt_devices.items()):
            if m and _model_match(old, m):
                self.cmt_devices[sn] = name
        self._cmt_render_sidebar()
        self._cmt_render_rules()
        self._cmt_render_chips()
        self._cmt_draw_timeline()
        self._cmt_after_change()
        self._cmt_set_status(f"已重命名为「{name}」（记得保存）", P["muted"])

    def _cmt_del_model(self):
        model = self.cmt_model
        if not model or self.cmt_mode != "model":
            return
        n = len(self.cmt_rules.get(model, []))
        if not messagebox.askokcancel(APP_NAME, f"删除机型「{model}」及其 {n} 条规则？"):
            return
        self._cmt_stash_rows()
        self.cmt_rules.pop(model, None)
        if model in self.cmt_order:
            self.cmt_order.remove(model)
        self.cmt_model = self.cmt_order[0] if self.cmt_order else ""
        self._cmt_render_sidebar()
        self._cmt_render_rules()
        self._cmt_render_chips()
        self._cmt_draw_timeline()
        self._cmt_after_change()
        self._cmt_set_status(f"已删除机型「{model}」（记得保存）", P["muted"])

    def _cmt_import_devices(self):
        if getattr(self, "cmt_locked", False):
            return
        models = []
        for sn, m in self.device_models.items():
            m = str(m or "").strip()
            if sn and m:
                self.cmt_devices[sn] = m
            if m and m not in models:
                models.append(m)
        if not models:
            self._toast("还没有检测到设备机型，先点顶部「重新检测」")
            return
        self._cmt_stash_rows()
        added = 0
        for m in models:
            if m not in self.cmt_rules:
                self.cmt_order.append(m)
                self.cmt_rules[m] = []
                added += 1
        self.cmt_mode = "model"
        if self.cmt_model not in self.cmt_rules:
            self.cmt_model = self.cmt_order[0] if self.cmt_order else ""
        self._cmt_render_sidebar()
        self._cmt_render_rules()
        self._cmt_render_chips()
        self._cmt_draw_timeline()
        self._cmt_after_change()
        self._cmt_set_status(f"已导入 {added} 个机型（检测到 {len(models)} 种），"
                             f"为它们添加规则后保存", P["muted"])
        self._toast(f"导入 {added} 个机型")

    def _cmt_copy_rules(self):
        if getattr(self, "cmt_locked", False):
            return
        self._cmt_stash_rows()
        source = [r for r in self._cmt_cur_rules()
                  if str(r.get("text") or "").strip()]
        if not source:
            self._toast("当前目标还没有规则可复制")
            return
        if self.cmt_mode == "device":
            src_name = self._cmt_short_serial(self.cmt_serial, 18)
            targets = [self._cmt_short_serial(s, 18) for s, _m, _o in self._cmt_device_items()
                       if s != self.cmt_serial]
            name = self._cmt_dialog(
                "复制规则",
                f"把设备「{src_name}」的 {len(source)} 条专属规则复制到其他设备"
                f"（直接输入下方设备号即可）。",
                choices=targets)
            if not name or name == src_name:
                return
            sn = name
            for s, _m, _o in self._cmt_device_items():
                if self._cmt_short_serial(s, 18) == name:
                    sn = s
                    break
            if self.cmt_dev_rules.get(sn):
                if not messagebox.askokcancel(APP_NAME, f"设备「{name}」已有专属规则，覆盖？"):
                    return
            self.cmt_dev_rules[sn] = [{"m": r.get("m"), "s": r.get("s"), "text": r.get("text")}
                                      for r in source]
            self.cmt_serial = sn
        else:
            src_name = self.cmt_model
            targets = [m for m in self.cmt_order if m != self.cmt_model]
            name = self._cmt_dialog(
                "复制规则",
                f"把「{src_name}」的 {len(source)} 条规则复制到其他机型（可直接输入新机型名）。",
                choices=targets)
            if not name or name == src_name:
                return
            if self.cmt_rules.get(name):
                if not messagebox.askokcancel(APP_NAME, f"机型「{name}」已有规则，覆盖？"):
                    return
            if name not in self.cmt_rules:
                self.cmt_order.append(name)
            self.cmt_rules[name] = [{"m": r.get("m"), "s": r.get("s"), "text": r.get("text")}
                                    for r in source]
            self.cmt_model = name
        self._cmt_render_sidebar()
        self._cmt_render_rules()
        self._cmt_render_chips()
        self._cmt_draw_timeline()
        self._cmt_after_change()
        self._cmt_set_status(f"已复制 {len(source)} 条规则到「{name}」（记得保存）", P["muted"])

    def _cmt_fill_from_model(self):
        """设备视图：把所属机型的规则复制成本机专属规则"""
        if getattr(self, "cmt_locked", False) or not self.cmt_serial:
            return
        sn = self.cmt_serial
        model = self.cmt_devices.get(sn) or self.device_models.get(sn) or ""
        base = []
        for m, rs in self.cmt_rules.items():
            if model and _model_match(m, model):
                base.extend({"m": r.get("m"), "s": r.get("s"), "text": r.get("text")}
                            for r in rs if str(r.get("text") or "").strip())
        if not base:
            self._toast("所属机型还没有规则，先在「按机型」里配置")
            return
        if self.cmt_dev_rules.get(sn):
            if not messagebox.askokcancel(APP_NAME, f"本机已有专属规则，用机型规则覆盖？"):
                return
        self.cmt_dev_rules[sn] = base
        self._cmt_render_rules()
        self._cmt_render_sidebar()
        self._cmt_render_chips()
        self._cmt_draw_timeline()
        self._cmt_after_change()
        self._cmt_set_status(f"已用机型规则填充 {len(base)} 条到本机（记得保存）", P["muted"])

    def _cmt_clear_device_rules(self):
        if getattr(self, "cmt_locked", False) or not self.cmt_serial:
            return
        sn = self.cmt_serial
        if not self.cmt_dev_rules.get(sn):
            self._toast("本机没有专属规则")
            return
        if not messagebox.askokcancel(APP_NAME, "清除本机专属规则？清除后将沿用机型规则。"):
            return
        self.cmt_dev_rules[sn] = []
        self._cmt_render_rules()
        self._cmt_render_sidebar()
        self._cmt_render_chips()
        self._cmt_draw_timeline()
        self._cmt_after_change()
        self._cmt_set_status("已清除本机专属规则，将沿用机型规则（记得保存）", P["muted"])

    def _cmt_add_rule(self):
        if getattr(self, "cmt_locked", False):
            return
        if self.cmt_mode == "device" and not self.cmt_serial:
            self._toast("请先选择设备")
            return
        if self.cmt_mode == "model" and not self.cmt_model:
            self._toast("请先选择或新增机型")
            return
        self._cmt_stash_rows()
        rules = self._cmt_cur_rules()
        secs = [_rule_seconds(r) for r in rules]
        secs = [v for v in secs if v is not None]
        sec = (max(secs) + 120) if secs else 0
        rules.append({"m": str(sec // 60), "s": f"{sec % 60:02d}", "text": ""})
        self._cmt_render_rules()
        self._cmt_draw_timeline()
        self._cmt_after_change()
        if self.cmt_rows:
            try:
                self.cmt_rows[-1][3].focus_set()
            except Exception:
                pass
        try:
            self.cmt_list._parent_canvas.yview_moveto(1.0)
        except Exception:
            pass

    def _cmt_del_rule(self, idx):
        if getattr(self, "cmt_locked", False):
            return
        self._cmt_stash_rows()
        rules = self._cmt_cur_rules()
        if 0 <= idx < len(rules):
            rules.pop(idx)
            self._cmt_render_rules()
            self._cmt_draw_timeline()
            self._cmt_after_change()
            self._cmt_set_status(f"已删除第 {idx + 1} 条规则（记得保存）", P["muted"])

    def _cmt_collect(self):
        """收集当前目标的编辑行，返回 (rules, errors)；错误项标黄"""
        self._cmt_stash_rows()
        rules = self._cmt_cur_rules()
        errors = []
        seen = {}
        for i, (row, mv, sv, tv, err, _cnt) in enumerate(self.cmt_rows):
            try:
                err.grid_remove()
                row.configure(border_color=P["stroke"])
            except Exception:
                pass
            raw_m = mv.get().strip()
            raw_s = sv.get().strip()
            text = tv.get().strip()
            if not raw_m and not raw_s and not text:
                continue
            total = None
            try:
                minute = int(float(raw_m or 0))
                second = int(float(raw_s or 0))
                if 0 <= minute <= 720 and 0 <= second <= 59:
                    total = minute * 60 + second
            except Exception:
                total = None

            msg = ""
            if total is None:
                msg = "时间需为 0–720 分、秒 00–59"
            elif not text:
                msg = "评论内容不能为空"
            else:
                if "~" in text:
                    msg = "不能包含波浪号 ~"
                elif EMOJI_RE_UI.search(text):
                    msg = "不能包含表情符号"
            if not msg:
                key = (total, text)
                if key in seen:
                    msg = f"与第 {seen[key]} 条重复（同一时刻同一文案）"
                else:
                    seen[key] = i + 1
            if msg:
                errors.append((i, msg))
                try:
                    err.configure(text=msg)
                    err.grid()
                    row.configure(border_color=P["warn"])
                except Exception:
                    pass
        return rules, errors

    def _cmt_rule_count(self):
        total = 0
        for _model, items in getattr(self, "cmt_rules", {}).items():
            total += len([r for r in items if str(r.get("text") or "").strip()])
        for _sn, items in getattr(self, "cmt_dev_rules", {}).items():
            total += len([r for r in items if str(r.get("text") or "").strip()])
        return total

    def _cmt_draw_timeline(self):
        c = getattr(self, "cmt_timeline", None)
        if c is None:
            return
        try:
            c.delete("all")
            w = c.winfo_width()
        except Exception:
            return
        if w < 80:
            return
        secs = []
        for r in self._cmt_cur_rules():
            v = _rule_seconds(r)
            if v is not None and 0 <= v <= 720 * 60:
                secs.append(v)
        x0, x1, y = 16, w - 16, 32
        c.create_line(x0, y, x1, y, fill=P["stroke2"], width=2)
        if not secs:
            c.create_text(x0, 14, text="时间轴 · 添加规则后显示每条评论的发送时刻（分:秒）",
                          anchor="w", fill=P["muted"],
                          font=("Microsoft YaHei UI", 10))
            return

        span = max(60, max(secs))
        step = 600
        for cand in (15, 30, 60, 120, 300, 600, 900):
            step = cand
            if span / cand <= 7:
                break
        t = 0
        while t <= span:
            x = x0 + (t / span) * (x1 - x0)
            anchor = "w" if t == 0 else ("e" if t >= span * 0.97 else "center")
            c.create_line(x, y - 3, x, y + 3, fill=P["stroke2"])
            c.create_text(x, y + 14, text=_fmt_clock(t), fill=P["muted"], anchor=anchor,
                          font=("Microsoft YaHei UI", 9))
            t += step
        for i, v in enumerate(sorted(secs)):
            x = x0 + (v / span) * (x1 - x0)
            yy = y - 5 if i % 2 else y + 5
            c.create_oval(x - 4, yy - 4, x + 4, yy + 4, fill=P["ink"],
                          outline=P["surface"], width=2)
        c.create_text(x0, 12, text=f"{len(secs)} 条 · {_fmt_clock(min(secs))}–{_fmt_clock(max(secs))}",
                      anchor="w", fill=P["text2"],
                      font=("Microsoft YaHei UI", 10, "bold"))

    def _cmt_dialog(self, title, subtitle, initial="", choices=None):
        """轻量模态输入框：返回输入内容，取消返回 None"""
        win = ctk.CTkToplevel(self)
        win.title(title)
        win.configure(fg_color=P["bg"])
        win.resizable(False, False)
        win.transient(self)
        result = {"value": None}

        wrap = ctk.CTkFrame(win, fg_color=P["surface"], corner_radius=16,
                            border_width=1, border_color=P["stroke"])
        wrap.pack(fill="both", expand=True, padx=14, pady=14)
        ctk.CTkLabel(wrap, text=title, font=self.f_h, text_color=P["text"],
                     anchor="w").pack(fill="x", padx=18, pady=(16, 2))
        ctk.CTkLabel(wrap, text=subtitle, font=self.f_tiny, text_color=P["muted"],
                     anchor="w", justify="left", wraplength=330).pack(fill="x", padx=18)

        var = tk.StringVar(value=str(initial or ""))
        if choices:
            entry = ctk.CTkComboBox(wrap, values=list(choices), variable=var,
                                    height=38, corner_radius=10, font=self.f_body,
                                    fg_color=P["surface2"], border_color=P["stroke2"],
                                    button_color=P["ink"], button_hover_color=P["ink_h"],
                                    dropdown_fg_color=P["surface"], text_color=P["text"])
        else:
            entry = ctk.CTkEntry(wrap, textvariable=var, height=38, corner_radius=10,
                                 font=self.f_body, fg_color=P["surface2"],
                                 border_color=P["stroke2"], text_color=P["text"],
                                 placeholder_text="例如：PDKM00 / Xiaomi 13")
        entry.pack(fill="x", padx=18, pady=(12, 0))

        btns = ctk.CTkFrame(wrap, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=(14, 16))

        def ok(_event=None):
            value = var.get().strip()
            if not value:
                try:
                    entry.configure(border_color=P["warn"])
                except Exception:
                    pass
                return
            result["value"] = value
            win.destroy()

        def cancel(_event=None):
            result["value"] = None
            win.destroy()

        ctk.CTkButton(btns, text="取消", width=80, height=34, corner_radius=10,
                      fg_color=P["surface2"], hover_color=P["surface3"],
                      text_color=P["text2"], font=self.f_small,
                      command=cancel).pack(side="right")
        ctk.CTkButton(btns, text="确定", width=88, height=34, corner_radius=10,
                      fg_color=P["accent"], hover_color=P["accent_h"],
                      text_color=P["on_ink"], font=self.f_btn,
                      command=ok).pack(side="right", padx=(0, 8))

        win.bind("<Return>", ok)
        win.bind("<Escape>", cancel)
        win.update_idletasks()
        w, h = 400, 232
        try:
            x = self.winfo_rootx() + max(0, (self.winfo_width() - w) // 2)
            y = self.winfo_rooty() + max(0, (self.winfo_height() - h) // 2)
            win.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            win.geometry(f"{w}x{h}")
        try:
            entry.focus_set()
            entry.icursor("end")
        except Exception:
            pass
        try:
            win.grab_set()
        except Exception:
            pass
        self.wait_window(win)
        return result["value"]

    # ============================================================
    # 运行
    # ============================================================
    def _gather(self):
        return [s for s, v in self.selected.items() if v]

    def _apply_snapshot(self, snap):
        """把校验后的快照一次性写入核心并锁定；此后运行中只读"""
        try:
            rc.apply_to_core(self.core, snap)
        except rc.ConfigError as e:
            messagebox.showerror(APP_NAME, str(e))
            return False
        except Exception as e:
            messagebox.showerror(APP_NAME, f"配置应用失败：{e}")
            return False
        self.cfg_snapshot = snap
        self._set_config_editable(False)
        self._set_preset_editable(False)
        return True

    def _on_start(self):
        if self.run_state != "idle":
            return
        if not self.core:
            messagebox.showwarning(APP_NAME, "核心模块还在加载，请稍候几秒")
            return
        if self.worker is not None and self.worker.is_alive():
            # 强制停止后旧线程可能仍阻塞在 adb 调用里：不拦住新回合，
            # 由核心的「回合代次」保证旧线程返回后自行退出
            self._append("[界面] 提示：上一轮仍有线程在收尾，本轮已接管（旧线程会自动失效）\n", "warn")
        if self.mem_busy:
            messagebox.showwarning(APP_NAME, "内存清理进行中，请稍候再开始运行")
            return
        serials = self._gather()
        if not serials:
            messagebox.showwarning(APP_NAME, "请至少勾选一台设备")
            return

        # 1) 启动前读取一次界面配置 → 校验 → 生成不可变快照
        snap, warnings = self._prepare_config()
        if snap is None:
            return

        like_txt = "点赞：关" if not snap["like_enabled"] else (
            f"点赞：开（每批 {snap['like_taps_per_batch']} 次 · 间隔 "
            f"{snap['like_tap_interval']:g}s · 抖动 ±{snap['like_jitter_px']}px）")
        rule_count = self._cmt_rule_count()
        if snap["comment_enabled"] and rule_count == 0:
            warnings = list(warnings) + ["评论已开启，但还没有评论规则，本轮不会发送评论"]
        cmt_txt = "评论：关" if not snap["comment_enabled"] else (
            f"评论：开（{snap['comment_preset_file']} · {rule_count} 条规则 · 进房 "
            f"{snap['comment_start_delay']}s 后开始）")
        audit_txt = (f"审核：每 {snap['audit_interval']}s 一次 · 连续 "
                     f"{snap['audit_confirm_count']} 次异常判定掉线")
        warn_txt = ""
        if warnings:
            warn_txt = "\n\n请留意：\n" + "\n".join(f"· {w}" for w in warnings)

        if not messagebox.askokcancel(
                APP_NAME,
                f"即将让 {len(serials)} 台设备进入直播间。\n\n"
                f"目标直播间：{snap['target_keyword']}\n{like_txt}\n{cmt_txt}\n{audit_txt}"
                f"{warn_txt}\n\n开始后配置会锁定为只读快照，本轮不可修改。\n确认开始？"):
            return

        # 2) 规则先落盘（本轮仅在启动时读取一次，运行中界面禁止编辑）
        if not self._save_preset(silent=True):
            messagebox.showwarning(APP_NAME, "评论规则有错误，请到「评论预设」页修正后再开始")
            self._select_tab("评论预设")
            return

        # 3) 应用并锁定；锁定后界面与核心都拒绝修改
        if not self._apply_snapshot(snap):
            return

        core = self.core
        # 把界面检测到的「设备 → 机型」交给核心，排程无需再等 adb 读型号
        try:
            core.set_device_models({s: self.device_models.get(s, "") for s in self.all_serials})
        except Exception:
            pass
        core.STOP_EVENT.clear()
        # 新回合：旧回合遗留线程（可能仍阻塞在 adb 调用）返回后会立刻失效
        if hasattr(core, "begin_run_generation"):
            core.begin_run_generation()
        core.first_comment_event.clear()
        core.first_comment_time = None
        with core.connected_lock:
            core.connected_devices.clear()
            core.device_controls.clear()

        self.run_state = "running"
        self.run_started_at = time.time()
        self.stop_requested_at = None
        self._finish_logged = False
        self.run_id += 1
        self.btn_start.configure(state="disabled", text="运行中…",
                                 fg_color=P["surface3"], hover_color=P["surface3"])
        self.btn_stop.configure(state="normal", text="■   停止", command=self._on_stop)
        self.mem_btn.configure(state="disabled")
        self.btn_scan.configure(state="disabled")
        self.pill_dot.configure(text_color=P["ok"])
        self.pill_text.configure(text="运行中", text_color=P["ok"])
        self.footer_hint.configure(text=f"运行中 · {len(serials)} 台设备 · 配置已锁定 · ESC 立即停止")
        self._select_tab("运行日志")
        self._toast(f"已启动 · {len(serials)} 台设备")

        self._append("\n" + "─" * 56 + "\n", "sys")
        self._append(f"[界面] 开始运行：{len(serials)} 台设备 | 目标：{snap['target_keyword']}\n", "sys")
        self._append(
            f"[配置] 只读快照 #{snap.fingerprint} 已锁定｜点赞"
            f"{'开' if snap['like_enabled'] else '关'}｜评论"
            f"{'开' if snap['comment_enabled'] else '关'}｜审核 "
            f"{snap['audit_interval']}s×{snap['audit_confirm_count']}｜"
            f"运行 {snap['max_runtime_minutes'] or '不限'} 分钟｜并发 {snap['max_concurrent']}\n",
            "sys")

        self.worker = threading.Thread(target=self._run_worker, name="run-worker",
                                       args=(serials, self.run_id), daemon=True)
        self.worker.start()

    def _device_task(self, serial, run_id=None):
        """线程池任务入口：已停止 / 已换回合的排队设备直接跳过，不再拉起抖音"""
        core = self.core
        try:
            if run_id is not None and run_id != self.run_id:
                print(f"[界面] [{serial}] 属于已结束的回合，跳过排队任务", flush=True)
                return
            if core.STOP_EVENT.is_set():
                print(f"[界面] [{serial}] 已收到停止指令，跳过排队任务", flush=True)
                return
            core.run_on_device(serial)
        except Exception as e:
            print(f"[界面] [{serial}] 设备线程异常：{e}", flush=True)

    def _run_worker(self, serials, run_id=None):
        core = self.core
        try:
            # 排程只看本轮勾选运行的设备：机型规则的设备索引必须与运行集合一致
            sched_serials = list(serials)
            self.scheduler_thread = threading.Thread(
                target=core.start_global_scheduler, args=(sched_serials,),
                name="scheduler", daemon=True)
            self.scheduler_thread.start()
            conc = int(core.MAX_CONCURRENT_DEVICES)
            if self.cfg_snapshot is not None:
                try:
                    conc = int(self.cfg_snapshot.get("max_concurrent", conc))
                except Exception:
                    pass
            with ThreadPoolExecutor(max_workers=max(1, min(conc, len(serials)))) as exe:
                futures = [exe.submit(self._device_task, s, run_id) for s in serials]
                for f in futures:
                    try:
                        f.result()
                    except Exception as e:
                        print(f"[界面] 设备线程异常：{e}", flush=True)
        except Exception as e:
            print(f"[界面] 运行异常：{e}", flush=True)
        finally:
            if self.scheduler_thread and self.scheduler_thread.is_alive():
                self.scheduler_thread.join(timeout=5)
            self._ui_call(lambda: self._on_finished(run_id))

    def _apply_idle_ui(self, forced=False):
        """把界面恢复到「本轮结束」状态（停止 / 强制结束 / 正常结束共用）"""
        self.run_state = "idle"
        self.run_started_at = None
        self.stop_requested_at = None
        self._cancel_stop_watchdog()
        try:
            self.btn_start.configure(state="normal", text="▶   开始运行",
                                     fg_color=P["accent"], hover_color=P["accent_h"])
            self.btn_stop.configure(state="disabled", text="■   停止",
                                    command=self._on_stop)
            self.mem_btn.configure(state="normal")
            self.btn_scan.configure(state="normal")
            self.pill_dot.configure(text_color=P["muted"])
            self.pill_text.configure(text="已结束", text_color=P["muted"])
            self.clock_lbl.configure(text="00:00")
            self.footer_hint.configure(
                text=("已强制停止：设备已回桌面，可直接再次开始"
                      if forced else "本轮已结束：配置已解锁，可调整后再次开始"))
        except Exception:
            pass
        self._sync_states()

    def _on_finished(self, run_id=None):
        if run_id is not None and run_id != self.run_id:
            # 上一轮（被强制结束 / 已释放）的收尾回调，不能影响当前界面
            return
        self._apply_idle_ui()
        if not self._finish_logged:
            self._finish_logged = True
            self._append("[界面] 本轮运行已结束\n", "sys")
        self._release_config()

    # ---------------- 停止流程 ----------------
    def _signal_stop(self):
        """只做信号下发：核心 + 各设备控制事件（不碰界面，异常不影响终止）"""
        core = self.core
        if core is None:
            return False
        try:
            core.STOP_EVENT.set()
        except Exception as e:
            print(f"[界面] 停止信号下发失败：{e}", flush=True)
            return False
        try:
            controls = list(core.device_controls.values())
        except Exception:
            controls = []
        for ctrl in controls:
            for key in ("pause_like", "need_reenter", "monitor_stop"):
                try:
                    ev = ctrl.get(key)
                    if ev:
                        ev.set()
                except Exception:
                    pass
        # 让排程线程立刻从「等待起点」中醒来并检查停止位
        try:
            core.first_comment_event.set()
        except Exception:
            pass
        return True

    def _on_stop(self):
        """停止按钮：不弹确认框、不等待线程，点一下立刻全部停下"""
        if self.core is None:
            return
        if self.run_state == "idle" and not (self.worker and self.worker.is_alive()):
            return
        self._hard_stop("手动停止")

    def _on_escape_stop(self, _event=None):
        """ESC 兜底：按钮点不动时也能立即停止"""
        if self.run_state in ("running", "stopping") or (
                self.worker and self.worker.is_alive()):
            self._hard_stop("ESC 停止")

    def _hard_stop(self, reason="手动停止"):
        """最粗暴的停止：信号 + 界面立即释放 + 杀线程 + 设备回桌面并强杀抖音"""
        t0 = time.time()
        core = self.core
        self.run_id += 1                    # 旧回合的回调全部作废
        self._cancel_stop_watchdog()

        serials = []
        try:
            with core.connected_lock:
                serials = list(core.connected_devices.keys())
        except Exception:
            serials = []
        if not serials:
            serials = self._gather()

        # 1) 先下发停止信号（任何界面异常都拦不住这一步）
        self._signal_stop()
        # 2) 界面立刻回到可再次开始的状态，不等任何线程
        self._finish_logged = True
        self._apply_idle_ui(forced=True)
        try:
            self.footer_hint.configure(
                text=f"{reason}：已强制结束，可直接再次开始（ESC 也可停止）")
        except Exception:
            pass
        # 3) 杀掉本次运行的线程（阻塞在 adb 调用里的，返回后立即退出）
        killed = self._kill_worker_threads()
        # 4) 重置核心共享状态（被杀线程可能死在锁里）
        self._reset_core_state()
        # 5) 设备侧：回桌面 + force-stop 抖音
        if serials:
            threading.Thread(target=self._force_stop_devices, args=(serials,),
                             name="device-killer", daemon=True).start()
        self._release_config()
        self._append(
            f"[界面] {reason}：已强制结束（线程 {killed} 个｜设备 {len(serials)} 台）"
            f"，耗时 {int((time.time() - t0) * 1000)}ms\n", "warn")
        self._toast("已强制停止")

    def _kill_worker_threads(self):
        """向本次运行的工作线程注入终止异常（卡在 C 层调用的线程会在返回后收到）"""
        me, main = threading.current_thread(), threading.main_thread()
        killed = 0
        for t in threading.enumerate():
            if t is me or t is main or not t.ident:
                continue
            name = t.name or ""
            if not (name == "run-worker" or name == "scheduler"
                    or name.startswith("live-monitor")
                    or name.startswith("ThreadPoolExecutor")):
                continue
            try:
                import ctypes
                # 注入 SystemExit：threading 会静默处理，不会打印回溯到日志窗口
                res = ctypes.pythonapi.PyThreadState_SetAsyncExc(
                    ctypes.c_ulong(t.ident), ctypes.py_object(SystemExit))
                if res > 1:
                    ctypes.pythonapi.PyThreadState_SetAsyncExc(
                        ctypes.c_ulong(t.ident), None)
                elif res == 1:
                    killed += 1
            except Exception:
                pass
        return killed

    def _reset_core_state(self):
        """重置核心共享状态：被杀线程可能死在锁/字典操作里"""
        core = self.core
        if core is None:
            return
        try:
            core.connected_lock = threading.Lock()
            core.first_comment_lock = threading.Lock()
        except Exception:
            pass
        try:
            with core.connected_lock:
                core.connected_devices.clear()
                core.device_controls.clear()
        except Exception:
            pass

    def _force_stop_devices(self, serials):
        """设备侧强停：回桌面 -> am force-stop 抖音（不依赖 u2）"""
        core = self.core
        pkg = getattr(core, "PACKAGE", None) or "com.ss.android.ugc.aweme"
        try:
            adb = core.adbutils.AdbClient()
        except Exception as e:
            print(f"[界面] 设备强停不可用：{e}", flush=True)
            return

        def one(serial):
            try:
                dev = adb.device(serial)
                try:
                    dev.shell("input keyevent 3", timeout=4)
                except TypeError:
                    dev.shell("input keyevent 3")
                except Exception:
                    pass
                try:
                    dev.shell(f"am force-stop {pkg}", timeout=6)
                except TypeError:
                    dev.shell(f"am force-stop {pkg}")
            except Exception:
                pass

        try:
            with ThreadPoolExecutor(max_workers=min(8, max(1, len(serials)))) as exe:
                list(exe.map(one, serials))
            print(f"[界面] 已在 {len(serials)} 台设备上回桌面并强制结束抖音", flush=True)
        except Exception as e:
            print(f"[界面] 设备强停异常：{e}", flush=True)

    def _cancel_stop_watchdog(self):
        if self._stop_watchdog_after:
            try:
                self.after_cancel(self._stop_watchdog_after)
            except Exception:
                pass
            self._stop_watchdog_after = None

    def _tick_clock(self):
        try:
            sc = getattr(self, "_cfg_scroll", None)
            if sc is not None:
                w = sc.winfo_width()
                if w > 1 and w != getattr(self, "_cfg_wrap_w", 0):
                    self._cfg_wrap_w = w
                    self._sync_cfg_wrap()
        except Exception:
            pass
        if self.run_state in ("running", "stopping") and self.run_started_at:
            sec = int(time.time() - self.run_started_at)
            self.clock_lbl.configure(text=f"{sec // 60:02d}:{sec % 60:02d}")
        if self.run_state == "running":
            # 运行指示灯呼吸（低频，仅改颜色，开销可忽略）
            k = (math.sin(time.time() * 2.2) + 1) / 2
            try:
                self.pill_dot.configure(text_color=lerp_color(P["ok"], P["ok_soft"],
                                                              0.15 + 0.75 * k))
            except Exception:
                pass
        self.after(500, self._tick_clock)

    def _on_close(self):
        if self.run_state in ("running", "stopping"):
            tip = ("任务仍在运行，关闭将停止所有设备，确认退出？"
                   if self.run_state == "running"
                   else "仍在停止中，关闭窗口会立即退出（后台 adb 调用随进程结束），确认退出？")
            if not messagebox.askokcancel(APP_NAME, tip):
                return
            self._signal_stop()
        if self.mem_busy:
            if not messagebox.askokcancel(APP_NAME, "内存清理仍在进行，确认退出？"):
                return
        sys.stdout = self._orig_stdout
        self.destroy()


if __name__ == "__main__":
    enable_dpi_awareness()
    App().mainloop()
